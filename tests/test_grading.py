"""Уровень для повторений: верен код или нет; пауза; тесты, которые ничего не ловят; главное об итоге."""
from datetime import timedelta

import pytest

from backend import attempts, checking
from backend.db import Attempt, Schedule

from conftest import REF, files

BAD = REF.replace("in xs:", "in xs[1:]:")


def solve(api, tid, code=REF, checks=()):
    aid = api.attempt(tid)
    for c in checks:
        api.write(aid, c)
        api.check(aid)
    api.write(aid, code)
    return api.submit(aid)


def test_correct_code_is_normal_never_easy(api, task):
    a = solve(api, task)
    assert (a["score"], a["grade_name"], a["summary"]["kind"]) == (100, "нормально", "solved")


def test_defect_is_forgotten_whatever_the_share(api, request):
    many = "from solution import total\nimport pytest\n\n\n@pytest.mark.parametrize('n', range(30))\ndef test_n(n):\n    assert total([0, n]) == n\n\n\ndef test_first():\n    assert total([5]) == 5\n"
    tid = api.upload("t_share", files(tests=many))
    a = solve(api, tid, BAD)
    assert a["score"] == 97 and a["grade_name"] == "забыл"
    assert a["summary"]["groups"] == [{"name": "test_first", "count": 1, "message": a["summary"]["groups"][0]["message"], "brick": None}]
    api("DELETE", f"/tasks/{tid}")


def test_many_red_checks_are_hard_typos_are_not(api, task):
    typo = "def total(xs:\n"
    assert solve(api, task, checks=[typo] * 3)["grade_name"] == "нормально"
    a = solve(api, task, checks=[BAD, BAD, BAD])
    assert a["grade_name"] == "трудно" and a["summary"]["red_checks"] == 3


def test_opened_reference_is_forgotten(api, task):
    aid = api.attempt(task)
    api("POST", f"/attempts/{aid}/reference")
    api.write(aid, REF)
    assert api.submit(aid)["grade_name"] == "забыл"


def test_person_may_overrule(api, task):
    a = solve(api, task)
    assert api("POST", f"/attempts/{a['id']}/grade", {"grade": 4})["grade_name"] == "легко"
    assert api("POST", f"/attempts/{a['id']}/grade", {"grade": None})["grade_name"] == "нормально"


@pytest.mark.parametrize("extra, code", [
    ({"tests/test_solution.py": "from solution import total\n\n\ndef test_exists():\n    assert callable(total)\n"}, "def total(xs):\n    pass\n"),
    ({"tests/test_solution.py": "from solution import total\n\n\ndef test_type():\n    assert isinstance(total([1]), int)\n",
      "starter/solution.py": "def total(xs):\n    return 0\n"}, REF),
], ids=["пустая функция", "заготовка"])
def test_hollow_tests_do_not_move_schedule(api, db, extra, code):
    tid = api.upload("t_hollow", {**files(), **extra})
    a = solve(api, tid, code)
    assert a["score"] == 100 and a["grade"] is None and a["summary"]["kind"] == "vacuous"
    assert db.query(Schedule).filter_by(task_id=tid).count() == 0
    from backend import bricks
    from backend.db import Task
    assert bricks.last_good(db, db.get(Task, tid)) is None  # и в чужую сборку такой код не попадёт
    api("DELETE", f"/tasks/{tid}")


def test_reference_without_functions_is_not_hollow(api):
    """Решение библиотекой бывает одной строкой: опустошать нечего, и сам эталон за пустышку не считается."""
    tid = api.upload("t_alias", files(ref="total = sum\n"))
    a = solve(api, tid, "total = sum\n")
    assert a["summary"]["kind"] == "solved" and a["grade_name"] == "нормально"
    api("DELETE", f"/tasks/{tid}")


def test_broken_reference_is_named(api):
    tid = api.upload("t_broken", files(ref=BAD))
    a = solve(api, tid)
    assert any("возможно, ошибся эталон" in w["text"] for w in a["report"]["warnings"])
    api("DELETE", f"/tasks/{tid}")


def test_pause_keeps_code_and_schedule(api, task, db):
    aid = api.attempt(task)
    assert not [p for p in api("GET", "/today")["paused"] if p["attempt_id"] == aid]  # только открыл
    api.write(aid, REF)
    api.check(aid)
    assert api("POST", f"/attempts/{aid}/pause", {"total_ms": 7000}) == {"ok": True, "status": "active"}
    row = next(p for p in api("GET", "/today")["paused"] if p["attempt_id"] == aid)
    assert row["last_check"] == {"passed": 3, "total": 3} and row["total_ms"] == 7000 and not row["old_version"]
    assert db.query(Schedule).filter_by(task_id=task).count() == 0
    assert api.attempt(task) == aid  # продолжаю ту же
    assert api("GET", f"/attempts/{aid}/file?path=solution.py")["content"] == REF


def test_restart_is_not_a_grade(api, task, db):
    aid = api.attempt(task)
    api.write(aid, BAD)
    api("POST", f"/attempts/{aid}/abandon", {"reason": "restart"})
    assert api("GET", f"/attempts/{aid}")["grade"] is None and api.attempt(task) != aid
    api("POST", f"/attempts/{aid}/abandon", {"reason": "чужое"}, status=400)


def test_open_attempt_knows_the_task_has_changed(api, task):
    aid = api.attempt(task)
    api.write(aid, REF)
    name = api("GET", f"/tasks/{task}")["name"]
    api.upload(name, files(ref=REF + "# правка\n"))
    assert api("GET", f"/attempts/{aid}")["old_version"]


def test_same_failures_on_another_day(api, task, db):
    first = solve(api, task, BAD)
    a = db.get(Attempt, first["id"])
    a.finished_at -= timedelta(days=17)
    db.commit()
    s = solve(api, task, BAD)["summary"]
    assert s["kind"] == "defect" and s["same_as"]["attempt_id"] == first["id"]
    assert solve(api, task)["summary"]["same_as"] is None


def test_old_grades_stay(api, task, db):
    """Прежние сдачи с «легко» новое правило не пересчитывает."""
    old = Attempt(task_id=task, version_id=api_version(db, task), status="submitted", files="{}", mode="scratch", score=97, grade=4, grade_auto=4,
                  started_at=attempts.datetime.now() - timedelta(days=3), finished_at=attempts.datetime.now() - timedelta(days=3),
                  report='{"result": {"tests": [], "passed": 85, "total": 86}, "reasons": ["оценка 97 → легко"]}')
    db.add(old)
    db.commit()
    solve(api, task)
    db.refresh(old)
    assert old.grade == 4 and checking.summary(old)["grade_why"] == "оценка 97 → легко"


def api_version(db, tid):
    from backend.db import Task
    return db.get(Task, tid).current.id


def test_editor_check_warns_about_hollow_tests(api, task):
    assert api.job(api("POST", f"/tasks/{task}/check")["job"])["check"]["hollow"] == []
    tid = api.upload("t_editor", files(tests="from solution import total\n\n\ndef test_exists():\n    assert callable(total)\n"))
    assert api.job(api("POST", f"/tasks/{tid}/check")["job"])["check"]["hollow"] == ["с нуля"]
    api("DELETE", f"/tasks/{tid}")
