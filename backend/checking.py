"""Проверка: тесты задачи (pytest) на эталоне и на вашем коде, оценка, отчёт.

- Прогон идёт в копии рабочей папки: файлы кода + tests/ + conftest.py с фикстурами (device, seed,
  data_dir), data/ по ссылке. Рабочая директория — корень, как при «Запустить».
- Тесты сначала гоняются на эталоне (результат кэшируется по версии задачи и окружению).
  Тест упал на эталоне -> «сломан», на оценку не влияет.
- Оценка 0–100: доля прошедших тестов, минус штрафы за лишние «Проверить», открытый эталон и время
  дольше прошлой попытки. Веса — в настройках.
- Уровень для повторений от оценки не зависит: код либо работает, либо нет (memory_grade). Правило действует
  на новые сдачи, прежние уровни остаются как были.
- Тесты, которые проходит и пустая функция, ничего не доказывают: расписание по ним не двигается (hollow)."""
import ast
import difflib
import hashlib
import json
import re
import shutil
from datetime import datetime

from . import bricks, llm, review, runner, semantic, taskfs
from .db import Attempt, BrickEvent, CheckRun, SessionLocal, Task, TaskVersion, get_setting

SCORE_DEFAULTS = {"free_checks": 2, "check_penalty": 3, "check_penalty_max": 15,
                  "ref_penalty": 30, "time_penalty": 10, "slower_pct": 20, "llm_judge": 0}


def score_settings(db) -> dict:
    out = {}
    for k, v in SCORE_DEFAULTS.items():
        try:
            out[k] = max(0, int(float(get_setting(db, k, str(v)))))
        except ValueError:
            out[k] = v
    return out


# ---------- прогоны ----------

def ref_key(version: TaskVersion, python: str, deps: str = "", mode: str = "") -> str:
    return hashlib.sha1(f"{python}\0{version.content_hash}\0{deps}\0{mode}".encode()).hexdigest()[:16]


def suite(db, task: Task, files: dict, assembly: dict, mine: dict, mode: str | None = None) -> tuple[dict, dict]:
    """(код для прогона, тесты) режима mode: мои файлы + кирпичики (bricks/, slots/) + общие тесты задачи,
    тесты режима (tests/<mode>/) и контрактные тесты слота."""
    mode = mode or taskfs.ref_mode(files)
    code, lib = bricks.assemble(db, task, files, assembly, mine, mode)
    # task.json — в папку прогона: проверки режима читают из него required_names / forbidden_names
    meta = {"task.json": files["task.json"]} if "task.json" in files else {}
    return {**lib, **code}, {**taskfs.test_files(files, mode), **bricks.contract_tests(db, files), **meta}


def reference_results(task: Task, version: TaskVersion, python: str, job=None, force=False, mode: str | None = None) -> dict:
    """Тесты режима на эталоне этого же режима (все зависимости — эталоны) — из кэша версии или свежий прогон.
    Ключ кэша учитывает режим и эталоны зависимостей: поменялся эталон кирпичика — тесты перепрогоняются."""
    files = json.loads(version.files)
    mode = mode or taskfs.ref_mode(files)
    with SessionLocal() as db:
        t = db.get(Task, task.id)
        try:
            code, tests = suite(db, t, files, {}, taskfs.reference_files(files, mode), mode)
        except bricks.DepError as e:
            return {"fatal": f"сборка не удалась: {e}", "tests": {}, "collection_errors": [], "ms": 0}
        key = ref_key(version, python, bricks.deps_key(db, t, files, None, mode), mode)
    cached = json.loads(version.ref_results or "{}")
    if not force and key in cached:
        if job:
            job.note(f"эталон ({taskfs.MODE_NAME[mode]}): результаты тестов из кэша (версия, зависимости и окружение не менялись)\n", "stdout")
        return cached[key]
    if job:
        job.note(f"=== тесты на эталоне · {taskfs.MODE_NAME[mode]} ===\n", "stdout")
    d = taskfs.run_dir(task.name, code, tests)
    try:
        res = runner.run_pytest(python, d, task.timeout, job)
    finally:
        shutil.rmtree(d, ignore_errors=True)
    res.pop("output", None)
    if not res.get("fatal") and not res.get("timeout"):
        with SessionLocal() as db:
            v = db.get(TaskVersion, version.id)
            cache = json.loads(v.ref_results or "{}")
            keep = {k: r for k, r in cache.items() if r.get("_mode") not in (None, mode)}  # кэш другого режима не трогаем
            v.ref_results = json.dumps({**keep, key: {**res, "_mode": mode}}, ensure_ascii=False)  # по ключу на режим
            db.commit()
    return res


