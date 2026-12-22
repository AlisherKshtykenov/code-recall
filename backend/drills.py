"""«Расследование»: в рабочий код внесён один дефект, его надо доказать и починить.

1. Улика — свой маленький тест в clue.py. Он обязан проходить на верном коде и падать на сломанном;
   проверяется тремя прогонами с разным seed, чтобы случайное падение не засчиталось.
2. Починка — правка кода, её подтверждают скрытые тесты задачи.

Подсказки открываются по одной: принцип → на каких входах искать → упавший тест → строка.
Расписание FSRS не меняется: чтение чужого кода и написание по памяти — разные навыки."""
import ast
import json
import shutil
import threading
from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from . import bricks, bugs, checking, files_api, runner, semantic, taskfs
from .db import Drill, SessionLocal, Task, TaskVersion

router = APIRouter(prefix="/api")
CLUE = "clue.py"
HINTS = ("Какой принцип нарушен", "На каких входах искать", "Упавший тест", "Строка с дефектом")
STATUS = {"active": "в процессе", "fixed": "починено", "gave_up": "открыт разбор"}
CLUE_TIMEOUT = 40  # секунд на один прогон улики: импорт torch на холодную бывает долгим
REPEAT_DAYS = 14  # через сколько дней снова предлагать дефект, который не дался без подсказок

BUSY: set[int] = set()  # расследования, у которых сейчас идёт прогон
STARTING: set[int] = set()  # задачи, для которых дефект сейчас подбирается
LOCK = threading.Lock()

SEEDS = '''import random

import pytest


@pytest.fixture(params=[0, 1, 2], autouse=True)
def _recall_seed(request):
    random.seed(request.param)
    try:
        import numpy as np
        np.random.seed(request.param)
    except ImportError:
        pass
    try:
        import torch
        torch.manual_seed(request.param)
    except ImportError:
        pass
'''


def get_db():
    with SessionLocal() as db:
        yield db


def load(db, did) -> Drill:
    d = db.get(Drill, did)
    if d is None:
        raise HTTPException(404, "расследование не найдено")
    return d


def active(db, did) -> Drill:
    d = load(db, did)
    if d.status != "active":
        raise HTTPException(409, "расследование уже закрыто")
    return d


def ddir(d: Drill):
    return taskfs.work_dir(d.task.name, ".drills", d.id)


def claim(pool: set, key: int, message: str):
    with LOCK:
        if key in pool:
            raise HTTPException(409, message)
        pool.add(key)


# ---------- какие дефекты есть и какой взять ----------

def playable(db, t: Task) -> list[dict]:
    """Дефекты, которые подходят к текущей версии задачи. Стены не берём: один прогон у них идёт минуты."""
    files = json.loads(t.current.files) if t.current else {}
    if not files or bricks.level_of(files) == "wall":
        return []
    main, modes, out = bricks.main_module(t, files), taskfs.modes_of(files), []
    for b in bugs.catalog(t.name, files):
        mode = b.get("mode") or "scratch"
        if mode in modes and bugs.plant(taskfs.reference_files(files, mode), b, main):
            out.append({**b, "mode": mode})
    return out


def is_clean(d: Drill) -> bool:
    return d.status == "fixed" and bool(d.clue_ok) and not d.hints


def ordered(t: Task, items: list[dict], now: datetime | None = None) -> list[dict]:
    """Сначала невиданные дефекты, потом те, что не дались чисто (давние первыми), потом остальные."""
    last = {d.bug_id: d for d in t.drills if d.status != "active"}

    def key(b):
        d = last.get(b["id"])
        return (0, 0) if d is None else (2 if is_clean(d) else 1, d.finished_at.timestamp())
    return sorted(items, key=key)


