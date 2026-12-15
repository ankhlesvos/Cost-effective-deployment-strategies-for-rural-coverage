"""Deterministic and statistical acceptance cases for phase one."""
from pathlib import Path

import numpy as np
import pytest
from pydantic import ValidationError
from scipy.special import ndtr

from rural_sim.config import SimulationConfig, load_config
from rural_sim.core import (coverage_mask, deploy_sites, grid_xy, hata_path_loss_db,
                            mean_ci95, median_probe_power_dbm, scan_summary, simulate_service)


def test_threshold_and_units():
    cfg = SimulationConfig()
    assert cfg.noise_dbm == pytest.approx(-93.9897, abs=5e-5)
    assert cfg.p_min_dbm == pytest.approx(-91.3689, abs=5e-5)
    assert coverage_mask([cfg.p_min_dbm-0.01, cfg.p_min_dbm, cfg.p_min_dbm+0.01], cfg.p_min_dbm).tolist() == [False, True, True]
    cfg50 = SimulationConfig(required_rate_bps=50e6)
    assert cfg50.p_min_dbm == pytest.approx(-87.3088, abs=5e-5)
    assert not np.any(coverage_mask([-100., -90., -80.], cfg50.p_min_dbm) & ~coverage_mask([-100., -90., -80.], cfg.p_min_dbm))


def test_grid_centres_and_central_square_boundary():
    xy = grid_xy(0.1)
    assert xy[0].tolist() == [-4.95, -4.95]
    assert xy[-1].tolist() == pytest.approx([4.95, 4.95], abs=1e-12)
    h = np.sqrt(20)/2
    central = (np.abs(xy[:, 0]) <= h) & (np.abs(xy[:, 1]) <= h)
    assert central.sum() == 1936
    assert central.mean() == 0.1936
    central50 = (np.abs(grid_xy(0.05)[:, 0]) <= h) & (np.abs(grid_xy(0.05)[:, 1]) <= h)
    assert central50.sum() == 8100


def test_single_site_no_shadow_document_values():
    assert hata_path_loss_db(1.0) == pytest.approx(127.2110, abs=5e-5)
    assert hata_path_loss_db(1-1e-12) == pytest.approx(hata_path_loss_db(1+1e-12), abs=1e-8)
    cfg = SimulationConfig()
    xy = grid_xy(0.1)
    median, serving = median_probe_power_dbm(xy, np.array([[0., 0.]]), cfg)
    assert np.all(serving == 0)
    covered = coverage_mask(median, cfg.p_min_dbm)
    # This is the authoritative §8.1 document reference; do not adjust to fit code.
    assert covered.sum() == 3388
    assert coverage_mask(median_probe_power_dbm(grid_xy(0.05), np.array([[0., 0.]]), cfg)[0], cfg.p_min_dbm).sum() == 13536
    from scipy.optimize import brentq
    maximum_radius = brentq(lambda d: float(hata_path_loss_db(d)) - 145.3895, 1, 20)
    assert maximum_radius == pytest.approx(3.2815, abs=5e-5)


def test_single_site_shadow_probability():
    cfg = SimulationConfig()
    rng = np.random.Generator(np.random.PCG64(731))
    shadows = rng.normal(0, cfg.shadow_std_db, 100_000)
    empirical = coverage_mask(cfg.p_min_dbm - shadows, cfg.p_min_dbm).mean()
    assert empirical == pytest.approx(0.5, abs=0.01)
    assert ndtr(0) == 0.5


def test_single_sector_resource_shortage():
    cfg = SimulationConfig()
    noise = cfg.noise_mw
    result = simulate_service([1, 1], [1, 1], [0, 0], [[3*noise], [3*noise]], noise)
    assert result.loads == pytest.approx([1.0])
    assert result.actual_rate_bps == pytest.approx([30e6, 10e6])
    assert result.satisfied_count == 1
    assert result.user_satisfaction == 0.5
    assert result.q_unlimited == 1.0
    assert result.failure_resources == 1


