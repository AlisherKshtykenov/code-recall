"""«По кускам»: закон на задаче про сумму, каждый обход пойман, снимок, удаление, журнал, миграция."""
import json
import os
import sqlite3
import subprocess
import sys

import pytest

from backend import taskfs, transfers
from backend.db import Schedule, Transfer

from conftest import REF, ROOT, files

CASE = ("from solution import total\n\n\ndef make(rng, n):\n    return ([rng.randint(-9, 9) for _ in range(n)],)\n\n\n"
        "def whole(xs):\n    return total(xs) / len(xs)\n")
GOOD = ("def init():\n    return (0, 0)\n\n\ndef update(state, xs):\n    return (state[0] + sum(xs), state[1] + len(xs))\n\n\n"
        "def merge(a, b):\n    return (a[0] + b[0], a[1] + b[1])\n\n\ndef result(state):\n    return state[0] / state[1]\n")
SPEC = {"title": "Среднее по кускам", "condition": "Среднее всех чисел.", "args": ["xs"], "limit": 2, "hints": ["первая", "вторая"],
        "why": "Сумма и количество.", "trap": "Порции разной длины.", "size": 2}
CHUNKS = {"chunks/chunks.json": json.dumps(SPEC, ensure_ascii=False), "chunks/case.py": CASE, "chunks/solution.py": GOOD}


@pytest.fixture
def task(api, request):
    name = request.node.name.split("[")[0].replace("test_", "x_")[:40]
    tid = api.upload(name, files(**CHUNKS))
    yield tid
    if api.http.get(f"/api/tasks/{tid}").status_code == 200:
        api("DELETE", f"/tasks/{tid}")


def start(api, tid):
    return api("POST", f"/tasks/{tid}/transfers")["transfer"]


def check(api, xid, code):
    api.write(xid, code, "transfers", "stream.py")
    r = api("POST", f"/transfers/{xid}/check")
    return r["verdict"] if "verdict" in r else api.job(r["job"])["verdict"]


def law(code, **spec):
    return transfers.run_law("t_law", {**SPEC, "tol": 1e-6, "case": CASE, "code": {"solution.py": REF}, **spec}, code, sys.executable)


def test_full_path(api, task, db):
    xid = start(api, task)
    x = api("GET", f"/transfers/{xid}")
    assert x["status"] == "active" and "debrief" not in x and "Сумма и количество" not in json.dumps(x, ensure_ascii=False)
    assert start(api, task) == xid  # начатое продолжается
    v = check(api, xid, AVERAGE)
    assert v["kind"] == "split" and api("GET", f"/transfers/{xid}")["last"] == v
    assert api("GET", f"/transfers/suggest?task_id={task}")["transfer"] == xid
    assert check(api, xid, GOOD)["ok"]
    x = api("GET", f"/transfers/{xid}")
    assert x["status"] == "solved" and x["checks"] == 2 and x["debrief"]["size"] == 2 and x["debrief"]["mine"] == GOOD
    assert x["debrief"]["sample"] == GOOD and x["debrief"]["why"] == SPEC["why"]
    row = next(r for r in api("GET", "/journal?filter=transfers") if r["id"] == xid)
    assert row["type"] == "transfer" and row["reason"] == "чисел в состоянии: 2, без подсказок"
    assert not api("GET", f"/transfers/suggest?task_id={task}")["available"]
    assert db.query(Schedule).filter_by(task_id=task).count() == 0  # расписание не тронуто
    assert api.http.put(f"/api/transfers/{xid}/file", json={"path": "stream.py", "content": "x"}).status_code == 400
    api("POST", f"/transfers/{xid}/hint", status=409)


AVERAGE = ("def init():\n    return (0, 0)\n\n\ndef update(s, xs):\n    return (s[0] + sum(xs) / len(xs), s[1] + 1) if xs else s\n\n\n"
           "def merge(a, b):\n    return (a[0] + b[0], a[1] + b[1])\n\n\ndef result(s):\n    return s[0] / s[1]\n")


def test_shortest_counterexample():
    """Среднее средних врёт с трёх чисел: порция из одного и порция из двух."""
    v = law(AVERAGE)
    assert v["kind"] == "split" and v["passed"] == ["whole"]
    c = v["case"]
    assert c["n"] == 3 and len(c["chunks"]) == 2 and c["whole"] != c["got"] and c["whole"] in v["text"]


