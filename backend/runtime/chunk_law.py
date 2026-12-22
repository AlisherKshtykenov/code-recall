"""Закон «По кускам»: stream.py человека обязан давать то же, что функция от целого, при любом разбиении данных.

Файл кладётся в папку прогона как tests/test_law.py. Рядом:
  stream.py          код человека: init, update, merge, result
  .ref/              эталон задачи с кирпичиками и case.py: make(rng, n) -> кортеж аргументов, whole(*args) -> ответ
  law_config.json    {"limit": чисел в состоянии, "tol": допуск, "args": имена аргументов}
Приговор уходит в law.json. Пункты идут от быстрых к долгим, внутри пункта — от коротких данных к длинным,
найденный пример ужимается: человек видит самые короткие порции, на которых закон нарушен."""
import ast
import contextlib
import json
import random
import signal
import sys
import time
import traceback
import warnings
from collections import Counter, OrderedDict, defaultdict, deque
from pathlib import Path

try:
    import numpy as np
except ImportError:
    np = None

CODE = "stream.py"
SIZES = (1, 2, 3, 4, 5, 6, 8, 12, 20)
CALL_LIMIT = 5  # секунд на один вызов: дольше бывает только бесконечный цикл
LOAD_LIMIT = 30  # первый import torch на холодную долгий
SOFT_LIMIT = 45  # секунд на весь закон: лучше сказать «медленно», чем быть убитым без объяснений
DEPTH = 8


class Fail(Exception):
    """Нарушение: kind — пункт закона или error | slow | broken; sig — чем именно упало (чтобы при ужатии не подменить причину)."""

    def __init__(self, kind, text, sig="", **extra):
        super().__init__(text)
        self.kind, self.text, self.sig, self.extra = kind, text, sig, extra


class Hang(BaseException):
    """Не Exception: except Exception в коде человека не должен её проглотить."""


@contextlib.contextmanager
def alarm(seconds):
    if not hasattr(signal, "setitimer"):  # Windows: остаётся общий лимит прогона
        yield
        return

    def ring(*_):
        raise Hang
    old = signal.signal(signal.SIGALRM, ring)
    signal.setitimer(signal.ITIMER_REAL, seconds)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, old)


# ---------- состояние: только числа, немного и без тайников ----------

def is_tensor(x):
    return type(x).__module__.startswith("torch") and hasattr(x, "untyped_storage")


def clean(x, depth=0):
    """(копия состояния, сколько в ней чисел). Копия собирается заново: всё, что прицеплено к объекту сбоку, в неё не попадает."""
    t = type(x)
    if depth > DEPTH:
        raise Fail("memory", f"Состояние вложено глубже {DEPTH} уровней: сделай его проще.")
    if x is None or t in (bool, float):
        return x, 1
    if t is int:
        if not -2 ** 63 <= x < 2 ** 64:
            raise Fail("memory", "В состоянии целое длиннее 64 бит: в такое число можно спрятать сами данные. Храни обычные счётчики и суммы.")
        return x, 1
    if t is complex:
        return x, 2
    if t in (list, tuple, deque):
        parts = [clean(v, depth + 1) for v in x]
        body = [v for v, _ in parts]
        return (deque(body, x.maxlen) if t is deque else t(body)), sum(n for _, n in parts) or int(depth > 0)  # пустой список внутри — тоже запись
    if t in (dict, Counter, defaultdict, OrderedDict):
        if t is defaultdict and x.default_factory not in (None, int, float, list, dict):
            raise Fail("memory", "У defaultdict в состоянии своя функция: положи обычный словарь или defaultdict(int).")
        out, total = (defaultdict(x.default_factory) if t is defaultdict else t()), 0
        for k, v in x.items():
            if type(k) is str:
                if k not in NAMES:
                    raise Fail("memory", f"Ключ словаря в состоянии собран на ходу: {k[:20]!r}. Строковый ключ — это имя, он должен стоять в коде как есть.")
            else:
                k, n = clean(k, depth + 1)
                total += n
            out[k], n = clean(v, depth + 1)
            total += n
        return out, total or int(depth > 0)
    if np is not None and isinstance(x, (np.ndarray, np.generic)):
        if x.dtype.kind not in "biufc" or x.dtype.itemsize > (16 if x.dtype.kind == "c" else 8):
            raise Fail("memory", f"Массив типа {x.dtype} в состоянии хранить нельзя: нужны обычные числа до 64 бит.")
        a = np.array(x, dtype=np.dtype(x.dtype.str), subok=False)
        n = int(a.size) * (2 if a.dtype.kind == "c" else 1)
        return (a if isinstance(x, np.ndarray) else a[()]), max(n, a.ndim)  # форма пустого массива — тоже числа
    if is_tensor(x):
        n = x.numel() * (2 if x.is_complex() else 1)
        return x.detach().cpu().clone(), max(n, x.ndim)
    what = "строка" if t in (str, bytes, bytearray) else t.__name__
    raise Fail("memory", f"В состоянии лежит {what}. Можно числа, bool, None, списки, кортежи, словари, массивы numpy и torch.")


