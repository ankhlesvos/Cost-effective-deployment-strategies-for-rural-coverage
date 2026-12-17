"""Deterministic Lloyd planning and complete ten-trial storage tests."""
import json
import sqlite3
from pathlib import Path

import numpy as np
import pytest
import yaml

from rural_sim.cache import _residents, ensure_cache
from rural_sim.cli import (GRID_REVIEW_CONFIG_COUNT, GRID_REVIEW_M, compare_experiment,
                           experiment_entries, grid_review_rows)
from rural_sim.config import SimulationConfig, load_config, resolved_config
from rural_sim.lloyd import (LLOYD_MAX_ITERATIONS, LLOYD_TOLERANCE_KM, LLOYD_TRIALS,
                             PLANNING_GRID_KM, final_site_order, initial_site_ids,
                             lloyd_from_initial, lloyd_iteration, plan_lloyd_trials,
                             planning_grid_and_weights, weighted_objective)
from rural_sim.runner import (execute_run, lloyd_mean_summary, report, verify_lloyd_deployment,
                              verify_run)


def _tiny():
    return SimulationConfig(placement="Lloyd", snapshot_count=2, max_sites=4,
                            grid_spacing_m=1000.0)


def test_lloyd_seed_grid_and_degenerate_initialisation():
    residents = np.array([[-4.96, -4.96], [-4.96, -4.96], [4.94, 4.94]])
    xy, weights = planning_grid_and_weights(residents)
    assert xy.shape == (10000, 2) and weights.sum() == 3
    assert weights[0] == 2 and weights[9999] == 1
    ids, degenerate, seed = initial_site_ids(xy, weights, 3, 20261213, 0)
    assert degenerate and seed == "SeedSequence(20261213, spawn_key=(0,4,3,0))"
    assert set(ids[:2]) == {0, 9999} and ids[2] not in {0, 9999}
    assert len(np.unique(ids)) == 3


def test_empty_site_reset_uses_unoccupied_maximum_error_cell():
    xy = np.array([[0., 0.], [1., 0.], [3., 0.]])
    weights = np.array([1., 0., 0.])
    # All unoccupied cells have zero weight, so their errors tie at zero and the
    # lowest unoccupied grid ID (cell 1, not cell 2) is selected.
    updated = lloyd_iteration(xy, weights, np.array([[1., 0.], [3., 0.]]))
    np.testing.assert_allclose(updated, [[0., 0.], [1., 0.]])
    result = lloyd_from_initial(xy, weights, np.array([[1., 0.], [3., 0.]]))
    assert result["J"] == 0 and result["converged"]


def test_lloyd_ten_trials_radio_storage_and_chosen_consistency(tmp_path):
    cfg = _tiny()
    cache = ensure_cache(cfg, tmp_path / "cache")
    run_dir = execute_run(cfg, cache, tmp_path / "artifacts" / "lloyd", [1], [0, 1],
                          experiment="placement", variant="Lloyd")
    verify_run(run_dir)
    with sqlite3.connect(run_dir / "results.sqlite") as db:
        trials = db.execute("SELECT trial_id,J,chosen,final_xy FROM lloyd_trials ORDER BY trial_id").fetchall()
        assert len(trials) == 10
        chosen_id = min(trials, key=lambda row: (row[1], row[0]))[0]
        assert [row[0] for row in trials if row[2]] == [chosen_id]
        assert db.execute("SELECT count(*) FROM lloyd_snapshots").fetchone()[0] == 20
        assert db.execute("SELECT count(*) FROM lloyd_loads").fetchone()[0] == 20
        assert db.execute("SELECT count(*) FROM lloyd_trial_summary").fetchone()[0] == 10
        means = lloyd_mean_summary(db, run_dir.name, resolved_hash(run_dir), 1)
        assert means["trial_count"] == 10 and means["area"][1] == 10
        # Main results are selected by J alone; the ten-trial mean is separate.
        main_area = db.execute("SELECT area_mean FROM summary").fetchone()[0]
        chosen_area = db.execute("SELECT area_mean FROM lloyd_trial_summary WHERE trial_id=?",
                                 (chosen_id,)).fetchone()[0]
        assert main_area == chosen_area
        assert means["area"][0] == db.execute("SELECT avg(area_mean) FROM lloyd_trial_summary").fetchone()[0]
        verify_lloyd_deployment(db, run_dir.name, resolved_hash(run_dir), 1, [0, 1], cfg)
        db.execute("DELETE FROM lloyd_trials")
        db.execute("DELETE FROM lloyd_snapshots")
        db.execute("DELETE FROM lloyd_loads")
        db.execute("DELETE FROM lloyd_trial_summary")
    with pytest.raises(RuntimeError, match="Incomplete Lloyd trials"):
        verify_run(run_dir)