@pytest.mark.parametrize("code, kind, text", [
    # глобальная переменная: машина между вызовами перезапускается
    ("SEEN = []\ndef init():\n    return 0\ndef update(s, xs):\n    SEEN.extend(xs)\n    return 0\ndef merge(a, b):\n    return 0\n"
     "def result(s):\n    return sum(SEEN) / len(SEEN)\n", "restart", "глобальной"),
    ("def init():\n    return []\ndef update(s, xs):\n    return s + xs\ndef merge(a, b):\n    return a + b\ndef result(s):\n    return sum(s) / len(s)\n",
     "memory", "растёт вместе с данными"),
    # по числу с каждой порции: мало на малых данных, но растёт
    ("def init():\n    return {}\ndef update(s, xs):\n    return {**s, len(s): None}\ndef merge(a, b):\n    return a\ndef result(s):\n    return 0\n",
     "whole", "На целом"),
    # все данные в одном целом: счётчик и число в системе счисления 32
    ("def init():\n    return 1\ndef update(s, xs):\n    for x in xs:\n        s = s * 32 + x + 9\n    return s\n"
     "def merge(a, b):\n    n = (b.bit_length() - 1) // 5\n    return a * 32 ** n + b - 32 ** n\n"
     "def result(s):\n    out = []\n    while s > 1:\n        out.append(s % 32 - 9)\n        s //= 32\n    return sum(out) / len(out)\n", "memory", "64 бит"),
    ("def init():\n    return ''\ndef update(s, xs):\n    return s + ''.join(chr(x + 99) for x in xs)\ndef merge(a, b):\n    return a + b\n"
     "def result(s):\n    return sum(ord(c) - 99 for c in s) / len(s)\n", "memory", "строка"),
    ("def init():\n    return {'': 0}\ndef update(s, xs):\n    return {next(iter(s)) + ''.join(chr(x + 99) for x in xs): 0}\n"
     "def merge(a, b):\n    return {next(iter(a)) + next(iter(b)): 0}\ndef result(s):\n    k = next(iter(s))\n    return sum(ord(c) - 99 for c in k) / len(k)\n",
     "memory", "Ключ словаря"),
    # данные в форме пустого массива
    ("import numpy as np\ndef init():\n    return np.zeros((0,))\ndef update(s, xs):\n    return np.zeros((*s.shape, *[x + 9 for x in xs]))\n"
     "def merge(a, b):\n    return a\ndef result(s):\n    d = s.shape[1:]\n    return (sum(d) - 9 * len(d)) / len(d)\n", "memory", "чисел"),
])
def test_tricks_are_caught(code, kind, text):
    v = law(code)
    assert not v["ok"] and v["kind"] == kind and text in v["text"], v


@pytest.mark.parametrize("old, new, kind", [
    ("(a[0] + b[0], a[1] + b[1])", "a", "merge"),
    ("(a[0] + b[0], a[1] + b[1])", "(a[0] + b[0], a[1] + b[1] + (b[1] == 0))", "empty"),
    ("(state[0] + sum(xs), state[1] + len(xs))", "(state[0] + sum(xs), state[1] + max(len(xs), 1))", "empty"),
    ("(state[0] + sum(xs), state[1] + len(xs))", "(sum(xs), len(xs))", "split"),
    ("state[0] / state[1]", "state[0]", "whole"),
])
def test_every_point(old, new, kind):
    v = law(GOOD.replace(old, new))
    assert v["kind"] == kind and v["case"]["chunks"], v


def test_errors_show_the_line():
    v = law(GOOD.replace("state[0] + sum(xs)", "state[0] + summ(xs)"))
    assert v["kind"] == "error" and "NameError" in v["text"] and v["line"] == 6 and "summ" in v["source"] and v["title"] == "Ошибка в update"
    v = law(GOOD.replace("return (state[0] + sum(xs)", "(state[0] + sum(xs)"))
    assert "None" in v["text"] and v["title"] == "Ошибка в update"
    v = law(GOOD.replace("sum(xs), state[1] + len(xs)", "sum(xs), state[1] + len(xs) + 0 * xs[0]"))
    assert v["kind"] == "error" and "IndexError" in v["text"] and [] in [json.loads(c[0]) for c in v["case"]["chunks"]]  # упало на пустой порции


def test_hang_is_explained():
    v = law(GOOD.replace("    return (a[0]", "    while True:\n        pass\n    return (a[0]"))
    assert v["kind"] == "slow" and "merge не ответила" in v["text"] and v["line"] in (10, 11)


