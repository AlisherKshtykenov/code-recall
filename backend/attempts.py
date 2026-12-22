"""Попытка решения задачи — мини-IDE: файлы, «Запустить», консоль, «Проверить», «Сдать»."""
import json
import threading
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from . import bricks, checking, files_api, review, reviews, runner, taskfs
from .db import Attempt, SessionLocal, Task, TaskVersion

router = APIRouter(prefix="/api")


def get_db():
    with SessionLocal() as db:
        yield db


def load(db, aid) -> Attempt:
    a = db.get(Attempt, aid)
    if a is None:
        raise HTTPException(404, "попытка не найдена")
    return a


def active(db, aid) -> Attempt:
    a = load(db, aid)
    if a.status != "active":
        raise HTTPException(409, "попытка уже сдана")
    return a


def adir(a: Attempt):
    return taskfs.attempt_dir(a.task.name, a.id)


def public(a: Attempt, db) -> dict:
    t = a.task
    v = db.get(TaskVersion, a.version_id)
    files = json.loads(v.files)
    roles = json.loads(v.roles or "{}")
    rep = json.loads(a.report) if a.report else None
    try:
        py = taskfs.resolve_python(t.python)
    except ValueError as e:
        py = f"ошибка: {e}"
    main = t.main_file if t.main_file in roles else next(
        (f for f in ("main.py", "train.py", "solution.py") if f in roles), sorted(roles)[0] if roles else "")
    mode = a.mode or "scratch"
    return {"id": a.id, "task_id": t.id, "title": t.title, "kind": t.kind, "tag": t.tag, "outcome": outcome(a),
            "mode": mode, "mode_name": taskfs.MODE_NAME[mode], "modes": taskfs.modes_of(files),
            "last_check": json.loads(a.last_check) if a.last_check else None,
            "last_output": json.loads(a.last_output) if a.last_output else None,
            "finished_at": a.finished_at.isoformat(timespec="seconds") if a.finished_at else None,
            "reviews": [review_short(r) for r in a.reviews],
            "version": v.number, "description": files.get("description.md", ""), "status": a.status,
            "started_at": a.started_at.isoformat(timespec="seconds"), "total_ms": a.total_ms,
            "files": sorted(json.loads(a.files)), "roles": roles, "main_file": main,
            "checks": a.checks, "ref_opened": bool(a.ref_opened), "timeout": t.timeout, "python": py,
            "readme_opened": taskfs.json_list(a.readme_opened), "repeat": is_repeat(a),
            "summary": checking.summary(a), "old_version": old_version(a),
            "score": a.score, "grade": a.grade, "grade_auto": a.grade_auto, "grade_manual": bool(a.grade_manual),
            "grade_name": review.GRADES.get(a.grade), "grades": review.GRADES, "report": rep,
            "due_at": (lambda r: r.due_at.date().isoformat() if r and r.due_at else None)(review.schedules(db, t).get(mode)),
            "data_link": taskfs.data_link(t.name), "worker": runner.state(f"a{a.id}"),
            "assembly": json.loads(a.assembly or "{}"), "bricks": attempt_bricks(db, a, files)}


def old_version(a: Attempt) -> bool:
    """Задачу изменили, пока попытка была открыта: она идёт по прежним тестам и эталону."""
    return a.status == "active" and a.task.current is not None and a.version_id != a.task.current.id


def paused_row(db, a: Attempt) -> dict:
    """Отложенная попытка для «Сегодня»: код и время на месте, оценки нет."""
    ch = json.loads(a.last_check) if a.last_check else None
    mode = a.mode or "scratch"
    return {"attempt_id": a.id, "task_id": a.task_id, "name": a.task.name, "title": a.task.title, "mode": mode, "mode_name": taskfs.MODE_NAME[mode],
            "total_ms": a.total_ms or 0, "touched_at": (a.touched_at or a.started_at).isoformat(timespec="minutes"),
            "last_check": {"passed": ch["passed"], "total": ch["total"]} if ch and ch.get("total") else None, "old_version": old_version(a)}


README_SECTIONS = ("apply", "how")  # «Как применять», «Как работает»


