"""Small-cache end-to-end regression for associations and empty snapshots."""
from pathlib import Path
import numpy as np
from rural_sim.cache import ensure_cache
from rural_sim.config import SimulationConfig
from rural_sim.core import run_deployment
from rural_sim.runner import execute_run, report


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
    for key in ["activation_u", "activation_mask"]:
        manifest["files"][key] = {**_array_record(getattr(empty_cache, f"{key}_path")),
                                  "activation_probability": cfg.activation_probability}
    import json
    (empty_cache.path / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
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
