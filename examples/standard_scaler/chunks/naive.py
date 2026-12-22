"""Типичная ошибка: дисперсии порций усреднены с весом по числу строк, расстояние между центрами забыто."""
import numpy as np


def init():
    return (0, np.zeros(3), np.zeros(3))


def update(state, X):
    if len(X) == 0:
        return state
    return merge(state, (len(X), X.mean(axis=0), X.var(axis=0)))


def merge(a, b):
    n = a[0] + b[0]
    if n == 0:
        return a
    return (n, (a[1] * a[0] + b[1] * b[0]) / n, (a[2] * a[0] + b[2] * b[0]) / n)


def result(state):
    return state[1], state[2]
