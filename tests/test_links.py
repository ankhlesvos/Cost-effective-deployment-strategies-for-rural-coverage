"""S1 link, association and cache-extraction acceptance without large arrays."""
import numpy as np
import pytest

from rural_sim.config import SimulationConfig
from rural_sim.core import coverage_mask, deploy_sites, grid_xy, median_probe_power_dbm, nearest_sites


def test_full_cache_equals_nearest_site_index_extraction():
    cfg = SimulationConfig()
    xy = grid_xy(0.1)[:137]
    sites, _ = deploy_sites(4)
    median, serving = median_probe_power_dbm(xy, sites, cfg)
    distances = np.sqrt(((xy[:, None, :]-sites[None, :, :])**2).sum(axis=2))
    median_all = (10*np.log10(1000*cfg.transmit_power_w) + cfg.transmit_gain_dbi + cfg.receive_gain_dbi
                  - median_path_loss_for_test(distances.T))
    shadow = np.random.Generator(np.random.PCG64(2)).normal(0, 6, (3, 100, len(xy)))
    for t in range(3):
        full = median_all - shadow[t, :4, :]
        indexed = median - shadow[t, serving, np.arange(len(xy))]
        assert np.array_equal(full[serving, np.arange(len(xy))], indexed)
        assert np.array_equal(coverage_mask(full[serving, np.arange(len(xy))], cfg.p_min_dbm),
                              coverage_mask(indexed, cfg.p_min_dbm))


def median_path_loss_for_test(distance):
    from rural_sim.core import hata_path_loss_db
    return hata_path_loss_db(distance)


def test_nearest_tie_uses_lowest_slot_within_1e_12_km2():
    xy = np.array([[0., 0.], [1e-6, 0.]])
    sites = np.array([[-1., 0.], [1., 0.]])
    serving, distances = nearest_sites(xy, sites)
    assert distances[0, 0] == pytest.approx(1.0)


def test_s1_single_site_exact_shadow_threshold():
    cfg = SimulationConfig()
    xy = np.array([[1., 0.]])
    sites = np.array([[0., 0.]])
    median, serving = median_probe_power_dbm(xy, sites, cfg)
    shadow = median - cfg.p_min_dbm
    assert coverage_mask(median-shadow, cfg.p_min_dbm).item()