def compare(ref: dict, mine: dict) -> list[dict]:
    """Итог по каждому тесту эталона: pass | fail | error | broken | skip."""
    out = []
    coll = {e["file"].split(".")[-1] + ".py": e for e in mine.get("collection_errors", [])}
    for e in ref.get("collection_errors", []):
        out.append({"id": e["file"], "name": e["file"], "file": e["file"], "status": "broken", "time": 0,
                    "message": "файл тестов не собирается даже на эталоне: " + e["message"], "text": e["text"]})
    for tid, r in ref.get("tests", {}).items():
        item = {"id": tid, "name": r["name"], "file": r["file"], "time": 0, "message": "", "text": "",
                "ref_time": r["time"]}
        if r["status"] in ("fail", "error"):
            item.update(status="broken", message="падает на эталоне: " + (r["message"] or r["status"]), text=r["text"],
                        mine=mine.get("tests", {}).get(tid, {}).get("status"))
        elif r["status"] == "skip":
            item["status"] = "skip"
        elif tid in mine.get("tests", {}):
            m = mine["tests"][tid]
            item.update(status=m["status"], time=m["time"], message=m["message"], text=m["text"])
        elif r["file"] in coll:
            e = coll[r["file"]]
            item.update(status="error", message="тесты не запустились: " + e["message"], text=e["text"])
        else:
            item.update(status="error", message="тест не выполнился" + (f": {mine['fatal']}" if mine.get("fatal") else ""))
        out.append(item)
    return out


def _run_one(task: Task, version: TaskVersion, code: dict, tests: dict, python: str, job, broken_note: str = "",
             mode: str | None = None) -> dict:
    ref = reference_results(task, version, python, job, mode=mode)
    if ref.get("fatal"):
        job.note(f"\n{ref['fatal']}\n")
        return {"fatal": ref["fatal"], "tests": []}
    job.note(f"\n=== тесты на вашем коде: {task.title}{f' · {taskfs.MODE_NAME[mode]}' if mode else ''} ===\n", "stdout")
    d = taskfs.run_dir(task.name, code, tests)
    try:
        mine = runner.run_pytest(python, d, task.timeout, job)
    finally:
        shutil.rmtree(d, ignore_errors=True)
    out = compare(ref, mine)
    if broken_note:
        for t in out:
            if t["status"] == "broken":
                t["message"] = f"{broken_note} · {t['message']}"
    return {"tests": out, "fatal": mine.get("fatal"), "timeout": mine.get("timeout"), "ms": mine["ms"]}


