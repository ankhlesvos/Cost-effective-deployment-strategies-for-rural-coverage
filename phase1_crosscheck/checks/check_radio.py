import numpy as np
import pytest
from s1_reference.radio import (
    noise,
    threshold,
    loss,
    power,
    mw,
    covered,
    grid,
    sites,
    nearest,
    service,
    resolution,
)
from s1_reference.inputs import residents, stream
from s1_reference.stats import scan, interval


def test_budget():
    assert round(noise(), 4) == -93.9897
    assert mw(0) == 1
    assert mw(30) == 1000
    for target, expected in [(30e6, -91.3689), (50e6, -87.3088)]:
        p = threshold(target)
        assert round(p, 4) == expected
        np.testing.assert_array_equal(
            covered(p + np.array([-0.01, -0.5e-9, 0, 0.01]), p), [0, 1, 1, 1]
        )
    assert threshold(50e6) > threshold()
    assert round(10 * np.log10(40000) + 8 - threshold(), 4) == 145.3895


def test_path():
    assert round(float(loss(1)), 4) == 127.2110
    assert np.isfinite(loss(0))
    assert np.max(abs(loss(np.array([1 - 1e-10, 1 + 1e-10])) - loss(1))) < 2e-9
    assert loss(0.5) - loss(1) == pytest.approx(
        10 * np.log10((0.25 + 0.0285**2) / (1 + 0.0285**2)), abs=1e-11
    )
    from scipy.optimize import brentq

    for margin, radius in [(0, 3.2815), (6 * 1.64485, 1.7215)]:
        assert (
            round(brentq(lambda d: power(d, margin) - threshold(), 1, 10), 4) == radius
        )


@pytest.mark.parametrize(
    "step,n,central,hits", [(100, 100, 1936, 3388), (50, 200, 8100, 13536)]
)
def test_grid(step, n, central, hits):
    xy = grid(step)
    assert xy.shape == (n * n, 2)
    a = 5 - step / 2000
    np.testing.assert_allclose(xy[[0, n - 1, -1]], [[-a, -a], [a, -a], [a, a]])
    assert (abs(xy) <= np.sqrt(5)).all(axis=1).sum() == central
    assert covered(power(np.linalg.norm(xy, axis=1))).sum() == hits


def test_shadow():
    shadow = np.random.Generator(np.random.PCG64(42)).normal(0, 6, 200000)
    assert abs(covered(threshold() - shadow).mean() - 0.5) < 0.004
    assert power(1, 6) == pytest.approx(power(1) - 6)


def test_layout():
    xy = residents(stream(20261213, 0))
    assert xy.shape == (1000, 2) and (abs(xy) <= 5).all()
    np.testing.assert_array_equal(
        (abs(xy) <= np.sqrt(5)).all(axis=1), np.arange(1000) < 800
    )
    for m in range(1, 101):
        s = sites(m)
        assert len(np.unique(s, axis=0)) == m
        assert np.all(np.lexsort((s[:, 0], s[:, 1])) == np.arange(m))
    np.testing.assert_allclose(sites(3), [[-2.5, -2.5], [2.5, -2.5], [-2.5, 2.5]])
    assert nearest(np.array([[0.0, 0.0], [1e-14, 0]]), sites(2))[0].tolist() == [0, 0]


def serve(p, active, ids, ok):
    return service(
        np.array(active, bool),
        np.array(ok, bool),
        np.array(ids),
        np.array(p) * mw(noise()),
    )


def test_empty():
    a = serve([[3]], [0], [0], [1])
    assert a["sat"] is None and a["q"] is None and a["total"] == 0
    assert not a["load"].any() and not a["on"].any()


def test_partial():
    a = serve([[3, 3]], [1, 1], [0, 0], [1, 1])
    np.testing.assert_allclose(a["share"], [0.75, 0.25])
    np.testing.assert_allclose(a["rates"], [30e6, 10e6])
    assert a["sat"] == 0.5 and a["q"] == 1 and a["load"][0] == 1
    assert a["fail"] == (0, 0, 1)


@pytest.mark.parametrize("second", [True, False])
def test_neighbors(second):
    a = serve([[3, 1], [2, 126]], [1, 1], [0, 1], [1, second])
    np.testing.assert_allclose(a["load"], [1, 0.25] if second else [0.75, 0])
    assert a["sinr"][0] == pytest.approx(1 if second else 3)
    assert a["fail"] == ((0, 1, 0) if second else (1, 0, 0))
    assert a["sat"] == 0.5
    assert a["interference"][0] / mw(noise()) == pytest.approx(2 if second else 0)


def test_counts():
    rng = np.random.default_rng(16)
    p = rng.random((8, 200)) * 1e-8
    ids = rng.integers(8, size=200)
    a = service(rng.random(200) < 0.7, rng.random(200) < 0.8, ids, p)
    np.testing.assert_allclose(np.bincount(ids, a["share"], minlength=8), a["load"])
    assert (a["load"] <= 1).all()
    assert sum(a["fail"]) + a["satisfied"] == a["active"]


def test_statistics():
    assert scan([1, 2, 3], [0.9499, 0.95, 0.8])["m95"] == 2
    assert scan([1], [0.95 - 5e-13])["m95"] == 1
    assert scan([1, 2, 3], [0.8, 0.94, 0.94])["peak_m"] == 2
    assert scan([1], [0.9499])["m95"] is None
    assert interval([None, 0.4]) == (0.4, 1, None)
    assert interval([0.2, None, 0.4]) == pytest.approx((0.3, 2, 1.27062047))


def test_x_first_cut():
    s = sites(7)
    assert (s[:, 0] < 0).sum() == 3 and (s[:, 0] > 0).sum() == 1


def test_artificial_end_to_end():
    from s1_reference.model import simulate

    dbm = noise() + 10 * np.log10([3.0, 7.0])
    data = dict(
        xy=np.array([[1.0, 0.0], [-1.0, 0.0]]),
        grid=np.zeros((2, 1, 10000)),
        shadow=np.tile(power(1) - dbm, (2, 1, 1)),
        mask=np.array([[1, 1], [0, 0]], bool),
    )
    tables, binary, prob, _ = simulate(1, 2, 100, data)
    np.testing.assert_array_equal(binary, prob)
    assert binary.sum() == 3388
    first, empty = tables["snapshots"]
    assert first[3:5] == empty[3:5] == (0.3388, 1.0)
    assert first[5:10] == (0.5, 0, 0, 1, 1.0)
    assert empty[5] is None and empty[9:] == (None, 0.0, None)
    np.testing.assert_allclose([row[-1] for row in tables["rates"]], [20e6, 30e6])
    assert [row[-1] for row in tables["loads"]] == [1.0, 0.0]


def test_nan_omitted():
    assert interval([0.2, np.nan]) == (0.2, 1, None)
    assert scan([1, 2], [np.nan, 0.8])["peak_m"] == 2