def summary(db, t: Task) -> dict:
    """Для страницы задачи. Дефекты без названий: название выдало бы ответ."""
    items = playable(db, t)
    last = {d.bug_id: d for d in t.drills if d.status != "active"}
    seen = [last[b["id"]] for b in items if b["id"] in last]
    act = next((d for d in reversed(t.drills) if d.status == "active"), None)
    return {"total": len(items), "seen": len(seen), "clean": sum(map(is_clean, seen)), "active": act.id if act else None,
            "solved_before": any(a.status == "submitted" and (a.mode or "scratch") == "scratch" for a in t.attempts),
            "history": [journal_row(d) for d in reversed(t.drills)]}


def suggestion(db, tasks: list[Task]) -> dict | None:
    """Одно расследование для «Сегодня»: начатое или по задаче, которую уже писал с нуля не хуже чем «нормально»."""
    now = datetime.now()
    act = db.query(Drill).filter_by(status="active").order_by(Drill.id.desc()).first()
    if act:
        return {"task_id": act.task_id, "name": act.task.name, "title": act.task.title, "drill": act.id,
                "symptom": json.loads(act.bug).get("symptom", ""), "reason": "не закончено"}
    if any(d.finished_at and d.finished_at.date() == now.date() for t in tasks for d in t.drills):
        return None  # одного в день достаточно
    best = None
    for t in tasks:
        done = [a for a in t.attempts if a.status == "submitted" and (a.mode or "scratch") == "scratch"]
        if not done or (max(done, key=lambda a: a.finished_at).grade or 0) < 3:
            continue
        items = ordered(t, playable(db, t))
        if not items:
            continue
        last = {d.bug_id: d for d in t.drills if d.status != "active"}.get(items[0]["id"])
        if last and (is_clean(last) or last.finished_at > now - timedelta(days=REPEAT_DAYS)):
            continue
        recent = max((d.finished_at for d in t.drills if d.finished_at), default=datetime.min)
        key = (last is not None, recent, t.id)  # новое раньше повторов; давно не расследованные задачи раньше
        if best is None or key < best[0]:
            best = (key, t, items[0], last)
    if not best:
        return None
    _, t, b, last = best
    return {"task_id": t.id, "name": t.name, "title": t.title, "drill": None, "symptom": b["symptom"],
            "reason": "в прошлый раз понадобилась помощь" if last else "этот код ты уже писал сам"}


def journal_row(d: Drill) -> dict:
    return {"type": "drill", "id": d.id, "task_id": d.task_id, "task": d.task.title, "kind": d.task.kind,
            "status": d.status, "status_name": STATUS.get(d.status, d.status), "mode": d.mode, "mode_name": taskfs.MODE_NAME[d.mode],
            "date": (d.finished_at or d.started_at).isoformat(timespec="minutes"),
            "started_at": d.started_at.isoformat(timespec="minutes"), "total_ms": d.total_ms,
            "checks": (d.clue_tries or 0) + (d.fix_tries or 0), "clue_ok": bool(d.clue_ok), "hints": d.hints or 0,
            "reason": outcome_text(d)}


def outcome_text(d: Drill) -> str:
    if d.status == "active":
        return ""
    clue = "улика найдена" if d.clue_ok else "без улики"
    return f"{clue}, " + (f"подсказок: {d.hints}" if d.hints else "без подсказок")


# ---------- начало ----------

def clue_template(broken: dict, main: str) -> str:
    code = broken.get(main, "")
    names = bugs.public_names(code)
    lib = "import torch\n" if "import torch" in code else "import numpy as np\n" if "numpy" in code else ""
    return (f"{lib}{chr(10) if lib else ''}from {main[:-3].replace('/', '.')} import {', '.join(names) or '*'}\n\n\n"
            "def test_clue():\n    # возьми вход, на котором дефект должен проявиться, и напиши, что ждёшь от верного кода\n    assert ...\n")