def run_tests(task: Task, version: TaskVersion, code: dict, python: str, job, assembly: dict | None = None,
              mode: str | None = None) -> dict:
    """Проверка в режиме mode с учётом кирпичиков: сначала собственные тесты кирпичиков «пишу сам» — каждый
    в своём режиме (глубокие первыми), потом тесты задачи на собранном коде. У тестов кирпичика — поле brick."""
    assembly = assembly or {}
    files = json.loads(version.files)
    mode = mode or taskfs.ref_mode(files)
    all_tests, fatal, timeout, ms, summary = [], None, None, 0, []
    with SessionLocal() as db:
        t = db.get(Task, task.id)
        try:
            nodes = bricks.tree(db, t, assembly, files, mode)
            merged, tests = suite(db, t, files, assembly, code, mode)
        except bricks.DepError as e:
            return {"fatal": f"сборка не удалась: {e}", "tests": [], "passed": 0, "total": 0, "broken": 0}
        own = []  # кирпичики «пишу сам»: их собственные тесты (в выбранном режиме) на моём коде кирпичика
        for n in sorted((n for n in nodes if bricks.is_self(assembly, n)), key=lambda n: -n["depth"]):
            bt = db.get(Task, n["task_id"])
            bfiles = json.loads(bt.current.files)
            bmode = bricks.node_mode(assembly, n)
            bmine = {n["main"]: merged.get(n["module"], ""), **{p: c for p, c in code.items() if p.startswith("bricks/")}}
            try:
                bcode, btests = suite(db, bt, bfiles, assembly, bmine, bmode)
            except bricks.DepError as e:
                own.append((n, None, None, None, str(e), bmode))
                continue
            own.append((n, bt, bt.current, (bcode, btests), "", bmode))
        broken_note = f"сломано зависимостью: {t.broken}" if t.broken else ""
    for n, bt, bv, pack, err, bmode in own:
        if err:
            all_tests.append({"id": f"brick:{n['name']}", "name": f"сборка кирпичика {n['name']}", "file": n["module"],
                              "status": "error", "message": err, "text": "", "time": 0, "brick": n["name"], "brick_title": n["title"]})
            summary.append({"name": n["name"], "title": n["title"], "passed": 0, "total": 1, "mode": bmode})
            continue
        r = _run_one(bt, bv, pack[0], pack[1], python, job, mode=bmode)
        tests_b = [{**x, "brick": n["name"], "brick_title": n["title"], "id": f"{n['name']}::{x['id']}"} for x in r["tests"]]
        if r.get("fatal") and not tests_b:
            tests_b = [{"id": f"brick:{n['name']}", "name": f"тесты кирпичика {n['name']}", "file": n["module"], "status": "error",
                        "message": r["fatal"], "text": "", "time": 0, "brick": n["name"], "brick_title": n["title"]}]
        counted = [x for x in tests_b if x["status"] not in ("broken", "skip")]
        summary.append({"name": n["name"], "title": n["title"], "task_id": bt.id, "mode": bmode,
                        "passed": sum(x["status"] == "pass" for x in counted), "total": len(counted)})
        all_tests += tests_b
        ms += r.get("ms") or 0
    r = _run_one(task, version, merged, tests, python, job, broken_note, mode)
    all_tests += r["tests"]
    fatal, timeout, ms = r.get("fatal"), r.get("timeout"), ms + (r.get("ms") or 0)
    counted = [t for t in all_tests if t["status"] not in ("broken", "skip")]
    return {"tests": all_tests, "passed": sum(t["status"] == "pass" for t in counted), "total": len(counted),
            "broken": sum(t["status"] == "broken" for t in all_tests), "bricks": summary,
            "fatal": fatal, "timeout": timeout, "ms": ms, "mode": mode, "checked_at": datetime.now().isoformat(timespec="seconds")}


def open_run(db, a: Attempt, kind: str) -> CheckRun:
    """Запись о проверке с кодом на момент нажатия. Код хранится, только если менялся с прошлой проверки."""
    last = next((r.files for r in reversed(a.check_runs) if r.files), None)
    r = CheckRun(attempt_id=a.id, kind=kind, total_ms=a.total_ms or 0, files="" if a.files == last else a.files)
    db.add(r)
    db.commit()
    return r


def close_run(run_id: int, result: dict, stopped: bool = False):
    """Итог проверки. «Не запустилось» и «упали тесты» — разные вещи: по первому нельзя судить, что человек помнит."""
    tests = result.get("tests", [])
    counted = [t for t in tests if t["status"] not in ("broken", "skip")]
    failed = [t for t in counted if t["status"] != "pass"]
    status = "stopped" if stopped else "timeout" if result.get("timeout") else "fatal" if result.get("fatal") or not counted \
        or all(t["message"].startswith(("тесты не запустились", "тест не выполнился")) for t in failed) and len(failed) == len(counted) else "ok"
    note = result.get("fatal") or (failed[0]["message"] if status == "fatal" and failed else "")
    with SessionLocal() as db:
        r = db.get(CheckRun, run_id)
        if r is None:
            return
        r.status, r.passed, r.total, r.note = status, len(counted) - len(failed), len(counted), note[:300]
        r.failed = json.dumps([{"id": t["id"], "name": t["name"], "brick": t.get("brick"), "message": (t["message"] or t["status"])[:200]}
                               for t in failed[:60]] if status == "ok" else [], ensure_ascii=False)
        db.commit()


