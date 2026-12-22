"""Метки для весов классов: редкие классы, большой номер метки, отрицательная метка, выборка из одного класса."""
import numpy as np

from solution import compute_class_weight

LABELS = (-1, 0, 1, 2, 7, 42)


def make(rng, n):
    labels = rng.sample(LABELS, rng.randint(1, len(LABELS)))
    return (np.array([labels[int(len(labels) * rng.random() ** 2)] for _ in range(n)], dtype=int),)  # степень 2 — дисбаланс


def whole(y):
    classes = np.unique(y)
    return dict(zip(classes.tolist(), compute_class_weight("balanced", classes=classes, y=y).tolist()))