def verify(tid: int, version_id: int, bug: dict, python: str) -> tuple[dict, dict, list] | None:
    """Прогнать тесты задачи на сломанном коде. Годится дефект, который ловят тесты поведения и который не вешает прогон."""
    with SessionLocal() as db:
        t, v = db.get(Task, tid), db.get(TaskVersion, version_id)
        files = json.loads(v.files)
        planted = bugs.plant(taskfs.reference_files(files, bug["mode"]), bug, bricks.main_module(t, files))
        if not planted:
            return None
        correct, broken = planted
        code, tests = checking.suite(db, t, files, {}, broken, bug["mode"])
    res = checking._run_one(t, v, code, tests, python, runner.Job("drill"), mode=bug["mode"])
    if res.get("fatal") or res.get("timeout"):
        return None
    failing = [{"name": x["name"], "message": (x["message"] or x["status"])[:600]} for x in res["tests"]
               if x["status"] in ("fail", "error") and not is_rule(x)]
    return (correct, broken, failing) if failing else None


def is_rule(test: dict) -> bool:
    """Проверка режима («нельзя вызывать готовую функцию»), а не поведения."""
    return test["file"].startswith(("test_scratch__", "test_library__"))


@router.get("/tasks/{tid}/drills")
def task_drills(tid: int, db=Depends(get_db)):
    t = db.get(Task, tid)
    if t is None:
        raise HTTPException(404, "задача не найдена")
    return summary(db, t)


@router.post("/tasks/{tid}/drills")
def start(tid: int, db=Depends(get_db)):
    """Начать расследование: {drill} — уже начатое, {job} — подбирается новое (в результате задания — drill)."""
    t = db.get(Task, tid)
    if t is None:
        raise HTTPException(404, "задача не найдена")
    act = next((d for d in reversed(t.drills) if d.status == "active"), None)
    if act:
        return {"drill": act.id}
    items = ordered(t, playable(db, t))
    if not items:
        raise HTTPException(400, "для этой задачи нет подходящих дефектов")
    try:
        python = taskfs.resolve_python(t.python)
    except ValueError as e:
        raise HTTPException(400, str(e))
    vid = t.current.id
    main = bricks.main_module(t)
    claim(STARTING, tid, "дефект для этой задачи уже подбирается")
    job = runner.new_job("drill")
    job.state = "running"

    def go():
        result = {"status": "error", "error": "Ни один дефект не подтвердился тестами: проверь, что тесты проходят на эталоне."}
        try:
            for bug in items:
                ok = verify(tid, vid, bug, python)
                if not ok:
                    continue
                correct, broken, failing = ok
                with SessionLocal() as db2:
                    d = Drill(task_id=tid, version_id=vid, mode=bug["mode"], bug_id=bug["id"], bug=dump(bug), correct=dump(correct),
                              broken=dump(broken), failing=dump(failing[:20]), files=dump({**broken, CLUE: clue_template(broken, main)}))
                    db2.add(d)
                    db2.commit()
                    result = {"status": "ok", "drill": d.id}
                break
        except Exception as e:
            result = {"status": "error", "error": f"не удалось подготовить расследование: {e}"}
        finally:
            STARTING.discard(tid)
            job.finish(result)
    threading.Thread(target=go, daemon=True).start()
    return {"job": job.id}


def dump(x) -> str:
    return json.dumps(x, ensure_ascii=False)


# ---------- состояние ----------

def hint_text(d: Drill, n: int) -> str:
    bug = json.loads(d.bug)
    if n == 1:
        return bug["principle"]
    if n == 2:
        return bug["inputs"]
    if n == 3:
        f = json.loads(d.failing)
        return f"{f[0]['name']}\n{f[0]['message']}" if f else "нет данных"
    c = bugs.changed(json.loads(d.correct), json.loads(d.broken))
    return f"{c['file']}, строка {c['line']}: {c['now']}"


