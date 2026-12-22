"""Оценки для PR-AUC. На малых n разные оценки отстоят хотя бы на 0.01: ошибка корзин там не усредняется."""
import numpy as np

from solution import average_precision_score


def make(rng, n):
    share, skill = rng.choice([0.0, 0.2, 0.5, 0.8, 1.0]) if n < 100 else 0.15, rng.choice([0.5, 1.5])
    y = [int(rng.random() < share) for _ in range(n)]
    if n < 100:
        grid = [i / 100 for i in rng.sample(range(0, 101, 1), min(n, 101))]
        score = [grid[rng.randrange(i + 1)] if rng.random() < 0.2 else grid[i] for i in range(n)]  # иногда точные повторы
        score = [rng.choice([0.0, 1.0]) if rng.random() < 0.15 else s for s in score]  # края шкалы: там корзину теряют чаще всего
    else:
        score = [rng.betavariate(1 + skill * k, 2) for k in y]
    return np.array(y, dtype=int), np.array(score, dtype=float)


def whole(y_true, y_score):
    return average_precision_score(y_true, y_score) if y_true.any() else 0.0
