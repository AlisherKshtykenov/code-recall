"""«По кускам»: знакомый алгоритм в новой постановке. Данные приходят порциями, целиком их не увидеть.

Человек пишет в stream.py четыре функции: init() → состояние, update(состояние, порция…) → состояние,
merge(a, b) → состояние, result(состояние) → ответ. Готовых ответов нет: судит закон (runtime/chunk_law.py) —
любое разбиение и любой порядок слияния обязаны дать то же, что функция от целого, а состояние — не расти.

Условие — папка chunks/ в задаче:
  chunks.json   {"title", "condition" (markdown), "args": имена аргументов, "limit": чисел в состоянии, "tol": допуск,
                 "hints": [2 строки], "why": разбор, "trap": почему врёт «посчитать на порции и усреднить», "size": чисел у примера}
  case.py       make(rng, n) → кортеж аргументов длины n (rng — random.Random), whole(*args) → ответ через `from solution import …`
  solution.py   пример решения      naive.py   типичная ошибка, закон обязан её поймать      starter.py   заготовка (необязательно)

Для задач из content/ и examples/, загруженных раньше, чем условие появилось, папка читается прямо из репозитория.
Расписание FSRS не меняется: перенос в новую постановку и письмо по памяти — разные навыки."""
import ast
import json
import shutil
import threading
from datetime import datetime, timedelta
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from . import bricks, files_api, runner, taskfs
from .bugs import REPO
from .db import SessionLocal, Task, TaskVersion, Transfer
from .drills import ALLOWED_IMPORTS, FORBIDDEN_ATTRS

router = APIRouter(prefix="/api")
KIND = "chunks"
CODE = "stream.py"
FUNCS = ("init", "update", "merge", "result")
STATUS = {"active": "в процессе", "solved": "решено", "gave_up": "открыт разбор"}
POINTS = {  # пункты закона в порядке проверки
    "whole": ("Одна порция", "Вся выборка одной порцией даёт то же, что функция от целого."),
    "split": ("Любое разбиение", "Как ни режь данные на порции, ответ тот же."),
    "merge": ("Слияние", "Состояния разных порций сливаются в любом порядке."),
    "empty": ("Пустая порция", "Пустая порция и слияние с init() ничего не меняют."),
    "memory": ("Память", "Состояние маленькое и не растёт вместе с данными."),
    "restart": ("Перезапуск", "Между вызовами остаётся только состояние."),
}
TIMEOUT = 90  # секунд на прогон; сам закон сдаётся раньше и объясняет, на чём застрял
REPEAT_DAYS = 14  # через сколько дней снова предлагать условие, на котором открыли разбор
LAW = Path(__file__).parent / "runtime" / "chunk_law.py"

BUSY: set[int] = set()
LOCK = threading.Lock()


def get_db():
    with SessionLocal() as db:
        yield db


def dump(x) -> str:
    return json.dumps(x, ensure_ascii=False)


def load(db, xid) -> Transfer:
    x = db.get(Transfer, xid)
    if x is None:
        raise HTTPException(404, "такого решения нет")
    return x


def active(db, xid) -> Transfer:
    x = load(db, xid)
    if x.status != "active":
        raise HTTPException(409, "решение уже закрыто")
    return x


def xdir(x: Transfer) -> Path:
    return taskfs.work_dir(x.task.name, ".transfers", x.id)


def key(xid: int) -> str:
    return f"x{xid}"


def claim(xid: int, message: str):
    with LOCK:
        if xid in BUSY:
            raise HTTPException(409, message)
        BUSY.add(xid)


# ---------- условие ----------

def chunk_files(name: str, files: dict) -> dict:
    """{имя: текст} папки chunks/ из версии задачи; если там её нет — из репозитория."""
    own = {k[len("chunks/"):]: v for k, v in files.items() if k.startswith("chunks/")}
    if own or taskfs.slug(name) != name:
        return own
    for base in ("content/tasks", "examples"):
        d = REPO / base / name / "chunks"
        if (d / "chunks.json").is_file():
            return {p.name: p.read_text(encoding="utf-8") for p in d.iterdir() if p.suffix in (".py", ".json")}
    return {}