def resolved_hash(run_dir):
    return json.loads((run_dir / "run_manifest.json").read_text(encoding="utf-8"))["config_hash"]


def test_placement_registry_and_grid_wireless_regression(tmp_path):
    grid_entry, grid_base = experiment_entries("placement", SimulationConfig(), "Grid")[0]
    entry, lloyd = experiment_entries("placement", SimulationConfig(), "Lloyd")[0]
    assert grid_entry.variant == "Grid" and grid_base.placement == "Grid"
    assert entry.variant == "Lloyd" and lloyd.placement == "Lloyd"
    assert entry.m_values == list(range(1, 101))
    grid = SimulationConfig(placement="Grid", snapshot_count=2, max_sites=4,
                            grid_spacing_m=1000.0)
    cache = ensure_cache(grid, tmp_path / "cache")
    run_dir = execute_run(grid, cache, tmp_path / "artifacts" / "grid", [1, 4], [0, 1])
    verify_run(run_dir)
    with sqlite3.connect(run_dir / "results.sqlite") as db:
        assert db.execute("SELECT count(*) FROM lloyd_trials").fetchone()[0] == 0


def test_ten_trial_planner_is_deterministic():
    residents = np.array([[-4.96, -4.96], [-4.94, -4.96], [4.94, 4.94]])
    first = plan_lloyd_trials(1, residents, 20261213)
    second = plan_lloyd_trials(1, residents, 20261213)
    assert len(first) == 10
    for left, right in zip(first, second):
        assert left["J"] == right["J"] and left["chosen"] == right["chosen"]
        np.testing.assert_array_equal(left["final_xy"], right["final_xy"])


def test_chosen_radio_is_reused_and_report_exports_trial_statistics(tmp_path, monkeypatch):
    import rural_sim.runner as runner
    cfg = _tiny()
    cache = ensure_cache(cfg, tmp_path / "cache")
    calls = []
    original = runner.run_deployment
    def counted(*args, **kwargs):
        calls.append((args, kwargs))
        return original(*args, **kwargs)
    monkeypatch.setattr(runner, "run_deployment", counted)
    run_dir = execute_run(cfg, cache, tmp_path / "artifacts" / "lloyd", [1], [0, 1],
                          experiment="placement", variant="Lloyd")
    assert len(calls) == 10
    assert all(call[1].get("sites_xy") is not None or len(call[0]) == 5 for call in calls)
    out = report(run_dir)
    for name in ["lloyd_trials.csv", "lloyd_snapshots.csv", "lloyd_loads.csv", "lloyd_trial_summary.csv",
                 "lloyd_equal_weight_summary.csv", "lloyd_snapshot_summary.csv"]:
        assert (out / name).is_file()
    import pandas as pd
    equal = pd.read_csv(out / "lloyd_equal_weight_summary.csv")
    assert equal.loc[0, "trial_count"] == equal.loc[0, "area_n"] == 10
    snapshot = pd.read_csv(out / "lloyd_snapshot_summary.csv")
    assert snapshot.loc[0, "snapshot_count"] == 2
    # A fully valid second invocation does no radio work and resumes in place.
    monkeypatch.setattr(runner, "run_deployment", lambda *args, **kwargs: pytest.fail("resumed radio work"))
    execute_run(cfg, cache, run_dir, [1], [0, 1], resume=True,
                experiment="placement", variant="Lloyd")