def check_story(a: Attempt) -> list[dict]:
    """История проверок попытки: что упало, что починилось с прошлой, что изменилось в коде."""
    out, code, prev = [], None, None
    for i, r in enumerate(a.check_runs):
        now = json.loads(r.files) if r.files else code
        diff = {}
        if code is not None and now != code:
            diff = {f: unified_plain(code.get(f, ""), now.get(f, ""), f) for f in sorted({*code, *now}) if code.get(f, "") != now.get(f, "")}
        failed = json.loads(r.failed or "[]")
        ids = {t["id"] for t in failed}
        out.append({"n": i + 1, "kind": r.kind, "status": r.status, "passed": r.passed, "total": r.total, "note": r.note or "",
                    "failed": failed, "fixed": [t["name"] for t in prev if t["id"] not in ids] if prev is not None and r.status == "ok" else [],
                    "ms": r.total_ms or 0, "diff": diff})
        code = now
        if r.status == "ok":
            prev = failed
    return out


def unified_plain(a: str, b: str, name: str) -> str:
    return "".join(difflib.unified_diff(a.splitlines(True), b.splitlines(True), f"было/{name}", f"стало/{name}", n=2))


def hollow_code(files: dict, roles: dict, mode: str) -> list[dict]:
    """Код без решения: заготовка как есть и эталон, у которого вместо тел функций pass."""
    stub, emptied = {}, False
    for name, text in taskfs.reference_files(files, mode).items():
        if roles.get(name) == "given":
            stub[name] = text
            continue
        tree = ast.parse(text)
        for n in ast.walk(tree):
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                n.body, emptied = [ast.Pass()], True
        stub[name] = ast.unparse(tree)
    start = taskfs.attempt_start_files(files, roles, mode)
    return [start, stub] if emptied else [start]  # эталон без функций (SGD = torch.optim.SGD) пустым не сделать


def hollow_files(name: str, tid: int, files: dict, roles: dict, python: str, timeout: int, mode: str, ref: dict | None = None) -> bool:
    """Прошёл ли тесты хоть один код без решения. ref — прогон эталона: тесты, упавшие на нём, не в счёт."""
    broken = {i for i, r in (ref or {}).get("tests", {}).items() if r["status"] != "pass"}
    try:
        for code in hollow_code(files, roles, mode):
            with SessionLocal() as db:
                pack = suite(db, db.get(Task, tid), files, {}, code, mode)
            d = taskfs.run_dir(name, *pack)
            try:
                mine = runner.run_pytest(python, d, timeout)
            finally:
                shutil.rmtree(d, ignore_errors=True)
            seen = [r["status"] for i, r in mine.get("tests", {}).items() if i not in broken and r["status"] != "skip"]
            if seen and not mine.get("fatal") and not mine.get("collection_errors") and all(x == "pass" for x in seen):
                return True
    except (bricks.DepError, SyntaxError):
        pass
    return False


def hollow(task: Task, version: TaskVersion, python: str, mode: str) -> bool:
    """Тесты задачи проходит код без решения: «100» по ним ничего не значит. Ответ хранится рядом с прогоном эталона."""
    ref = reference_results(task, version, python, mode=mode)
    if "hollow" in ref or ref.get("fatal") or ref.get("timeout"):
        return bool(ref.get("hollow"))
    found = hollow_files(task.name, task.id, json.loads(version.files), json.loads(version.roles or "{}"), python, task.timeout, mode, ref)
    with SessionLocal() as db:
        v = db.get(TaskVersion, version.id)
        cache = json.loads(v.ref_results or "{}")
        for r in cache.values():
            if r.get("_mode") == mode:
                r["hollow"] = found
        v.ref_results = json.dumps(cache, ensure_ascii=False)
        db.commit()
    return found


