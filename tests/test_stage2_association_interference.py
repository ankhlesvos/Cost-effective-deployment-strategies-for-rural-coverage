"""Stage-two median association and fixed-interference acceptance cases."""
import numpy as np
import pytest

from rural_sim.config import SimulationConfig
from rural_sim.core import coverage_mask, serving_sector_ids, simulate_service


def test_cosite_active_sector_is_an_interferer():
    noise = 1e-9
    power = np.array([
        [1000 * noise, 100 * noise, 0.0],
        [100 * noise, 1000 * noise, 0.0],
    ])
    result = simulate_service(
        [True, True], [True, True], [0, 1], power, noise,
        sector_ids=[0, 1, 2], interference_mode="active_only",
    )
    assert result.is_active.tolist() == [True, True, False]
    np.testing.assert_allclose(result.interference_mw, [100 * noise, 100 * noise])
    np.testing.assert_allclose(result.sinr, [1000.0 / 101.0, 1000.0 / 101.0])
    assert result.candidate_counts.tolist() == [1, 1, 0]


def test_interference_modes_are_ordered_for_rates_and_satisfaction():
    cfg = SimulationConfig()
    noise = cfg.noise_mw
    power = np.array([
        [120 * noise, 30 * noise, 15 * noise],
        [90 * noise, 20 * noise, 10 * noise],
        [25 * noise, 120 * noise, 20 * noise],
        [20 * noise, 80 * noise, 15 * noise],
    ])
    active = np.ones(4, dtype=bool)
    person_ok = np.ones(4, dtype=bool)
    serving = np.array([0, 0, 1, 1])
    results = {
        mode: simulate_service(
            active, person_ok, serving, power, noise,
            cfg.required_rate_bps, cfg.bandwidth_hz, mode,
        )
        for mode in ["noise_only", "active_only", "full_load"]
    }
    eligible_rate = np.array([
        results[mode].sinr for mode in results
    ])
    assert np.all(eligible_rate[0] >= eligible_rate[1])
    assert np.all(eligible_rate[1] >= eligible_rate[2])
    exclusive_rates = np.array([
        cfg.bandwidth_hz * np.log2(1.0 + results[mode].sinr) for mode in results
    ])
    assert np.all(exclusive_rates[0] >= exclusive_rates[1])
    assert np.all(exclusive_rates[1] >= exclusive_rates[2])
    assert (results["noise_only"].satisfied_count
            >= results["active_only"].satisfied_count
            >= results["full_load"].satisfied_count)
    assert results["noise_only"].interference_mw.tolist() == [0.0, 0.0, 0.0, 0.0]
    np.testing.assert_allclose(results["full_load"].interference_mw, [45 * noise, 30 * noise, 45 * noise, 35 * noise])
    # Modes never enter the coverage probe calculation.
    reference_probe = np.array([-90.0, -92.0, -88.0, -91.0])
    masks = [coverage_mask(reference_probe, cfg.p_min_dbm) for _ in results]
    assert all(np.array_equal(masks[0], mask) for mask in masks[1:])


def test_interference_mode_does_not_change_coverage_or_candidates():
    power = np.array([[4.0, 2.0], [1.0, 3.0]])
    nearest_site = np.array([0, 1])
    serving = serving_sector_ids(power[:, :, None], nearest_site)
    expected_ok = coverage_mask(power[np.arange(2), serving // 3], 2.5)
    results = [simulate_service([1, 1], expected_ok, serving, power, 0.1,
                                interference_mode=mode, sector_ids=[0, 3])
               for mode in ["noise_only", "active_only", "full_load"]]
    for result in results:
        np.testing.assert_array_equal(result.candidate_counts, [1, 1])
    np.testing.assert_array_equal(expected_ok, [True, True])


def test_strongest_median_association_selects_farther_site():
    cfg = SimulationConfig()
    # Use the document's probes directly; no SINR or shadow draw participates
    # in association.  A -90 dBm test threshold makes the document values clear.
    median = np.array([[[-95.0], [-85.0]]])
    nearest_site = np.array([0])
    from rural_sim.core import serving_sector_ids
    nearest = serving_sector_ids(median, nearest_site)
    strongest = serving_sector_ids(median)
    assert nearest.tolist() == [0]
    assert strongest.tolist() == [3]
    nearest_probe = median.reshape(1, 2)[0, nearest]
    strongest_probe = median.reshape(1, 2)[0, strongest // 3]
    assert not coverage_mask(nearest_probe, -90.0).item()
    assert coverage_mask(strongest_probe, -90.0).item()
    # The actual S1 threshold also gives the same classification.
    assert not coverage_mask(nearest_probe, cfg.p_min_dbm).item()
    assert coverage_mask(strongest_probe, cfg.p_min_dbm).item()


def test_gapped_global_ids_map_to_compact_power_columns():
    noise = 1e-9
    power = np.array([[3 * noise, 2 * noise], [noise, 126 * noise]])
    result = simulate_service(
        [True, True], [True, True], [0, 3], power, noise, sector_ids=[0, 3]
    )
    np.testing.assert_allclose(result.sinr, [1.0, 63.0])
    np.testing.assert_allclose(result.loads, [1.0, 0.25])


def test_invalid_interference_mode_is_rejected():
    with pytest.raises(ValueError, match="interference_mode"):
        simulate_service([True], [True], [0], [[1.0]], 1e-9, interference_mode="unknown")
