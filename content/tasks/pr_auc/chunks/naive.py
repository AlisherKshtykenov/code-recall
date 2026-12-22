"""Типичная ошибка: AP каждой порции, потом среднее с весом по числу объектов."""
import numpy as np


def ap(y, score):
    total = 0.0
    for t in np.unique(score[y == 1]):
        total += (score[y == 1] == t).sum() * (y[score >= t] == 1).mean()
    return total / max((y == 1).sum(), 1)


def init():
    return (0.0, 0)


def update(state, y_true, y_score):
    return (state[0] + float(ap(y_true, y_score)) * len(y_true), state[1] + len(y_true))


def merge(a, b):
    return (a[0] + b[0], a[1] + b[1])


def result(state):
    return state[0] / state[1] if state[1] else 0.0
