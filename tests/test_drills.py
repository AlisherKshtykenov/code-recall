"""Расследование: улика, починка, подсказки, предложение на «Сегодня»."""
import json

import pytest

from backend import bugs, drills
from backend.db import Attempt, Drill, Schedule, Task

from conftest import BUGS, REF, files

GOOD_CLUE = "from solution import total\n\n\ndef test_clue():\n    assert total([5, 1]) == 6\n"


def start(api, tid):
    r = api("POST", f"/tasks/{tid}/drills")
    if "job" in r:
        r = api.job(r["job"])
        assert r["status"] == "ok", r
    return r["drill"]


def clue(api, did, code):
    api.write(did, code, "drills", "clue.py")
    r = api("POST", f"/drills/{did}/clue")
    return r["verdict"] if "verdict" in r else api.job(r["job"])["verdict"]


def fix(api, did, code):
    api.write(did, code, "drills")
    r = api("POST", f"/drills/{did}/fix")
    return r["verdict"] if "verdict" in r else api.job(r["job"])["verdict"]


def test_full_path(api, task):
    did = start(api, task)
    d = api("GET", f"/drills/{did}")
    text = json.dumps(d, ensure_ascii=False)
    assert d["status"] == "active" and "debrief" not in d
    assert "Считать надо" not in text and "Срез теряет" not in text and "test_two" not in text  # ответов до разбора нет
    assert start(api, task) == did  # начатое продолжается, второе не создаётся
    assert clue(api, did, GOOD_CLUE)["verdict"] == "caught"
    assert fix(api, did, REF)["ok"]
    d = api("GET", f"/drills/{did}")
    assert d["status"] == "fixed" and d["clue_ok"] and d["debrief"]["now"] == "for x in xs[1:]:"
    assert d["debrief"]["was"] == "for x in xs:" and d["debrief"]["clue"] == GOOD_CLUE and d["debrief"]["same_fix"]
    api("POST", f"/drills/{did}/hint", status=409)
    assert api.http.put(f"/api/drills/{did}/file", json={"path": "solution.py", "content": "x"}).status_code >= 400
    row = next(x for x in api("GET", "/journal?filter=drills") if x["id"] == did)
    assert row["reason"] == "улика найдена, без подсказок"


@pytest.mark.parametrize("body, verdict", [
    ("assert total([]) == 0", "miss"),
    ("assert total([5, 1]) == 7", "wrong"),
    ("assert total([5, 1]) == zzz", "error"),
    ("assert ...", "error"),
    ("total([5])", "error"),
    ("assert open('solution.py')", "error"),
    ("import random\n    assert total([random.randrange(2), 1]) == total([1]) + 1 or random.random() < 2 and total([0, 1]) == 1", "miss"),
])
def test_clue_verdicts(api, task, body, verdict):
    did = start(api, task)
    v = clue(api, did, f"from solution import total\n\n\ndef test_clue():\n    {body}\n")
    assert not v["ok"] and v["verdict"] == verdict, v
    assert not api("GET", f"/drills/{did}")["clue_ok"]


HEAD = "import pytest\nfrom solution import total\n\n\n"
OK, CATCH, WRONG = ("def test_a():\n    assert total([]) == 0\n\n\n", "def test_b():\n    assert total([5, 1]) == 6\n\n\n",
                    "def test_c():\n    assert total([5, 1]) == 9\n\n\n")


@pytest.mark.parametrize("code, verdict", [
    (OK + CATCH, "caught"),  # один тест на дефект не смотрит — второго достаточно
    (WRONG + CATCH, "wrong"),
    ("@pytest.mark.parametrize('n', [0, 5])\ndef test_p(n):\n    assert total([n, 1]) == n + 1\n", "caught"),
    ("def test_r():\n    with pytest.raises(TypeError):\n        total([5, 1])\n", "wrong"),
])
def test_clue_with_several_tests(api, task, code, verdict):
    v = clue(api, start(api, task), HEAD + code)
    assert v["verdict"] == verdict, v


@pytest.mark.parametrize("code", [
    "def test_x():\n    pytest.fail(str(total([1000, 234])))\n    assert total([]) == 0\n",
    "def test_x():\n    raise ValueError(total([1000, 234]))\n    assert total([]) == 0\n",
    "raise ValueError(total([1000, 234]))\n\ndef test_x():\n    assert total([]) == 0\n",
])
def test_clue_error_hides_values(api, task, code):
    v = clue(api, start(api, task), HEAD + code)
    assert v["verdict"] == "error" and "1234" not in v["text"], v


@pytest.mark.parametrize("body", [
    "import dis\n    assert dis", "import linecache\n    assert linecache", "assert total.__code__.co_consts == ()", "assert total.__globals__",
    "import tempfile\n    assert tempfile", "import numpy as np\n    np.save('/tmp/x', 1)\n    assert total([]) == 0", "assert getattr(total, 'x')",
])
def test_clue_must_test_behaviour(body):
    assert "поведение" in drills.clue_problem(f"from solution import total\n\ndef test_a():\n    {body}\n", ["total"], [])