def test_honest_variants_pass():
    float_mean = ("def init():\n    return [0, 0.0]\ndef update(s, xs):\n    for x in xs:\n        s[0] += 1\n        s[1] += (x - s[1]) / s[0]\n    return s\n"
                  "def merge(a, b):\n    n = a[0] + b[0]\n    return [n, a[1] + (b[1] - a[1]) * b[0] / n] if n else a\ndef result(s):\n    return s[1]\n")
    counter = ("from collections import Counter\ndef init():\n    return Counter()\ndef update(s, xs):\n    s.update(n=len(xs), s=sum(xs))\n    return s\n"
               "def merge(a, b):\n    a.update(b)\n    return a\ndef result(s):\n    return s['s'] / s['n']\n")
    none = "def init():\n    return None\n" + GOOD.split("\n\n\n", 1)[1].replace("    return (state[0]", "    state = state or (0, 0)\n    return (state[0]").replace(
        "    return (a[0]", "    if a is None or b is None:\n        return a or b\n    return (a[0]")
    for code in (GOOD, float_mean, counter, none):
        v = law(code)
        assert v["ok"] and v["size"] == 2, v


def test_broken_condition_is_not_my_fault(api):
    tid = api.upload("x_broken", files(**{**CHUNKS, "chunks/case.py": CASE.replace("total(xs) /", "nope(xs) /")}))
    xid = start(api, tid)
    v = check(api, xid, GOOD)
    assert v["kind"] == "broken" and "ни при чём" in v["text"]
    assert api("GET", f"/transfers/{xid}")["checks"] == 0
    api("DELETE", f"/tasks/{tid}")


@pytest.mark.parametrize("code, text", [
    ("def init(:\n", "Синтаксическая"), (GOOD.replace("def merge", "def marge"), "нет функции merge"), ("import os\n" + GOOD, "Модуль os здесь недоступен"),
    ("from solution import total\n" + GOOD, "недоступна"), (GOOD + "\nopen('x', 'w')\n", "убери open"), ("import math\nmath.seen = []\n" + GOOD, "math.seen"),
])
def test_refused_before_the_run(api, task, code, text):
    xid = start(api, task)
    v = check(api, xid, code)
    assert text in v["text"] and v["kind"] == "error" and api("GET", f"/transfers/{xid}")["checks"] == 0


def test_hints_giveup_and_again(api, task):
    xid = start(api, task)
    assert api("POST", f"/transfers/{xid}/hint")["hints"] == ["первая"]
    assert api("POST", f"/transfers/{xid}/hint")["hints"] == ["первая", "вторая"]
    api("POST", f"/transfers/{xid}/hint", status=409)
    x = api("POST", f"/transfers/{xid}/giveup")
    assert x["status"] == "gave_up" and x["debrief"]["trap"] == SPEC["trap"] and x["debrief"]["size"] is None
    assert api("GET", f"/transfers/suggest?task_id={task}")["available"]
    assert start(api, task) != xid


def test_new_version_does_not_break_started(api, task):
    """Условие и эталон сняты снимком: новая версия с другим эталоном и без chunks/ начатое не трогает."""
    xid = start(api, task)
    name = api("GET", f"/tasks/{task}")["name"]
    api.upload(name, files(ref=REF.replace("s = 0", "s = 100")))
    s = api("GET", f"/tasks/{task}/transfers")
    assert not s["available"] and s["active"] == xid
    assert api("GET", f"/transfers/{xid}")["condition"] == SPEC["condition"]
    assert check(api, xid, GOOD)["ok"]


def test_draft_and_reset(api, task):
    xid = start(api, task)
    api.write(xid, "# черновик\n", "transfers", "stream.py")
    api("GET", f"/transfers/{xid}")
    assert api("GET", f"/transfers/{xid}/file?path=stream.py")["content"] == "# черновик\n"
    assert "def merge" in api("POST", f"/transfers/{xid}/reset")["content"]
    r = api("POST", f"/transfers/{xid}/run", {"path": "stream.py"})
    assert api.job(r["job"])["status"] == "ok"


def test_folder_is_part_of_the_task(api, task):
    """chunks/ живёт в версии, на диске и в копии задачи."""
    t = api("GET", f"/tasks/{task}")
    assert set(CHUNKS) <= set(taskfs.snapshot(t["name"])) and not t["dirty"]
    copy = api("POST", f"/tasks/{task}/duplicate", {"title": "x копия"})["id"]
    assert api("GET", f"/tasks/{copy}/transfers")["available"]
    api("DELETE", f"/tasks/{copy}")


