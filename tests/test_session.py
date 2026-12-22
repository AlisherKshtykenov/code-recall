"""Занятие: отбор под время и жизненный цикл одного занятия."""
import json
import random
from datetime import datetime, timedelta

import pytest

from backend import session
from backend.db import Attempt, Task, set_setting

from conftest import REF

NOW = datetime(2026, 12, 22, 12)
BAD = "def total(xs):\n    return 1\n"


def row(id_, minutes=5, days=10, s=10.0, **extra):
    """Задача, которую пора повторить: сколько занимает, сколько дней не повторяли, стабильность FSRS."""
    return {"id": id_, "mode": "scratch", "median_ms": minutes and minutes * 60_000, "s": s,
            "last_review": NOW - timedelta(days=days), **extra}


def ids(rows):
    return [r["id"] for r in rows]


def plan(rows, minutes=20, new=()):
    return session.plan(rows, minutes, new, NOW)


# ---------- отбор ----------

def test_plan_starts_with_what_is_most_likely_forgotten():
    rows = [row(1, days=5), row(2, days=60), row(3, days=60, s=300.0), row(4, days=1, failed=True)]
    assert ids(plan(rows)["items"]) == [4, 2, 1, 3]


def test_plan_fits_the_limit_and_skips_ahead():
    p = plan([row(1, 12, days=50), row(2, 10, days=40), row(3, 8, days=30)])
    assert ids(p["items"]) == [1, 3] and ids(p["rest"]) == [2] and not p["long"]


def test_plan_takes_one_task_of_unknown_length():
    p = plan([row(1, None, days=50), row(2, None, days=40), row(3, 8, days=30)])
    assert ids(p["items"]) == [1, 3] and ids(p["rest"]) == [2]
    full = plan([row(1, 20, days=50), row(2, None, days=40)])
    assert ids(full["items"]) == [1]  # время кончилось — неизвестную не добавляем


def test_plan_names_tasks_longer_than_the_whole_session():
    p = plan([row(1, 32, days=50), row(2, 5, days=5)])
    assert ids(p["items"]) == [2] and ids(p["long"]) == [1] and not p["rest"] and not p["over"]


def test_plan_takes_the_shortest_when_nothing_fits():
    p = plan([row(1, 32, days=50), row(2, 25, days=5)])
    assert ids(p["items"]) == [2] and p["over"] and ids(p["long"]) == [1]


def test_plan_all_has_no_limit():
    p = plan([row(1, 90, days=50), row(2, None, days=40), row(3, None, days=30)], minutes=0)
    assert ids(p["items"]) == [1, 2, 3] and not p["long"] and not p["rest"]


def test_plan_brick_goes_before_what_is_built_from_it():
    assert ids(plan([row(1, days=50, needs={2}), row(2, days=5)])["items"]) == [2, 1]
    assert ids(plan([row(1, needs={2}), row(2, needs={1})])["items"]) == [2, 1]  # круг не зацикливает
    both = plan([row(1, days=50), {**row(1, days=5), "mode": "library"}])["items"]
    assert [r["mode"] for r in both] == ["library", "scratch"]


def test_plan_without_repeats_offers_one_simple_new_task():
    new = [{"id": 1, "level": "wall", "difficulty": 1}, {"id": 2, "level": "brick", "difficulty": 4}, {"id": 3, "level": "brick", "difficulty": 2}]
    p = plan([], new=new)
    assert ids(p["items"]) == [3] and p["fresh"]
    assert not plan([row(9)], new=new)["fresh"]


def test_plan_of_empty_base():
    p = plan([])
    assert p["items"] == p["long"] == p["rest"] == [] and not p["fresh"] and not p["over"]


# ---------- жизненный цикл ----------

@pytest.fixture(autouse=True)
def _clean(db):
    """Своё занятие на каждый тест; чужие задачи, оставшиеся в общей базе, не мешают."""
    set_setting(db, "session", "")
    set_setting(db, "session_minutes", "20")
    db.commit()


def begin(db, *tids, start=None):
    """Занятие из заданных задач: отбор проверен отдельно, а база у тестов общая."""
    items = [{"id": t, "mode": "scratch", "name": "x", "title": "x", "median_ms": 60_000} for t in tids]
    set_setting(db, "session", json.dumps({"started_at": (start or datetime.now()).isoformat(), "minutes": 20, "items": items}))
    db.commit()


def states(api):
    cur = api("GET", "/session?plan=false")["current"]
    return cur and [x["state"] for x in cur["items"]]