def is_repeat(a: Attempt) -> bool:
    """Эту задачу в этом режиме уже сдавали: разделы README с ответом на повторе свёрнуты."""
    return any(x.status == "submitted" and x.id != a.id and (x.mode or "scratch") == (a.mode or "scratch")
               and x.started_at < a.started_at for x in a.task.attempts)


def attempt_bricks(db, a: Attempt, files: dict) -> list[dict]:
    """Кирпичики попытки: что пишу сам, что эталоном (скрыт), какая реализация слота."""
    asm = json.loads(a.assembly or "{}")
    try:
        nodes = bricks.tree(db, a.task, asm, files, a.mode or "scratch")
    except bricks.DepError as e:
        return [{"error": str(e)}]
    return [{"name": n["name"], "kind": n["kind"], "slot": n.get("slot"), "title": n["title"], "task_id": n["task_id"],
             "module": n["module"], "source": bricks.source_of(asm, n), "mode": bricks.node_mode(asm, n, db),
             "depth": n["depth"]} for n in nodes]


OUTCOME = {"active": "в процессе", "checking": "проверяется", "abandoned": "брошена",
           "passed": "сдана", "partial": "тесты частично", "vacuous": "тесты не подтверждают решение"}


def outcome(a: Attempt) -> str:
    """Пустая функция тоже прошла проверки — результат нельзя отмечать как успех."""
    if a.status != "submitted":
        return a.status
    res = (json.loads(a.report) if a.report else {}).get("result") or {}
    if res.get("hollow") and res.get("passed") == res.get("total"):
        return "vacuous"
    return "passed" if res.get("total") and res.get("passed") == res.get("total") else "partial"


def review_short(r) -> dict:
    return {"id": r.id, "status": r.status, "step": r.step, "idx": r.idx, "files": json.loads(r.files),
            "started_at": r.started_at.isoformat(timespec="minutes"), **reviews.progress(r)}


def journal_row(a: Attempt) -> dict:
    o = outcome(a)
    return {"type": "attempt", "id": a.id, "task_id": a.task_id, "task": a.task.title, "kind": a.task.kind,
            "status": o, "status_name": OUTCOME.get(o, o),
            "date": (a.finished_at or a.started_at).isoformat(timespec="minutes"),
            "started_at": a.started_at.isoformat(timespec="minutes"),
            "finished_at": a.finished_at.isoformat(timespec="minutes") if a.finished_at else None,
            "mode": a.mode or "scratch", "mode_name": taskfs.MODE_NAME[a.mode or "scratch"],
            "total_ms": a.total_ms, "score": a.score, "grade": review.GRADES.get(a.grade),
            "grade_manual": bool(a.grade_manual), "checks": a.checks, "ref_opened": bool(a.ref_opened),
            "reviews": [review_short(r) for r in a.reviews], "reason": failure(a) if o in ("partial", "vacuous") else ""}


def failure(a: Attempt) -> str:
    """Почему сдача не засчитана — одной строкой для журнала."""
    s = checking.summary(a, again=False)
    if s is None:
        return ""
    more = len(s["groups"]) - 1
    return taskfs.cut(s["text"], 160) if more < 0 else f"упало: {s['groups'][0]['name']}" + (f" и ещё {more}" if more else "")


def touch(a: Attempt):
    a.touched_at = datetime.now()


def clean_assembly(db, t: Task, files: dict, assembly: dict | None, mode: str = "scratch") -> dict:
    """Сборка только из известных зависимостей режима; «моя последняя версия» без такой версии -> эталон;
    «пишу сам — библиотекой» у кирпичика без режима «Библиотека» -> «с нуля» (и наоборот)."""
    out = {}
    for n in bricks.tree(db, t, assembly or {}, files, mode):
        src = bricks.source_of(assembly or {}, n)
        if src == "last" and not bricks.last_good(db, db.get(Task, n["task_id"])):
            src = "ref"
        if src in bricks.SELF_MODE and bricks.SELF_MODE[src] not in n["modes"]:
            src = f"self_{n['modes'][0]}" if n["modes"] else "ref"
        out[n["name"]] = {"source": src}
        if n["kind"] == "slot":
            out[n["name"]]["impl"] = n["task_name"]
    return out


