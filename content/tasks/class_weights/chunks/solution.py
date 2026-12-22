"""Веса классов по кускам: словарь счётчиков, ключи появляются по ходу."""
from collections import Counter


def init():
    return Counter()


def update(state, y):
    return state + Counter(y.tolist())


def merge(a, b):
    return a + b  # ключи объединяются, счётчики складываются


def result(state):
    n, k = sum(state.values()), len(state)
    return {label: n / (k * count) for label, count in state.items()}