def run_check(attempt_id: int, job, code: dict, final: bool = False) -> dict:
    """«Проверить» / «Сдать»: тесты на снимке кода code — том самом, что записан в CheckRun."""
    with SessionLocal() as db:
        a = db.get(Attempt, attempt_id)
        task, version = a.task, db.get(TaskVersion, a.version_id)
        assembly = json.loads(a.assembly or "{}")
        mode = a.mode or "scratch"
        python = taskfs.resolve_python(task.python)
    res = run_tests(task, version, code, python, job, assembly, mode)
    if not final:
        return res
    own = own_tests(res)  # всё прошло: а поймали бы эти тесты пустой ответ?
    with SessionLocal() as db:  # версия перечитывается: в ней уже лежит свежий прогон эталона
        if own and all(t["status"] == "pass" for t in own):
            res["hollow"] = hollow(task, db.get(TaskVersion, version.id), python, mode)
        for b in res.get("bricks") or []:
            if b.get("task_id") and b["total"] and b["passed"] == b["total"]:
                bt = db.get(Task, b["task_id"])
                b["hollow"] = hollow(bt, bt.current, python, b["mode"])
    return res


def own_tests(result: dict) -> list[dict]:
    """Учтённые тесты самой задачи: без сломанных на эталоне и без тестов кирпичиков."""
    return [t for t in result.get("tests", []) if t["status"] not in ("broken", "skip") and not t.get("brick")]


def bad_bricks(result: dict) -> list[dict]:
    return [b for b in result.get("bricks") or [] if b["passed"] < b["total"]]


def no_verdict(result: dict) -> bool:
    """Прогон ничего не говорит о коде: судить не по чему, прогон остановил человек или в окружении нет pytest.
    Код, который сам оборвал прогон (бесконечный цикл, os._exit), сюда не относится: он не верен."""
    return not own_tests(result) or bool(result.get("stopped")) or "нет pytest" in (result.get("fatal") or "")


# ---------- оценка и отчёт ----------

def unified(a: str, b: str, name: str) -> str:
    return "".join(difflib.unified_diff(a.splitlines(True), b.splitlines(True), f"эталон/{name}", f"моё/{name}", n=3))


def previous(db, a: Attempt):
    """Прошлая сданная попытка того же режима (время сравниваем с «библиотекой» — по библиотеке)."""
    rows = (db.query(Attempt).filter(Attempt.task_id == a.task_id, Attempt.status == "submitted",
                                     Attempt.id != a.id, Attempt.finished_at < a.finished_at)
            .order_by(Attempt.finished_at.desc()).all())
    return next((x for x in rows if (x.mode or "scratch") == (a.mode or "scratch")), None)


def fmt_ms(ms) -> str:
    s = int((ms or 0) / 1000)
    return f"{s // 60:02d}:{s % 60:02d}"


def red_checks(a: Attempt) -> int:
    """Проверки до сдачи, на которых код запустился, но дал неверный ответ. Опечатки и ошибки импорта не в счёт."""
    return sum(r.kind == "check" and r.status == "ok" and r.passed < r.total for r in a.check_runs)


def memory_grade(a: Attempt, result: dict, w: dict) -> tuple[int | None, str]:
    """Уровень для повторений и причина одной фразой. Доля тестов тут ни при чём: у FSRS «трудно» значит «вспомнил
    с усилием», а код с дефектом на краях проходит и 85 тестов из 86. «Легко» ставит только человек."""
    if result.get("hollow"):
        return None, "тесты проходит и пустая функция, по ним нельзя судить: расписание не сдвинулось"
    if result.get("timeout") or any(t["status"] != "pass" for t in own_tests(result)):
        return 1, "код пока не верен → забыл"
    if a.ref_opened:
        return 1, "верно, но с открытым эталоном → забыл"
    red = red_checks(a)
    if red > w["free_checks"]:
        return 2, f"верно, но до этого {red} проверок с ошибкой (без последствий {w['free_checks']}) → трудно"
    if bad := bad_bricks(result):  # упавший кирпичик получает свой повтор отдельно
        return 3, f"код самой задачи верен → нормально; отдельно вернётся {'кирпичик' if len(bad) == 1 else 'кирпичики'} {', '.join(b['name'] for b in bad)}"
    return 3, "код верен → нормально"