def condition(name: str, files: dict) -> dict | None:
    """Условие задачи с проверенными полями; None — условия нет или оно кривое."""
    got = chunk_files(name, files)
    c = taskfs.json_dict(got.get("chunks.json"))
    texts, args, hints = ("title", "condition", "why", "trap"), c.get("args"), c.get("hints")
    ok = (all(isinstance(c.get(f), str) and c[f].strip() for f in texts) and isinstance(c.get("limit"), int) and c["limit"] > 0
          and isinstance(c.get("tol", 1e-6), (int, float)) and all(got.get(f, "").strip() for f in ("case.py", "solution.py"))
          and all(isinstance(v, list) and v and all(isinstance(s, str) for s in v) for v in (args, hints)))
    if not ok or not taskfs.modes_of(files):
        return None
    return {**{f: c[f] for f in (*texts, "limit", "args", "hints")}, "tol": c.get("tol", 1e-6), "size": c.get("size"), "case": got["case.py"],
            "solution": got["solution.py"], "naive": got.get("naive.py", ""), "starter": got.get("starter.py") or starter(args)}


def starter(args: list[str]) -> str:
    names = ", ".join(args)
    return ('def init():\n    """Состояние, когда данных ещё не было."""\n    ...\n\n\n'
            f'def update(state, {names}):\n    """Новое состояние после порции. Порция может быть пустой."""\n    ...\n\n\n'
            'def merge(a, b):\n    """Одно состояние из двух, посчитанных на разных порциях."""\n    ...\n\n\n'
            'def result(state):\n    """Ответ, как если бы функция видела все данные сразу."""\n    ...\n')


def snapshot(db, t: Task) -> dict | None:
    """Всё, что нужно закону: условие и эталон «С нуля» со своими кирпичиками."""
    files = json.loads(t.current.files) if t.current else {}
    c = condition(t.name, files)
    if c is None:
        return None
    mode = taskfs.ref_mode(files)
    code, lib = bricks.assemble(db, t, files, {}, taskfs.reference_files(files, mode), mode)
    return {**c, "code": {**lib, **code}}


# ---------- закон ----------

def code_problem(code: str) -> tuple[str, int | None] | None:
    """Что мешает запустить закон. Это не песочница, а защита от нечаянного обхода: файл на диске пережил бы перезапуск."""
    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError) as e:
        return f"Синтаксическая ошибка: {getattr(e, 'msg', e)}.", getattr(e, "lineno", None)
    here = {n.name for n in tree.body if isinstance(n, ast.FunctionDef)} | {
        x.id for n in tree.body if isinstance(n, ast.Assign) for t in n.targets for x in ast.walk(t) if isinstance(x, ast.Name)}
    missing = [f for f in FUNCS if f not in here]
    if missing:
        return f"В {CODE} нет функции {missing[0]}. Нужны все четыре: {', '.join(FUNCS)}.", None
    allowed = ALLOWED_IMPORTS - {"pytest", "bricks", "slots"} | {"heapq", "bisect"}
    modules = set()
    for n in ast.walk(tree):
        mods = [a.name for a in n.names] if isinstance(n, ast.Import) else [n.module or ""] if isinstance(n, ast.ImportFrom) else []
        if isinstance(n, ast.Import):
            modules |= {(a.asname or a.name).split(".")[0] for a in n.names}
        for m in mods:
            if m.split(".")[0] in ("solution", "case", "bricks", "slots"):
                return "Функция от целого здесь недоступна: собери ответ из состояния сам.", n.lineno
            if m.split(".")[0] not in allowed:
                return f"Модуль {m.split('.')[0]} здесь недоступен. Можно: math, collections, itertools, functools, heapq, bisect, numpy, torch и другие модули для счёта; sys, os и работа с файлами закрыты.", n.lineno
        used = n.id if isinstance(n, ast.Name) else ""
        if used in ("open", "eval", "exec", "compile", "globals", "__import__", "setattr") or isinstance(n, ast.Attribute) and (
                n.attr in FORBIDDEN_ATTRS or n.attr in ("__globals__", "__dict__")):
            return f"Между вызовами остаётся только состояние: убери {used or n.attr}.", n.lineno
    for n in ast.walk(tree):  # np.memo = … пережило бы перезапуск модуля
        targets = n.targets if isinstance(n, ast.Assign) else [n.target] if isinstance(n, (ast.AugAssign, ast.AnnAssign)) else []
        for t in targets:
            if isinstance(t, ast.Attribute) and isinstance(t.value, ast.Name) and t.value.id in modules:
                return f"Не клади данные в чужой модуль ({ast.unparse(t)}): после перезапуска их не будет. Всё нужное — в состоянии.", n.lineno
    return None