def prepare_dir(db, a: Attempt):
    """Папка попытки = черновик: мои файлы в корне, скрытые кирпичики и slots/ — в .lib/."""
    v = db.get(TaskVersion, a.version_id)
    mine = json.loads(a.files)
    taskfs.write_code(adir(a), mine)
    try:
        _, lib = bricks.assemble(db, a.task, json.loads(v.files), json.loads(a.assembly or "{}"), mine, a.mode or "scratch")
    except bricks.DepError:
        lib = {}
    bricks.write_lib(adir(a), lib)


class StartIn(BaseModel):
    assembly: dict | None = None  # {имя зависимости: {source, impl}}; None — как в прошлый раз
    mode: str | None = None  # library | scratch; None — режим по умолчанию (сначала «Библиотека»)


@router.post("/tasks/{tid}/attempts")
def start_attempt(tid: int, body: StartIn | None = None, db=Depends(get_db)):
    t = db.get(Task, tid)
    if t is None:
        raise HTTPException(404, "задача не найдена")
    v = t.current
    files = json.loads(v.files)
    modes = taskfs.modes_of(files)
    if not modes:
        raise HTTPException(400, "у задачи нет эталона ни в одном режиме (это концепт — только README)")
    mode = body.mode if body and body.mode else taskfs.default_mode(files)
    if mode not in modes:
        raise HTTPException(400, f"у задачи нет режима «{taskfs.MODE_NAME.get(mode, mode)}»; есть: {', '.join(taskfs.MODE_NAME[m] for m in modes)}")
    existing = next((a for a in reversed(t.attempts) if a.status == "active" and (a.mode or "scratch") == mode), None)
    if existing:
        return public(existing, db)  # незаконченная попытка этого режима — продолжаем её
    start = taskfs.attempt_start_files(files, json.loads(v.roles or "{}"), mode)
    want = body.assembly if body and body.assembly is not None else json.loads(t.last_assembly or "{}")
    try:
        assembly = clean_assembly(db, t, files, want, mode)
        nodes = bricks.tree(db, t, assembly, files, mode)
    except bricks.DepError as e:
        raise HTTPException(400, str(e))
    for n in nodes:  # кирпичики «пишу сам» — файлы bricks/<имя>.py (заготовка своего режима или пусто)
        if bricks.is_self(assembly, n):
            start[n["module"]] = bricks.brick_starter(db, n, bricks.node_mode(assembly, n))
    a = Attempt(task_id=t.id, version_id=v.id, files=json.dumps(start, ensure_ascii=False),
                assembly=json.dumps(assembly, ensure_ascii=False), mode=mode)
    if nodes:
        t.last_assembly = a.assembly  # выбор запоминается («как в прошлый раз»)
    db.add(a)
    db.commit()
    prepare_dir(db, a)
    return public(a, db)


@router.get("/attempts/{aid}")
def get_attempt(aid: int, db=Depends(get_db)):
    a = load(db, aid)
    if a.status == "active":
        prepare_dir(db, a)  # папка совпадает с черновиком
    return public(a, db)


@router.get("/tasks/{tid}/attempts")
def list_attempts(tid: int, db=Depends(get_db)):
    rows = db.query(Attempt).filter_by(task_id=tid).order_by(Attempt.started_at.desc()).all()
    return [journal_row(a) for a in rows]


class TimeIn(BaseModel):
    total_ms: int


@router.put("/attempts/{aid}/time")
def save_time(aid: int, body: TimeIn, db=Depends(get_db)):
    a = active(db, aid)
    a.total_ms = max(a.total_ms, body.total_ms)
    touch(a)
    db.commit()
    return {"ok": True}


# ---------- файлы попытки ----------

def sync_files(db, a: Attempt):
    """Файлы кода попытки в базе = .py в папке попытки (кроме data/ и results/)."""
    base = adir(a)
    files = {}
    for p in sorted(base.rglob("*.py")):
        rel = p.relative_to(base).as_posix()
        if rel.split("/")[0] in ("data", "results", ".lib") or "__pycache__" in rel:
            continue
        files[rel] = p.read_text(encoding="utf-8", errors="replace")
    a.files = json.dumps(files, ensure_ascii=False)
    touch(a)
    db.commit()