def score_attempt(db, a: Attempt, result: dict) -> dict:
    """Оценка 0–100 (формула видна в отчёте) и уровень для повторений (memory_grade)."""
    w = score_settings(db)
    prev = previous(db, a)
    parts, reasons = [], []
    # зависший код — это не «нет результата»: тесты не прошли, задача должна вернуться на повтор
    base = None if no_verdict(result) else 100 * result["passed"] / result["total"]
    score, grade = base, None
    if base is not None:
        parts.append(f"тесты {result['passed']}/{result['total']} → {base:.0f}")
        extra = max(0, a.checks - w["free_checks"])
        if extra:
            p = min(w["check_penalty_max"], extra * w["check_penalty"])
            score -= p
            parts.append(f"«Проверить» {a.checks} раз (без штрафа {w['free_checks']}) → −{p}")
        if a.ref_opened:
            score -= w["ref_penalty"]
            parts.append(f"открыт эталон → −{w['ref_penalty']}")
        if prev and prev.total_ms and a.total_ms > prev.total_ms * (1 + w["slower_pct"] / 100):
            score -= w["time_penalty"]
            parts.append(f"время {fmt_ms(a.total_ms)} дольше прошлого ({fmt_ms(prev.total_ms)}) больше чем на "
                         f"{w['slower_pct']}% → −{w['time_penalty']}")
        score = max(0, min(100, round(score)))
        grade, why = memory_grade(a, result, w)
        reasons.append(why)
    else:
        reasons.append("нет результатов тестов — поставьте уровень сами («не согласен»)")
    return {"score": score, "grade": grade, "parts": parts, "reasons": reasons, "weights": w,
            "prev": {"id": prev.id, "total_ms": prev.total_ms, "score": prev.score} if prev else None}


def warnings(a: Attempt, result: dict, sc: dict) -> list[dict]:
    out = []
    prev = sc["prev"]
    if prev:
        diff = a.total_ms - prev["total_ms"]
        out.append({"level": "warn" if diff > 0 else "ok",
                    "text": f"Решил за {fmt_ms(a.total_ms)} (прошлый раз {fmt_ms(prev['total_ms'])}, "
                            f"{'+' if diff > 0 else '−'}{fmt_ms(abs(diff))})"})
    else:
        out.append({"level": "ok", "text": f"Решил за {fmt_ms(a.total_ms)} — первая сданная попытка"})
    if result.get("fatal"):
        out.append({"level": "err", "text": result["fatal"]})
    for t in result.get("tests", []):
        if t["status"] in ("fail", "error"):
            first = (t["message"] or t["status"]).strip().splitlines() or [t["status"]]
            out.append({"level": "err", "text": f"{t['name']}: {first[0][:200]}"})
        elif t["status"] == "broken":
            out.append({"level": "warn", "text": f"{t['name']}: тест сломан на эталоне — не учитывался"
                        + (". Твой код его проходит: возможно, ошибся эталон" if t.get("mine") == "pass" else "")})
    if result.get("total") and result["passed"] == result["total"]:
        out.append({"level": "ok", "text": f"Прошли все учтённые тесты ({result['total']})" if result.get("broken") else f"Все тесты прошли ({result['total']})"})
    if a.checks:
        out.append({"level": "warn" if a.checks > sc["weights"]["free_checks"] else "ok",
                    "text": f"«Проверить» нажато {a.checks} раз"})
    if a.ref_opened:
        out.append({"level": "warn", "text": "Эталон открыт до сдачи"})
    return out


def first_line(t: dict) -> str:
    text = ((t.get("message") or "").strip().splitlines() or [t["status"]])[0]
    return re.sub(r" \(\S*/run-[^)]*\)", "", text)[:240]  # путь временной папки прогона ничего не объясняет


def failed_ids(a: Attempt) -> set[str]:
    res = (json.loads(a.report) if a.report else {}).get("result") or {}
    return {t["id"] for t in res.get("tests", []) if t["status"] in ("fail", "error")}


def not_started(t: dict) -> bool:
    return (t.get("message") or "").startswith(("тесты не запустились", "тест не выполнился"))


def broken_text(tests: list[dict]) -> str:
    """Сколько тестов упало на самом эталоне и чем первый из них. Пусто — таких нет."""
    broken = [t for t in tests if t["status"] == "broken"]
    if not broken:
        return ""
    why = first_line(broken[0]).split("падает на эталоне: ")[-1]
    return f"{len(broken)} из {len(tests)} тестов падают на самом эталоне: {taskfs.cut(why, 140)}"


