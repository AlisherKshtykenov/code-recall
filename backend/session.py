"""«Занятие» — повтор конечного размера: очередь под 10/20/40 минут, ход и итог.

Отбор — чистая функция plan(). Само занятие одно и хранится JSON-ом в настройках (ключ session): в нём только
список пар (задача, режим) и время начала. Что сделано, каждый раз читается из попыток, поэтому разойтись им негде."""
import json
from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from . import bricks, review, taskfs
from .db import Attempt, Schedule, SessionLocal, Task, get_setting, set_setting

router = APIRouter(prefix="/api")

CHOICES = (10, 20, 40, 0)  # минут; 0 — «всё»
DEFAULT_MINUTES = 20
LEVEL_RANK = {"brick": 0, "block": 1, "wall": 2}
KEEP = ("id", "name", "title", "mode", "mode_name", "level", "category", "median_ms", "reason", "why", "active_attempt", "is_new")


def get_db():
    with SessionLocal() as db:
        yield db


# ---------- отбор ----------

def recall_chance(s, last_review, now) -> float:
    """Вероятность вспомнить по кривой FSRS. Нужна только для порядка, человеку не показывается."""
    if not s or not last_review:
        return 0.0
    days = max((now - last_review).total_seconds() / 86400, 0.0)
    return (1 + review.FACTOR * days / s) ** review.DECAY


def by_risk(rows: list[dict], now) -> list[dict]:
    """Сначала упавшее в прошлый раз, потом то, что вероятнее забыто. Но кирпичик — раньше собранного из него,
    «Библиотека» — раньше «С нуля» той же задачи."""
    rows = sorted(rows, key=lambda r: (not r.get("failed"), recall_chance(r.get("s"), r.get("last_review"), now)))
    out, seen = [], set()

    def take(r):
        if (r["id"], r["mode"]) in seen:
            return
        seen.add((r["id"], r["mode"]))
        for b in rows:
            if b["id"] in r.get("needs", ()) or (b["id"] == r["id"] and b["mode"] == "library"):
                take(b)
        out.append(r)

    for r in rows:
        take(r)
    return out


def _blocked(row, waiting, libraries):
    """Учитываем только тех предшественников, которым уже пора на повтор."""
    needs = set(row.get("needs", ())) - {row["id"]}
    return bool(needs & waiting) or (row["mode"] == "scratch" and row["id"] in libraries)


def one_more(rows: list[dict], new: list[dict], now, undone: list[dict] = ()) -> list[dict]:
    """«Ещё одну»: самая короткая из тех, у которых не ждут повтора свои кирпичики. undone — несделанное из текущего
    занятия: второй раз его не предлагаем, но собранное из него тоже ждёт."""
    waiting = {r["id"] for r in (*rows, *undone)}
    libraries = {r["id"] for r in (*rows, *undone) if r["mode"] == "library"}
    order = by_risk(rows, now)
    ready = [r for r in order if not _blocked(r, waiting, libraries)]
    if not ready and not undone:
        ready = order[:1]  # ждут друг друга по кругу: порядок уже выбран в by_risk
    return sorted(ready, key=lambda r: r.get("median_ms") or float("inf"))[:1] or easiest(new)[:1]


def easiest(new: list[dict]) -> list[dict]:
    """Новые задачи от простых к сложным: кирпичик, блок, стена; внутри — по сложности."""
    return sorted(new, key=lambda r: (LEVEL_RANK.get(r.get("level"), 0), r.get("difficulty") or 3))


def plan(rows: list[dict], minutes: int, new: list[dict] = (), now: datetime | None = None) -> dict:
    """Очередь занятия. rows — что пора повторить: {id, mode, median_ms, s, last_review, failed, needs}; minutes 0 — всё.
    items — очередь; long — не влезает даже в пустое занятие; rest — остальное; over — взята задача длиннее занятия,
    потому что короче ничего нет; fresh — повторять нечего, взята новая."""
    order, limit = by_risk(rows, now or datetime.now()), minutes * 60_000
    items, used, unknown = [], 0, False
    deferred, libraries = set(), set()
    fallback = None
    for r in order:
        ms = r.get("median_ms")
        # by_risk ставит предшественников раньше. Если пропустили один из них,
        # откладываем и зависящие от него задачи, включая следующие уровни.
        if not _blocked(r, deferred, libraries):
            if not limit or (ms and used + ms <= limit) or (not ms and not unknown and used < limit):
                items.append(r)
                used += ms or 0
                unknown = unknown or not ms
                continue
            if not items and (fallback is None or ms < fallback["median_ms"]):
                fallback = r
        deferred.add(r["id"])
        if r["mode"] == "library":
            libraries.add(r["id"])
    over = fresh = False
    if not items and fallback is not None:
        items, over = [fallback], True
    if not order and new:
        items, fresh = easiest(new)[:1], True
    left = [r for r in order if r not in items]
    long = [r for r in left if limit and (r.get("median_ms") or 0) > limit]
    return {"items": items, "long": long, "rest": [r for r in left if r not in long], "over": over, "fresh": fresh}