def _attempt_files(aid, db, write):
    a = db.get(Attempt, aid)
    if a is None:
        raise ValueError("попытка не найдена")
    if write and a.status != "active":
        raise ValueError("попытка сдана — файлы только для чтения")

    def on_change(db2, rel):
        if rel.endswith(".py") or "." not in rel.split("/")[-1]:
            sync_files(db2, db2.get(Attempt, aid))
    return adir(a), on_change


file_router = files_api.make_router("/api/attempts", _attempt_files)


class ResetIn(BaseModel):
    path: str


@router.post("/attempts/{aid}/reset")
def reset_file(aid: int, body: ResetIn, db=Depends(get_db)):
    """«Сбросить файл»: вернуть заготовку (или пустой файл; «дан» — как в эталоне)."""
    a = active(db, aid)
    v = db.get(TaskVersion, a.version_id)
    mode = a.mode or "scratch"
    asm = json.loads(a.assembly or "{}")
    start = start_files(db, a)
    if body.path not in start:
        raise HTTPException(400, "этого файла нет в задаче")
    files = json.loads(a.files)
    files[body.path] = start[body.path]
    a.files = json.dumps(files, ensure_ascii=False)
    db.commit()
    (adir(a) / body.path).write_text(start[body.path], encoding="utf-8")
    return {"content": start[body.path]}


# ---------- запуск и консоль ----------

class RunIn(BaseModel):
    path: str


class ExecIn(BaseModel):
    code: str


def worker_args(a: Attempt) -> dict:
    try:
        py = taskfs.resolve_python(a.task.python)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"key": f"a{a.id}", "python": py, "cwd": str(adir(a)), "task_id": a.task_id}


@router.post("/attempts/{aid}/run")
def run_file(aid: int, body: RunIn, db=Depends(get_db)):
    a = active(db, aid)
    if not (adir(a) / body.path).is_file():
        raise HTTPException(404, "файла нет")
    touch(a)
    db.commit()
    return {"job": runner.submit(**worker_args(a), cmd={"op": "run", "path": body.path}, timeout=a.task.timeout,
                                 on_done=lambda job: remember_output(aid, body.path, job))}


def remember_output(aid: int, path: str, job):
    """Вывод последнего «Запустить» — чтобы он был виден и в журнале у брошенной попытки."""
    outs = runner.outputs_snapshot(job)
    with SessionLocal() as db:
        a = db.get(Attempt, aid)
        if a:
            a.last_output = json.dumps({"path": path, "outputs": outs, "result": job.result,
                                        "at": datetime.now().isoformat(timespec="seconds")}, ensure_ascii=False)
            db.commit()


@router.post("/attempts/{aid}/exec")
def exec_code(aid: int, body: ExecIn, db=Depends(get_db)):
    a = active(db, aid)
    return {"job": runner.submit(**worker_args(a), cmd={"op": "exec", "code": body.code}, timeout=a.task.timeout)}


@router.post("/attempts/{aid}/stop")
def stop(aid: int):
    runner.interrupt(f"a{aid}")
    return {"ok": True}


@router.post("/attempts/{aid}/restart")
def restart(aid: int):
    runner.stop(f"a{aid}")  # новый процесс поднимется при следующем запуске
    return {"ok": True}


@router.get("/attempts/{aid}/worker")
def worker_state(aid: int):
    return runner.state(f"a{aid}")


@router.get("/jobs/{job}")
def poll(job: str, have: int = 0, rev: int = 0):
    j = runner.JOBS.get(job)
    if j is None:
        return {"state": "lost"}
    return j.poll(have, rev)


# ---------- проверка и сдача ----------

RUNNING: set[int] = set()  # попытки, у которых сейчас идёт прогон
RUN_LOCK = threading.Lock()


def claim_run(aid: int):
    """Две проверки одной попытки разом перепутали бы код и результат."""
    with RUN_LOCK:
        if aid in RUNNING:
            raise HTTPException(409, "проверка уже идёт")
        RUNNING.add(aid)


