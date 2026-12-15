"""Small-cache end-to-end regression for associations and empty snapshots."""
import sqlite3
from pathlib import Path
import numpy as np
import pandas as pd
import pytest

from rural_sim.cache import ensure_cache
from rural_sim.cli import main
from rural_sim.config import SimulationConfig
from rural_sim.core import run_deployment
from rural_sim.runner import execute_run, report, threshold_neighbourhood, verify_run


def test_small_cache_end_to_end_and_report(tmp_path: Path):
    cfg = SimulationConfig(snapshot_count=2, max_sites=4, grid_spacing_m=1000.0)
    cache = ensure_cache(cfg, tmp_path / "cache")
    result = run_deployment(4, cfg, cache)
    assert result["probability"].shape == result["binary_t0"].shape == (10, 10)
    assert len(result["loads"]) == 8
    # Force an empty activation mask in a separate tiny test cache.
    empty_cache = ensure_cache(cfg, tmp_path / "empty_cache")
    activation = np.load(empty_cache.activation_u_path)
    activation[:] = 1
    with empty_cache.activation_u_path.open("wb") as f:
        np.save(f, activation)
    with empty_cache.activation_mask_path.open("wb") as f:
        np.save(f, activation < cfg.activation_probability)
    manifest = empty_cache.manifest
    from rural_sim.cache import _array_record
    manifest["files"]["activation_u"] = {
        **_array_record(empty_cache.activation_u_path),
        "activation_probability": cfg.activation_probability,
    }
    manifest["files"]["activation_mask"] = {
        repr(cfg.activation_probability): {
            **_array_record(empty_cache.activation_mask_path),
            "predicate": "activation_u < activation_probability",
            "activation_probability": cfg.activation_probability,
        }
    }
    import json
    (empty_cache.path / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    # The rewritten manifest must still satisfy the cache contract checks.
    reloaded = ensure_cache(cfg, tmp_path / "empty_cache")
    assert reloaded.activation_mask_path == empty_cache.activation_mask_path
    empty = run_deployment(4, cfg, empty_cache)
    assert all(r["active_count"] == 0 and r["user_satisfaction"] is None and r["q_unlimited"] is None
               for r in empty["snapshots"])
    assert np.allclose([r["area_coverage"] for r in result["snapshots"]],
                       [r["area_coverage"] for r in empty["snapshots"]])
    assert all(r["load_fraction"] == 0 for r in empty["loads"])
    execute_run(cfg, cache, tmp_path / "run", [1, 4], [0, 1])
    assert (tmp_path / "run/run_manifest.json").is_file()
    report(tmp_path / "run")
    assert len(list((tmp_path / "run/exports").glob("*.csv"))) == 6
    exported = pd.read_csv(tmp_path / "run/exports/summary.csv")
    for column in ["population_minus_area_mean", "population_minus_area_ci95_half_width",
                   "idle_fraction", "mean_throughput_mbps"]:
        assert column in exported
    report(tmp_path / "run", publish=tmp_path / "published")
    published = {path.name for path in (tmp_path / "published").iterdir()}
    assert len(published) == 8 and "loads.csv" not in published


def test_checksum_and_scope_guard(tmp_path: Path):
    cfg = SimulationConfig(snapshot_count=2, max_sites=4, grid_spacing_m=1000.0)
    cache = ensure_cache(cfg, tmp_path / "cache")
    run_dir = execute_run(cfg, cache, tmp_path / "run", [1, 4], [0, 1])
    verify_run(run_dir)
    db = sqlite3.connect(run_dir / "results.sqlite")
    db.execute("UPDATE loads SET load_fraction=0.5 WHERE m=1")
    db.commit()
    with pytest.raises(RuntimeError, match="Corrupt M=1"):
        verify_run(run_dir)
    # A resume must notice the altered rows and recompute that deployment.
    execute_run(cfg, cache, run_dir, [1, 4], [0, 1], resume=True)
    verify_run(run_dir)
    db.execute("INSERT INTO summary VALUES ('other','cfg',1,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0)")
    db.commit()
    with pytest.raises(RuntimeError, match="Unexpected"):
        verify_run(run_dir)
    db.close()


def test_full_scan_requires_explicit_approval():
    with pytest.raises(SystemExit, match="approved"):
        main(["run"])


def test_threshold_neighbourhood_reports_interval_overlap():
    # rows are (m, mean, ci_half_width); M95 is the centre row.
    rows = [(8, 0.935, 0.001), (9, 0.974, 0.001), (10, 0.946, 0.001)]
    assert threshold_neighbourhood(rows, 1, 2, 9) == [
        [8, 0.934, 0.936, False], [9, 0.973, 0.975, True], [10, 0.945, 0.947, False]]
    overlapping = [(8, 0.974, 0.001), (9, 0.975, 0.001)]
    assert threshold_neighbourhood(overlapping, 1, 2, 9) == [
        [8, 0.973, 0.975, True], [9, 0.974, 0.976, True]]
    assert threshold_neighbourhood(rows, 1, 2, None) == []
