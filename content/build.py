"""Сборка контента задач (content/tasks/*, content/slots/*).

python content/build.py prepare           — в каждую задачу: общий тест-запрет tests/test_rules.py
                                            и раздел README «Где используется на карте» (из combinations.csv)
python content/build.py run recall f1     — прогнать тесты на эталоне локально, как это делает приложение:
                                            зависимости -> bricks/<имя>.py, слот -> slots/<слот>.py, контрактные тесты
python content/build.py run all
python content/build.py bugs [имя …]      — проверить каталог дефектов (bugs.json): верный код без комментариев
                                            проходит тесты, каждый дефект ложится на эталон и пойман
                                            тестами задачи, а пример улики (clue) его доказывает
python content/build.py chunks [имя …]    — проверить условия «По кускам» (chunks/): пример проходит закон и помнит
                                            столько чисел, сколько заявлено; наивное решение и «запомнить всё» пойманы"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT.parent))
from backend import bugs, skillmap  # noqa: E402

TASKS, SLOTS = ROOT / "tasks", ROOT / "slots"
START, END = "<!-- map:start -->", "<!-- map:end -->"


def meta(task: Path) -> dict:
    return json.loads((task / "task.json").read_text(encoding="utf-8"))


def map_section(name: str, parsed: dict) -> str:
    b = parsed["bricks"].get(name)
    titles = {r["key"]: r["title"] for r in parsed["rows"]}
    notes = meta(TASKS / name).get("map_notes", {})
    if not b:  # блок не из CSV (conv_block, train_one_epoch…): строки — те, где он нужен по цепочке
        return "".join(f"- [{titles.get(k, k)}](#/map) — {v}\n" for k, v in notes.items()) or "- на карте пока нет\n"
    return "".join(f"- [{titles[k]}](#/map/{name})" + (f" — {notes[k]}" if k in notes else "") + "\n" for k in b["rows"])


def prepare():
    parsed = skillmap.parse_csv((ROOT.parent / "combinations.csv").read_text(encoding="utf-8"))
    for task in sorted(p for p in TASKS.iterdir() if (p / "task.json").exists()):
        (task / "tests").mkdir(exist_ok=True)
        (task / "tests" / "test_rules.py").unlink(missing_ok=True)  # старое место проверки «С нуля»
        for mode, rules in (("scratch", "test_rules.py"), ("library", "test_library_rules.py")):
            if mode in modes(task):  # проверки режима — только если у задачи есть этот режим
                (task / "tests" / mode).mkdir(exist_ok=True)
                shutil.copy(ROOT / "common" / rules, task / "tests" / mode / rules)
            else:
                shutil.rmtree(task / "tests" / mode, ignore_errors=True)
        shutil.copy(ROOT / "common" / "likelib.py", task / "tests" / "likelib.py")
        if meta(task).get("implements") == "optimizer":
            shutil.copy(ROOT / "common" / "optimlib.py", task / "tests" / "optimlib.py")
        readme = task / "description.md"
        text = readme.read_text(encoding="utf-8")
        if START in text:
            head, rest = text.split(START, 1)
            tail = rest.split(END, 1)[1]
            readme.write_text(f"{head}{START}\n{map_section(task.name, parsed)}{END}{tail}", encoding="utf-8")
        print("prepared", task.name)


def modes(task: Path) -> list:
    """Режимы задачи: library и/или scratch — по папкам reference/<режим>/ (плоский reference/ — scratch)."""
    found = [m for m in ("library", "scratch") if (task / "reference" / m).is_dir()]
    return found or (["scratch"] if list((task / "reference").glob("*.py")) else [])


def ref_dir(task: Path, mode: str | None = None) -> Path:
    mode = mode or ("scratch" if "scratch" in modes(task) else modes(task)[0])
    return task / "reference" / mode if (task / "reference" / mode).is_dir() else task / "reference"


def main_of(task: Path) -> str:
    return meta(task).get("main", "solution.py")


def assemble(task: Path, out: Path, mode: str):
    """Код задачи режима mode в корень + зависимости этого режима (эталоны — с нуля, если есть) в bricks/ + slots/."""
    for f in ref_dir(task, mode).glob("*.py"):
        shutil.copy(f, out / f.name)
    add_deps(task, out, set(), mode)


def add_deps(task: Path, out: Path, seen: set, mode: str):
    for d in meta(task).get("deps", []):
        if isinstance(d.get("modes"), list) and mode not in d["modes"]:
            continue  # зависимость нужна только другому режиму
        dep = TASKS / d["task"] if d.get("task") else default_impl(d["slot"])
        mod = d["name"] if d.get("task") else dep.name
        (out / "bricks").mkdir(exist_ok=True)
        dep_mode = "scratch" if "scratch" in modes(dep) else modes(dep)[0]  # скрытый эталон — с нуля, как в приложении
        shutil.copy(ref_dir(dep, dep_mode) / main_of(dep), out / "bricks" / f"{mod}.py")
        if d.get("slot"):
            slot_shim(out, d["slot"], f"bricks.{mod}")
        if dep.name not in seen:
            seen.add(dep.name)
            add_deps(dep, out, seen, dep_mode)


def slot_meta(slot: str) -> dict:
    return json.loads((SLOTS / f"slot_{slot}" / "slot.json").read_text(encoding="utf-8"))


def default_impl(slot: str) -> Path:
    want = slot_meta(slot).get("default")
    if want and (TASKS / want).exists():
        return TASKS / want
    return next(p for p in sorted(TASKS.iterdir()) if (p / "task.json").exists() and meta(p).get("implements") == slot)


def slot_shim(out: Path, slot: str, module: str):
    (out / "slots").mkdir(exist_ok=True)
    sym = slot_meta(slot).get("symbol", slot)
    (out / "slots" / f"{slot}.py").write_text(f"from {module} import *  # noqa\nfrom {module} import {sym}  # noqa\n", encoding="utf-8")


def copy_tests(task: Path, out: Path, mode: str):
    """Общие тесты + тесты режима, плоско как tests/test_<режим>__<имя> (так же раскладывает приложение)."""
    (out / "tests").mkdir()
    for f in (task / "tests").iterdir():
        if f.is_file():
            shutil.copy(f, out / "tests" / f.name)
    for f in (task / "tests" / mode).glob("*") if (task / "tests" / mode).is_dir() else []:
        name = f"test_{mode}__{f.name[5:]}" if f.name.startswith("test_") else f.name
        shutil.copy(f, out / "tests" / name)


def run(name: str, mode: str | None = None) -> bool:
    task = TASKS / name
    if mode is None:
        return all([run(name, m) for m in modes(task)])
    r = pytest_on(task, mode)
    last = (r.stdout.strip().splitlines() or ["?"])[-1]
    print(f"{name:24} {mode:8} {last}")
    if r.returncode:
        print("\n".join([line for line in r.stdout.splitlines() if line.startswith(("FAILED", "ERROR", "E "))][:40]))
    return r.returncode == 0


def pytest_on(task: Path, mode: str, code: dict | None = None):
    """Тесты задачи в отдельной папке; code — чем заменить файлы эталона."""
    out = workdir(task, mode, code)
    r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "tests"], cwd=out, capture_output=True, text=True)
    shutil.rmtree(out, ignore_errors=True)
    return r


def workdir(task: Path, mode: str, code: dict | None = None) -> Path:
    name = task.name
    out = Path(tempfile.mkdtemp(prefix=f"content-{name}-"))
    assemble(task, out, mode)
    for f, text in (code or {}).items():
        (out / f).write_text(text, encoding="utf-8")
    copy_tests(task, out, mode)
    shutil.copy(task / "task.json", out / "task.json")
    shutil.copy(ROOT.parent / "backend" / "runtime" / "conftest_recall.py", out / "conftest.py")
    if (task / "data").exists():
        shutil.copytree(task / "data", out / "data")
    impl = meta(task).get("implements")
    if impl:
        slot_shim(out, impl, main_of(task)[:-3])
        for t in (SLOTS / f"slot_{impl}" / "tests").glob("test_*.py"):
            shutil.copy(t, out / "tests" / f"test_contract_{impl}_{t.name[5:]}")
    return out


def clue_verdict(task: Path, mode: str, planted: tuple, clue: str) -> dict:
    """Пример улики из каталога проходит тот же суд, что и улика человека."""
    os.environ["CODE_RECALL_DATA"] = tempfile.mkdtemp(prefix="content-data-")  # backend.db не должен тронуть data/
    from backend import drills, runner
    main = main_of(task)
    bad = drills.clue_problem(clue, bugs.public_names(planted[0][main]), meta(task).get("forbidden_modules") or [])
    if bad:
        return {"ok": False, "text": bad}
    res = []
    for code in planted:
        out = workdir(task, mode, code)
        shutil.rmtree(out / "tests")
        (out / "tests").mkdir()
        (out / "tests" / "test_clue.py").write_text(clue, encoding="utf-8")
        (out / "tests" / "conftest.py").write_text(drills.SEEDS, encoding="utf-8")
        res.append(runner.run_pytest(sys.executable, out, 120))
        shutil.rmtree(out, ignore_errors=True)
    return drills.judge(*res)


def check_bugs(name: str) -> bool:
    task = TASKS / name if (TASKS / name).exists() else ROOT.parent / "examples" / name
    ok = True
    for bug in bugs.catalog(name, {"bugs.json": (task / "bugs.json").read_text(encoding="utf-8")}):
        mode = bug.get("mode") or "scratch"
        code = {f.name: f.read_text(encoding="utf-8") for f in ref_dir(task, mode).glob("*.py")}
        planted = bugs.plant(code, bug, main_of(task))
        if planted is None:
            ok = False
            print(f"{name:24} {bug['id']:16} НЕ ЛОЖИТСЯ на эталон")
            continue
        good, bad = (pytest_on(task, mode, c) for c in planted)
        caught = [line for line in bad.stdout.splitlines() if line.startswith("FAILED") and "__" not in line.split("::")[0]]
        fine = good.returncode == 0 and bool(caught)
        v = clue_verdict(task, mode, planted, bug["clue"]) if bug.get("clue") else {"ok": False, "text": "нет примера улики"}
        ok &= fine and v["ok"]
        print(f"{name:24} {bug['id']:16} {'пойман, упало ' + str(len(caught)) if fine else 'НЕ ПОЙМАН' if good.returncode == 0 else 'ВЕРНЫЙ КОД НЕ ПРОШЁЛ'} · улика {'верна' if v['ok'] else 'НЕ ГОДИТСЯ: ' + v['text']}", flush=True)
    return ok


HOARDER = '''"""Запомнить всё: ответ верный всегда, поймать его может только лимит памяти."""
import sys

import numpy as np

sys.path.insert(0, ".ref")
from case import whole  # noqa: E402


def init():
    return []


def update(state, *chunk):
    return state + [list(chunk)] if len(chunk[0]) else state


def merge(a, b):
    return a + b


def result(state):
    return whole(*(np.concatenate(parts) for parts in zip(*state)))
'''


def check_chunks(name: str) -> bool:
    """Условие задачи: закон принимает пример и ловит наивное решение и накопителя."""
    from backend import transfers
    task = TASKS / name if (TASKS / name).exists() else ROOT.parent / "examples" / name
    files = {p.relative_to(task).as_posix(): p.read_text(encoding="utf-8") for p in task.rglob("*") if p.suffix in (".py", ".json", ".md")}
    spec = transfers.condition(name, files)
    if spec is None:
        print(f"{name:20} УСЛОВИЕ НЕ ЧИТАЕТСЯ: проверь поля chunks.json, case.py и solution.py")
        return False
    code = Path(tempfile.mkdtemp(prefix=f"content-{name}-"))
    assemble(task, code, "scratch")
    spec["code"] = {p.relative_to(code).as_posix(): p.read_text(encoding="utf-8") for p in code.rglob("*.py")}
    shutil.rmtree(code)

    def law(stream: str) -> dict:
        d = Path(tempfile.mkdtemp(prefix=f"content-{name}-"))
        for part in transfers.law_files(spec, stream):
            for rel, text in part.items():
                (d / rel).parent.mkdir(parents=True, exist_ok=True)
                (d / rel).write_text(text, encoding="utf-8")
        v = transfers.verdict_in(d, sys.executable)
        shutil.rmtree(d, ignore_errors=True)
        return v
    good, naive, hoard = law(spec["solution"]), law(spec["naive"]), law(HOARDER)
    bad = [text for ok, text in (
        (not transfers.code_problem(spec["solution"]) and not transfers.code_problem(spec["starter"]), "пример или заготовка не проходят разбор кода"),
        (good["ok"], f"пример не прошёл: {good['title']}. {good['text']}"),
        (good.get("size") == spec["size"], f"пример помнит {good.get('size')}, а в chunks.json {spec['size']}"),
        (naive["kind"] in ("whole", "split", "merge", "empty"), f"наивное решение не поймано по ответу: {naive['title']}. {naive['text']}"),
        (hoard["kind"] == "memory", f"«запомнить всё» не поймано: {hoard['title']}. {hoard['text']}")) if not ok]
    print(f"{name:20} " + ("; ".join(bad) if bad else f"пример проходит, помнит {good['size']} из {spec['limit']} · наивное: {naive['title'].lower()}, "
                           f"{naive['text']} · накопитель пойман"), flush=True)
    return not bad


if __name__ == "__main__":
    cmd, *names = sys.argv[1:] or ["prepare"]
    if cmd == "prepare":
        prepare()
    elif cmd == "run":
        names = [p.name for p in sorted(TASKS.iterdir()) if (p / "task.json").exists()] if names in ([], ["all"]) else names
        ok = [run(*n.split(":")) for n in names]  # recall или recall:library
        sys.exit(0 if all(ok) else 1)
    elif cmd == "bugs":
        found = sorted(p.parent.name for base in (TASKS, ROOT.parent / "examples") for p in base.glob("*/bugs.json"))
        sys.exit(0 if all([check_bugs(n) for n in names or found]) else 1)
    elif cmd == "chunks":
        found = sorted(p.parent.parent.name for base in (TASKS, ROOT.parent / "examples") for p in base.glob("*/chunks/chunks.json"))
        sys.exit(0 if all([check_chunks(n) for n in names or found]) else 1)
