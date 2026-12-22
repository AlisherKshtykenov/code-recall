"""Порции для log_loss с балансом классов: дисбаланс, порции из одного класса, вероятности ровно 0 и 1."""
import numpy as np

from solution import log_loss


def make(rng, n):
    share, edge = rng.choice([0.0, 0.1, 0.3, 0.5, 1.0]), rng.choice([0.0, 0.0, 0.3])
    y = [int(rng.random() < share) for _ in range(n)]
    p = [float(rng.random() < 0.5) if rng.random() < edge else round(rng.uniform(0.01, 0.99), 2) for _ in range(n)]
    return np.array(y, dtype=int), np.array(p, dtype=float)


def whole(y_true, p):
    counts = np.array([(y_true == 0).sum(), (y_true == 1).sum()])
    return log_loss(y_true, p, sample_weight=1.0 / counts[y_true], labels=[0, 1])