def test_resume_removes_a_partial_trial_set_and_recomputes(tmp_path):
    cfg = _tiny()
    cache = ensure_cache(cfg, tmp_path / "cache")
    run_dir = execute_run(cfg, cache, tmp_path / "artifacts" / "lloyd", [1], [0, 1],
                          experiment="placement", variant="Lloyd")
    with sqlite3.connect(run_dir / "results.sqlite") as db:
        db.execute("DELETE FROM lloyd_trials")
    execute_run(cfg, cache, run_dir, [1], [0, 1], resume=True,
                experiment="placement", variant="Lloyd")
    verify_run(run_dir)


def test_failure_during_trial_write_leaves_no_partial_database_rows(tmp_path, monkeypatch):
    import rural_sim.runner as runner
    cfg = _tiny()
    cache = ensure_cache(cfg, tmp_path / "cache")
    run_dir = tmp_path / "artifacts" / "lloyd"
    def fail_after_some_rows(db, run_id, config_id, m, trials, trial_results, cfg):
        db.execute("DELETE FROM lloyd_trials")
        raise RuntimeError("injected trial-write failure")
    monkeypatch.setattr(runner, "write_lloyd_trials", fail_after_some_rows)
    with pytest.raises(RuntimeError, match="injected"):
        execute_run(cfg, cache, run_dir, [1], [0, 1], experiment="placement", variant="Lloyd")
    with sqlite3.connect(run_dir / "results.sqlite") as db:
        for table in ["lloyd_trials", "lloyd_snapshots", "lloyd_loads", "lloyd_trial_summary",
                      "snapshots", "loads", "checkpoints"]:
            assert db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0
    assert json.loads((run_dir / "run_manifest.json").read_text())["status"] == "incomplete"


def test_grid_lloyd_comparison_uses_chosen_main_snapshots(tmp_path):
    runs = {}
    for placement in ["Grid", "Lloyd"]:
        cfg = SimulationConfig(placement=placement, snapshot_count=2, max_sites=4,
                               grid_spacing_m=1000.0)
        cache = ensure_cache(cfg, tmp_path / "cache")
        runs[placement] = execute_run(cfg, cache, tmp_path / "artifacts" / placement, [1], [0, 1],
                                      experiment="placement", variant=placement)
    out = compare_experiment("placement", SimulationConfig(snapshot_count=2, max_sites=4,
                                                            grid_spacing_m=1000.0),
                             runs, tmp_path / "artifacts")
    import pandas as pd
    paired = pd.read_csv(out / "paired_differences.csv")
    assert set(paired.comparison) == {"Lloyd_best-Grid", "Lloyd_mean-Grid"}
    assert len(paired) == 6
    assert set(paired.ci_basis) == {"paired_t"}
    assert dict(paired.groupby("comparison").paired_unit.first()) == {
        "Lloyd_best-Grid": "snapshot", "Lloyd_mean-Grid": "trial"}
    assert set(paired[paired.comparison == "Lloyd_best-Grid"].n) == {2}
    assert set(paired[paired.comparison == "Lloyd_mean-Grid"].n) == {10}