def public(db, d: Drill) -> dict:
    t, bug = d.task, json.loads(d.bug)
    v = db.get(TaskVersion, d.version_id)
    files = json.loads(v.files) if v else {}
    try:
        py = taskfs.resolve_python(t.python)
    except ValueError as e:
        py = f"ошибка: {e}"
    out = {"id": d.id, "task_id": t.id, "name": t.name, "title": t.title, "mode": d.mode, "status": d.status,
           "symptom": bug["symptom"], "description": files.get("description.md", ""), "files": sorted(json.loads(d.files)),
           "code_files": sorted(json.loads(d.broken)), "clue_file": CLUE, "clue_ok": bool(d.clue_ok), "clue_tries": d.clue_tries or 0,
           "fix_tries": d.fix_tries or 0, "hints": [{"title": HINTS[i], "text": hint_text(d, i + 1)} for i in range(d.hints or 0)],
           "next_hint": HINTS[d.hints or 0] if (d.hints or 0) < len(HINTS) else None, "hints_total": len(HINTS),
           "total_ms": d.total_ms or 0, "timeout": t.timeout, "python": py, "busy": d.id in BUSY,
           "main_file": bricks.main_module(t, files), "outcome": outcome_text(d),
           "finished_at": d.finished_at.isoformat(timespec="minutes") if d.finished_at else None}
    if d.status != "active":
        correct, broken, mine = json.loads(d.correct), json.loads(d.broken), json.loads(d.files)
        where = bugs.changed(correct, broken)
        out["debrief"] = {**where, "principle": bug["principle"], "inputs": bug["inputs"], "why": bug["why"], "failing": json.loads(d.failing),
                          "clue": mine.get(CLUE, "") if d.clue_ok else "",
                          "correct": correct.get(where["file"], ""), "broken": broken.get(where["file"], ""),
                          "mine": mine.get(where["file"], ""),
                          "same_fix": semantic.compare(mine.get(where["file"], ""), correct.get(where["file"], "")).get("equal", False)}
    return out


def write_workdir(db, d: Drill):
    """Папка расследования: код с дефектом и улика в корне, кирпичики-эталоны и slots/ — в .lib/."""
    files = json.loads(d.files)
    taskfs.write_code(ddir(d), files)
    v = db.get(TaskVersion, d.version_id)
    try:
        _, lib = bricks.assemble(db, d.task, json.loads(v.files), {}, code_only(files), d.mode)
    except bricks.DepError:
        lib = {}
    bricks.write_lib(ddir(d), lib)


def code_only(files: dict) -> dict:
    return {f: c for f, c in files.items() if f != CLUE}


@router.get("/drills/{did}")
def get(did: int, db=Depends(get_db)):
    d = load(db, did)
    if d.status == "active":
        write_workdir(db, d)
    return public(db, d)


class TimeIn(BaseModel):
    total_ms: int


@router.put("/drills/{did}/time")
def save_time(did: int, body: TimeIn, db=Depends(get_db)):
    d = active(db, did)
    d.total_ms = max(d.total_ms or 0, body.total_ms)
    db.commit()
    return {"ok": True}


# ---------- улика ----------

READS_FILES = ("inspect", "os", "sys", "pathlib", "subprocess", "importlib", "ast", "io", "builtins")


