"""Полнота по кускам: копим числитель и знаменатель, делим в самом конце."""


def init():
    return (0, 0)  # TP, настоящих единиц


def update(state, y_true, y_pred):
    tp, positives = state
    return (tp + int(((y_true == 1) & (y_pred == 1)).sum()), positives + int((y_true == 1).sum()))


def merge(a, b):
    return (a[0] + b[0], a[1] + b[1])


def result(state):
    tp, positives = state
    return tp / positives if positives else 0.0
