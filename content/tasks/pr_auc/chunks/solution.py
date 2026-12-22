"""Average Precision: точные счётчики по оценкам, затем ограниченная гистограмма."""
import numpy as np

EXACT = 250  # до 750 чисел: оценка и два счётчика
BINS = 400   # после перехода 800 чисел, даже если все оценки разные


def init():
    return {}


def _bin(score):
    return min(int(score * BINS), BINS - 1)


def _histogram(state):
    if isinstance(state, np.ndarray):
        return state
    hist = np.zeros((2, BINS), dtype=np.int64)
    for score, counts in state.items():
        hist[:, _bin(score)] += counts
    return hist


def _add(state, score, neg, pos):
    if isinstance(state, dict):
        a, b = state.get(score, (0, 0))
        state[score] = (a + neg, b + pos)
        if len(state) > EXACT:
            return _histogram(state)
    else:
        i = _bin(score)
        state[0, i] += neg
        state[1, i] += pos
    return state


def update(state, y_true, y_score):
    out = state.copy()
    for y, score in zip(y_true, y_score):
        out = _add(out, float(score), 1 - int(y), int(y))
    return out


def merge(a, b):
    # Если одна часть уже сжата, в объединении точно больше EXACT разных оценок.
    if isinstance(a, np.ndarray) or isinstance(b, np.ndarray):
        return _histogram(a) + _histogram(b)
    out = a.copy()
    for score, (neg, pos) in b.items():
        out = _add(out, score, neg, pos)
    return out


def result(state):
    if isinstance(state, dict):
        if not state:
            return 0.0
        counts = np.array([state[s] for s in sorted(state, reverse=True)]).T
    else:
        counts = state[:, ::-1]
    fp, tp = np.cumsum(counts, axis=1)
    if tp[-1] == 0:
        return 0.0
    precision = tp / np.maximum(tp + fp, 1)
    return float((np.diff(tp, prepend=0) / tp[-1] * precision).sum())