def test_session_follows_attempts(api, task, db):
    begin(db, task)
    assert states(api) == ["todo"]
    aid = api.attempt(task)
    assert states(api) == ["active"]
    api.write(aid, REF)
    api.submit(aid)
    cur = api("GET", "/session")["current"]
    item = cur["items"][0]
    assert (item["state"], item["attempt_id"], cur["done"], cur["todo"], cur["left_ms"]) == ("done", aid, 1, 0, 0)
    assert item["grade"] and item["due_at"] > datetime.now().date().isoformat()


def test_session_forgotten_and_untouched(api, task, db):
    begin(db, task)
    api("POST", f"/attempts/{api.attempt(task)}/abandon", {})
    assert states(api) == ["todo"]  # открыл и закрыл — не итог
    aid = api.attempt(task)
    api.write(aid, BAD)
    api("POST", f"/attempts/{aid}/abandon", {})
    assert states(api) == ["failed"]


def test_attempt_before_the_session_does_not_count(api, task, db):
    aid = api.attempt(task)
    api.write(aid, REF)
    api.submit(aid)
    begin(db, task)
    assert states(api) == ["todo"]


def test_session_start_repeat_and_finish(api, task):
    first = api("POST", "/session", {"minutes": 40})
    assert first["current"]["items"] and first["minutes"] == 40
    again = api("POST", "/session", {"minutes": 10})
    assert again["current"]["started_at"] == first["current"]["started_at"] and again["minutes"] == 40
    more = api("POST", "/session", {"more": True})["current"] if first["plan"]["rest"] else None
    assert more is None or len(more["items"]) == len(first["current"]["items"]) + 1
    assert api("POST", "/session/finish")["current"]["finished"]
    assert api("POST", "/session/finish")["current"]["finished"]
    assert not api("POST", "/session", {"minutes": 10})["current"]["finished"]
    assert api("GET", "/session")["minutes"] == 10
    api("POST", "/session", {"minutes": 7}, status=400)
    api("GET", "/session?minutes=-1", status=400)


def test_session_more_adds_a_task_once(api, task, db):
    begin(db, 10**6)
    other = api("POST", "/session", {"more": True})["current"]["items"]
    assert len(other) == 2 and other[1]["id"] != 10**6
    keys = [(x["id"], x["mode"]) for x in api("POST", "/session/finish")["current"]["items"]]
    assert len(set(keys)) == len(keys)


def test_session_survives_deleted_task(api, task, db):
    begin(db, task)
    api("DELETE", f"/tasks/{task}")
    cur = api("GET", "/session?plan=false")["current"]
    assert [x["state"] for x in cur["items"]] == ["gone"] and (cur["todo"], cur["done"]) == (0, 0)
    api("POST", "/session/finish")


def test_yesterdays_session_is_over(api, task, db):
    begin(db, task, start=datetime.now() - timedelta(days=1))
    assert states(api) is None
    api("POST", "/session/finish")
    set_setting(db, "session", "{не json")
    db.commit()
    assert states(api) is None


def test_session_on_empty_base(api, db, monkeypatch):
    monkeypatch.setattr(session, "candidates", lambda db, skip=(): ([], []))
    s = api("GET", "/session")
    assert s["plan"]["items"] == [] and s["current"] is None
    api("POST", "/session", {}, status=409)
    assert states(api) is None


def test_session_preview_describes_due_task(api, task, db):
    aid = api.attempt(task)
    api.write(aid, BAD)
    api.submit(aid)
    a = db.get(Attempt, aid)
    a.finished_at -= timedelta(days=9)
    a.grade = a.grade_auto = 1
    db.commit()
    from backend import review
    review.replay(db, db.get(Task, task))
    db.commit()
    p = api("GET", "/session?minutes=0")["plan"]
    mine = next(r for r in p["items"] if r["id"] == task)
    assert mine["why"] == "прошлый раз «забыл», 9 дн. назад" and not mine["is_new"]


def test_wrong_code_is_not_done(api, task, db):
    begin(db, task)
    aid = api.attempt(task)
    api.write(aid, BAD)
    api.submit(aid)
    assert states(api) == ["failed"]


def test_one_more_is_the_shortest_ready():
    rows = [row(1, 30), row(2, 4, needs={3}), row(3, 6), row(4, None)]
    now = datetime.now()
    assert ids(session.one_more(rows, [], now)) == [3]  # короче всех 2, но сначала её кирпичик 3
    assert ids(session.one_more([], [row(9, level="wall"), row(8, level="brick")], now)) == [8]
    assert session.one_more([], [], now) == []


