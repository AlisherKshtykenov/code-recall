"""Попытки: история проверок, зависший код, брошенные, README на повторе."""
import threading
import time

from backend import attempts
from backend.db import Attempt, Schedule

from conftest import REF

BAD = REF.replace("in xs:", "in xs[1:]:")


def test_check_story(api, task):
    aid = api.attempt(task)
    api.write(aid, BAD)
    api.check(aid)
    api.check(aid)
    api.write(aid, REF)
    api.submit(aid)
    s = api("GET", f"/attempts/{aid}/checks")
    assert [(x["kind"], x["status"], x["passed"], x["total"]) for x in s] == \
        [("check", "ok", 1, 3), ("check", "ok", 1, 3), ("submit", "ok", 3, 3)]
    assert s[1]["diff"] == {} and "+    for x in xs:" in s[2]["diff"]["solution.py"]
    assert len(s[0]["failed"]) == 2 and len(s[2]["fixed"]) == 2


def test_code_that_does_not_start_is_not_a_failed_memory(api, task):
    aid = api.attempt(task)
    api.write(aid, "def total(xs:\n")
    api.check(aid)
    assert api("GET", f"/attempts/{aid}/checks")[0]["status"] == "fatal"


def test_parallel_checks_are_refused(api, task):
    aid = api.attempt(task)
    api.write(aid, "import time\ntime.sleep(1.5)\n" + REF)
    job = api("POST", f"/attempts/{aid}/check")["job"]
    api("POST", f"/attempts/{aid}/check", status=409)
    api("POST", f"/attempts/{aid}/submit", {"total_ms": 1}, status=409)
    api.job(job)
    api.write(aid, REF)
    assert api.submit(aid)["score"] is not None
    assert not attempts.RUNNING


def test_hanging_code_scores_zero(api, task):
    api("PATCH", f"/tasks/{task}", {"timeout": 3})
    aid = api.attempt(task)
    api.write(aid, "def total(xs):\n    while True:\n        pass\n")
    a = api.submit(aid)
    assert a["score"] == 0 and a["grade"] == 1 and a["due_at"]
    assert api("GET", f"/attempts/{aid}/checks")[0]["status"] == "timeout"


def test_opened_and_closed_is_not_forgotten(api, task, db):
    aid = api.attempt(task)
    api("POST", f"/attempts/{aid}/abandon", {"total_ms": 5})
    a = api("GET", f"/attempts/{aid}")
    assert a["status"] == "abandoned" and a["grade"] is None
    assert db.query(Schedule).filter_by(task_id=task).count() == 0


def test_abandoned_after_real_work_is_forgotten(api, task, db):
    aid = api.attempt(task)
    api.write(aid, "def total(xs):\n    return 1\n")
    api("POST", f"/attempts/{aid}/abandon", {"total_ms": 5})
    assert api("GET", f"/attempts/{aid}")["grade"] == 1
    assert db.query(Schedule).filter_by(task_id=task).count() == 1


def test_opening_reference_counts_as_work(api, task):
    aid = api.attempt(task)
    api.http.get(f"/api/attempts/{aid}/reference")
    if api("GET", f"/attempts/{aid}")["ref_opened"]:
        api("POST", f"/attempts/{aid}/abandon", {})
        assert api("GET", f"/attempts/{aid}")["grade"] == 1


def test_readme_sections_on_repeat(api, task):
    first = api.attempt(task)
    assert not api("GET", f"/attempts/{first}")["repeat"]
    api.write(first, REF)
    score = api.submit(first)["score"]
    second = api.attempt(task)
    assert api("GET", f"/attempts/{second}")["repeat"]
    api("POST", f"/attempts/{second}/readme", {"section": "apply"})
    api("POST", f"/attempts/{second}/readme", {"section": "apply"})
    api("POST", f"/attempts/{second}/readme", {"section": "чужое"}, status=400)
    api.write(second, REF)
    a = api.submit(second)
    assert a["readme_opened"] == ["apply"] and a["score"] == score


def test_reset_file(api, task):
    aid = api.attempt(task)
    api.write(aid, REF)
    assert "..." in api("POST", f"/attempts/{aid}/reset", {"path": "solution.py"})["content"]


def test_old_attempt_has_no_story(api, task, db):
    a = Attempt(task_id=task, version_id=api_version(db, task), status="submitted", files="{}", mode="scratch", started_at=attempts.datetime.now(),
                finished_at=attempts.datetime.now(), checks=4)
    db.add(a)
    db.commit()
    assert api("GET", f"/attempts/{a.id}/checks") == []
    api("GET", f"/attempts/{a.id}")


def api_version(db, tid):
    from backend.db import Task
    return db.get(Task, tid).current.id
