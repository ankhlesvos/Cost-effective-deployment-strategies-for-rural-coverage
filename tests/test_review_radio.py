import numpy as np
import pandas as pd
import pytest

from rural_sim import core, cli
from rural_sim.cache import ensure_cache
from rural_sim.config import SimulationConfig, resolved_config
from rural_sim.runner import execute_run


@pytest.mark.parametrize("scheme", ["S1", "S2", "S3"])
def test_shadow_changes_serving_site_every_frame(tmp_path, scheme):
    cfg = SimulationConfig(scheme=scheme, transmit_power_w=120 if scheme=="S2" else 40,
                           snapshot_count=2, max_sites=2, association_rule="strongest",
                           grid_spacing_m=200, activation_probability=.99)
    cache = ensure_cache(cfg, tmp_path/"cache")
    for path in (cache.grid_shadow_path, cache.resident_shadow_path):
        y = np.load(path, mmap_mode="r+")
        y[:] = 200
        y[0, 1] = -100
        y[1, 0] = -100
        y.flush()
    result = core.run_deployment(2, cfg, cache)
    for t, row in enumerate(result["snapshots"]):
        assert row["area_coverage"] == row["population_coverage"] == 1
        used = {r["sector_id"]//3 for r in result["loads"] if r["snapshot_id"]==t and r["is_active"]}
        assert used == {1-t}


def test_classic_only_changes_cm():
    d = np.array([.1, 1., 10.])
    diff = core.hata_path_loss_db(d) - core.hata_path_loss_db(d, propagation="classic")
    np.testing.assert_allclose(diff, 30.1532, atol=.0001)
    cfg = SimulationConfig()
    assert resolved_config(cfg)["config_hash"].startswith("cd1db356")
    assert resolved_config(cfg)["config_hash"] != resolved_config(SimulationConfig(propagation="classic"))["config_hash"]


@pytest.mark.parametrize("exp,n", [("population",4),("propagation",6)])
def test_paired_scope(tmp_path, exp, n):
    base = SimulationConfig(snapshot_count=2, max_sites=4, grid_spacing_m=1000)
    entries = cli.experiment_entries(exp, base)
    assert len(entries) == n
    runs = {}
    for entry, cfg in entries:
        assert entry.m_values == [1,4,16,64]
        cache = ensure_cache(cfg, tmp_path/"cache")
        runs[entry.variant] = execute_run(cfg, cache, tmp_path/entry.variant, [1], [0,1],
                                         experiment=exp, variant=entry.variant)
    out = cli.compare_experiment(exp, base, runs, tmp_path)
    assert set(pd.read_csv(out/"paired_differences.csv").n) == {2}
    assert len(pd.read_csv(out/"domain.csv")) == n
    if exp == "population":
        assert len(pd.read_csv(out/"periphery.csv")) == 2
    else:
        assert len(pd.read_csv(out/"propagation_diagnostics.csv")) == n


def test_population_preflight_preserves_nonpopulation_streams(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    base = SimulationConfig(snapshot_count=2, max_sites=4, grid_spacing_m=1000)
    entries = cli._prepare_entries("population", base, None)
    assert len({cache.cache_id for _, _, cache in entries}) == 2
    for key in ("activation_u", "grid_shadow", "resident_shadow"):
        assert len({cache.manifest["files"][key]["sha256"] for _,_,cache in entries}) == 1


def test_domain_denominators_and_boundaries():
    from rural_sim.diagnostics import domain_counts, spatial_diagnostics
    assert domain_counts(np.array([0,1,400,401]), "x") == dict(
        x_n=4, x_near=1, x_beyond=1, x_near_fraction=.25, x_beyond_fraction=.25)
    for spacing, expected in [(100,1936),(50,8100)]:
        xy = core.grid_xy(spacing/1000)
        outside = (abs(xy) > np.sqrt(5)).any(axis=1)
        result = spatial_diagnostics(core.deploy_sites(4)[0], xy[:5],
                                     SimulationConfig(grid_spacing_m=spacing), outside)
        assert result["outer_cells"] == len(xy)-expected
        assert result["outer_area"] == 1 and result["resident_site_n"] == 20


def test_strongest_probe_tie_and_blocks():
    med = np.array([[[0., -1, -2], [1.,0.,-1.]]]*5)
    y = np.array([[0.]*5, [1.-5e-10, 0, 3, 0, 1]])
    np.testing.assert_array_equal(core.strongest_probe(med,y,chunk=2), [0,1,0,1,0])


def test_reference_shadowed_frame(tmp_path):
    cfg = SimulationConfig(snapshot_count=1, association_rule="strongest")
    frame = core.run_deployment(4, cfg, ensure_cache(cfg, tmp_path/"cache"))["snapshots"][0]
    assert (frame["area_coverage"],frame["population_coverage"]) == (.9165,.953)
    assert [frame[k] for k in ("active_count","satisfied_count","failure_coverage",
                               "failure_interference","failure_resources")] == [62,10,2,20,30]


def test_documented_sensitivity_registry():
    import yaml
    from pathlib import Path
    spec = yaml.safe_load((Path(__file__).resolve().parents[1]/"configs/stage3.yaml").read_text())
    for name in ("population", "propagation"):
        assert [e.variant for e in cli.EXPERIMENTS[name]] == spec["sensitivities"][name]
        assert all(e.m_values == spec["sensitivities"]["m_values"] for e in cli.EXPERIMENTS[name])
