"""F1 по кускам: после упрощения формулы хватает двух сумм."""


def init():
    return (0, 0)  # TP; настоящих единиц + предсказанных единиц


def update(state, y_true, y_pred):
    return (state[0] + int(((y_true == 1) & (y_pred == 1)).sum()), state[1] + int((y_true == 1).sum() + (y_pred == 1).sum()))


def merge(a, b):
    return (a[0] + b[0], a[1] + b[1])


def result(state):
    tp, ones = state  # ones = 2·TP + FP + FN
    return 2 * tp / ones if ones else 0.0
