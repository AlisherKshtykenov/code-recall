"""Типичная ошибка: веса каждой порции, потом среднее по порциям, где класс встретился."""


def init():
    return {}


def update(state, y):
    labels = y.tolist()
    classes, out = set(labels), dict(state)
    for c in classes:
        total, parts = out.get(c, (0.0, 0))
        out[c] = (total + len(labels) / (len(classes) * labels.count(c)), parts + 1)
    return out


def merge(a, b):
    zero = (0.0, 0)
    return {c: tuple(x + y for x, y in zip(a.get(c, zero), b.get(c, zero))) for c in {*a, *b}}


def result(state):
    return {c: total / parts for c, (total, parts) in state.items()}
