"""Small-cache end-to-end regression for associations and empty snapshots."""
import json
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


def _tiny_run(tmp_path: Path, name: str = "run") -> Path:
    cfg = SimulationConfig(snapshot_count=2, max_sites=4, grid_spacing_m=1000.0)
    cache = ensure_cache(cfg, tmp_path / "cache")
    return execute_run(cfg, cache, tmp_path / name, [1, 4], [0, 1])


def _rewrite_manifest(run_dir: Path, **changes) -> None:
    manifest_path = run_dir / "run_manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest.update(changes)
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")


def test_publish_accepts_a_verified_run(tmp_path: Path):
    run_dir = _tiny_run(tmp_path)
    target = tmp_path / "published"
    report(run_dir, publish=target)
    published = {path.name for path in target.iterdir()}
    assert len(published) == 8 and "loads.csv" not in published
    verify_run(run_dir)


@pytest.mark.parametrize("status", ["incomplete", "running"])
def test_publish_rejects_an_incomplete_run(tmp_path: Path, status: str):
    run_dir = _tiny_run(tmp_path)
    _rewrite_manifest(run_dir, status=status)
    target = tmp_path / "published"
    with pytest.raises(RuntimeError, match="not complete"):
        report(run_dir, publish=target)
    # The check runs before any export or copy: nothing may exist afterwards.
    assert not target.exists()
    assert not (run_dir / "exports").exists()


def test_publish_rejects_a_corrupt_run(tmp_path: Path):
    run_dir = _tiny_run(tmp_path)
    db = sqlite3.connect(run_dir / "results.sqlite")
    db.execute("UPDATE loads SET load_fraction=0.5 WHERE m=1")
    db.commit()
    db.close()
    target = tmp_path / "published"
    with pytest.raises(RuntimeError, match="Corrupt"):
        report(run_dir, publish=target)
    assert not target.exists()
    assert not (run_dir / "exports").exists()


def test_publish_rejects_a_foreign_manifest(tmp_path: Path):
    run_dir = _tiny_run(tmp_path)
    target = tmp_path / "published"
    _rewrite_manifest(run_dir, run_id="another-run")
    with pytest.raises(RuntimeError, match="run_id"):
        report(run_dir, publish=target)
    assert not target.exists()
    assert not (run_dir / "exports").exists()


def test_publish_rejects_an_invalid_cache_path(tmp_path: Path):
    run_dir = _tiny_run(tmp_path)
    target = tmp_path / "published"
    stray = tmp_path / "shadow_grid_100m.npy"
    stray.write_bytes(b"not a directory")
    for cache_path in [str(stray), str(tmp_path / "missing_cache"), ""]:
        _rewrite_manifest(run_dir, cache_path=cache_path)
        with pytest.raises(RuntimeError, match="cache_path"):
            report(run_dir, publish=target)
        assert not target.exists()
        assert not (run_dir / "exports").exists()


def _tiny_run_under_artifacts(tmp_path: Path) -> Path:
    """A run shaped like <root>/artifacts/<name>, with its cache under <root>/artifacts/cache."""
    cfg = SimulationConfig(snapshot_count=2, max_sites=4, grid_spacing_m=1000.0)
    cache = ensure_cache(cfg, tmp_path / "artifacts" / "cache")
    return execute_run(cfg, cache, tmp_path / "artifacts" / "run", [1, 4], [0, 1])


def test_relative_cache_path_verifies_from_another_directory(tmp_path: Path, monkeypatch):
    run_dir = _tiny_run_under_artifacts(tmp_path)
    # A real run records 'artifacts/cache/<id>'; the manifest written above holds the absolute
    # tmp_path form, so write the relative shape by hand to exercise the resolution.
    cache_id = json.loads((run_dir / "run_manifest.json").read_text(encoding="utf-8"))["cache_id"]
    relative = f"artifacts/cache/{cache_id}"
    _rewrite_manifest(run_dir, cache_path=relative)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    # The recorded value alone is meaningless here: only the run-relative resolution finds it.
    assert not Path(relative).is_dir()
    target = tmp_path / "published"
    report(run_dir, publish=target)
    assert len({path.name for path in target.iterdir()}) == 8
    verify_run(run_dir)


def test_missing_relative_cache_path_is_rejected_from_another_directory(tmp_path: Path, monkeypatch):
    run_dir = _tiny_run_under_artifacts(tmp_path)
    _rewrite_manifest(run_dir, cache_path="artifacts/cache/does-not-exist")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    target = tmp_path / "published"
    with pytest.raises(RuntimeError, match="existing cache directory"):
        report(run_dir, publish=target)
    assert not target.exists()
    assert not (run_dir / "exports").exists()


def test_rejected_publish_leaves_an_existing_target_untouched(tmp_path: Path):
    run_dir = _tiny_run(tmp_path)
    target = tmp_path / "published"
    target.mkdir()
    (target / "sentinel.txt").write_text("keep", encoding="utf-8")
    _rewrite_manifest(run_dir, status="incomplete")
    with pytest.raises(RuntimeError, match="not complete"):
        report(run_dir, publish=target)
    assert [path.name for path in target.iterdir()] == ["sentinel.txt"]
    assert not (run_dir / "exports").exists()


def test_notebook_final_cell_is_authorised_and_content_addressed():
    notebook_path = Path(__file__).resolve().parents[1] / "notebooks" / "phase1_validation.ipynb"
    notebook = json.loads(notebook_path.read_text(encoding="utf-8"))
    source = "".join(notebook["cells"][-1]["source"])
    assert "--approved" in source
    assert "default_run_dir" in source
    assert "artifacts/baseline" not in source
