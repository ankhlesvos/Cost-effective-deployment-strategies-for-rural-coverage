"""Independent endpoints and decision counterexamples from §§5.5, 7, 8.1."""
import numpy as np
import pandas as pd
import pytest
from rural_sim.economics import costs, target_table, budget_table, scenarios


def inputs():
    return pd.DataFrame(dict(scheme=["S1"]*2+["S2"]*3+["S3"], m=[1]*6,
                             sectors=[1]*5+[3], height_m=[30]*6,
                             rf_w=[0,40,0,60,120,60], mean_satisfied=[0,2,0,4,5,6]))


def test_energy_equations():
    frame = costs(inputs())
    np.testing.assert_allclose(frame.power_w, [130,318,130,412,694,672])
    np.testing.assert_allclose(frame.kwh_year, [1138.8,1962.24,1138.8,2373.96,3609.12,4651.56])
    np.testing.assert_allclose(frame.capex, [2.5,2.5,3,3,3,5])
    assert frame.opex_year[0] == pytest.approx(.34388)
    assert frame.tco[0] == pytest.approx(5.155350207448073)
    assert np.isnan(frame.w_per_satisfied[0]) and np.isnan(frame.cu_per_satisfied[0])
    assert frame.w_per_satisfied[1] == 159


def test_single_factor():
    assert len(list(scenarios())) == 23
    for name, scale in scenarios():
        shifted = costs(inputs(), name, scale)
        if name.startswith("s2_"):
            np.testing.assert_array_equal(shifted.tco.iloc[[0,1,5]], costs(inputs()).tco.iloc[[0,1,5]])
    assert costs(inputs(),"s2_radio",.7).capex[2] == pytest.approx(2.7)
    assert costs(inputs(),"s2_static",1.3).power_w[2] == pytest.approx(169)
    assert costs(inputs(),"s2_slope",.7).power_w[4] == pytest.approx(130+3.29*120)


def test_decisions():
    frame = pd.DataFrame(dict(strategy=["A","B","C"], m=[3,2,1], tco=[10.,10.,20.],
                              area_mean=[.95,.9499,.97], population_mean=[.96,.96,.96+1e-11],
                              satisfaction_mean=[.7,.8,.9], power_w=[1.,2.,3.]))
    targets = target_table(frame).set_index("target")
    assert targets.loc["area","min_m"] == 1 and targets.loc["area","strategy"] == "A"
    assert not targets.loc["joint","feasible"]
    budgets = budget_table(frame, [5,25])
    assert not budgets[budgets.budget==5].feasible.any()
    assert budgets[budgets.budget==25].set_index("metric").strategy.to_dict() == {
        "population":"B","satisfaction":"C"}


def test_full_scan_approval_guard():
    from rural_sim.delivery import batch
    with pytest.raises(SystemExit, match="approved"):
        batch([], False)


@pytest.mark.parametrize("placement", ["Grid", "Lloyd"])
def test_worker_results_match_serial(tmp_path, placement):
    from concurrent.futures import ProcessPoolExecutor
    import sqlite3
    from rural_sim.cache import ensure_cache
    from rural_sim.config import SimulationConfig
    from rural_sim.runner import execute_run, verify_run
    from rural_sim.economics import load_radio
    cfg = SimulationConfig(snapshot_count=2, max_sites=4, grid_spacing_m=1000, placement=placement)
    cache = ensure_cache(cfg, tmp_path/"cache")
    a = execute_run(cfg, cache, tmp_path/"a", [1,4], [0,1])
    with ProcessPoolExecutor(2) as pool:
        b = execute_run(cfg, cache, tmp_path/"b", [1,4], [0,1], executor=pool)
    verify_run(b)
    for table in ("snapshots","loads","sites","sectors","summary","scan_summary","lloyd_trials",
                  "lloyd_snapshots","lloyd_loads","lloyd_trial_summary"):
        def rows(path):
            with sqlite3.connect(path/"results.sqlite") as db:
                return [r[1:] for r in db.execute(f"SELECT * FROM {table}")]
        assert rows(a) == rows(b)
    assert costs(load_radio(b)).m.tolist() == [1,4]


def test_projection(tmp_path):
    from rural_sim.cache import ensure_cache
    from rural_sim.config import SimulationConfig
    from rural_sim.runner import execute_run
    from rural_sim.cli import compare_experiment
    cfg = SimulationConfig(max_sites=64, grid_spacing_m=2000, population_count=10)
    path = execute_run(cfg, ensure_cache(cfg, tmp_path/"cache"), tmp_path/"run", [1,2,4,16,64])
    out = compare_experiment("interference", cfg, {"S1-active_only":path}, tmp_path,
                             ["S1-active_only"], restrict_to_design=True)
    for name in ("compare_interference", "active_rate_distribution", "long_interference"):
        assert set(pd.read_csv(out/f"{name}.csv").m) == {1,4,16,64}


def test_sensitivity_comparison(tmp_path):
    from rural_sim.economics import economic_tables
    from rural_sim.release import economic_figures
    frame = inputs().assign(strategy=lambda t: t.scheme, area_mean=.98, population_mean=.96,
                            satisfaction_mean=.5)
    result = economic_tables(frame, tmp_path)
    economic_figures(result,tmp_path)
    assert (tmp_path/"service_cost.png").stat().st_size>1000
    table = pd.read_csv(tmp_path/"sensitivity.csv")
    assert len(table) == 23*4*4
    assert not table[table.target=="joint"].feasible.any()