# ---------- машина, которая перезапускается между вызовами ----------

def where(tb):
    """Последняя строка stream.py в traceback: (номер, текст)."""
    lines = [f for f in traceback.extract_tb(tb) if f.filename == CODE]
    if not lines:
        return None, ""
    n = lines[-1].lineno
    src = SOURCE.splitlines()
    return n, src[n - 1].strip() if 0 < n <= len(src) else ""


class Machine:
    """restart=True: перед каждым вызовом stream.py исполняется заново. False — как в обычной программе:
    нужно только, чтобы отличить «неверно» от «держится на глобальной переменной»."""

    def __init__(self, limit, restart=True):
        self.limit, self.restart, self.ns, self.size = limit, restart, None, 0

    def load(self, seconds=CALL_LIMIT):
        ns = {"__name__": "stream", "__file__": CODE}
        self.guard("при загрузке", lambda: exec(COMPILED, ns), seconds)
        return ns

    def guard(self, name, call, seconds=CALL_LIMIT):
        if time.monotonic() > DEADLINE[0]:
            raise Fail("slow", f"Проверка не уложилась в {SOFT_LIMIT} с: код верен ли, неизвестно, но он слишком медленный.")
        try:
            with alarm(seconds):
                return call()
        except Hang as e:
            n, src = where(e.__traceback__)
            raise Fail("slow", f"{name} не ответила за {seconds} с: похоже на бесконечный цикл.", sig=name, line=n, source=src) from None
        except KeyboardInterrupt:
            raise
        except BaseException as e:
            n, src = where(e.__traceback__)
            if n is None and name in self.lines():  # не подошли аргументы: до тела функции дело не дошло
                n, src = self.lines()[name]
            raise Fail("error", f"{type(e).__name__}: {str(e)[:300]}", sig=f"{name} {type(e).__name__}", call=name, line=n, source=src) from None

    @staticmethod
    def lines():
        return {s.split("def ", 1)[1].split("(")[0].strip(): (i, s.strip()) for i, s in enumerate(SOURCE.splitlines(), 1) if s.startswith("def ")}

    def call(self, name, *args):
        if self.restart or self.ns is None:
            self.ns = self.load()
        fn = self.ns.get(name)
        if not callable(fn):
            raise Fail("error", f"В {CODE} нет функции {name}.", sig=name)
        return self.guard(name, lambda: fn(*args))

    def state(self, name, *args, must=True):
        out, n = clean(self.call(name, *args))
        if out is None and must:
            raise Fail("error", f"{name} вернула None. Состояние — это то, что она возвращает: проверь return.", sig=f"{name} None", call=name)
        self.size = max(self.size, n)
        if self.limit and n > self.limit:
            raise Fail("memory", "", sig="size", count=n)
        return out

    def go(self, plan, parts):
        """План — дерево: ("seq", [порции]) подряд от init(); ("init",); ("merge", a, b); ("then", план, [порции])."""
        kind = plan[0]
        if kind == "merge":
            a, b = self.go(plan[1], parts), self.go(plan[2], parts)
            return self.state("merge", a, b, must=a is not None or b is not None)
        s = self.go(plan[1], parts) if kind == "then" else self.state("init", must=False)
        for i in ([] if kind == "init" else plan[-1]):
            chunk = tuple(copy(a) for a in parts[i])
            s = self.state("update", s, *chunk, must=s is not None or bool(len(chunk[0])))
        return s


# ---------- данные ----------

def copy(a):
    return a.copy() if hasattr(a, "copy") else a.clone() if hasattr(a, "clone") else a


def take(a, ix):
    if not len(ix):
        return a[:0]
    if isinstance(ix, range):
        return a[ix.start:ix.stop]
    return a[list(ix)] if hasattr(a, "shape") else type(a)(a[i] for i in ix)


