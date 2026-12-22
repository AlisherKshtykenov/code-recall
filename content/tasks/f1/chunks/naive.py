"""Типичная ошибка: F1 каждой порции со средним, взвешенным размером порции."""


def init():
    return (0.0, 0)  # сумма F1 · n, объектов


def update(state, y_true, y_pred):
    ones = (y_true == 1).sum() + (y_pred == 1).sum()
    f1 = 2 * ((y_true == 1) & (y_pred == 1)).sum() / ones if ones else 0.0
    return (state[0] + float(f1) * len(y_true), state[1] + len(y_true))


def merge(a, b):
    return (a[0] + b[0], a[1] + b[1])


def result(state):
    return state[0] / state[1] if state[1] else 0.0