# ---------- что пора повторить ----------

def _why(row: dict, days) -> str:
    """Почему задача в занятии — одной фразой."""
    parts = row["reason"].split(" · ")
    text = parts[1] if parts[0].startswith("просрочено") and len(parts) > 1 else parts[0]
    if row["is_new"] or row["weak_brick"] or days is None or not text.startswith(("прошлый раз", "давно", "прошлая попытка")):
        return text  # новая, упала в большой задаче, после работы над ошибками — причина уже названа
    if row["last_grade"] in ("забыл", "трудно"):
        return f"прошлый раз «{row['last_grade']}», " + (f"{days} дн. назад" if days else "сегодня")
    return f"не повторял {days} дн." if days else "повторял сегодня"


def candidates(db) -> tuple[list[dict], list[dict]]:
    """(пора повторить, новые) — из списков «Сегодня», с данными для отбора."""
    lists, now = review.today_lists(db), datetime.now()

    def rich(r, is_new):
        t, sched = db.get(Task, r["id"]), db.get(Schedule, (r["id"], r["mode"]))
        needs = set()
        if not is_new:
            try:
                nodes = bricks.tree(db, t, json.loads(t.last_assembly or "{}"), None, r["mode"])
                needs = {n["task_id"] for n in nodes}
            except bricks.DepError:
                pass
        row = {**r, "is_new": is_new, "s": sched.fsrs_s if sched else None, "last_review": sched.last_review if sched else None,
               "failed": r["last_grade"] == "забыл" or r["weak_brick"], "needs": needs, "difficulty": t.difficulty}
        row["why"] = _why(row, (now.date() - row["last_review"].date()).days if row["last_review"] else None)
        return row

    def pick(rows, is_new):
        return [rich(r, is_new) for r in rows]

    return pick([*lists["overdue"], *lists["due"]], False), pick(lists["new"], True)


def short(rows: list[dict]) -> list[dict]:
    return [{k: r.get(k) for k in KEEP} for r in rows]


def public_plan(p: dict) -> dict:
    return {**p, **{k: short(p[k]) for k in ("items", "long", "rest")}}


# ---------- состояние ----------

def _saved(db) -> dict | None:
    """Текущее занятие; вчерашнее и испорченная запись — уже не занятие. Через полночь перейти можно."""
    try:
        s = json.loads(get_setting(db, "session", "") or "null")
        start = datetime.fromisoformat(s["started_at"])
        s["items"] = [x for x in s["items"] if "id" in x and "mode" in x]
    except (ValueError, TypeError, KeyError):
        return None
    now = datetime.now()
    return s if start.date() == now.date() or now - start < timedelta(hours=4) else None


def _save(db, s: dict):
    set_setting(db, "session", json.dumps(s, ensure_ascii=False))
    db.commit()


def _saved_minutes(db) -> int:
    try:
        m = int(get_setting(db, "session_minutes", DEFAULT_MINUTES))
    except ValueError:
        return DEFAULT_MINUTES
    return m if m in CHOICES else DEFAULT_MINUTES


def _state(db, item: dict, start: datetime) -> dict:
    """Пункт занятия и что с ним стало: gone — задачу удалили, todo, active — начата, checking, done, failed — не далась."""
    out = {**item, "state": "gone", "attempt_id": None, "total_ms": 0, "score": None, "grade": None, "due_at": None}
    t = db.get(Task, item["id"])
    if t is None or not t.current or item["mode"] not in taskfs.modes_of(json.loads(t.current.files)):
        return out
    out.update(name=t.name, title=t.title, state="todo")
    tries = [a for a in t.attempts if (a.mode or "scratch") == item["mode"]]
    ended = [a for a in tries if a.finished_at and a.finished_at >= start]
    done = [a for a in ended if a.status == "submitted"]
    forgot = [a for a in ended if a.status == "abandoned" and a.grade is not None]  # нетронутая и «начать заново» — не итог
    live = [a for a in tries if a.status in ("active", "checking")]
    if done or forgot:
        a = max(done or forgot, key=lambda x: x.finished_at)
        out["state"] = "done" if done and a.grade != 1 else "failed"
        if done and a.grade is None and (taskfs.json_dict(a.report).get("result") or {}).get("hollow"):
            out["state"] = "vacuous"
    elif live:
        a = live[-1]
        out["state"] = a.status
    else:
        return out
    row = db.get(Schedule, (t.id, item["mode"]))
    ended_now = out["state"] in ("done", "failed")
    out.update(attempt_id=a.id, total_ms=a.total_ms or 0, score=a.score, grade=review.GRADES.get(a.grade),
               due_at=row.due_at.date().isoformat() if ended_now and row and row.due_at else None)
    return out


