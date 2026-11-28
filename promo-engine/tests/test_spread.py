from hypothesis import given
from hypothesis import strategies as st

from app.spread import spread


def test_worked_example():
    assert spread(1000, [1000, 1000, 1000]) == [333, 333, 334]


def test_partial_return_refund():
    parts = spread(1000, [1000, 1000, 1000])
    assert 1000 - parts[2] == 666


def test_zero_and_proportional():
    assert spread(0, [5, 5]) == [0, 0]
    assert spread(300, [100, 200]) == [100, 200]
    assert spread(7, [0, 0]) == [0, 7]


@given(st.integers(0, 10**7), st.lists(st.integers(0, 10**6), min_size=1, max_size=30))
def test_sum_is_always_exact(amount, weights):
    parts = spread(amount, weights)
    assert sum(parts) == amount
    assert all(p >= 0 for p in parts)


@given(st.data())
def test_parts_never_exceed_weight_when_amount_fits(data):
    weights = data.draw(st.lists(st.integers(1, 10**6), min_size=1, max_size=30))
    amount = data.draw(st.integers(0, sum(weights)))
    parts = spread(amount, weights)
    assert sum(parts) == amount
    assert all(p <= w for p, w in zip(parts, weights))


@given(st.integers(0, 10**6), st.lists(st.integers(1, 10**4), min_size=1, max_size=30))
def test_deterministic(amount, weights):
    assert spread(amount, weights) == spread(amount, weights)