def summary(a: Attempt, again: bool = True) -> dict | None:
    """Главное о сданной попытке: чем кончилось, какие проверки упали (варианты одного теста — вместе), было ли так раньше
    (again; для списков лишнее). Считается на лету по сохранённому отчёту, поэтому есть и у старых попыток."""
    if a.status != "submitted" or not a.report:
        return None
    rep = json.loads(a.report)
    res = rep.get("result") or {}
    tests = [t for t in res.get("tests", []) if t["status"] not in ("broken", "skip")]
    failed = [t for t in tests if t["status"] != "pass"]
    groups: dict = {}
    for t in failed:
        g = groups.setdefault((t.get("brick"), re.sub(r"\[.*\]$", "", t["name"])),
                              {"name": re.sub(r"\[.*\]$", "", t["name"]), "count": 0, "message": first_line(t), "brick": t.get("brick")})
        g["count"] += 1
    if res.get("timeout"):
        kind, text = "timeout", "Код не уложился в лимит времени: похоже на бесконечный цикл."
    elif not tests:
        why = broken_text(res.get("tests", []))
        kind, text = "no_result", f"{why}. Судить не по чему: нужно чинить задачу, а не твой код." if why else \
            f"Тесты не дали результата: {res.get('fatal') or 'причина неизвестна'}"
    elif res.get("stopped"):
        kind, text = "no_result", "Прогон остановлен, результата нет."
    elif failed and len(failed) == len(tests) and all(map(not_started, failed)):
        kind, text = "not_run", first_line(failed[0]).replace("тесты не запустились", "Код не запустился").replace("тест не выполнился", "Код не запустился")
        if "pytest не выдал отчёт" in text:
            text = "Прогон оборвался на полпути: код завершил процесс (exit) или уронил интерпретатор."
    elif failed and all(t.get("brick") for t in failed) and any(not t.get("brick") for t in tests):
        names = sorted({t["brick"] for t in failed})
        n = sum(t.get("brick") in names for t in tests)
        kind, text = "defect", (f"Сама задача решена верно, дефект в {'кирпичике' if len(names) == 1 else 'кирпичиках'} {', '.join(names)}: "
                                f"не прошло {len(failed)} из {n} {'его' if len(names) == 1 else 'их'} тестов.")
    elif failed:
        kind, text = "defect", f"В коде дефект: не прошло {len(failed)} из {len(tests)}."
    elif res.get("hollow"):
        why = broken_text(res.get("tests", []))
        kind, text = "vacuous", (f"{why}. Оставшиеся проходит и пустая функция." if why else
                                 "Тесты проходят, но их проходит и пустая функция. Допиши в задачу проверку, которая ловит неверный ответ.")
    else:
        kind, text = "solved", "Код верен: прошли все тесты."
    ids, same = {t["id"] for t in failed}, None
    if again and kind == "defect":  # тот же набор упавших тестов — это факт, а не доказательство той же ошибки
        same = max((x for x in a.task.attempts if x.status == "submitted" and x.version_id == a.version_id and x.finished_at
                    and x.finished_at.date() < a.finished_at.date() and (x.mode or "scratch") == (a.mode or "scratch") and failed_ids(x) == ids),
                   key=lambda x: x.finished_at, default=None)
    why = " · ".join(rep.get("reasons") or [])
    return {"kind": kind, "text": text, "groups": list(groups.values()) if kind == "defect" else [], "red_checks": red_checks(a),
            "same_as": {"attempt_id": same.id, "date": same.finished_at.date().isoformat()} if same else None,
            "grade_why": why if not why or rep.get("rule") == 2 else f"{why} (по прежнему правилу)"}