def _undone(cur: dict | None, due: list[dict]) -> list[dict]:
    """Что в занятии ещё не сделано и при этом пора повторить. Кирпичик, которому не срок, никого не держит."""
    pairs = {(r["id"], r["mode"]) for r in due}
    return [x for x in (cur or {}).get("items", ()) if x["state"] in ("todo", "active", "checking") and (x["id"], x["mode"]) in pairs]


def _current(db) -> dict | None:
    s = _saved(db)
    if s is None:
        return None
    start = datetime.fromisoformat(s["started_at"])
    items = [_state(db, x, start) for x in s["items"]]
    todo = [x for x in items if x["state"] in ("todo", "active")]
    return {"started_at": s["started_at"], "minutes": s.get("minutes", DEFAULT_MINUTES), "finished": bool(s.get("finished_at")),
            "items": items, "done": len([x for x in items if x["state"] in ("done", "failed", "vacuous")]), "todo": len(todo),
            "left_ms": sum(max(x["median_ms"] - x["total_ms"], 0) for x in todo if x.get("median_ms")),
            "left_unknown": sum(not x.get("median_ms") for x in todo)}


def _overview(db, minutes: int | None = None, with_plan: bool = True) -> dict:
    minutes = _saved_minutes(db) if minutes is None else minutes
    out = {"minutes": minutes, "choices": CHOICES, "current": _current(db)}
    if with_plan:
        rows, new = candidates(db)
        midnight = datetime.combine(datetime.now().date(), datetime.min.time())
        sent = db.query(Attempt).filter(Attempt.status == "submitted")
        taken = {(x["id"], x["mode"]) for x in out["current"]["items"]} if out["current"] else set()
        free = [[r for r in part if (r["id"], r["mode"]) not in taken] for part in (rows, new)]
        out.update(plan=public_plan(plan(rows, minutes, new)), more=short(one_more(*free, datetime.now(), _undone(out["current"], rows))), tasks=db.query(Task).count(), ever=sent.count() > 0,
                   done_today=sent.filter(Attempt.finished_at >= midnight).count())
    return out


# ---------- API ----------

def _minutes(m: int | None) -> int | None:
    if m is not None and m not in CHOICES:
        raise HTTPException(400, "занятие бывает на 10, 20, 40 минут или 0 — всё сразу")
    return m


@router.get("/session")
def get_session(minutes: int | None = None, plan: bool = True, db=Depends(get_db)):
    """Предпросмотр занятия на minutes и текущее занятие. plan=false — только текущее (для полосы на экране решения)."""
    return _overview(db, _minutes(minutes), plan)


class SessionIn(BaseModel):
    minutes: int | None = None
    more: bool = False  # «Ещё одну»: добавить в текущее занятие следующую задачу


@router.post("/session")
def start_session(body: SessionIn | None = None, db=Depends(get_db)):
    """Начать занятие. Повторный старт незаконченного возвращает его же; more — добавить ещё одну задачу."""
    body = body or SessionIn()
    minutes = _minutes(body.minutes)
    now = datetime.now()
    s, cur = _saved(db), _current(db)
    if body.more and s:
        taken = {(x["id"], x["mode"]) for x in s["items"]}
        rows, new = candidates(db)
        free = [[r for r in part if (r["id"], r["mode"]) not in taken] for part in (rows, new)]
        picked = one_more(*free, now, _undone(cur, rows))
        s["finished_at"] = None
    elif cur and not cur["finished"] and cur["todo"]:
        return _overview(db)
    else:
        minutes = _saved_minutes(db) if minutes is None else minutes
        rows, new = candidates(db)
        picked = plan(rows, minutes, new, now)["items"]
        s = {"started_at": now.isoformat(), "minutes": minutes, "items": []}
        set_setting(db, "session_minutes", str(minutes))
    if not picked:
        raise HTTPException(409, "больше нечего взять: повторять нечего и новых задач нет")
    s["items"] += short(picked)
    _save(db, s)
    return _overview(db)


@router.post("/session/finish")
def finish_session(db=Depends(get_db)):
    """Закончить: занятие остаётся видно до конца дня, несделанное просто вернётся в «Сегодня»."""
    s = _saved(db)
    if s and not s.get("finished_at"):
        s["finished_at"] = datetime.now().isoformat()
        _save(db, s)
    return _overview(db)