class Reference:
    """Эталон виден только закону: для кода человека модулей solution и bricks в прогоне нет."""

    def __init__(self):
        self.path, self.mods = str(Path(".ref").resolve()), {}
        self.names = {p.name.split(".")[0] for p in Path(".ref").iterdir()}
        with self.open():
            import case
            self.case = case

    @contextlib.contextmanager
    def open(self):
        sys.path.insert(0, self.path)
        sys.modules.update(self.mods)
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                yield
        finally:
            sys.path.remove(self.path)
            for m in [m for m in sys.modules if m.split(".")[0] in self.names]:
                self.mods[m] = sys.modules.pop(m)

    def make(self, rng, n):
        with self.open():
            return tuple(self.case.make(rng, n))

    def whole(self, args):
        with self.open():
            return self.case.whole(*(copy(a) for a in args))


# ---------- сравнение и запись ----------

def plain(x):
    return x.detach().cpu().numpy() if is_tensor(x) else x


def same(want, got, tol):
    """"" — совпало; иначе «differ» или пояснение, что вернулось не то."""
    want, got = plain(want), plain(got)
    if isinstance(want, dict):
        if not isinstance(got, dict):
            return f"result вернула {type(got).__name__}, а нужен словарь"
        if set(want) != set(got):
            return "differ"
        return next((r for r in (same(want[k], got[k], tol) for k in want) if r), "")
    if isinstance(want, (tuple, list)):
        if not hasattr(got, "__len__") or isinstance(got, (dict, str)) or len(got) != len(want):
            return f"result вернула не то: нужно значений {len(want)}"
        return next((r for r in (same(w, g, tol) for w, g in zip(want, got)) if r), "")
    if np is not None and isinstance(want, np.ndarray):
        try:
            got = np.asarray(got, dtype=float)
        except (ValueError, TypeError):
            return f"result вернула {type(got).__name__}, а нужен массив чисел"
        if got.shape != want.shape:
            return f"result вернула форму {got.shape}, а нужна {want.shape}"
        return next((r for r in (same(float(w), float(g), tol) for w, g in zip(want.ravel(), got.ravel())) if r), "")
    try:
        w, g = float(want), float(got)
    except (ValueError, TypeError):
        return f"result вернула {type(got).__name__}, а нужно число"
    if w == g or (w != w and g != g):
        return ""
    return "" if abs(w - g) <= tol * max(1.0, abs(w)) else "differ"


def num(x, long=False):
    if isinstance(x, bool) or x is None or type(x).__name__ in ("bool_", "bool"):
        return str(x)
    try:
        f = float(x)
    except (ValueError, TypeError):
        return repr(x)[:40]
    if f == int(f) if abs(f) < 1e15 else False:
        return str(int(f))
    r = repr(f)
    return r if long or len(r) <= 12 else f"{f:.6g}"


def show(x, long=False, most=12):
    x = plain(x)
    if isinstance(x, dict):
        return "{" + ", ".join(f"{num(k)}: {show(v, long)}" for k, v in sorted(x.items(), key=str)[:most]) + "}"
    if np is not None and isinstance(x, np.ndarray):
        x = x.tolist()
    if isinstance(x, (list, tuple)):
        rest = f", … всего {len(x)}" if len(x) > most else ""
        body = ", ".join(show(v, long) for v in list(x)[:most]) + rest
        return f"({body})" if isinstance(x, tuple) else f"[{body}]"
    return num(x, long)


def expr(plan, top=True):
    """План словами: «порция 1 → порция 2», «merge(s2, s1) → порция 3», где s1 — состояние после порции 1."""
    kind = plan[0]
    if kind == "seq" and top:
        return " → ".join(f"порция {i + 1}" for i in plan[1])
    if kind == "init":
        return "init()"
    if kind == "merge":
        return f"merge({expr(plan[1], False)}, {expr(plan[2], False)})"
    if kind == "then":
        return " → ".join([expr(plan[1], False), *(f"порция {i + 1}" for i in plan[2])])
    return f"s{plan[1][0] + 1}"  # в слияниях лист — одна порция


# ---------- закон ----------