def test_short_session_defers_dependents_including_indirect_ones():
    rows = [row(3, 1, needs={2}), row(2, 4, needs={1}), row(1, 15), row(4, 6)]
    p = plan(rows, minutes=10)
    assert ids(p["items"]) == [4]
    assert ids(p["long"]) == [1] and ids(p["rest"]) == [2, 3]
    assert not p["over"]
    assert ids(plan(rows, minutes=20)["items"]) == [1, 2, 3]
    assert ids(plan(rows, minutes=0)["items"]) == [1, 2, 3, 4]


def test_overrun_offers_ready_prerequisite_instead_of_short_dependent():
    p = plan([row(2, 4, needs={1}), row(1, 15)], minutes=10)
    assert ids(p["items"]) == [1] and p["over"]
    assert ids(p["rest"]) == [2]


def test_skipped_prerequisite_after_partial_fill():
    rows = [row(1, 7), row(2, 5), row(3, 1, needs={2}), row(4, 3)]
    assert ids(plan(rows, minutes=10)["items"]) == [1, 4]
    assert ids(plan([row(3, 1, needs={2})])["items"]) == [3]  # кирпичик пока не пора повторять


def test_library_precedes_scratch_even_for_one_more():
    rows = [row(1, 2), {**row(1, 15), "mode": "library"}]
    assert [r["mode"] for r in plan(rows, minutes=10)["items"]] == ["library"]
    assert [r["mode"] for r in session.one_more(rows, [], NOW)] == ["library"]


def test_one_more_waits_for_bricks_left_undone_in_the_session():
    rows = [row(2, 4, needs={1}), row(3, 9)]
    assert ids(session.one_more(rows, [], NOW, undone=[row(1, 15)])) == [3]
    assert ids(session.one_more(rows, [], NOW)) == [2]  # кирпичик сделан или ему не срок
    assert session.one_more(rows[:1], [], NOW, undone=[row(1, 15)]) == []
    assert session.one_more([row(1, 2)], [], NOW, undone=[{**row(1, 9), "mode": "library"}]) == []


def test_one_more_survives_a_cycle():
    assert ids(session.one_more([row(1, needs={2}), row(2, needs={1})], [], NOW)) == [2]


def test_undone_holds_only_due_and_unfinished():
    cur = {"items": [{"id": i, "mode": "scratch", "state": s} for i, s in enumerate(["todo", "active", "checking", "done", "failed", "vacuous", "todo"])]}
    assert ids(session._undone(cur, [row(i) for i in range(6)])) == [0, 1, 2]
    assert session._undone(None, [row(1)]) == []


def test_plan_never_lets_a_dependent_pass_a_skipped_brick():
    rng = random.Random(1)
    for _ in range(2000):
        n, minutes = rng.randint(1, 9), rng.choice([10, 20, 40, 0])
        rows = [{**row(i, rng.choice([None, 1, 3, 6, 12, 30]), rng.randint(1, 60), needs={j for j in range(i) if rng.random() < .25}),
                 "mode": rng.choice(["scratch", "library"])} for i in range(n)]
        rows += [{**r, "mode": "library", "median_ms": 60_000 * rng.randint(1, 15)} for r in rows if r["mode"] == "scratch" and rng.random() < .3]
        rng.shuffle(rows)
        p, seen = plan(rows, minutes), set()
        assert p["items"] and len(p["items"]) + len(p["long"]) + len(p["rest"]) == len(rows)
        for r in p["items"]:
            before = [b for b in rows if b["id"] in r["needs"] or (b["id"] == r["id"] and b["mode"] == "library" != r["mode"])]
            assert all((b["id"], b["mode"]) in seen for b in before)
            seen.add((r["id"], r["mode"]))
        if minutes and not p["over"]:
            assert sum(r["median_ms"] or 0 for r in p["items"]) <= minutes * 60_000
        if not minutes:
            assert len(p["items"]) == len(rows)


def test_session_marks_hollow_attempt_as_unverified(api, db):
    from conftest import files

    tests = "from solution import total\n\ndef test_callable():\n    assert callable(total)\n"
    tid = api.upload("t_session_hollow", files(tests=tests))
    try:
        begin(db, tid)
        aid = api.attempt(tid)
        api.write(aid, "def total(xs):\n    pass\n")
        api.submit(aid)
        cur = api("GET", "/session?plan=false")["current"]
        assert cur["items"][0]["state"] == "vacuous"
        assert cur["items"][0]["grade"] is None
        assert cur["done"] == 1 and cur["todo"] == 0
    finally:
        api("DELETE", f"/tasks/{tid}")