def _check_job(db, a: Attempt, final: bool) -> str:
    aid, code = a.id, json.loads(a.files)
    try:
        run_id = checking.open_run(db, a, "submit" if final else "check").id
    except Exception:
        RUNNING.discard(aid)
        raise
    job = runner.new_job("submit" if final else "check")
    job.owner = f"a{aid}"
    job.state = "running"

    def go():
        try:
            run()
        finally:
            RUNNING.discard(aid)

    def run():
        try:
            res = checking.run_check(aid, job, code, final)
        except Exception as e:
            job.note(f"проверка упала: {e}\n")
            res = {"fatal": f"проверка упала: {e}", "tests": [], "passed": 0, "total": 0, "broken": 0}
        if job.stopped:
            res["stopped"] = True
        checking.close_run(run_id, res, job.stopped)
        with SessionLocal() as db:  # последний результат тестов — виден и у брошенной попытки
            a = db.get(Attempt, aid)
            a.last_check = json.dumps(res, ensure_ascii=False)
            db.commit()
        if final:
            try:
                checking.finish_submit(aid, res)
            except Exception as e:
                job.note(f"не удалось сохранить отчёт: {e}\n")
                with SessionLocal() as db:
                    a = db.get(Attempt, aid)
                    a.status = "submitted"
                    a.report = json.dumps({"result": res, "fatal": str(e)}, ensure_ascii=False)
                    db.commit()
        RUNNING.discard(aid)  # до ответа странице: следующая проверка может прийти сразу
        job.finish({"status": "ok", "check": res})

    threading.Thread(target=go, daemon=True).start()
    return job.id


@router.get("/attempts/{aid}/checks")
def checks(aid: int, db=Depends(get_db)):
    """История проверок: по шагам, с упавшими тестами и изменениями кода."""
    return checking.check_story(load(db, aid))


class ReadmeIn(BaseModel):
    section: str


@router.post("/attempts/{aid}/readme")
def open_readme(aid: int, body: ReadmeIn, db=Depends(get_db)):
    """На повторе открыт раздел README. Только факт для отчёта: на оценку не влияет."""
    a = active(db, aid)
    if body.section not in README_SECTIONS:
        raise HTTPException(400, "нет такого раздела")
    seen = taskfs.json_list(a.readme_opened)
    if body.section not in seen:
        a.readme_opened = json.dumps([*seen, body.section])
        db.commit()
    return {"readme_opened": taskfs.json_list(a.readme_opened)}


@router.post("/attempts/{aid}/check")
def check(aid: int, body: TimeIn | None = None, db=Depends(get_db)):
    """«Проверить»: тесты без оценки, сколько угодно раз (влияет на оценку только числом нажатий)."""
    a = active(db, aid)
    claim_run(aid)
    a.checks += 1
    a.total_ms = max(a.total_ms or 0, body.total_ms if body else 0)
    db.commit()
    return {"job": _check_job(db, a, final=False), "checks": a.checks}


@router.post("/attempts/{aid}/submit")
def submit(aid: int, body: TimeIn, db=Depends(get_db)):
    """«Сдать»: финальный прогон, оценка, время, сдвиг расписания."""
    a = active(db, aid)
    claim_run(aid)
    a.total_ms = max(a.total_ms, body.total_ms)
    a.status = "checking"
    a.finished_at = datetime.now()
    db.commit()
    runner.stop(f"a{aid}")
    return {"job": _check_job(db, a, final=True)}


@router.post("/attempts/{aid}/pause")
def pause(aid: int, body: TimeIn | None = None, db=Depends(get_db)):
    """Уход со страницы: попытка отложена. Код и время остаются, оценки нет: о памяти закрытая вкладка не говорит."""
    a = load(db, aid)
    if a.status != "active":
        return {"ok": True, "status": a.status}
    a.total_ms = max(a.total_ms or 0, body.total_ms if body else 0)
    sync_files(db, a)
    runner.stop(f"a{aid}")
    return {"ok": True, "status": a.status}


class AbandonIn(BaseModel):
    total_ms: int = 0
    reason: str = "forgot"  # forgot — «Не помню»; restart — начать заново (без оценки)


@router.post("/attempts/{aid}/abandon")
def abandon(aid: int, body: AbandonIn | None = None, db=Depends(get_db)):
    """Закончить без сдачи: попытка в историю как «брошена», с кодом и временем. «Не помню» для повторений — «забыл»,
    «начать заново» расписание не трогает."""
    if body and body.reason not in ("forgot", "restart"):
        raise HTTPException(400, "reason: forgot или restart")
    a = load(db, aid)
    if a.status != "active":
        return {"ok": True, "status": a.status}  # повторный сигнал (например, при закрытии вкладки)
    sync_files(db, a)
    abandon_attempt(db, a, body.total_ms if body else 0, forgot=not body or body.reason == "forgot")
    runner.stop(f"a{aid}")
    return {"ok": True, "status": a.status}


