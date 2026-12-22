"""PR-AUC по кускам: гистограмма оценок отдельно для нулей и единиц."""
import numpy as np

BINS = 400


def init():
    return np.zeros((2, BINS), dtype=int)  # строка 0 — нули, строка 1 — единицы


def update(state, y_true, y_score):
    cell = np.minimum((y_score * BINS + 1e-9).astype(int), BINS - 1)  # оценка 1.0 — в последнюю корзину
    return state + np.stack([np.bincount(cell[y_true == k], minlength=BINS) for k in (0, 1)])


def merge(a, b):
    return a + b  # границы корзин одинаковы


def result(state):
    fp, tp = np.cumsum(state[:, ::-1], axis=1)  # порог опускается от верхней корзины
    if tp[-1] == 0:
        return 0.0
    precision = tp / np.maximum(tp + fp, 1)
    return float((np.diff(tp, prepend=0) / tp[-1] * precision).sum())