class Law:
    def __init__(self, ref, limit, tol, names):
        self.ref, self.limit, self.tol, self.names = ref, limit, tol, names
        self.size, self.cache = 0, {}

    def data(self, n, trial):
        """(аргументы, ответ на целом). Одинаковы от прогона к прогону: контрпример не прыгает."""
        key = (n, trial)
        if key not in self.cache:
            args = self.broken(lambda: self.ref.make(random.Random(f"{n}:{trial}"), n))
            self.cache[key] = args, self.broken(lambda: self.ref.whole(args))
        return self.cache[key]

    @staticmethod
    def broken(fn):
        try:
            return fn()
        except Exception as e:
            raise Fail("broken", f"Условие не считается на эталоне этой задачи: {type(e).__name__}: {str(e)[:200]}. Твой код ни при чём.") from None

    def try_plan(self, args, want, chunks, plan, restart=True):
        """None — закон выполнен, иначе Fail."""
        m = Machine(self.limit, restart)
        parts = [tuple(take(a, ix) for a in args) for ix in chunks]
        try:
            got = m.call("result", m.go(plan, parts))
            bad = same(want, got, self.tol)
            if not bad:
                return None
            if got is None:
                return Fail("error", "result вернула None: проверь return.", sig="result None", call="result")
            if bad != "differ":
                return Fail("error", bad[0].upper() + bad[1:] + ".", sig="type", call="result", want=show(want), got=show(got))
            a, b = show(want), show(got)
            return Fail("differ", "", sig="differ", want=show(want, a == b), got=show(got, a == b))
        except Fail as f:
            return f
        finally:
            if restart:
                self.size = max(self.size, m.size)

    def shrink(self, args, chunks, plan, bad):
        """Выкидывать по одному объекту (и лишние порции), пока нарушение то же самое."""
        def check(cs, p):
            ids = sorted(i for c in cs for i in c)
            try:
                want = self.ref.whole(tuple(take(a, ids) for a in args))
            except Exception:
                return None  # на таких данных функция от целого не определена
            f = self.try_plan(args, want, cs, p)
            return f if f and (f.kind, f.sig) == (bad.kind, bad.sig) else None

        chunks, again = [list(c) for c in chunks], True
        while again:
            again = False
            options = []
            if plan[0] == "seq" and len(chunks) > 2:
                options += [([c for j, c in enumerate(chunks) if j != i], ("seq", list(range(len(chunks) - 1)))) for i in range(len(chunks))]
            options += [([c if j != i else c[:k] + c[k + 1:] for j, c in enumerate(chunks)], plan)
                        for i, c0 in enumerate(chunks) if len(c0) > 1 for k in range(len(c0))]
            for cs, p in options:
                f = check(cs, p)
                if f:
                    chunks, plan, bad, again = cs, p, f, True
                    break
        return chunks, plan, bad

    def check(self, kind, n, trial, chunks, plan):
        args, want = self.data(n, trial)
        bad = self.try_plan(args, want, chunks, plan)
        if bad is None:
            return
        if bad.kind in ("broken", "memory", "slow"):
            raise bad
        chunks, plan, bad = self.shrink(args, chunks, plan, bad)
        ids = sorted(i for c in chunks for i in c)
        want = self.ref.whole(tuple(take(a, ids) for a in args))
        if self.try_plan(args, want, chunks, plan, restart=False) is None:  # без перезапуска всё сходится
            bad.kind = "restart"
        elif bad.kind == "differ":
            bad.kind = kind
        bad.extra["case"] = {"names": self.names, "chunks": [[show(take(a, c)) for a in args] for c in chunks], "whole": show(want),
                             "got": bad.extra.get("got"), "how": expr(plan), "n": len(ids)}
        raise bad

    def splits(self, n, trial):
        """Разбиения: на малых n — все, дальше — крайние (по одному, неравные) и случайные."""
        if n <= 4:
            cuts = [[i + 1 for i in range(n - 1) if mask >> i & 1] for mask in range(1, 2 ** (n - 1))]
        else:
            rng = random.Random(f"split {n}:{trial}")
            cuts = [[1], [n - 1], list(range(1, n))] + [sorted(rng.sample(range(1, n), rng.randint(1, min(4, n - 1)))) for _ in range(2)]
        for c in cuts:
            edges = [0, *c, n]
            yield [range(a, b) for a, b in zip(edges, edges[1:])]

    def cases(self, least=1):
        for n in SIZES:
            for trial in range(16 if n <= 6 else 5) if n >= least else ():
                yield n, trial

    def whole(self):
        for n, t in self.cases():
            self.check("whole", n, t, [range(n)], ("seq", [0]))

    def split(self):
        for n, t in self.cases(2):
            for chunks in self.splits(n, t):
                self.check("split", n, t, chunks, ("seq", list(range(len(chunks)))))

    def empty(self):
        no = range(0)
        for n, t in self.cases():
            half = n // 2
            for chunks in [[no, range(n)], [range(n), no], *([[range(half), no, range(half, n)]] if half else [])]:
                self.check("empty", n, t, chunks, ("seq", list(range(len(chunks)))))

    def merge(self):
        s = [("seq", [i]) for i in range(3)]
        for n, t in self.cases(2):
            for chunks in self.splits(n, t):
                if len(chunks) == 2:
                    plans = [("merge", s[0], s[1]), ("merge", s[1], s[0])]
                elif len(chunks) == 3:
                    plans = [("merge", ("merge", s[0], s[1]), s[2]), ("merge", s[0], ("merge", s[1], s[2])), ("merge", ("merge", s[2], s[0]), s[1]),
                             ("then", ("merge", s[1], s[0]), [2])]
                else:
                    continue
                for p in plans:
                    self.check("merge", n, t, chunks, p)

    def merge_empty(self):
        s, i = ("seq", [0]), ("init",)
        for n, t in self.cases():
            for p in (("merge", s, i), ("merge", i, s), ("then", ("merge", i, i), [0])):
                self.check("empty", n, t, [range(n)], p)

    def big(self):
        """Много объектов и порций больше, чем чисел в лимите: список «по числу с каждой порции» тоже не пройдёт."""
        n, k = max(4000, 10 * self.limit), 2 * self.limit + 50
        args, want = self.data(n, 0)
        rng = random.Random("big")
        edges = [0, *sorted(rng.randrange(n + 1) for _ in range(k - 1)), n]
        chunks, half = [range(a, b) for a, b in zip(edges, edges[1:])], k // 2
        for kind, plan in (("split", ("seq", list(range(k)))),
                           ("merge", ("merge", ("seq", list(range(half, k))), ("seq", list(range(half)))))):
            bad = self.try_plan(args, want, chunks, plan)
            if bad and bad.kind == "differ":
                bad.kind = kind
                bad.extra["case"] = {"names": self.names, "chunks": [], "whole": bad.extra["want"], "got": bad.extra["got"], "how": "", "n": n, "parts": k}
            if bad:
                raise bad

    def growth(self, count):
        """Словами: сколько чисел помнит состояние и растёт ли оно вместе с данными."""
        seen = []
        for n in (8, 64, 512):
            m = Machine(None)
            args, _ = self.data(n, 0)
            try:
                m.go(("seq", list(range(n))), [tuple(take(a, range(i, i + 1)) for a in args) for i in range(n)])
            except Fail:
                break
            seen.append(m.size)
        if len(seen) == 3 and seen[2] > seen[1]:
            return (f"Состояние растёт вместе с данными: после 64 объектов в нём чисел {seen[1]}, после 512 — {seen[2]}. Лимит {self.limit}. "
                    "Похоже, ты запоминаешь сами данные или по записи с каждой порции."), seen[2]
        return f"В состоянии чисел {count}, а лимит {self.limit}. Подумай, без чего ответ всё ещё можно посчитать.", count


