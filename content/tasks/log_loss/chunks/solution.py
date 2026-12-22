"""log_loss с балансом классов: вес зависит от всей выборки, поэтому применяется в result."""
import numpy as np

EPS = np.finfo(float).eps


def init():
    return {"loss": np.zeros(2), "n": np.zeros(2, dtype=int)}  # по классам: сумма потерь и число объектов


def update(state, y_true, p):
    p_true = np.clip(np.where(y_true == 1, p, 1 - p), EPS, 1 - EPS)  # вероятность настоящего класса
    loss = -np.log(p_true)
    return {"loss": state["loss"] + [loss[y_true == k].sum() for k in (0, 1)],
            "n": state["n"] + [int((y_true == k).sum()) for k in (0, 1)]}


def merge(a, b):
    return {"loss": a["loss"] + b["loss"], "n": a["n"] + b["n"]}


def result(state):
    seen = state["n"] > 0  # класса могло не быть совсем
    return float((state["loss"][seen] / state["n"][seen]).mean()) if seen.any() else 0.0