def start_files(db, a: Attempt) -> dict:
    """Какими файлы попытки были на старте: заготовки, «данные» файлы и кирпичики «пишу сам»."""
    v = db.get(TaskVersion, a.version_id)
    files, mode, asm = json.loads(v.files), a.mode or "scratch", json.loads(a.assembly or "{}")
    start = taskfs.attempt_start_files(files, json.loads(v.roles or "{}"), mode)
    for n in bricks.tree(db, a.task, asm, files, mode):
        if bricks.is_self(asm, n):
            start.setdefault(n["module"], bricks.brick_starter(db, n, bricks.node_mode(asm, n)))
    return start


def untouched(db, a: Attempt) -> bool:
    """Задачу открыли и закрыли: код не менялся, проверок не было, эталон не открывали. О памяти это ничего не говорит."""
    if a.checks or a.ref_opened:
        return False
    try:
        return json.loads(a.files) == start_files(db, a)
    except bricks.DepError:
        return False


def abandon_attempt(db, a: Attempt, total_ms: int = 0, forgot: bool = True):
    a.total_ms = max(a.total_ms, total_ms or 0)
    a.status = "abandoned"
    a.finished_at, a.rule = datetime.now(), 2
    a.grade = a.grade_auto = 1 if forgot and not untouched(db, a) else None  # нетронутая попытка остаётся в журнале, но повтор не сдвигает
    review.replay(db, a.task)
    db.commit()


@router.post("/attempts/{aid}/reference")
def open_reference(aid: int, db=Depends(get_db)):
    """Эталон. До сдачи — только с отметкой «открыт» (снижает оценку)."""
    a = load(db, aid)  # у сданной и брошенной эталон открыт без штрафа
    if a.status == "active" and not a.ref_opened:
        a.ref_opened = 1
        db.commit()
    v = db.get(TaskVersion, a.version_id)
    files = json.loads(v.files)
    mode = a.mode or "scratch"
    try:  # эталон того же режима; кирпичики «пишу сам» — в своих режимах; скрытые эталоном не показываем
        ref = bricks.reference_code(db, a.task, files, json.loads(a.assembly or "{}"), mode)
    except bricks.DepError:
        ref = taskfs.reference_files(files, mode)
    return {"files": ref, "tests": taskfs.test_files(files, mode), "roles": json.loads(v.roles or "{}"), "mode": mode}


class GradeIn(BaseModel):
    grade: int | None = None


@router.post("/attempts/{aid}/grade")
def set_grade(aid: int, body: GradeIn, db=Depends(get_db)):
    """«Не согласен с оценкой»: ручной уровень сразу пересчитывает расписание."""
    a = load(db, aid)
    if a.status != "submitted":
        raise HTTPException(409, "уровень можно менять только у сданной попытки")
    if body.grade is not None and body.grade not in review.GRADES:
        raise HTTPException(400, "уровень 1..4")
    checking.set_manual_grade(db, a, body.grade)
    return public(a, db)


# ---------- запуск эталона в редакторе задачи ----------

def dev_args(t: Task, mode: str | None = None) -> dict:
    """Окружение запуска эталона в редакторе задачи: в корне .dev/ — эталон режима mode."""
    try:
        py = taskfs.resolve_python(t.python)
    except ValueError as e:
        raise HTTPException(400, str(e))
    files = taskfs.snapshot(t.name)
    mode = mode or taskfs.ref_mode(files)
    d = taskfs.dev_dir(t.name, files, mode)
    with SessionLocal() as db:  # кирпичики-эталоны и slots/ — в .dev/.lib/
        try:
            _, lib = bricks.assemble(db, db.get(Task, t.id), files, {}, taskfs.reference_files(files, mode), mode)
        except bricks.DepError:
            lib = {}
    bricks.write_lib(d, lib)
    return {"key": f"t{t.id}", "python": py, "cwd": str(d), "task_id": t.id}


