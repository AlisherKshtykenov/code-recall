"""Типичная ошибка: полнота каждой порции, потом среднее."""


def init():
    return (0.0, 0)  # сумма полнот, порций


def update(state, y_true, y_pred):
    positives = (y_true == 1).sum()
    recall = ((y_true == 1) & (y_pred == 1)).sum() / positives if positives else 0.0
    return (state[0] + float(recall), state[1] + 1)


def merge(a, b):
    return (a[0] + b[0], a[1] + b[1])


def result(state):
    return state[0] / state[1] if state[1] else 0.0
