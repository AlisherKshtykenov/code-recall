"""Порции для полноты: доля единиц гуляет от 0 до 1, поэтому бывают порции из одного класса и выборки без единиц."""
import numpy as np

from solution import recall_score


def make(rng, n):
    share, skill = rng.choice([0.0, 0.2, 0.5, 0.5, 0.8, 1.0]), rng.choice([0.3, 0.6, 0.9])
    y_true = [int(rng.random() < share) for _ in range(n)]
    y_pred = [y if rng.random() < skill else 1 - y for y in y_true]
    return np.array(y_true, dtype=int), np.array(y_pred, dtype=int)


def whole(y_true, y_pred):
    return recall_score(y_true, y_pred, labels=[1], average="micro", zero_division=0)