@router.post("/tasks/{tid}/run")
def task_run(tid: int, body: RunIn, db=Depends(get_db)):
    """Запуск файла эталона (reference/x.py) из редактора задачи: код лежит в корне .dev/."""
    t = db.get(Task, tid)
    if t is None:
        raise HTTPException(404, "задача не найдена")
    path = body.path[len("reference/"):] if body.path.startswith("reference/") else body.path
    mode = None
    if path.split("/")[0] in taskfs.MODES:  # reference/library/x.py -> режим library, файл x.py
        mode, path = path.split("/", 1)
    args = dev_args(t, mode)
    if not (taskfs.dev_dir(t.name) / path).is_file():
        raise HTTPException(400, "запускать можно файлы из reference/")
    return {"job": runner.submit(**args, cmd={"op": "run", "path": path}, timeout=t.timeout)}


@router.post("/tasks/{tid}/exec")
def task_exec(tid: int, body: ExecIn, db=Depends(get_db)):
    t = db.get(Task, tid)
    if t is None:
        raise HTTPException(404, "задача не найдена")
    return {"job": runner.submit(**dev_args(t), cmd={"op": "exec", "code": body.code}, timeout=t.timeout)}


@router.post("/tasks/{tid}/stop")
def task_stop(tid: int):
    runner.interrupt(f"t{tid}")
    return {"ok": True}


@router.post("/tasks/{tid}/check")
def task_check(tid: int, mode: str | None = None, db=Depends(get_db)):
    """Тесты на эталоне из текущей папки задачи (до сохранения версии) — проверить сами тесты.
    mode — один режим; без него — все режимы задачи по очереди (у тестов поле mode)."""
    t = db.get(Task, tid)
    if t is None:
        raise HTTPException(404, "задача не найдена")
    job = runner.new_job("check")
    job.owner = f"t{tid}"
    job.state = "running"
    name, timeout, roles = t.name, t.timeout, json.loads(t.current.roles or "{}") if t.current else {}
    py = dev_args(t)["python"]

    def go():
        import shutil
        files = taskfs.snapshot(name)
        modes = [mode] if mode else taskfs.modes_of(files)
        tests, fatal, per_mode, hollow = [], None, {}, []
        for m in modes:
            job.note(f"=== эталон · {taskfs.MODE_NAME.get(m, m)} ===\n", "stdout")
            with SessionLocal() as db:  # эталон режима + кирпичики-эталоны + контрактные тесты слота
                try:
                    code, suite_tests = checking.suite(db, db.get(Task, tid), files, {}, taskfs.reference_files(files, m), m)
                except bricks.DepError as e:
                    fatal = f"сборка не удалась: {e}"
                    break
            d = taskfs.run_dir(name, code, suite_tests)
            try:
                res = runner.run_pytest(py, d, timeout, job)
            finally:
                shutil.rmtree(d, ignore_errors=True)
            got = [{**x, "mode": m} for x in res.get("tests", {}).values()]
            for e in res.get("collection_errors", []):
                got.append({"id": e["file"], "name": e["file"], "file": e["file"], "status": "error", "time": 0,
                            "message": e["message"], "text": e["text"], "mode": m})
            per_mode[m] = {"passed": sum(x["status"] == "pass" for x in got), "total": len(got), "fatal": res.get("fatal")}
            fatal = fatal or res.get("fatal")
            tests += got
            if got and all(x["status"] == "pass" for x in got) and checking.hollow_files(name, tid, files, roles, py, timeout, m):
                hollow.append(taskfs.MODE_NAME[m])
        with SessionLocal() as db:  # для значка тестов эталона на карточках конструктора
            from .db import get_setting, set_setting
            seen = json.loads(get_setting(db, f"reftests:{tid}", "{}") or "{}")
            seen.update({m: [v["passed"], v["total"]] for m, v in per_mode.items()})
            set_setting(db, f"reftests:{tid}", json.dumps(seen))
            db.commit()
        job.finish({"status": "ok", "check": {"tests": tests, "fatal": fatal, "modes": per_mode, "hollow": hollow,
                                               "passed": sum(x["status"] == "pass" for x in tests), "total": len(tests)}})

    threading.Thread(target=go, daemon=True).start()
    return {"job": job.id}