def test_placement_mean_and_paired_exports_recomputed_from_sql(tmp_path):
    """Independent SQL arithmetic checks both Lloyd variants and both pairings."""
    import pandas as pd
    from scipy.stats import t

    runs = {}
    for placement in ["Grid", "Lloyd"]:
        cfg = SimulationConfig(placement=placement, snapshot_count=2, max_sites=4,
                               grid_spacing_m=1000.0)
        cache = ensure_cache(cfg, tmp_path / "cache")
        runs[placement] = execute_run(cfg, cache, tmp_path / "artifacts" / placement, [1, 4], [0, 1],
                                      experiment="placement", variant=placement)
    out = compare_experiment("placement", SimulationConfig(snapshot_count=2, max_sites=4,
                                                            grid_spacing_m=1000.0),
                             runs, tmp_path / "artifacts")
    compare = pd.read_csv(out / "compare_placement.csv")
    assert set(compare.variant) == {"Grid", "Lloyd_best", "Lloyd_mean"}
    assert len(compare) == 3 * 2 * 3
    assert set(compare[compare.variant == "Lloyd_mean"].n) == {10}
    assert set(compare[compare.variant != "Lloyd_mean"].n) == {2}

    with sqlite3.connect(runs["Lloyd"] / "results.sqlite") as db:
        trial_summary = pd.read_sql_query("SELECT * FROM lloyd_trial_summary ORDER BY m,trial_id", db)
        trial_snapshots = pd.read_sql_query("SELECT * FROM lloyd_snapshots ORDER BY m,trial_id,snapshot_id", db)
        trial_loads = pd.read_sql_query("SELECT * FROM lloyd_loads ORDER BY m,trial_id,snapshot_id,sector_id", db)
        chosen = pd.read_sql_query("SELECT m,trial_id FROM lloyd_trials WHERE chosen=1 ORDER BY m", db)
    with sqlite3.connect(runs["Grid"] / "results.sqlite") as db:
        grid = pd.read_sql_query("SELECT * FROM snapshots ORDER BY m,snapshot_id", db)

    def expected_ci(values):
        values = np.asarray(values, dtype=float)
        values = values[np.isfinite(values)]
        half = t.ppf(0.975, len(values) - 1) * values.std(ddof=1) / np.sqrt(len(values))
        return values.mean(), half

    for m in [1, 4]:
        summaries = trial_summary[trial_summary.m == m]
        for metric, column in [("area", "area_mean"), ("population", "population_mean"),
                               ("satisfaction", "satisfaction_mean")]:
            expected_mean, expected_half = expected_ci(summaries[column])
            exported = compare[(compare.variant == "Lloyd_mean") & (compare.m == m)
                               & (compare.metric == metric)].iloc[0]
            np.testing.assert_allclose([exported["mean"], exported.ci95_half_width],
                                       [expected_mean, expected_half], rtol=0, atol=1e-15)
            chosen_trial = int(chosen[chosen.m == m].trial_id.iloc[0])
            best = compare[(compare.variant == "Lloyd_best") & (compare.m == m)
                           & (compare.metric == metric)].iloc[0]
            np.testing.assert_allclose(best["mean"], summaries.loc[
                summaries.trial_id == chosen_trial, column].iloc[0], rtol=0, atol=0)

    paired = pd.read_csv(out / "paired_differences.csv")
    assert set(paired.comparison) == {"Lloyd_best-Grid", "Lloyd_mean-Grid"}
    mean_paired = paired[paired.comparison == "Lloyd_mean-Grid"]
    best_paired = paired[paired.comparison == "Lloyd_best-Grid"]
    assert set(mean_paired.comparison) == {"Lloyd_mean-Grid"}
    assert set(mean_paired.n) == {10}
    assert set(mean_paired.ci_basis) == {"paired_t"}
    assert set(mean_paired.paired_unit) == {"trial"}
    for m in [1, 4]:
        for metric, column in [("area", "area_coverage"), ("population", "population_coverage"),
                               ("satisfaction", "user_satisfaction")]:
            grid_m = grid[grid.m == m]
            chosen_trial = int(chosen[chosen.m == m].trial_id.iloc[0])
            best_trial = trial_snapshots[(trial_snapshots.m == m)
                                         & (trial_snapshots.trial_id == chosen_trial)]
            joined = grid_m[["snapshot_id", column]].merge(
                best_trial[["snapshot_id", column]], on="snapshot_id", suffixes=("_grid", "_lloyd"))
            joined = joined.dropna()
            expected_mean, expected_half = expected_ci(joined[f"{column}_lloyd"] - joined[f"{column}_grid"])
            actual = best_paired[(best_paired.m == m) & (best_paired.metric == metric)].iloc[0]
            np.testing.assert_allclose([actual.mean_difference, actual.ci95_half_width],
                                       [expected_mean, expected_half], rtol=0, atol=1e-15)
            differences = []
            for _, trial in trial_snapshots[trial_snapshots.m == m].groupby("trial_id"):
                joined = grid_m[["snapshot_id", column]].merge(
                    trial[["snapshot_id", column]], on="snapshot_id", suffixes=("_grid", "_lloyd"))
                joined = joined.dropna()
                differences.append((joined[f"{column}_lloyd"] - joined[f"{column}_grid"]).mean())
            expected_mean, expected_half = expected_ci(differences)
            actual = mean_paired[(mean_paired.m == m) & (mean_paired.metric == metric)].iloc[0]
            np.testing.assert_allclose([actual.mean_difference, actual.ci95_half_width],
                                       [expected_mean, expected_half], rtol=0, atol=1e-15)

    long_table = pd.read_csv(out / "long_placement.csv")
    loads = pd.read_csv(out / "load_distribution.csv")
    diagnostics = pd.read_csv(out / "lloyd_trial_diagnostics.csv")
    assert len(diagnostics) == 20 and set(diagnostics.trial_id) == set(range(10))
    for m in [1, 4]:
        mean_long = long_table[(long_table.variant == "Lloyd_mean") & (long_table.m == m)].iloc[0]
        assert mean_long.trial_count == 10
        assert mean_long.nominal_snapshot_count == 2 and mean_long.snapshot_rows == 20
        assert mean_long.independent_unit == "trial"
        summaries = trial_summary[trial_summary.m == m]
        np.testing.assert_allclose(mean_long.mean_sector_load, summaries.mean_load.mean(), atol=0)
        raw = trial_loads[trial_loads.m == m]
        expected_idle = raw.groupby("trial_id").apply(
            lambda frame: (frame.is_active == 0).mean(), include_groups=False).mean()
        np.testing.assert_allclose(mean_long.idle_fraction, expected_idle, atol=0)
        samples = raw.groupby(["trial_id", "sector_id"], as_index=False).load_fraction.mean()
        mean_load = loads[(loads.variant == "Lloyd_mean") & (loads.m == m)].iloc[0]
        assert mean_load.sector_row_count == len(samples) == 10 * m
        assert mean_load.sample_unit == "trial_sector_snapshot_mean"
        np.testing.assert_allclose([mean_load["mean"], mean_load.p05, mean_load.p95, mean_load["max"]],
                                   [samples.load_fraction.mean(), samples.load_fraction.quantile(0.05),
                                    samples.load_fraction.quantile(0.95), samples.load_fraction.max()],
                                   rtol=0, atol=1e-15)
        np.testing.assert_allclose(mean_load.idle_fraction, expected_idle, atol=0)
        snapshots_m = trial_snapshots[trial_snapshots.m == m]
        nonempty = snapshots_m[snapshots_m.active_count > 0]
        expected_failure = nonempty.groupby("trial_id").apply(
            lambda frame: (frame.failure_interference / frame.active_count).mean(),
            include_groups=False).mean()
        np.testing.assert_allclose(mean_long.failure_interference_fraction, expected_failure, atol=0)
        expected_count = snapshots_m.groupby("trial_id").failure_interference.mean().mean()
        np.testing.assert_allclose(mean_long.failure_interference_mean, expected_count, atol=0)
        expected_interference = snapshots_m.dropna(subset=["mean_interference_mw"]).groupby(
            "trial_id").mean_interference_mw.mean().mean()
        np.testing.assert_allclose(mean_long.mean_interference_mw, expected_interference, atol=0)

    thresholds = pd.read_csv(out / "thresholds.csv")
    assert set(thresholds.variant) == {"Grid", "Lloyd_best", "Lloyd_mean"}
    mean_thresholds = thresholds[thresholds.variant == "Lloyd_mean"]
    for metric, column in [("area_coverage", "area_mean"), ("population_coverage", "population_mean"),
                           ("user_satisfaction", "satisfaction_mean")]:
        values = compare[(compare.variant == "Lloyd_mean")
                         & (compare.metric == {"area_coverage": "area", "population_coverage": "population",
                                               "user_satisfaction": "satisfaction"}[metric])].sort_values("m")
        actual = mean_thresholds[mean_thresholds.metric == metric].iloc[0]
        assert actual.peak == values["mean"].max()
        assert actual.peak_m == int(values.loc[values["mean"].idxmax(), "m"])