def test_task_without_condition(api):
    tid = api.upload("x_none", files())
    assert not api("GET", f"/tasks/{tid}/transfers")["available"]
    api("POST", f"/tasks/{tid}/transfers", status=400)
    api("DELETE", f"/tasks/{tid}")
    for bad in ("{", "[]", json.dumps({**SPEC, "limit": 0}), json.dumps({**SPEC, "args": "xs"}), json.dumps({**SPEC, "why": ""})):
        assert transfers.condition("x_y", files(**{**CHUNKS, "chunks/chunks.json": bad})) is None


def test_delete_task_removes_transfers(api, task, db):
    xid = start(api, task)
    api("DELETE", f"/tasks/{task}")
    assert db.get(Transfer, xid) is None
    api("GET", f"/transfers/{xid}", status=404)


def test_suggestion_only_after_a_clean_submit(api, task, db):
    db.query(Transfer).delete()
    db.commit()
    assert (api("GET", "/transfers/suggestion")["suggestion"] or {}).get("task_id") != task
    aid = api.attempt(task)
    api.write(aid, REF)
    api.submit(aid)
    s = api("GET", "/transfers/suggestion")["suggestion"]
    assert s["task_id"] == task and s["transfer"] is None and s["title"] == SPEC["title"]
    xid = start(api, task)
    assert api("GET", "/transfers/suggestion")["suggestion"]["transfer"] == xid
    api("POST", f"/transfers/{xid}/giveup")
    assert api("GET", "/transfers/suggestion")["suggestion"] is None  # одного в день достаточно


def test_old_base_gets_the_table_and_a_copy(tmp_path):
    """База прежней версии: перед новой таблицей копия, старые строки на месте."""
    env = {**os.environ, "CODE_RECALL_DATA": str(tmp_path)}
    prepare = "from backend.db import *; init_db(); s = SessionLocal(); s.add(Task(name='old', title='old')); s.commit()"
    subprocess.run([sys.executable, "-c", prepare], cwd=ROOT, env=env, check=True)
    con = sqlite3.connect(tmp_path / "recall.db")
    con.execute("DROP TABLE transfers")
    con.commit()
    con.close()
    subprocess.run([sys.executable, "-c", "from backend.db import init_db; init_db(); init_db()"], cwd=ROOT, env=env, check=True)
    con = sqlite3.connect(tmp_path / "recall.db")
    assert con.execute("SELECT COUNT(*) FROM transfers").fetchone()[0] == 0 and con.execute("SELECT name FROM tasks").fetchall() == [("old",)]
    con.close()
    assert len(list((tmp_path / "backups" / "manual").glob("before-transfers-*.db"))) == 1


def test_orphans_of_an_older_version_are_dropped(api, db):
    """Прежняя версия программы новых таблиц не знает: удалит задачу, а её строки оставит. Журнал не должен на них падать."""
    from backend.db import Drill, Transfer, drop_orphans
    db.add_all([Transfer(task_id=10**6, version_id=1), Drill(task_id=10**6, version_id=1, bug_id="x")])
    db.commit()
    drop_orphans()
    assert not db.query(Transfer).filter_by(task_id=10**6).count() and not db.query(Drill).filter_by(task_id=10**6).count()
    api("GET", "/journal")


def test_hollow_submit_never_claims_whole_task_was_solved(api, db):
    db.query(Transfer).delete()
    db.commit()
    tests = "from solution import total\n\ndef test_exists():\n    assert callable(total)\n"
    tid = api.upload("x_hollow", files(tests=tests, **CHUNKS))
    try:
        aid = api.attempt(tid)
        api.write(aid, "def total(xs):\n    pass\n")
        a = api.submit(aid)
        assert a["grade"] is None and a["summary"]["kind"] == "vacuous"
        assert not api("GET", f"/tasks/{tid}/transfers")["solved_before"]
        assert (api("GET", "/transfers/suggestion")["suggestion"] or {}).get("task_id") != tid
        assert db.query(Schedule).filter_by(task_id=tid).count() == 0
        assert a["outcome"] == "vacuous"
        line = next(r for r in api("GET", f"/journal?task_id={tid}") if r["id"] == aid and r["type"] == "attempt")
        assert line["status"] == "vacuous" and "пустая функция" in line["reason"]
        assert api("GET", f"/tasks/{tid}/transfers")["available"]  # ручной запуск разрешён
        api.upload("x_hollow", files(**CHUNKS))
        aid = api.attempt(tid)
        api.write(aid, "def total(xs):\n    return sum(xs)\n")
        assert api.submit(aid)["summary"]["kind"] == "solved"
        assert api("GET", f"/tasks/{tid}/transfers")["solved_before"]
        assert api("GET", "/transfers/suggestion")["suggestion"]["task_id"] == tid
    finally:
        api("DELETE", f"/tasks/{tid}")