def test_clue_needs_the_code_and_no_request():
    assert "не импортирует" in drills.clue_problem("def test_a():\n    assert 1 + 1 == 2\n", ["total"], [])
    assert drills.clue_problem("from solution import total\n\ndef test_a(request):\n    assert request.path\n", ["total"], [])


def test_clue_does_not_leak_expected_value(api, task):
    did = start(api, task)
    v = clue(api, did, "from solution import total\n\n\ndef test_clue():\n    assert total([1000, 234]) == 1\n")
    assert v["verdict"] == "wrong" and "1234" not in v["text"]


def test_unstable_clue(api, task):
    did = start(api, task)
    v = clue(api, did, "import random\nfrom solution import total\n\n\ndef test_clue():\n    a = random.choice([0, 1])\n    assert total([a, 1]) == a + 1\n")
    assert v["verdict"] == "unstable", v


def test_fix_verdicts(api, task):
    did = start(api, task)
    assert drills_fix_same(api, did)["verdict"] == "same"
    assert fix(api, did, "def total(xs):\n    return 0\n")["verdict"] == "still"
    assert fix(api, did, "def total(xs:\n")["verdict"] == "crash"
    assert api("GET", f"/drills/{did}")["fix_tries"] == 2


def drills_fix_same(api, did):
    return api("POST", f"/drills/{did}/fix")["verdict"]


def test_hints_go_one_by_one_and_giveup_opens_debrief(api, task):
    did = start(api, task)
    texts = [api("POST", f"/drills/{did}/hint")["hints"][-1]["text"] for _ in range(4)]
    assert texts[0] == "Считать надо все элементы." and texts[1] == "Список не из нулей."
    assert "test_two" in texts[2] and "строка 3" in texts[3]
    api("POST", f"/drills/{did}/hint", status=409)
    d = api("POST", f"/drills/{did}/giveup")
    assert d["status"] == "gave_up" and d["debrief"]["why"] == "Срез теряет первый."


def test_draft_survives_reopening(api, task):
    did = start(api, task)
    api.write(did, "# черновик\n", "drills", "clue.py")
    api("GET", f"/drills/{did}")
    assert api("GET", f"/drills/{did}/file?path=clue.py")["content"] == "# черновик\n"


def test_schedule_is_untouched(api, task, db):
    did = start(api, task)
    fix(api, did, REF)
    assert db.query(Schedule).filter_by(task_id=task).count() == 0


def test_today_suggests_only_learned_and_once_a_day(api, task, db):
    assert (api("GET", "/today")["drill"] or {}).get("task_id") != task  # ни разу не решал
    aid = api.attempt(task)
    api.write(aid, REF)
    assert api.submit(aid)["grade"] >= 3
    db.query(Drill).delete()
    db.commit()
    s = api("GET", "/today")["drill"]
    assert s["task_id"] == task and s["drill"] is None
    did = start(api, task)
    assert api("GET", "/today")["drill"]["drill"] == did
    api("POST", f"/drills/{did}/giveup")
    assert api("GET", "/today")["drill"] is None


def test_task_without_catalog(api):
    tid = api.upload("t_nobugs", files())
    assert api("GET", f"/tasks/{tid}/drills")["total"] == 0
    api("POST", f"/tasks/{tid}/drills", status=400)
    api("DELETE", f"/tasks/{tid}")


def test_uncaught_or_broken_catalog(api):
    """Дефект, который тесты задачи не ловят, человеку не показывается; кривой файл ничего не роняет."""
    tid = api.upload("t_uncaught", files(tests="def test_ok():\n    assert True\n", **{"bugs.json": BUGS}))
    r = api.job(api("POST", f"/tasks/{tid}/drills")["job"])
    assert r["status"] == "error" and "drill" not in r
    api("DELETE", f"/tasks/{tid}")
    for bad in ("{", "[]", '{"bugs": 1}', '{"bugs": [1, {"id": "x"}]}', BUGS.replace('"in xs:"', '"нет такого"')):
        assert drills_catalog(bad) == []


def drills_catalog(text):
    return [b for b in bugs.catalog("t_x", {"bugs.json": text}) if bugs.plant({"solution.py": REF}, b, "solution.py")]


def test_not_found(api):
    api("GET", "/drills/999999", status=404)
    api("POST", "/tasks/999999/drills", status=404)


def test_library_comparison_is_refused():
    code = "import torch\nfrom solution import relu\n\ndef test_a():\n    x = torch.ones(3)\n    assert torch.equal(relu(x), {})\n"
    assert "сверять" in drills.clue_problem(code.format("torch.nn.functional.relu(x)"), ["relu"], ["torch.nn.functional"])
    assert "сверять" in drills.clue_problem(code.format("torch.relu(x)"), ["relu"], [])
    assert drills.clue_problem(code.format("torch.zeros(3)"), ["relu"], ["torch.nn.functional"]) == ""


def test_clean_hides_comments_keeps_contract():
    out = bugs.clean('"""модуль"""\n# пояснение\ndef f(x):\n    """контракт"""\n    return "#1"  # подсказка\n')
    assert out == 'def f(x):\n    """контракт"""\n    return "#1"\n'