STAGES = (("whole", "whole"), ("split", "split"), ("empty", "empty"), ("merge", "merge"), ("empty", "merge_empty"), ("memory", "big"))
DEADLINE = [float("inf")]
SOURCE, COMPILED, NAMES = "", None, set()


def say(**kw):
    tmp = Path("law.json.tmp")
    tmp.write_text(json.dumps(kw, ensure_ascii=False), encoding="utf-8")
    tmp.replace("law.json")


def judge() -> dict:
    global SOURCE, COMPILED, NAMES
    conf = json.loads(Path("law_config.json").read_text(encoding="utf-8"))
    SOURCE = Path(CODE).read_text(encoding="utf-8")
    COMPILED = compile(SOURCE, CODE, "exec")
    tree = ast.parse(SOURCE)  # строки из самого кода; d.update(n=1) и dict(n=1) — тоже имена ключей
    NAMES = {n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)} | {n.arg for n in ast.walk(tree) if isinstance(n, ast.keyword)}
    law, passed = None, []
    try:
        law = Law(Law.broken(Reference), conf["limit"], conf["tol"], conf["args"])
        Machine(None).load(LOAD_LIMIT)
        DEADLINE[0] = time.monotonic() + SOFT_LIMIT
        for kind, step in STAGES:
            say(ok=False, kind="slow", stage=kind, passed=passed)
            getattr(law, step)()
            passed.append(kind)
        return {"ok": True, "kind": "ok", "size": law.size, "passed": sorted({*passed, "restart"})}
    except Fail as f:
        size = f.extra.pop("count", None) or (law.size if law else None)
        if f.kind == "memory" and f.sig == "size":
            f.text, size = law.growth(size)
        rest = [k for k, step in STAGES if step == "merge_empty"] if "merge" not in passed else []  # пункт из двух частей: пройден, когда пройдены обе
        return {"ok": False, "kind": f.kind, "text": f.text, "size": size or None, "passed": sorted({p for p in passed if p != f.kind and p not in rest}),
                **{k: v for k, v in f.extra.items() if k in ("case", "line", "source", "call")}}


def test_law():
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        verdict = judge()
    say(**verdict)
    assert verdict["ok"], verdict.get("text") or verdict["kind"]