def clue_problem(code: str, names: list[str], forbidden_modules: list[str]) -> str:
    """Почему улику нельзя принять ещё до прогона: '' — можно. Сверка с готовой функцией библиотеки не требует
    знать, что должно получиться, поэтому ожидаемое значение считают сами."""
    try:
        tree = ast.parse(code)
    except SyntaxError as e:
        return f"в улике синтаксическая ошибка, строка {e.lineno}: {e.msg}"
    if not any(isinstance(n, ast.FunctionDef) and n.name.startswith("test_") for n in ast.walk(tree)):
        return "в clue.py нет функции test_…: без неё проверять нечего"
    if any(isinstance(n, ast.Assert) and isinstance(n.test, ast.Constant) for n in ast.walk(tree)):
        return "замени «assert ...» на настоящую проверку: вход и то, что от него ждёшь"
    checks = [n for n in ast.walk(tree) if isinstance(n, ast.Assert)
              or isinstance(n, ast.Call) and getattr(n.func, "attr", getattr(n.func, "id", "")).startswith(("assert", "raises"))]
    if not checks:
        return "в улике нет ни одного assert: она пройдёт на любом коде"
    banned = tuple(m for m in forbidden_modules if m not in ("numpy", "torch", "pandas"))

    def hit(mod: str) -> bool:
        return any(mod == b or mod.startswith(b + ".") for b in banned)
    for n in ast.walk(tree):
        mods = [a.name for a in n.names] if isinstance(n, ast.Import) else \
            [n.module or "", *(f"{n.module}.{a.name}" for a in n.names)] if isinstance(n, ast.ImportFrom) else []
        if any(m.split(".")[0] in READS_FILES for m in mods) or isinstance(n, ast.Name) and n.id in ("open", "__import__", "eval", "exec"):
            return "улика проверяет поведение функции, а не её исходный текст"
        bad = next((m for m in mods if hit(m)), None)
        if bad or isinstance(n, ast.Attribute) and (hit(ast.unparse(n)) or n.attr in names and isinstance(n.value, ast.Name)
                                                    and n.value.id in ("torch", "np", "numpy", "F")):
            what = bad or ast.unparse(n)
            return f"сверять с готовой {what} нельзя: посчитай ожидаемое сам или проверь свойство результата"
    return ""


def run_clue(t: Task, code: dict, clue: str, python: str) -> dict:
    d = taskfs.run_dir(t.name, code, {"tests/test_clue.py": clue, "tests/conftest.py": SEEDS})
    try:
        return runner.run_pytest(python, d, CLUE_TIMEOUT)
    finally:
        shutil.rmtree(d, ignore_errors=True)


def judge(good: dict, bad: dict | None) -> dict:
    """Приговор улике. Значения, которые вернул верный код, наружу не выходят: иначе ответ можно было бы списать."""
    if good.get("timeout"):
        return {"ok": False, "verdict": "slow", "text": f"Улика не уложилась в {CLUE_TIMEOUT} с. Возьми вход поменьше."}
    if good.get("collection_errors"):
        return {"ok": False, "verdict": "error", "text": f"Улика не запустилась: {good['collection_errors'][0]['message']}"}
    if good.get("fatal"):
        return {"ok": False, "verdict": "error", "text": good["fatal"]}
    tests = list(good["tests"].values())
    failed = [x for x in tests if x["status"] in ("fail", "error")]
    if not any(x["status"] != "skip" for x in tests):
        return {"ok": False, "verdict": "error", "text": "Ни один тест улики не выполнился."}
    if failed:
        msg = failed[0]["message"].strip().splitlines()[0] if failed[0]["message"].strip() else ""
        if msg and not msg.startswith(("assert", "AssertionError")):
            return {"ok": False, "verdict": "error", "text": f"Ошибка в самой улике: {msg[:300]}"}
        if len(failed) < len(tests):
            return {"ok": False, "verdict": "unstable", "text": "На верном коде улика то проходит, то падает. Возьми больше данных или допуск шире."}
        return {"ok": False, "verdict": "wrong", "text": "Улика падает и на верном коде: значит, неверно само ожидание. Пересчитай, что должно получиться."}
    caught = [x for x in (bad or {}).get("tests", {}).values() if x["status"] in ("fail", "error")]
    if (bad or {}).get("timeout"):
        return {"ok": False, "verdict": "slow", "text": "На сломанном коде улика зависла. Возьми вход поменьше."}
    if not caught:
        return {"ok": False, "verdict": "miss", "text": "Улика проходит и на сломанном коде: на этом входе дефект не виден. Поищи другой вход."}
    if len(caught) < len(tests):
        return {"ok": False, "verdict": "unstable", "text": "Улика ловит дефект не каждый раз. Возьми вход, где он виден всегда."}
    return {"ok": True, "verdict": "caught", "text": "Дефект доказан: на верном коде улика проходит, на сломанном падает. Теперь найди причину и почини."}