def test_partial_and_idle_neighbour():
    n = 1e-6  # common scale cancels; noise is 1 in this artificial power matrix
    power = np.array([[3*n, 2*n], [n, 126*n]])
    result = simulate_service([1, 1], [1, 1], [0, 1], power, n)
    assert result.sinr[:2] == pytest.approx([1.0, 63.0])
    assert result.loads == pytest.approx([1.0, 0.25])
    assert result.actual_rate_bps[:2] == pytest.approx([20e6, 30e6])
    assert result.failure_interference == 1
    assert result.user_satisfaction == 0.5
    assert result.interference_mw[0] == pytest.approx(2*n)
    idle = simulate_service([1, 1], [1, 0], [0, 1], power, n)
    assert idle.candidate_counts.tolist() == [1, 0]
    assert idle.is_active.tolist() == [True, False]
    assert idle.interference_mw[0] == 0
    assert idle.loads == pytest.approx([0.75, 0])
    assert idle.actual_rate_bps[0] == pytest.approx(30e6)


def test_empty_snapshot():
    result = simulate_service([0, 0], [1, 1], [0, 0], np.ones((2, 1)), 1e-9)
    assert result.active_count == result.satisfied_count == 0
    assert result.user_satisfaction is None and result.q_unlimited is None
    assert result.loads.tolist() == [0.0]
    assert result.total_rate_bps == 0


def test_m95_unrounded_mean_precision():
    assert scan_summary(np.array([0.9499, 0.9500]))['m95'] == 2
    assert scan_summary(np.array([0.95-2e-12]))['m95'] is None
    assert scan_summary(np.array([0.95]))['m95'] == 1
    assert scan_summary([0.1, 0.96], m_values=[1, 100])['m95'] == 100


def test_empty_summary_is_null_not_nan():
    assert mean_ci95([None, np.nan]) == (None, 0, None)


def test_grid_review_supports_zero_shadow():
    from rural_sim.core import theoretical_area_coverage
    cfg = SimulationConfig(shadow_std_db=0)
    sites, _ = deploy_sites(1)
    assert 0 <= theoretical_area_coverage(sites, cfg, 0.1) <= 1


def test_integer_site_order_and_square_grids():
    for k in range(1, 11):
        sites, integer_xy = deploy_sites(k*k)
        assert len(sites) == k*k
        assert np.all(sites[:-1, 1] <= sites[1:, 1])
    for m in range(1, 101):
        sites, integer_xy = deploy_sites(m)
        assert sites.shape == (m, 2)
        p = int(np.ceil(np.sqrt(m)))
        q = int(np.ceil(m/p))
        expected = sorted([(2*c+1-p, 2*r+1-q) for r in range(q) for c in range(p)],
                          key=lambda v: (v[0]**2*q*q+v[1]**2*p*p, v[0], v[1]))[:m]
        assert sorted(map(tuple, integer_xy)) == sorted(expected)


def test_phase_one_geometry_is_locked():
    # Phase one hard-codes the 10 km x 10 km square and the 20 km2 centre in the core, so the
    # configuration must refuse any other geometry instead of silently simulating a different one.
    cfg = SimulationConfig()
    assert cfg.area_side_km == 10.0 and cfg.central_area_km2 == 20.0
    base = Path(__file__).resolve().parents[1] / "configs" / "base.yaml"
    loaded = load_config(base)
    assert loaded.area_side_km == 10.0 and loaded.central_area_km2 == 20.0
    with pytest.raises(ValidationError, match="10 km"):
        SimulationConfig(area_side_km=12.0)
    with pytest.raises(ValidationError, match="20 km"):
        SimulationConfig(central_area_km2=25.0)


def test_phase_one_geometry_is_locked_from_yaml(tmp_path):
    good = tmp_path / "good.yaml"
    good.write_text("area_side_km: 10\ncentral_area_km2: 20\n", encoding="utf-8")
    cfg = load_config(good)
    assert cfg.area_side_km == 10.0 and cfg.central_area_km2 == 20.0
    for name, text in [("side.yaml", "area_side_km: 12.0\n"),
                       ("centre.yaml", "central_area_km2: 25.0\n")]:
        path = tmp_path / name
        path.write_text(text, encoding="utf-8")
        with pytest.raises(ValidationError):
            load_config(path)
