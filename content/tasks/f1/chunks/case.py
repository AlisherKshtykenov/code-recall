"""Порции для F1: много порций без единиц и моделей, которые ошибаются в одну сторону (только FP или только FN)."""
import numpy as np

from solution import f1_score


def make(rng, n):
    share = rng.choice([0.0, 0.2, 0.5, 0.5, 0.8])
    miss, alarm = rng.choice([(0.0, 0.5), (0.5, 0.0), (0.3, 0.3), (0.0, 0.0), (1.0, 0.2)])
    y_true = [int(rng.random() < share) for _ in range(n)]
    y_pred = [int(rng.random() >= miss) if y else int(rng.random() < alarm) for y in y_true]
    return np.array(y_true, dtype=int), np.array(y_pred, dtype=int)


def whole(y_true, y_pred):
    return f1_score(y_true, y_pred, labels=[1], average="micro", zero_division=0)