@router.post("/drills/{did}/clue")
def check_clue(did: int, db=Depends(get_db)):
    d = active(db, did)
    clue = json.loads(d.files).get(CLUE, "")
    correct, broken = json.loads(d.correct), json.loads(d.broken)
    v = db.get(TaskVersion, d.version_id)
    files = json.loads(v.files)
    main = bricks.main_module(d.task, files)
    bad = clue_problem(clue, bugs.public_names(correct.get(main, "")), taskfs.read_meta(files).get("forbidden_modules") or [])
    if bad:
        return {"verdict": {"ok": False, "verdict": "error", "text": bad[0].upper() + bad[1:]}}  # не прогон — попыткой не считаем
    python = python_of(d)
    _, lib = bricks.assemble(db, d.task, files, {}, correct, d.mode)
    claim(BUSY, did, "проверка уже идёт")
    d.clue_tries = (d.clue_tries or 0) + 1
    db.commit()
    task = d.task

    def work():
        good = run_clue(task, {**lib, **correct}, clue, python)
        passed = not good.get("fatal") and all(x["status"] == "pass" for x in good["tests"].values())
        res = judge(good, run_clue(task, {**lib, **broken}, clue, python) if passed else None)
        if res["ok"]:
            with SessionLocal() as db2:
                d2 = db2.get(Drill, did)
                d2.clue_ok = 1
                db2.commit()
        return {"verdict": res}
    return {"job": in_background(did, work)}


def python_of(d: Drill) -> str:
    try:
        return taskfs.resolve_python(d.task.python)
    except ValueError as e:
        raise HTTPException(400, str(e))


def in_background(did: int, work) -> str:
    job = runner.new_job("drill")
    job.state = "running"

    def go():
        try:
            res = {"status": "ok", **work()}
        except Exception as e:
            res = {"status": "error", "verdict": {"ok": False, "verdict": "error", "text": f"Проверка не выполнилась: {e}"}}
        BUSY.discard(did)
        job.finish(res)
    threading.Thread(target=go, daemon=True).start()
    return job.id


# ---------- починка, подсказки, разбор ----------

def finish(db, d: Drill, status: str):
    d.status = status
    d.finished_at = datetime.now()
    db.commit()
    runner.stop(f"d{d.id}")
    shutil.rmtree(ddir(d), ignore_errors=True)


@router.post("/drills/{did}/fix")
def check_fix(did: int, db=Depends(get_db)):
    d = active(db, did)
    mine = code_only(json.loads(d.files))
    if mine == code_only(json.loads(d.broken)):
        return {"verdict": {"ok": False, "verdict": "same", "text": "Код ещё не менялся: дефект на месте."}}
    task, version, mode = d.task, db.get(TaskVersion, d.version_id), d.mode
    python = python_of(d)
    try:
        code, tests = checking.suite(db, task, json.loads(version.files), {}, mine, mode)
    except bricks.DepError as e:
        raise HTTPException(400, str(e))
    claim(BUSY, did, "проверка уже идёт")
    d.fix_tries = (d.fix_tries or 0) + 1
    db.commit()

    def work():
        res = checking._run_one(task, version, code, tests, python, runner.Job("drill"), mode=mode)
        verdict = fix_verdict(res)
        if verdict["ok"]:
            with SessionLocal() as db2:
                finish(db2, db2.get(Drill, did), "fixed")
        return {"verdict": verdict}
    return {"job": in_background(did, work)}


