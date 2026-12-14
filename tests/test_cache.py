import hashlib
import json
from pathlib import Path

import numpy as np

from rural_sim.cache import ensure_cache
from rural_sim.config import SimulationConfig, load_config, resolved_config


def small_config(**changes) -> SimulationConfig:
    values = dict(snapshot_count=3, max_sites=2, population_count=10, grid_spacing_m=5000.0)
    return SimulationConfig(**(values | changes))


def rng(cfg: SimulationConfig, k: int) -> np.random.Generator:
    return np.random.Generator(
        np.random.PCG64(np.random.SeedSequence(cfg.master_seed, spawn_key=(0, k)))
    )


def test_config_thresholds_and_yaml() -> None:
    cfg = load_config(Path(__file__).parents[1] / "configs" / "base.yaml")
    assert cfg == SimulationConfig()
    assert np.isclose(cfg.noise_dbm, -93.9897000433602)
    assert np.isclose(cfg.noise_mw, 10 ** (-93.9897000433602 / 10))
    assert np.isclose(cfg.p_min_dbm, -91.3688893575869)
    assert cfg.model_copy(update={"required_rate_bps": 50e6}).p_min_dbm > cfg.p_min_dbm
    resolved = resolved_config(cfg)
    assert resolved["noise_dbm"] == cfg.noise_dbm
    assert resolved["noise_mw"] == cfg.noise_mw
    assert resolved["p_min_dbm"] == cfg.p_min_dbm
    json.dumps(resolved, allow_nan=False)
    assert resolved["config_hash"] != resolved_config(
        cfg.model_copy(update={"transmit_power_w": 20.0})
    )["config_hash"]


def test_population_and_all_stream_paths(tmp_path: Path) -> None:
    cfg = small_config()
    cache = ensure_cache(cfg, tmp_path)
    assert cache.activation_mask_path.name == "activation_a005.npy"
    assert cache.grid_shadow_path.name == "shadow_grid_5000m.npy"
    xy = np.load(cache.residents_path)
    central_count = round(cfg.population_count * cfg.central_population_fraction)
    expected_rng = rng(cfg, 0)
    half_central = np.sqrt(20) / 2
    rectangles = np.array([
        [-5, 5, -5, -half_central], [-5, 5, half_central, 5],
        [-5, -half_central, -half_central, half_central],
        [half_central, 5, -half_central, half_central],
    ])
    areas = np.array([10 * (5 - half_central)] * 2 + [(5 - half_central) * 2 * half_central] * 2)
    expected = np.empty_like(xy)
    for i in range(10):
        bounds = (
            [-half_central, half_central, -half_central, half_central]
            if i < central_count else rectangles[expected_rng.choice(4, p=areas / 80)]
        )
        x_lo, x_hi, y_lo, y_hi = bounds
        expected[i] = [expected_rng.uniform(x_lo, x_hi), expected_rng.uniform(y_lo, y_hi)]
    np.testing.assert_array_equal(xy, expected)
    assert np.all(np.abs(xy[:central_count]) <= half_central)
    assert np.all(np.max(np.abs(xy[central_count:]), axis=1) >= half_central)
    np.testing.assert_array_equal(
        np.load(cache.activation_u_path), rng(cfg, 1).random((3, 10))
    )
    np.testing.assert_array_equal(
        np.load(cache.activation_mask_path),
        np.load(cache.activation_u_path) < cfg.activation_probability,
    )
    for k, path, locations in [
        (2, cache.resident_shadow_path, 10), (3, cache.grid_shadow_path, 4)
    ]:
        expected_shadow = rng(cfg, k).normal(0, cfg.shadow_std_db, (3, 2, locations))
        np.testing.assert_array_equal(np.load(path), expected_shadow)
        assert np.load(path, mmap_mode="r").dtype == np.float64


def test_manifest_reuse_and_grid_independence(tmp_path: Path) -> None:
    cfg = small_config()
    first = ensure_cache(cfg, tmp_path)
    before = {p: p.read_bytes() for p in [
        first.residents_path, first.activation_u_path, first.activation_mask_path,
        first.resident_shadow_path, first.grid_shadow_path,
    ]}
    assert ensure_cache(cfg, tmp_path).manifest == first.manifest
    assert before == {p: p.read_bytes() for p in before}
    assert first.manifest["generation_order"] == [
        "population", "activation", "resident_shadow", "grid_shadow"
    ]
    assert first.manifest["seeds"]["population"]["spawn_key"] == [0, 0]
    assert first.manifest["seeds"]["grid_shadow"]["spawn_key"] == [0, 3]
    assert first.manifest["cache_contract"]["population"]["count"] == 10
    assert first.manifest["cache_contract"]["population"]["layout_id"] == "80_20:20261213"
    assert first.manifest["cache_contract"]["shapes"]["resident_shadow"] == [3, 2, 10]
    for name, record in first.manifest["files"].items():
        path = getattr(first, f"{name}_path")
        assert record["shape"] == list(np.load(path, mmap_mode="r").shape)
        assert record["sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()

    other_grid = ensure_cache(small_config(grid_spacing_m=2500.0), tmp_path)
    assert other_grid.cache_id != first.cache_id
    np.testing.assert_array_equal(
        np.load(other_grid.resident_shadow_path), np.load(first.resident_shadow_path)
    )
    other_activity = ensure_cache(small_config(activation_probability=0.1), tmp_path)
    assert other_activity.cache_id == first.cache_id
    np.testing.assert_array_equal(
        np.load(other_activity.activation_u_path), np.load(first.activation_u_path)
    )
    assert other_activity.activation_mask_path != first.activation_mask_path
    assert not np.any(np.load(first.activation_mask_path) & ~np.load(other_activity.activation_mask_path))
    for name in ["residents", "activation_u", "resident_shadow", "grid_shadow"]:
        assert first.manifest["files"][name] == other_activity.manifest["files"][name]
    assert other_activity.manifest["files"]["activation_mask"]["activation_probability"] == 0.1
    other_population = ensure_cache(small_config(layout_seed=20261214), tmp_path)
    assert other_population.cache_id != first.cache_id
    np.testing.assert_array_equal(
        np.load(other_population.resident_shadow_path), np.load(first.resident_shadow_path)
    )


def test_cache_rejects_corruption(tmp_path: Path) -> None:
    import pytest
    cache = ensure_cache(small_config(), tmp_path)
    with cache.residents_path.open("r+b") as stream:
        stream.seek(-1, 2)
        byte = stream.read(1)
        stream.seek(-1, 2)
        stream.write(bytes([byte[0] ^ 1]))
    with pytest.raises(RuntimeError, match="checksum"):
        ensure_cache(small_config(), tmp_path)