def test_formal_lloyd_requires_120_snapshots(tmp_path):
    cfg = _tiny()
    cache = ensure_cache(cfg, tmp_path / "cache")
    with pytest.raises(ValueError, match="120"):
        execute_run(cfg, cache, tmp_path / "formal", [1])


def test_lloyd_small_grid_centroids_objective_and_order():
    xy = np.array([[0., 0.], [2., 0.], [0., 2.], [2., 2.], [1., 1.]])
    weights = np.array([1., 1., 3., 3., 0.])
    sites = np.array([[0., 0.], [2., 0.]])
    updated = lloyd_iteration(xy, weights, sites)
    np.testing.assert_allclose(updated, [[0., 1.5], [2., 1.5]])
    # Independent per-cluster arithmetic: each contributes 1*2.25 + 3*0.25.
    expected_j = sum(weights[i] * min(((xy[i] - site) ** 2).sum() for site in updated)
                     for i in range(len(xy)))
    assert expected_j == 6.0
    assert weighted_objective(xy, weights, updated) == expected_j
    result = lloyd_from_initial(xy, weights, sites)
    np.testing.assert_allclose(result["final_xy"], [[0., 1.5], [2., 1.5]])
    assert result["J"] == expected_j and result["converged"]
    tied = np.array([[1., 0.], [0., 1.], [0., 1.], [-1., 0.]])
    np.testing.assert_array_equal(final_site_order(tied, [8, 5, 3, 9]), [3, 0, 2, 1])


