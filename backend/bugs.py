"""Каталог дефектов для «Расследования»: bugs.json в папке задачи.

{"bugs": [{"id": "scale", "mode": "scratch",
           "edits": [{"find": "1.0 / (1.0 - p)", "replace": "1.0 - p"}],   — правка верного кода; find встречается ровно один раз
           "symptom": "что заметил бы человек",                            — видно сразу
           "principle": "какой принцип нарушен",                           — подсказка 1
           "inputs": "на каких входах искать",                             — подсказка 2
           "why": "почему это важно",                                      — разбор после
           "clue": "from solution import …"}]}                             — пример улики для разбора (необязательно)

Свой bugs.json можно положить в любую задачу. Для задач из content/ и examples/, загруженных раньше, чем каталог
появился, файл читается прямо из репозитория: перезагружать задачи не нужно."""
import ast
import io
import tokenize
from pathlib import Path

from . import taskfs

REPO = Path(__file__).resolve().parent.parent
FIELDS = ("id", "symptom", "principle", "inputs", "why")


def catalog(name: str, files: dict) -> list[dict]:
    """Дефекты задачи с заполненными полями; кривые записи пропускаются."""
    text = files.get("bugs.json")
    if text is None:
        for base in ("content/tasks", "examples"):
            p = REPO / base / name / "bugs.json"
            if taskfs.slug(name) == name and p.is_file():
                text = p.read_text(encoding="utf-8")
                break
    rows = taskfs.json_dict(text).get("bugs")
    return [b for b in rows if isinstance(b, dict) and all(isinstance(b.get(f), str) and b[f].strip() for f in FIELDS)
            and isinstance(b.get("edits"), list) and b["edits"]] if isinstance(rows, list) else []


def clean(code: str) -> str:
    """Код без комментариев и описания модуля: пояснение рядом с испорченной строкой сразу выдало бы дефект.
    Описания функций остаются — это контракт, с ним и надо сверять поведение."""
    lines = code.splitlines(True)
    try:
        comments = [t for t in tokenize.generate_tokens(io.StringIO(code).readline) if t.type == tokenize.COMMENT]
        tree = ast.parse(code)
    except (tokenize.TokenError, SyntaxError):
        return code
    gone = set()
    for t in comments:
        row, col = t.start
        left = lines[row - 1][:col].rstrip()
        lines[row - 1] = left + "\n"
        if not left:
            gone.add(row - 1)
    if ast.get_docstring(tree) is not None:
        gone.update(range(tree.body[0].lineno - 1, tree.body[0].end_lineno))
    return "".join(x for i, x in enumerate(lines) if i not in gone).lstrip("\n")


def plant(code: dict, bug: dict, main: str) -> tuple[dict, dict] | None:
    """(верный код, код с дефектом), оба без комментариев. None — дефект не подходит к этой версии эталона."""
    file = bug.get("file") or main
    text = code.get(file)
    if text is None:
        return None
    for e in bug["edits"]:
        find, replace = (e.get("find"), e.get("replace")) if isinstance(e, dict) else (None, None)
        if not find or not isinstance(replace, str) or text.count(find) != 1:
            return None
        text = text.replace(find, replace)
    correct = {f: clean(c) for f, c in code.items()}
    broken = {**correct, file: clean(text)}
    try:
        if ast.dump(ast.parse(broken[file])) == ast.dump(ast.parse(correct[file])):
            return None
    except SyntaxError:
        return None
    return correct, broken


def changed(correct: dict, broken: dict) -> dict:
    """Где дефект: {file, line, was, now} — первая различающаяся строка (номер — в сломанном коде)."""
    for f, bad in broken.items():
        a, b = correct.get(f, "").splitlines(), bad.splitlines()
        if a != b:
            i = next((i for i, (x, y) in enumerate(zip(a, b)) if x != y), min(len(a), len(b)) - 1)
            return {"file": f, "line": i + 1, "was": a[i].strip(), "now": b[i].strip()}
    return {"file": "", "line": 0, "was": "", "now": ""}


def public_names(code: str) -> list[str]:
    """Функции и классы модуля без подчёркивания — то, что импортирует улика."""
    try:
        return [n.name for n in ast.parse(code).body if isinstance(n, (ast.FunctionDef, ast.ClassDef))
                and not n.name.startswith("_") and not any(getattr(b, "id", "") == "UserWarning" for b in getattr(n, "bases", []))]
    except SyntaxError:
        return []
