"""Тесты самого приложения: python -m pytest tests

Папка данных — временная, своя на каждый запуск: база пользователя не участвует. Задачи маленькие и без torch,
поэтому весь набор проходит меньше чем за минуту."""
import os
import tempfile
import time
from pathlib import Path

import pytest

DATA = Path(tempfile.mkdtemp(prefix="code-recall-tests-"))
os.environ["CODE_RECALL_DATA"] = str(DATA)  # до импорта backend: путь к базе читается при импорте

from fastapi.testclient import TestClient  # noqa: E402

from backend import runner  # noqa: E402
from backend.db import SessionLocal, init_db  # noqa: E402
from backend.main import app  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
REF = "def total(xs):\n    s = 0\n    for x in xs:\n        s += x\n    return s\n"
TESTS = ("from solution import total\n\n\ndef test_empty():\n    assert total([]) == 0\n\n\n"
         "def test_two():\n    assert total([1, 2]) == 3\n\n\ndef test_negative():\n    assert total([-1, -2]) == -3\n")
BUGS = ('{"bugs": [{"id": "first", "symptom": "Сумма иногда меньше.", "principle": "Считать надо все элементы.", '
        '"inputs": "Список не из нулей.", "why": "Срез теряет первый.", "edits": [{"find": "in xs:", "replace": "in xs[1:]:"}]}]}')


def files(ref=REF, tests=TESTS, **extra) -> dict:
    return {"description.md": "# Сумма\n\n## Условие\n\nСложи числа.\n\n## Как применять\n\nсекрет\n", "reference/solution.py": ref,
            "starter/solution.py": "def total(xs):\n    ...\n", "tests/test_solution.py": tests, **extra}


@pytest.fixture(scope="session", autouse=True)
def _db():
    init_db()
    yield
    runner.stop_all()


class Api:
    """Клиент приложения без фоновых потоков: ответы JSON, ошибки — исключением."""

    def __init__(self):
        self.http = TestClient(app, base_url="http://127.0.0.1:8000")

    def __call__(self, method, url, body=None, status=200):
        r = self.http.request(method, "/api" + url, json=body)
        assert r.status_code == status, (r.status_code, r.text[:500])
        return r.json()

    def job(self, id_, limit=60):
        end = time.time() + limit
        while time.time() < end:
            j = self("GET", f"/jobs/{id_}")
            if j["state"] == "done":
                return j["result"]
            time.sleep(0.05)
        raise AssertionError("задание не закончилось")

    def upload(self, name, content: dict):
        parts = [("files", (p.rsplit("/", 1)[-1], text.encode())) for p, text in content.items()]
        r = self.http.post("/api/tasks/upload", files=parts, data={"paths": [f"{name}/{p}" for p in content]})
        assert r.status_code == 200, r.text
        return next(t["id"] for t in self("GET", "/tasks") if t["name"] == name)

    def attempt(self, tid):
        return self("POST", f"/tasks/{tid}/attempts", {"mode": "scratch"})["id"]

    def write(self, aid, code, kind="attempts", path="solution.py"):
        return self("PUT", f"/{kind}/{aid}/file", {"path": path, "content": code})

    def check(self, aid):
        return self.job(self("POST", f"/attempts/{aid}/check")["job"])

    def submit(self, aid, ms=1000):
        self.job(self("POST", f"/attempts/{aid}/submit", {"total_ms": ms})["job"])
        return self("GET", f"/attempts/{aid}")


@pytest.fixture
def api():
    return Api()


@pytest.fixture
def task(api, request):
    """Своя задача на каждый тест, имя — по тесту."""
    name = request.node.name.split("[")[0].replace("test_", "t_")[:40]
    tid = api.upload(name, files(**{"bugs.json": BUGS}))
    yield tid
    if api.http.get(f"/api/tasks/{tid}").status_code == 200:
        api("DELETE", f"/tasks/{tid}")


@pytest.fixture
def db():
    with SessionLocal() as s:
        yield s
