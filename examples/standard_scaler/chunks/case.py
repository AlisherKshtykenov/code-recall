"""Таблицы для среднего и дисперсии: обычная колонка, большая со сдвигом 1e8 и малым разбросом, константа."""
import numpy as np

from solution import StandardScaler


def make(rng, n):
    shift = rng.choice([0, 0, 1e8])
    rows = [[rng.randint(-3, 3), shift + rng.randint(0, 4) / 2, 5.0] for _ in range(n)]
    return (np.array(rows, dtype=float).reshape(n, 3),)


def whole(X):
    s = StandardScaler().fit(X)
    constant = X.max(axis=0) == X.min(axis=0)  # у константной колонки эталон хранит std = 1, чтобы не делить на ноль
    return s.mean_, np.where(constant, 0.0, s.std_ ** 2)