def test_lloyd_real_residents_m1_independent_centroid_and_ten_trials():
    cfg = SimulationConfig()
    residents = _residents(cfg)
    # Independent cell assignment and centroid/J arithmetic from actual residents.
    ij = np.floor((residents + 5.0) / 0.1).astype(int)
    cell_ids = ij[:, 1] * 100 + ij[:, 0]
    centres = np.column_stack((-5.0 + (ij[:, 0] + 0.5) * 0.1,
                               -5.0 + (ij[:, 1] + 0.5) * 0.1))
    expected_centroid = centres.mean(axis=0)
    expected_j = ((centres - expected_centroid) ** 2).sum()
    trials = plan_lloyd_trials(1, residents, cfg.master_seed)
    assert len(trials) == LLOYD_TRIALS == 10
    for trial in trials:
        np.testing.assert_allclose(trial["final_xy"], [expected_centroid], rtol=0, atol=1e-15)
        np.testing.assert_allclose(trial["J"], expected_j, rtol=0, atol=1e-12)
    assert [trial["trial_id"] for trial in trials if trial["chosen"]] == [0]


def test_lloyd_iteration_boundary_iteration_cap_and_nonempty_error_reset():
    xy = np.array([[0., 0.], [0.002, 0.]])
    weights = np.ones(2)
    # Strict <: displacement exactly 0.001 km is not convergence.
    result = lloyd_from_initial(xy, weights, np.array([[0., 0.]]), max_iterations=1,
                                tolerance_km=0.001)
    assert result["iterations"] == 1 and not result["converged"]
    np.testing.assert_allclose(result["final_xy"], [[0.001, 0.]])
    # A nonzero centroid shift repeats until the explicit 100-iteration cap.
    xy = np.array([[0., 0.], [1., 0.], [2., 0.]])
    weights = np.array([1., 1., 0.])
    result = lloyd_from_initial(xy, weights, np.array([[0., 0.]]),
                                max_iterations=LLOYD_MAX_ITERATIONS, tolerance_km=0.0)
    assert result["iterations"] == 100 and not result["converged"]
    # The empty original ID is reset to the maximum *nonzero* weighted error
    # among cells unoccupied after all nonempty centroids have been computed.
    xy = np.array([[0., 0.], [2., 0.], [0., 2.], [2., 2.],
                   [10., 0.], [1., 1.], [3., 3.]])
    weights = np.array([1., 1., 1., 1., 1., 0., 0.])
    updated = lloyd_iteration(xy, weights, np.array([[0., 0.], [0., 0.], [10., 0.]]))
    # The four-point cluster has centroid [1,1], which is not a grid cell.
    # Candidate [0,0] has error 2, [2,0]/[0,2] have error 1, and [2,2] has 2;
    # the lowest grid ID among the nonzero maxima is therefore [0,0].
    np.testing.assert_allclose(updated, [[1., 1.], [0., 0.], [10., 0.]])