def finish_submit(attempt_id: int, result: dict):
    """После финального прогона: оценка, отчёт, расписание; затем (если включён) комментарий LLM."""
    with SessionLocal() as db:
        a = db.get(Attempt, attempt_id)
        version = db.get(TaskVersion, a.version_id)
        files = json.loads(version.files)
        roles = json.loads(version.roles or "{}")
        assembly = json.loads(a.assembly or "{}")
        mine = json.loads(a.files)
        sc = score_attempt(db, a, result)
        mode = a.mode or "scratch"
        try:  # эталон для сравнения — из того же режима
            ref_code = bricks.reference_code(db, a.task, files, assembly, mode)
            written = bricks.written_paths(db, a.task, files, assembly, mode)
        except bricks.DepError:
            ref_code = taskfs.reference_files(files, mode)
            written = sorted(f for f in set(ref_code) | set(mine) if roles.get(f, "write") == "write")
        brick_events(db, a, result, mine)
        diffs = {f: semantic.unified(ref_code.get(f, ""), mine.get(f, ""), f) for f in written}  # по смыслу
        history = [{"id": x.id, "date": x.finished_at.isoformat(timespec="minutes"), "score": x.score,
                    "total_ms": x.total_ms} for x in a.task.attempts
                   if x.status == "submitted" and x.id != a.id and (x.mode or "scratch") == mode]  # история того же режима
        history.append({"id": a.id, "date": a.finished_at.isoformat(timespec="minutes"), "score": sc["score"],
                        "total_ms": a.total_ms})
        report = {"rule": 2, "result": result, **sc, "diffs": diffs, "written": written, "history": history,
                  "warnings": warnings(a, result, sc), "judge": "pending" if sc["weights"]["llm_judge"] else None}
        a.score, a.grade_auto = sc["score"], sc["grade"]
        if not a.grade_manual:
            a.grade = sc["grade"]
        a.status, a.rule = "submitted", 2
        a.report = json.dumps(report, ensure_ascii=False)
        review.replay(db, a.task)
        db.commit()
        title = a.task.title
    if not sc["weights"]["llm_judge"]:
        return
    s = llm.settings()
    model = s["groq_model"] if s["llm_provider"] == "groq" else s["ollama_model"]
    try:
        judge = {"ok": True, **llm.review_comment(title, {f: ref_code.get(f, "") for f in written},
                                                  {f: mine.get(f, "") for f in written})}
    except llm.LLMError as e:
        judge = {"ok": False, "error": str(e)}
    judge.update(provider=s["llm_provider"], model=model)
    with SessionLocal() as db:
        a = db.get(Attempt, attempt_id)
        rep = json.loads(a.report)
        rep["judge"] = judge
        a.report = json.dumps(rep, ensure_ascii=False)
        db.commit()


def brick_events(db, a: Attempt, result: dict, mine: dict):
    """Кирпичики «пишу сам» в составной задаче -> событие повторения у самого кирпичика:
    его тесты прошли — «нормально», упали — «забыл» (и строка в «Сегодня»)."""
    files = json.loads(db.get(TaskVersion, a.version_id).files)
    assembly = json.loads(a.assembly or "{}")
    try:
        nodes = {n["name"]: n for n in bricks.tree(db, a.task, assembly, files, a.mode or "scratch")}
    except bricks.DepError:
        return
    for b in result.get("bricks") or []:
        n = nodes.get(b["name"])
        if not n or b.get("hollow"):  # тесты кирпичика проходит и пустая функция: о памяти они молчат
            continue
        ok = bool(b["total"]) and b["passed"] == b["total"]
        bad = [t for t in result.get("tests", []) if t.get("brick") == b["name"] and t["status"] in ("fail", "error")]
        note = "; ".join(f"{t['name']}: {(t['message'] or t['status']).strip().splitlines()[0][:120]}" for t in bad[:3])
        db.add(BrickEvent(task_id=n["task_id"], parent_task_id=a.task_id, attempt_id=a.id, dep_name=b["name"],
                          at=a.finished_at, passed=int(ok), grade=3 if ok else 1, code=mine.get(n["module"], ""), note=note,
                          mode=b.get("mode") or bricks.node_mode(assembly, n)))  # повтор — в том режиме, в котором кирпичик написан
        db.flush()
        review.replay(db, db.get(Task, n["task_id"]))


def set_manual_grade(db, a: Attempt, grade: int | None):
    """«Не согласен с оценкой»: ручной уровень (None — вернуть автоматический)."""
    if grade is None:
        a.grade_manual, a.grade = 0, a.grade_auto
    else:
        a.grade_manual, a.grade = 1, grade
    review.replay(db, a.task)
    db.commit()