def law_files(spec: dict, code: str) -> tuple[dict, dict]:
    """(код, тесты) папки прогона."""
    ref = {f".ref/{k}": v for k, v in {**spec["code"], "case.py": spec["case"]}.items()}
    return {CODE: code, **ref}, {"tests/test_law.py": LAW.read_text(encoding="utf-8"),
                                 "law_config.json": dump({"limit": spec["limit"], "tol": spec["tol"], "args": spec["args"]})}


def verdict_in(folder: Path, python: str, job=None) -> dict:
    """Прогнать закон в готовой папке: {ok, kind, title, text, size, passed, case?, line?, source?}."""
    res = runner.run_pytest(python, folder, TIMEOUT, job)
    try:
        v = json.loads((folder / "law.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        v = {}
    if job is not None and job.stopped:
        return {"ok": False, "kind": "stopped", "title": "Проверка остановлена", "text": "", "passed": []}
    if not v or v["kind"] == "slow" and not v.get("text"):
        if res.get("timeout"):
            v = {"ok": False, "kind": "slow", "passed": v.get("passed", []),
                 "text": f"Проверка не закончилась за {TIMEOUT} с" + (f", застряла на пункте «{POINTS[v['stage']][0]}»." if v.get("stage") else ".")}
        else:
            why = res.get("fatal") or next((e["message"] for e in res["collection_errors"]), "") or \
                next((x["message"].splitlines()[0] for x in res["tests"].values() if x["message"]), "процесс закрылся раньше времени")
            v = {"ok": False, "kind": "broken", "text": f"Проверка не запустилась: {why}", "passed": []}
    v.setdefault("text", "")
    v["title"] = title_of(v)
    return v


def title_of(v: dict) -> str:
    kind, case = v["kind"], v.get("case") or {}
    if v["ok"]:
        return "Закон выполнен"
    if kind in ("whole", "split", "merge", "empty"):
        v["text"] = f"На целом {case['whole']}, {'одной порцией' if kind == 'whole' else 'по кускам'} {case['got']}." + (f" Это на {case['n']} объектах и {case['parts']} порциях." if case.get("parts") else "")
    if kind == "restart":
        v["text"] = "Если модуль не перезапускать, ответ верный. Значит, часть данных лежит в глобальной переменной, а не в состоянии."
    if kind in POINTS:
        return f"Нарушен пункт {list(POINTS).index(kind) + 1}: {POINTS[kind][0].lower()}"
    if kind == "error":
        return f"Ошибка в {v['call']}" if v.get("call") in FUNCS else f"Ошибка в {CODE}"
    return {"slow": "Слишком долго"}.get(kind, "Проверить не удалось")


def run_law(name: str, spec: dict, code: str, python: str, job=None) -> dict:
    d = taskfs.run_dir(name, *law_files(spec, code))
    try:
        return verdict_in(d, python, job)
    finally:
        shutil.rmtree(d, ignore_errors=True)


# ---------- что показать и что предложить ----------

def solved_from_scratch(t: Task) -> datetime | None:
    """Когда задача в последний раз сдана «С нуля» без единого упавшего теста."""
    for a in sorted((a for a in t.attempts if a.status == "submitted" and (a.mode or "scratch") == "scratch" and a.finished_at),
                    key=lambda a: a.finished_at, reverse=True):
        r = taskfs.json_dict(a.report).get("result") or {}
        if r.get("total") and r.get("passed") == r.get("total") and not r.get("hollow"):
            return a.finished_at
    return None


def current(t: Task) -> Transfer | None:
    return next((x for x in reversed(t.transfers) if x.status == "active" and x.kind == KIND), None)


def summary(t: Task) -> dict:
    """Для страницы задачи."""
    c = condition(t.name, json.loads(t.current.files)) if t.current else None
    act = current(t)
    return {"available": c is not None, "title": c["title"] if c else "", "active": act.id if act else None,
            "solved": any(x.status == "solved" for x in t.transfers), "clean": any(x.status == "solved" and not x.hints for x in t.transfers),
            "solved_before": solved_from_scratch(t) is not None, "history": [journal_row(x) for x in reversed(t.transfers)]}


def offer(t: Task, title: str, act: Transfer | None, reason: str) -> dict:
    return {"task_id": t.id, "name": t.name, "task": t.title, "title": title, "kind": KIND, "transfer": act.id if act else None, "reason": reason}


def suggestion(db) -> dict | None:
    """Одно предложение: начатое или условие к задаче, верно сданной «с нуля» (недавние первыми)."""
    act = db.query(Transfer).filter_by(status="active").order_by(Transfer.id.desc()).first()
    if act:
        return offer(act.task, json.loads(act.spec)["title"], act, "не закончено")
    now = datetime.now()
    if db.query(Transfer).filter(Transfer.finished_at >= datetime(now.year, now.month, now.day)).first():
        return None  # одного в день достаточно
    ready = []
    for t in db.query(Task).all():
        if any(x.status == "solved" or x.finished_at and x.finished_at > now - timedelta(days=REPEAT_DAYS) for x in t.transfers):
            continue
        at = solved_from_scratch(t)
        c = condition(t.name, json.loads(t.current.files)) if at and t.current else None
        if c:
            ready.append((at, t.id, t, c))
    if not ready:
        return None
    _, _, t, c = max(ready, key=lambda r: r[:2])
    return offer(t, c["title"], None, "в прошлый раз открыт разбор" if t.transfers else "целиком ты это уже написал")


def outcome(x: Transfer) -> str:
    last = taskfs.json_dict(x.last)
    hints = f"подсказок: {x.hints}" if x.hints else "без подсказок"
    if x.status == "solved":
        return f"чисел в состоянии: {last.get('size')}, {hints}"
    if not last:
        return "" if x.status == "active" else hints
    return last["title"] + ("" if x.status == "active" else f", {hints}")


def journal_row(x: Transfer) -> dict:
    return {"type": "transfer", "kind_of": x.kind, "id": x.id, "task_id": x.task_id, "task": x.task.title, "kind": x.task.kind, "status": x.status,
            "status_name": STATUS.get(x.status, x.status), "mode": "scratch", "mode_name": taskfs.MODE_NAME["scratch"],
            "date": (x.finished_at or x.started_at).isoformat(timespec="minutes"), "started_at": x.started_at.isoformat(timespec="minutes"),
            "total_ms": x.total_ms, "checks": x.checks or 0, "hints": x.hints or 0, "reason": outcome(x)}


def public(db, x: Transfer) -> dict:
    t, spec = x.task, json.loads(x.spec)
    v = db.get(TaskVersion, x.version_id)
    try:
        py = taskfs.resolve_python(t.python)
    except ValueError as e:
        py = f"ошибка: {e}"
    opened, last = x.hints or 0, taskfs.json_dict(x.last) or None
    out = {"id": x.id, "kind": x.kind, "task_id": t.id, "name": t.name, "task": t.title, "title": spec["title"], "status": x.status,
           "condition": spec["condition"], "args": spec["args"], "limit": spec["limit"], "tol": spec["tol"], "code_file": CODE,
           "files": sorted(json.loads(x.files)), "points": [{"id": k, "title": a, "text": b} for k, (a, b) in POINTS.items()],
           "description": taskfs.json_dict(v.files if v else "").get("description.md", ""), "checks": x.checks or 0, "last": last,
           "hints": spec["hints"][:opened], "hints_total": len(spec["hints"]), "total_ms": x.total_ms or 0, "timeout": t.timeout,
           "python": py, "busy": x.id in BUSY, "finished_at": x.finished_at.isoformat(timespec="minutes") if x.finished_at else None}
    if x.status != "active":
        out["debrief"] = {"why": spec["why"], "trap": spec["trap"], "sample": spec["solution"], "sample_size": spec.get("size"),
                          "mine": json.loads(x.files).get(CODE, ""), "size": (last or {}).get("size")}
    return out


# ---------- страница задачи ----------

def task_or_404(db, tid: int) -> Task:
    t = db.get(Task, tid)
    if t is None:
        raise HTTPException(404, "задача не найдена")
    return t


@router.get("/tasks/{tid}/transfers")
def task_transfers(tid: int, db=Depends(get_db)):
    return summary(task_or_404(db, tid))


@router.post("/tasks/{tid}/transfers")
def start(tid: int, db=Depends(get_db)):
    """Начать или продолжить начатое: {transfer}."""
    t = task_or_404(db, tid)
    act = current(t)
    if act:
        return {"transfer": act.id}
    try:
        spec = snapshot(db, t)
    except bricks.DepError as e:
        raise HTTPException(400, str(e))
    if spec is None:
        raise HTTPException(400, "у этой задачи нет условия «По кускам»")
    x = Transfer(task_id=tid, version_id=t.current.id, kind=KIND, spec=dump(spec), files=dump({CODE: spec["starter"]}))
    db.add(x)
    db.commit()
    return {"transfer": x.id}


@router.get("/transfers/suggest")
def suggest(task_id: int, db=Depends(get_db)):
    """Есть ли у задачи нерешённое условие: {available, …}."""
    t = task_or_404(db, task_id)
    s = summary(t)
    free = bool(s["active"]) or s["available"] and not s["solved"]
    return {"available": free, "task_id": t.id, "title": s["title"], "transfer": s["active"], "kind": KIND}


@router.get("/transfers/suggestion")
def one_suggestion(db=Depends(get_db)):
    return {"suggestion": suggestion(db)}


# ---------- решение ----------

@router.get("/transfers/{xid}")
def get(xid: int, db=Depends(get_db)):
    x = load(db, xid)
    if x.status == "active":
        taskfs.write_code(xdir(x), json.loads(x.files))
    return public(db, x)


class TimeIn(BaseModel):
    total_ms: int


@router.put("/transfers/{xid}/time")
def save_time(xid: int, body: TimeIn, db=Depends(get_db)):
    x = active(db, xid)
    x.total_ms = max(x.total_ms or 0, body.total_ms)
    db.commit()
    return {"ok": True}


def python_of(x: Transfer) -> str:
    try:
        return taskfs.resolve_python(x.task.python)
    except ValueError as e:
        raise HTTPException(400, str(e))


def finish(db, x: Transfer, status: str):
    x.status = status
    x.finished_at = datetime.now()
    db.commit()
    runner.stop(key(x.id))
    shutil.rmtree(xdir(x), ignore_errors=True)


@router.post("/transfers/{xid}/check")
def check(xid: int, db=Depends(get_db)):
    x = active(db, xid)
    code, spec, name, python = json.loads(x.files)[CODE], json.loads(x.spec), x.task.name, python_of(x)
    bad = code_problem(code)
    if bad:  # до закона не дошло — проверкой не считаем
        line = code.splitlines()[bad[1] - 1].strip() if bad[1] and bad[1] <= len(code.splitlines()) else ""
        return {"verdict": {"ok": False, "kind": "error", "title": f"Ошибка в {CODE}", "text": bad[0], "line": bad[1], "source": line, "passed": []}}
    claim(xid, "проверка уже идёт")
    job = runner.new_job("transfer")
    job.owner, job.state = key(xid), "running"

    def go():
        try:
            v = run_law(name, spec, code, python, job)
            with SessionLocal() as db2:
                y = db2.get(Transfer, xid)
                if y is not None and v["kind"] not in ("broken", "stopped"):  # сломанное условие и остановка — не попытка
                    y.checks = (y.checks or 0) + 1
                    y.last = dump(v)
                    if v["ok"]:
                        y.files = dump({**json.loads(y.files), CODE: code})  # в разборе — тот код, что прошёл
                        finish(db2, y, "solved")
                    db2.commit()
            res = {"status": "ok", "verdict": v}
        except Exception as e:
            res = {"status": "error", "verdict": {"ok": False, "kind": "broken", "title": "Проверить не удалось", "text": str(e), "passed": []}}
        BUSY.discard(xid)
        job.finish(res)
    threading.Thread(target=go, daemon=True).start()
    return {"job": job.id}


@router.post("/transfers/{xid}/hint")
def hint(xid: int, db=Depends(get_db)):
    x = active(db, xid)
    if (x.hints or 0) >= len(json.loads(x.spec)["hints"]):
        raise HTTPException(409, "подсказок больше нет")
    x.hints = (x.hints or 0) + 1
    db.commit()
    return public(db, x)


@router.post("/transfers/{xid}/giveup")
def give_up(xid: int, db=Depends(get_db)):
    """Закончить и открыть разбор."""
    x = active(db, xid)
    claim(xid, "дождись конца проверки")
    try:
        finish(db, x, "gave_up")
    finally:
        BUSY.discard(xid)
    return public(db, x)


# ---------- запуск, консоль, файлы ----------

class RunIn(BaseModel):
    path: str


class ExecIn(BaseModel):
    code: str


def worker_args(x: Transfer) -> dict:
    return {"key": key(x.id), "python": python_of(x), "cwd": str(xdir(x)), "task_id": x.task_id}


@router.post("/transfers/{xid}/run")
def run(xid: int, body: RunIn, db=Depends(get_db)):
    x = active(db, xid)
    taskfs.write_code(xdir(x), json.loads(x.files))
    return {"job": runner.submit(**worker_args(x), cmd={"op": "run", "path": body.path}, timeout=x.task.timeout)}


@router.post("/transfers/{xid}/exec")
def exec_code(xid: int, body: ExecIn, db=Depends(get_db)):
    x = active(db, xid)
    return {"job": runner.submit(**worker_args(x), cmd={"op": "exec", "code": body.code}, timeout=x.task.timeout)}


@router.post("/transfers/{xid}/stop")
def stop(xid: int):
    runner.interrupt(key(xid))
    return {"ok": True}


@router.post("/transfers/{xid}/reset")
def reset_file(xid: int, db=Depends(get_db)):
    """Вернуть stream.py к заготовке."""
    x = active(db, xid)
    text = json.loads(x.spec)["starter"]
    x.files = dump({**json.loads(x.files), CODE: text})
    db.commit()
    (xdir(x) / CODE).write_text(text, encoding="utf-8")
    return {"content": text}


def _transfer_files(xid, db, write):
    x = db.get(Transfer, xid)
    if x is None:
        raise ValueError("такого решения нет")
    if write and x.status != "active":
        raise ValueError("решение закрыто — файлы только для чтения")

    def on_change(db2, rel):
        y = db2.get(Transfer, xid)
        files, p = json.loads(y.files), xdir(y) / rel
        if rel in files and p.exists():  # в базу идёт только stream.py; удалённый вернётся при следующем открытии
            files[rel] = p.read_text(encoding="utf-8")
            y.files = dump(files)
            db2.commit()
    return xdir(x), on_change


file_router = files_api.make_router("/api/transfers", _transfer_files)
