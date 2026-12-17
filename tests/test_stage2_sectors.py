"""Stage-two antenna, power, configuration and S1 regression checks."""
import hashlib
import json
from pathlib import Path

import numpy as np
import pytest
from pydantic import ValidationError

from rural_sim.cache import _cache_contract, ensure_cache
from rural_sim.config import SimulationConfig, load_config, resolved_config
from rural_sim.core import (
    coverage_mask,
    grid_xy,
    link_power_dbm_all,
    run_deployment,
    sector_gain_dbi,
    serving_sector_ids,
    site_electric_power_w,
    site_power_w,
)


ROOT = Path(__file__).resolve().parents[1]


def _digest(contract):
    return hashlib.sha256(
        json.dumps(contract, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def test_s2_power_eirp_and_coverage_superset():
    s1 = SimulationConfig()
    s2 = SimulationConfig(scheme="S2", transmit_power_w=120.0)
    xy = grid_xy(0.1)
    sites = np.array([[0.0, 0.0]])
    rng = np.random.Generator(np.random.PCG64(814))
    shadow = rng.normal(0.0, 6.0, (len(sites), len(xy)))
    p1 = link_power_dbm_all(xy, sites, s1, shadow)[:, 0, 0]
    p2 = link_power_dbm_all(xy, sites, s2, shadow)[:, 0, 0]
    np.testing.assert_allclose(p2 - p1, 10 * np.log10(3), rtol=1e-9, atol=1e-9)
    assert 10 * np.log10(1000 * s2.transmit_power_w) + s2.transmit_gain_dbi == pytest.approx(
        58.7918, abs=5e-5
    )
    assert np.all(coverage_mask(p2, s2.p_min_dbm) >= coverage_mask(p1, s1.p_min_dbm))


def test_s3_power_conservation_and_s2_load_endpoints():
    s3 = SimulationConfig(scheme="S3")
    loads = np.array([1.0, 0.5, 0.0])
    assert site_power_w(loads, s3) == 60.0
    assert site_electric_power_w(loads, s3) == 672.0
    assert site_power_w(np.ones(3), s3) == 120.0
    s2 = SimulationConfig(scheme="S2", transmit_power_w=120.0)
    assert [site_electric_power_w(np.array([load]), s2) for load in [0, 0.5, 1]] == [
        130.0, 412.0, 694.0
    ]


def test_sector_pattern_clamp_symmetry_and_monotonicity():
    theta = np.linspace(0, 180, 1801)
    gains = sector_gain_dbi(theta)
    assert sector_gain_dbi(0.0) == 15.0
    assert sector_gain_dbi(60.0) == pytest.approx(15.0 - 12.0 * (60.0 / 65.0) ** 2)
    assert sector_gain_dbi(180.0) == -10.0
    np.testing.assert_allclose(gains, sector_gain_dbi(-theta))
    assert np.all(np.diff(gains) <= 0)


def test_s3_boundary_tie_uses_lowest_local_id():
    cfg = SimulationConfig(scheme="S3")
    xy = np.array([[np.cos(np.pi / 3), np.sin(np.pi / 3)]])
    median = link_power_dbm_all(xy, np.array([[0.0, 0.0]]), cfg, np.zeros((1, 1)))
    assert median[0, 0, 0] == pytest.approx(median[0, 0, 1], abs=1e-12)
    assert serving_sector_ids(median, np.array([0])).tolist() == [0]
    assert serving_sector_ids(median).tolist() == [0]


def test_scheme_validation_resolved_fields_and_cache_identity():
    with pytest.raises(ValidationError, match="S2 requires transmit_power_w"):
        SimulationConfig(scheme="S2", transmit_power_w=40.0)
    with pytest.raises(ValidationError, match="S3 requires transmit_power_w"):
        SimulationConfig(scheme="S3", transmit_power_w=120.0)
    configs = [
        SimulationConfig(),
        SimulationConfig(scheme="S2", transmit_power_w=120.0),
        SimulationConfig(scheme="S3"),
    ]
    assert [cfg.sectors_per_site for cfg in configs] == [1, 1, 3]
    for cfg in configs:
        resolved = resolved_config(cfg)
        assert resolved["scheme"] == cfg.scheme
        assert resolved["sectors_per_site"] == cfg.sectors_per_site
    digests = {_digest(_cache_contract(cfg)) for cfg in configs}
    assert len(digests) == 1
    assert len({resolved_config(cfg)["config_hash"] for cfg in configs}) == 3


def test_default_and_base_yaml_hashes_are_unchanged():
    # The added derived fields are visible in JSON but excluded from the legacy
    # S1 hash payload, preserving all published phase-one run identities.
    assert resolved_config(SimulationConfig())["config_hash"] == (
        "cd1db356cea7efea0785d23efa6a4d775e7a325d1446f1cab8a5619eabd54231"
    )
    assert resolved_config(load_config(ROOT / "configs" / "base.yaml"))["config_hash"] == (
        "cd1db356cea7efea0785d23efa6a4d775e7a325d1446f1cab8a5619eabd54231"
    )


def test_s1_tiny_deployment_is_bit_identical_to_prechange_reference(tmp_path):
    reference_path = ROOT / "artifacts" / "stage2_ref" / "s1_tiny.npy"
    historical = np.loadtxt(ROOT / "reference/s1_crosscheck/s1_tiny_63768a6.csv",
                            delimiter=",", skiprows=1)
    if reference_path.is_file():
        np.testing.assert_array_equal(np.load(reference_path), historical)
    kwargs = dict(snapshot_count=2, max_sites=4, grid_spacing_m=1000.0)
    implicit = SimulationConfig(**kwargs)
    explicit = SimulationConfig(**kwargs, scheme="S1")
    assert resolved_config(implicit) == resolved_config(explicit)
    implicit_result = run_deployment(4, implicit, ensure_cache(implicit, tmp_path / "implicit"))
    explicit_result = run_deployment(4, explicit, ensure_cache(explicit, tmp_path / "explicit"))
    for key in ["snapshots", "loads", "probability", "binary_t0", "actual_rate_bps_active"]:
        if isinstance(implicit_result[key], np.ndarray):
            np.testing.assert_array_equal(implicit_result[key], explicit_result[key])
        else:
            assert implicit_result[key] == explicit_result[key]
    rows = np.array([
        [row["m"], row["snapshot_id"], row["sector_id"], row["candidate_count"],
         row["is_active"], row["load_fraction"]]
        for row in implicit_result["loads"]
    ])
    np.testing.assert_array_equal(rows, historical)
    assert [row["sector_id"] for row in implicit_result["loads"][:4]] == [0, 3, 6, 9]
    assert [meta["sector_id"] for meta in implicit_result["sector_meta"]] == [0, 3, 6, 9]


@pytest.mark.parametrize("mode", ["noise_only", "active_only", "full_load"])
@pytest.mark.parametrize("association", ["nearest", "strongest"])
def test_s3_deployment_metadata_and_mode_coverage(tmp_path, association, mode):
    kwargs = dict(snapshot_count=2, max_sites=4, grid_spacing_m=1000.0,
                  scheme="S3", association_rule=association)
    reference = run_deployment(4, SimulationConfig(**kwargs), ensure_cache(SimulationConfig(**kwargs), tmp_path / "cache"))
    result = run_deployment(4, SimulationConfig(**kwargs, interference_mode=mode),
                            ensure_cache(SimulationConfig(**kwargs), tmp_path / "cache"))
    assert [row["sector_id"] for row in result["sector_meta"]] == list(range(12))
    assert len(result["loads"]) == 24
    np.testing.assert_array_equal(result["probability"], reference["probability"])
    np.testing.assert_array_equal(result["binary_t0"], reference["binary_t0"])
    assert [row["area_coverage"] for row in result["snapshots"]] == [
        row["area_coverage"] for row in reference["snapshots"]]
    assert [row["population_coverage"] for row in result["snapshots"]] == [
        row["population_coverage"] for row in reference["snapshots"]]
