"""Average Precision по порциям. Точные совпадения, близкие оценки и переход к гистограмме."""
import runpy

import numpy as np
import pytest

from backend.runtime.chunk_law import clean
from conftest import ROOT

TASK = ROOT / "content/tasks/pr_auc"
STREAM = runpy.run_path(str(TASK / "chunks/solution.py"))
AP = runpy.run_path(str(TASK / "reference/scratch/solution.py"))["average_precision_score"]


def state(y, scores):
    return STREAM["update"](STREAM["init"](), y, scores)


@pytest.mark.parametrize("pos,neg,expected", [(0.501, 0.500, 1.0), (0.500, 0.501, 0.5), (0.5, 0.5, 0.5)])
def test_close_and_tied_scores(pos, neg, expected):
    y, x = np.repeat([1, 0], 500), np.repeat([pos, neg], 500)
    assert AP(y, x) == pytest.approx(expected)
    a, b = state(y[:500], x[:500]), state(y[500:], x[500:])
    for s in (state(y, x), STREAM["merge"](a, b), STREAM["merge"](b, a)):
        assert STREAM["result"](s) == pytest.approx(expected)
        assert clean(s)[1] <= 1000


def test_ap_matches_exact_at_capacity_and_merges_after_overflow():
    x = np.linspace(0, 1, 501)
    y = (np.arange(len(x)) % 3 == 0).astype(int)
    a, b = state(y[:250], x[:250]), state(y[250:], x[250:])
    assert STREAM["result"](a) == pytest.approx(AP(y[:250], x[:250]))
    whole = state(y, x)
    assert STREAM["result"](whole) == pytest.approx(AP(y, x), abs=0.02)
    for s in (STREAM["merge"](a, b), STREAM["merge"](b, a), STREAM["update"](a, y[250:], x[250:])):
        assert clean(s)[1] <= 1000
        assert STREAM["result"](s) == pytest.approx(STREAM["result"](whole))
    crossed = STREAM["merge"](a, state(y[250:251], x[250:251]))
    assert clean(crossed)[1] <= 1000
    assert STREAM["result"](crossed) == pytest.approx(STREAM["result"](state(y[:251], x[:251])))


def test_ap_edges():
    empty = state([], [])
    assert STREAM["result"](empty) == 0.0
    y, x = np.array([1, 0, 1]), np.array([1.0, 0.0, 0.0])
    assert STREAM["result"](state(y, x)) == pytest.approx(AP(y, x))
    many = np.linspace(0, 1, 600)
    assert STREAM["result"](state([0, 0], [0.0, 1.0])) == STREAM["result"](state(np.zeros(600, int), many)) == 0.0
    big = state((many > 0.5).astype(int), many)
    for s in (STREAM["merge"](big, empty), STREAM["merge"](empty, big), STREAM["update"](big, [], [])):
        assert np.array_equal(s, big)


def test_merge_and_update_keep_their_inputs():
    a, b = state([1, 0], [0.7, 0.2]), state([0], [0.7])
    before = dict(a), dict(b)
    STREAM["merge"](a, b)
    STREAM["update"](a, [1], [0.7])
    assert (a, b) == before
