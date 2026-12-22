"""Типичная ошибка: веса классов взяты из самой порции, потом среднее с учётом её размера."""
import numpy as np

EPS = np.finfo(float).eps


def init():
    return (0.0, 0)


def update(state, y_true, p):
    if len(y_true) == 0:
        return state
    loss = -np.log(np.clip(np.where(y_true == 1, p, 1 - p), EPS, 1 - EPS))
    balanced = np.mean([loss[y_true == k].mean() for k in np.unique(y_true)])
    return (state[0] + float(balanced) * len(y_true), state[1] + len(y_true))


def merge(a, b):
    return (a[0] + b[0], a[1] + b[1])


def result(state):
    return state[0] / state[1] if state[1] else 0.0