def fix_verdict(res: dict) -> dict:
    """Имена упавших тестов не показываем: это третья подсказка."""
    if res.get("timeout"):
        return {"ok": False, "verdict": "slow", "text": "Код не уложился в лимит времени: похоже на бесконечный цикл."}
    counted = [x for x in res["tests"] if x["status"] not in ("broken", "skip")]
    failed = [x for x in counted if x["status"] != "pass"]
    if counted and not failed:
        return {"ok": True, "verdict": "fixed", "text": "Починено: все скрытые тесты проходят."}
    rule = next((x for x in failed if is_rule(x)), None)
    if rule:
        return {"ok": False, "verdict": "rule", "text": rule["message"].splitlines()[0].replace("AssertionError: ", "")[:300]}
    if not counted or len(failed) == len([x for x in counted if not is_rule(x)]):
        return {"ok": False, "verdict": "crash", "text": "Не прошёл ни один тест: возможно, правка сломала код. Запусти его и посмотри на ошибку."}
    return {"ok": False, "verdict": "still", "text": f"Ещё не починено: скрытых тестов падает {len(failed)} из {len(counted)}."}


@router.post("/drills/{did}/hint")
def hint(did: int, db=Depends(get_db)):
    d = active(db, did)
    if (d.hints or 0) >= len(HINTS):
        raise HTTPException(409, "подсказок больше нет")
    d.hints = (d.hints or 0) + 1
    db.commit()
    return public(db, d)


@router.post("/drills/{did}/giveup")
def give_up(did: int, db=Depends(get_db)):
    """Закончить и открыть разбор."""
    d = active(db, did)
    claim(BUSY, did, "дождись конца проверки")
    try:
        finish(db, d, "gave_up")
    finally:
        BUSY.discard(did)
    return public(db, d)


# ---------- запуск, консоль, файлы ----------

class ResetIn(BaseModel):
    path: str


@router.post("/drills/{did}/reset")
def reset_file(did: int, body: ResetIn, db=Depends(get_db)):
    """Вернуть файл к началу расследования: код с дефектом или заготовку улики."""
    d = active(db, did)
    broken = json.loads(d.broken)
    start = {**broken, CLUE: clue_template(broken, bricks.main_module(d.task, json.loads(db.get(TaskVersion, d.version_id).files)))}
    if body.path not in start:
        raise HTTPException(400, "этого файла нет в расследовании")
    d.files = dump({**json.loads(d.files), body.path: start[body.path]})
    db.commit()
    (ddir(d) / body.path).write_text(start[body.path], encoding="utf-8")
    return {"content": start[body.path]}


class RunIn(BaseModel):
    path: str


class ExecIn(BaseModel):
    code: str


def worker_args(d: Drill) -> dict:
    return {"key": f"d{d.id}", "python": python_of(d), "cwd": str(ddir(d)), "task_id": d.task_id}


@router.post("/drills/{did}/run")
def run(did: int, body: RunIn, db=Depends(get_db)):
    d = active(db, did)
    write_workdir(db, d)
    return {"job": runner.submit(**worker_args(d), cmd={"op": "run", "path": body.path}, timeout=d.task.timeout)}


@router.post("/drills/{did}/exec")
def exec_code(did: int, body: ExecIn, db=Depends(get_db)):
    d = active(db, did)
    return {"job": runner.submit(**worker_args(d), cmd={"op": "exec", "code": body.code}, timeout=d.task.timeout)}


@router.post("/drills/{did}/stop")
def stop(did: int):
    runner.interrupt(f"d{did}")
    return {"ok": True}


def _drill_files(did, db, write):
    d = db.get(Drill, did)
    if d is None:
        raise ValueError("расследование не найдено")
    if write and d.status != "active":
        raise ValueError("расследование закрыто — файлы только для чтения")

    def on_change(db2, rel):
        d2 = db2.get(Drill, did)
        files = json.loads(d2.files)
        if rel in files:  # в базу идут только файлы дела; удалённый файл вернётся при следующем открытии
            p = ddir(d2) / rel
            if p.exists():
                files[rel] = p.read_text(encoding="utf-8")
                d2.files = dump(files)
                db2.commit()
    return ddir(d), on_change


file_router = files_api.make_router("/api/drills", _drill_files)
