"""Защита от чужих страниц, удаление задач, перенос старой базы, бэкап."""
import json
import os
import sqlite3
import subprocess
import sys

import pytest

from backend.db import BrickEvent, CheckRun, Drill, Schedule

from conftest import BUGS, REF, ROOT, files


@pytest.mark.parametrize("headers, status", [
    ({}, 200), ({"origin": "http://127.0.0.1:8000"}, 200), ({"origin": "http://evil.example"}, 403), ({"origin": "null"}, 403),
    ({"host": "evil.example"}, 403), ({"host": "evil.example:8000", "origin": "http://evil.example:8000"}, 403),
    ({"host": "localhost:8000", "origin": "http://localhost:8000"}, 200), ({"host": "[::1]:8000"}, 200), ({"host": "LOCALHOST:8000"}, 200),
    ({"origin": "http://127.0.0.1:9000"}, 403)])
def test_only_own_page(api, headers, status):
    assert api.http.post("/api/compare", json={"mine": "a", "ref": "a"}, headers=headers).status_code == status


def test_deleted_task_leaves_nothing(api, db):
    tid = api.upload("t_gone", files(**{"bugs.json": BUGS}))
    aid = api.attempt(tid)
    api.write(aid, REF)
    api.check(aid)
    api.submit(aid)
    api.job(api("POST", f"/tasks/{tid}/drills")["job"])
    assert db.query(Schedule).filter_by(task_id=tid).count() == 1
    api("DELETE", f"/tasks/{tid}")
    for q in (db.query(Schedule).filter_by(task_id=tid), db.query(BrickEvent).filter_by(task_id=tid),
              db.query(Drill).filter_by(task_id=tid), db.query(CheckRun).filter_by(attempt_id=aid)):
        assert q.count() == 0


def test_backup_keeps_new_tables(api, task, db):
    aid = api.attempt(task)
    api.write(aid, REF)
    api.check(aid)
    api.submit(aid)
    did = api.job(api("POST", f"/tasks/{task}/drills")["job"])["drill"]
    data = api.http.get("/api/backup/export").content
    api("POST", f"/drills/{did}/giveup")
    r = api.http.post("/api/backup/import", files={"file": ("b.zip", data)})
    assert r.status_code == 200, r.text
    assert api("GET", f"/drills/{did}")["status"] == "active"
    assert len(api("GET", f"/attempts/{aid}/checks")) == 2


OLD = """
import json, os, sys
sys.path.insert(0, {old!r})
from backend.db import init_db, SessionLocal, Task, TaskVersion, Attempt, Schedule
from datetime import datetime, timedelta
from backend import taskfs, review
init_db()
files = json.loads(sys.stdin.read())
with SessionLocal() as db:
    t = Task(name="old_task", title="Старая", kind="algo")
    db.add(t); db.flush()
    v = TaskVersion(task_id=t.id, number=1, content_hash="x", files=json.dumps(files)); db.add(v); db.flush()
    now = datetime.now()
    for i, g in enumerate((3, 1, 4)):
        db.add(Attempt(task_id=t.id, version_id=v.id, status="submitted" if g > 1 else "abandoned", mode="scratch", files=json.dumps({{"solution.py": "x=%d" % i}}),
                       score=90, grade=g, grade_auto=g, total_ms=1000, started_at=now - timedelta(days=30 - i * 9), finished_at=now - timedelta(days=30 - i * 9)))
    db.flush(); db.refresh(t); review.replay(db, t)
    db.add(Schedule(task_id=777, mode="scratch", due_at=now))
    db.commit()
taskfs.materialize("old_task", files)
"""


def rows(path, table):
    with sqlite3.connect(path) as c:
        c.row_factory = sqlite3.Row
        return [dict(r) for r in c.execute(f"select * from {table} order by 1, 2")]


@pytest.mark.skipif(not (ROOT / ".git").exists(), reason="нужна история git")
def test_old_database_opens_without_loss(tmp_path):
    """База, созданная версией до «Расследования»: после обновления все прежние строки на месте, второй запуск ничего не меняет."""
    old, data = tmp_path / "old", tmp_path / "data"
    old.mkdir()
    tar = subprocess.run(["git", "archive", "e4570cb", "backend"], cwd=ROOT, capture_output=True)
    if tar.returncode:
        pytest.skip("старой версии нет в истории git")
    subprocess.run(["tar", "x", "-C", str(old)], input=tar.stdout, check=True)
    env = {**os.environ, "CODE_RECALL_DATA": str(data)}
    subprocess.run([sys.executable, "-c", OLD.format(old=str(old))], input=json.dumps(files()), text=True, env=env, cwd=old, check=True)
    base = data / "recall.db"
    tables = ("tasks", "task_versions", "attempts", "schedules")
    before = {t: rows(base, t) for t in tables}
    assert len(before["attempts"]) == 3 and len(before["schedules"]) == 2
    for _ in range(2):
        subprocess.run([sys.executable, "-c", "from backend.db import init_db; init_db()"], env=env, cwd=ROOT, check=True)
        for t in tables:
            now = rows(base, t)
            want = [r for r in before[t] if r.get("task_id") != 777]  # чужая строка расписания удалённой задачи уходит
            assert [{k: r[k] for k in w} for r, w in zip(now, want)] == want and len(now) == len(want), t
        assert rows(base, "check_runs") == [] and rows(base, "drills") == []


def test_recheck_always_answers(api, task):
    r = api.job(api("POST", f"/tasks/{task}/recheck")["job"])
    assert r["status"] == "ok" and r["bad"] == []
