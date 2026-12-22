"""Среднее и дисперсия по кускам: n, среднее и M2, слияние по формуле Чена."""
import numpy as np


def init():
    return (0, np.zeros(3), np.zeros(3))  # n, среднее, сумма квадратов отклонений от среднего


def update(state, X):
    if len(X) == 0:
        return state
    mean = X.mean(axis=0)
    return merge(state, (len(X), mean, ((X - mean) ** 2).sum(axis=0)))  # порция — тоже кусок


def merge(a, b):
    (na, ma, sa), (nb, mb, sb) = a, b
    n = na + nb
    if n == 0:
        return a
    d = mb - ma
    return (n, ma + d * nb / n, sa + sb + d ** 2 * na * nb / n)  # поправка на расстояние между центрами


def result(state):
    n, mean, m2 = state
    return mean, m2 / max(n, 1)