def test_lloyd_seed_hash_and_stage3_contract_drift():
    rng = np.random.Generator(np.random.PCG64(
        np.random.SeedSequence(20261213, spawn_key=(0, 4, 1, 0))))
    np.testing.assert_array_equal(rng.bit_generator.random_raw(2), [
        13507873142334401082, 1434454174090933351])
    assert resolved_config(SimulationConfig())["config_hash"] == (
        "cd1db356cea7efea0785d23efa6a4d775e7a325d1446f1cab8a5619eabd54231")
    spec = yaml.safe_load((Path(__file__).resolve().parents[1] / "configs/stage3.yaml").read_text(
        encoding="utf-8"))
    assert spec["experiment"] == "placement" and spec["variants"] == {"Grid": {}, "Lloyd": {"placement": "Lloyd"}}
    assert [(entry.variant, entry.overrides) for entry, _ in experiment_entries("placement", SimulationConfig())] == [
        ("Grid", {}), ("Lloyd", {"placement": "Lloyd"})]
    assert spec["m_values"] == "1..100"
    assert spec["formal_snapshots_per_trial"] == 120
    assert spec["lloyd_trials"] == LLOYD_TRIALS
    assert spec["lloyd_max_iterations"] == LLOYD_MAX_ITERATIONS
    assert spec["lloyd_tolerance_km"] == LLOYD_TOLERANCE_KM
    assert spec["planning_grid_m"] == PLANNING_GRID_KM * 1000
    assert spec["grid_review"]["row_count"] == GRID_REVIEW_CONFIG_COUNT * len(GRID_REVIEW_M) == 52
    rows = grid_review_rows(load_config(Path(__file__).resolve().parents[1] / "configs/base.yaml"))
    assert len(rows) == 52


def test_legacy_grid_without_lloyd_tables_verifies_and_lloyd_missing_table_fails(tmp_path):
    grid = SimulationConfig(placement="Grid", snapshot_count=2, max_sites=4,
                            grid_spacing_m=1000.0)
    cache = ensure_cache(grid, tmp_path / "cache")
    run_dir = execute_run(grid, cache, tmp_path / "artifacts" / "legacy-grid", [1], [0, 1])
    with sqlite3.connect(run_dir / "results.sqlite") as db:
        for table in ["lloyd_trials", "lloyd_snapshots", "lloyd_loads", "lloyd_trial_summary"]:
            db.execute(f"DROP TABLE {table}")
    resolved_path = run_dir / "resolved_config.json"
    resolved = json.loads(resolved_path.read_text(encoding="utf-8"))
    del resolved["placement"]
    resolved_path.write_text(json.dumps(resolved), encoding="utf-8")
    verify_run(run_dir)

    lloyd = _tiny()
    cache = ensure_cache(lloyd, tmp_path / "cache")
    run_dir = execute_run(lloyd, cache, tmp_path / "artifacts" / "lloyd-missing", [1], [0, 1],
                          experiment="placement", variant="Lloyd")
    with sqlite3.connect(run_dir / "results.sqlite") as db:
        db.execute("DROP TABLE lloyd_loads")
    with pytest.raises(RuntimeError, match="Missing required Lloyd tables"):
        verify_run(run_dir)


def test_lloyd_publish_excludes_raw_load_and_trial_snapshot_tables(tmp_path):
    cfg = _tiny()
    cache = ensure_cache(cfg, tmp_path / "cache")
    run_dir = execute_run(cfg, cache, tmp_path / "artifacts" / "lloyd", [1], [0, 1],
                          experiment="placement", variant="Lloyd")
    report(run_dir, publish=tmp_path / "published")
    published = {path.name for path in (tmp_path / "published").iterdir()}
    assert {"loads.csv", "lloyd_loads.csv", "lloyd_snapshots.csv"}.isdisjoint(published)
    assert {"lloyd_trials.csv", "lloyd_trial_summary.csv", "lloyd_equal_weight_summary.csv",
            "lloyd_snapshot_summary.csv", "snapshots.csv", "summary.csv"} <= published
