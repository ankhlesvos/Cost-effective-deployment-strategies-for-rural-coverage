"""Stage-two registry, per-sector export and comparison tests."""
import json
import sqlite3
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
import yaml

from rural_sim.cache import ensure_cache
from rural_sim.cli import (EXPERIMENTS, GRID_REVIEW_CONFIG_COUNT, GRID_REVIEW_CONFIGS, GRID_REVIEW_M, SMOKE_M,
                           SMOKE_SNAPSHOTS, compare_experiment, grid_decision, grid_review_rows,
                           experiment_entries, run_cache, smoke_mode)
from rural_sim.config import SimulationConfig, load_config, resolved_config
from rural_sim.runner import code_version, default_run_dir, execute_run, filter_export_status, verify_run


ROOT = Path(__file__).resolve().parents[1]


def _tiny(scheme="S1", **changes):
    return SimulationConfig(snapshot_count=2, max_sites=4, grid_spacing_m=1000.0,
                            scheme=scheme, transmit_power_w=120.0 if scheme == "S2" else 40.0,
                            **changes)


def test_registry_completeness_and_entry_configs():
    assert set(EXPERIMENTS) == {"baseline", "power_sector", "tower", "interference", "association", "demand",
                                "population", "propagation", "placement"}
    expected_counts = {"baseline": 1, "power_sector": 3, "tower": 4, "interference": 9,
                       "association": 6, "demand": 12, "placement": 2, "population": 4, "propagation": 6}
    assert {name: len(entries) for name, entries in EXPERIMENTS.items()} == expected_counts
    base = load_config(ROOT / "configs/base.yaml")
    configs = {(name, entry.variant): experiment_entries(name, base, entry.variant)[0][1]
               for name, entries in EXPERIMENTS.items() for entry in entries}
    for name, entries in EXPERIMENTS.items():
        for entry in entries:
            cfg = configs[name, entry.variant]
            assert list(entry.m_values) == (list(range(1, 101)) if name in {"baseline", "power_sector", "tower", "placement"}
                                             else [1, 4, 16, 64])
            experiment_entries(name, _tiny(), entry.variant)
    assert configs["power_sector", "S2"].transmit_power_w == 120.0
    assert configs["power_sector", "S3"].sectors_per_site == 3
    assert configs["power_sector", "S3"].sector_azimuths_deg == (0.0, 120.0, 240.0)
    assert [configs["tower", f"h{height}"].base_station_height_m for height in [30, 60, 100, 150]] == [30, 60, 100, 150]
    assert [configs["demand", f"S1-act{label}"].activation_probability for label in ["0.01", "0.05", "0.10"]] == [0.01, 0.05, 0.10]
    assert configs["demand", "S3-rate50"].required_rate_bps == 50e6
    assert configs["demand", "S3-rate50"].activation_probability == 0.05
    assert configs["association", "S2-strongest"].association_rule == "strongest"
    assert configs["interference", "S1-full_load"].interference_mode == "full_load"
    # Labels are unique within each experiment, including the shared baseline S1.
    assert len(configs) == sum(expected_counts.values())


def test_one_cache_and_activation_masks(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    base = load_config(ROOT / "configs/base.yaml")
    configs = [cfg for name in EXPERIMENTS for _, cfg in experiment_entries(name, base)]
    caches = [run_cache(cfg) for cfg in configs]
    assert len({cache.cache_id for cache in caches}) == 2
    for cfg, cache in zip(configs, caches):
        assert (cache.path == caches[0].path) == (cfg.population_layout == "80_20")
        for key in ("activation_u", "grid_shadow", "resident_shadow"):
            assert cache.manifest["files"][key]["sha256"] == caches[0].manifest["files"][key]["sha256"]
    masks = caches[-1].manifest["files"]["activation_mask"]
    assert set(masks) == {"0.01", "0.05", "0.1"}
    activation_index = sum(len(EXPERIMENTS[name]) for name in ["baseline", "power_sector", "tower",
                                                               "interference", "association"])
    for probability, cache in [("0.01", caches[activation_index]), ("0.1", caches[activation_index + 2])]:
        path = cache.path / masks[probability]["path"]
        assert path.is_file()
        np.testing.assert_array_equal(np.load(path), np.load(cache.activation_u_path) < float(probability))


def test_sector_export_uses_core_metadata(tmp_path):
    for scheme, expected_local, expected_azimuths, expected_gain in [
        ("S1", [0], [0.0], 8.0), ("S3", [0, 1, 2], [0.0, 120.0, 240.0], 15.0)
    ]:
        cfg = _tiny(scheme)
        cache = ensure_cache(cfg, tmp_path / f"{scheme}-cache")
        run_dir = execute_run(cfg, cache, tmp_path / f"{scheme}-run", [4], [0, 1],
                              experiment="power_sector", variant=scheme)
        with sqlite3.connect(run_dir / "results.sqlite") as db:
            rows = db.execute("SELECT sector_id,site_slot,local_id,azimuth_deg,p_max_w,gain_peak_dbi,bandwidth_hz "
                              "FROM sectors ORDER BY sector_id").fetchall()
            assert db.execute("SELECT count(*) FROM sectors").fetchone()[0] == 4 * cfg.sectors_per_site
        assert len(rows) == 4 * cfg.sectors_per_site
        assert [row[0] for row in rows] == [3 * slot + local for slot in range(4) for local in expected_local]
        assert [row[2] for row in rows] == expected_local * 4
        assert [row[3] for row in rows] == expected_azimuths * 4
        assert {row[4:] for row in rows} == {(40.0, expected_gain, 20e6)}
        manifest = json.loads((run_dir / "run_manifest.json").read_text(encoding="utf-8"))
        assert manifest["experiment"] == "power_sector"
        assert manifest["variant"] == scheme
        assert manifest["config_hash"] == resolved_config(cfg)["config_hash"]


def test_compare_three_tiny_power_sector_runs(tmp_path):
    run_dirs = {}
    for scheme in ["S1", "S2", "S3"]:
        cfg = _tiny(scheme)
        cache = ensure_cache(cfg, tmp_path / "cache")
        run_dir = tmp_path / "artifacts" / f"run-{scheme}"
        execute_run(cfg, cache, run_dir, [1, 4], [0, 1], experiment="power_sector", variant=scheme)
        run_dirs[scheme] = run_dir
    out = compare_experiment("power_sector", _tiny(), run_dirs, tmp_path / "artifacts")
    exported = pd.read_csv(out / "compare_power_sector.csv")
    assert set(exported.variant) == {"S1", "S2", "S3"}
    assert set(exported.metric) == {"area", "population", "satisfaction"}
    assert set(exported.m) == {1, 4}
    assert len(exported) == 3 * 2 * 3
    assert set(exported.n) == {2}
    assert (out / "compare_power_sector.png").is_file()
    differences = pd.read_csv(out / "paired_differences.csv", keep_default_na=False)
    assert set(differences.comparison) == {"S2-S1", "S3-S2", "S3-S1"}
    # Two common snapshots give a numeric paired t interval, never a placeholder.
    assert differences.ci95_half_width.notna().all()
    assert (differences.ci95_half_width.astype(float) >= 0).all()
    assert set(differences.n) == {2}
    assert len(differences) == 3 * 2 * 3
    assert "n/a" not in (out / "paired_differences.csv").read_text(encoding="utf-8")
    exported_columns = pd.read_csv(out / "paired_differences.csv").columns
    assert list(exported_columns) == ["comparison", "m", "metric", "mean_difference",
                                      "ci95_half_width", "ci95_low", "ci95_high", "n"]
    long_table = pd.read_csv(out / "long_power_sector.csv")
    assert set(long_table.variant) == {"S1", "S2", "S3"}
    assert set(long_table.snapshots) == {2}
    for run_dir in run_dirs.values():
        verify_run(run_dir)


def test_baseline_directory_contract_is_unchanged():
    cfg = SimulationConfig()
    entry, entry_cfg = experiment_entries("baseline", cfg)[0]
    assert entry.variant == "S1"
    assert entry_cfg == cfg
    assert entry.m_values == list(range(1, 101))


def test_stage2_yaml_documents_the_same_matrix():
    spec = yaml.safe_load((ROOT / "configs/stage2.yaml").read_text(encoding="utf-8"))
    scopes = {"full": list(range(1, 101)), "small": [1, 4, 16, 64]}
    for name, experiment in spec["experiments"].items():
        factors = experiment["variants"]
        expected = []
        for scheme in experiment.get("schemes", ["S1"]):
            for factor, overrides in factors.items():
                variant = scheme if len(factors) == 1 else factor if len(experiment["schemes"]) == 1 else f"{scheme}-{factor}"
                expected.append((variant, {"scheme": scheme,
                                           "transmit_power_w": 120.0 if scheme == "S2" else 40.0,
                                           **(overrides or {})},
                                 scopes[experiment["m_values"]]))
        actual = [(entry.variant, entry.overrides, entry.m_values) for entry in EXPERIMENTS[name]]
        if name == "baseline":
            expected = [("S1", {}, scopes["full"])]
        assert actual == expected
    assert set(spec["experiments"]) == set(EXPERIMENTS) - {"placement", "population", "propagation"}
    for scheme, values in spec["schemes"].items():
        assert SimulationConfig.model_validate(values).scheme == scheme
    # Activation masks are declared once and cover the three documented rates.
    masks = spec["activation_masks"]
    assert [entry["probability"] for entry in masks] == [0.01, 0.05, 0.10]
    assert [entry["variant"] for entry in masks] == ["act0.01", "act0.05", "act0.10"]
    assert [entry["path"] for entry in masks] == ["activation_p0.01.npy", "activation_p0.05.npy",
                                                 "activation_p0.1.npy"]
    # Smoke truth is documented per registry entry, matching smoke_mode().
    assert spec["smoke_identity"] == "smoke-{experiment}-{variant}"
    assert spec["smoke_identity"].format(experiment="tower", variant="h30") == smoke_mode("tower", "h30")


def test_expanded_grid_review_covers_seventeen_configs_and_freezes_100m():
    base = load_config(ROOT / "configs/base.yaml")
    rows = grid_review_rows(base)
    assert len(rows) == GRID_REVIEW_CONFIG_COUNT * len(GRID_REVIEW_M) == 68
    assert {row["config"] for row in rows} == {spec.label for spec in GRID_REVIEW_CONFIGS} | {"S1-Lloyd-30Mbps-h30", "S1-Lloyd-uniform"}
    assert {row["m"] for row in rows} == {1, 4, 16, 64}
    # Every row carries both resolutions and a non-negative difference.
    for row in rows:
        assert row["absolute_difference"] == abs(row["theoretical_area_100m"]
                                                - row["theoretical_area_50m"])
        assert 0.0 <= row["theoretical_area_100m"] <= 1.0
        assert 0.0 <= row["theoretical_area_50m"] <= 1.0
    # The review matrix is the one the experiment registry actually scans.
    designs = {(cfg.scheme, cfg.association_rule, cfg.base_station_height_m, cfg.required_rate_bps)
               for spec in GRID_REVIEW_CONFIGS
               for cfg in [SimulationConfig.model_validate(
                   base.model_dump(exclude=set(SimulationConfig.model_computed_fields)) | spec.overrides)]}
    assert len(designs) == 12
    decision = grid_decision(rows, "test-hash")
    assert decision["selected_grid_spacing_m"] == 100
    assert decision["grid_review_rows"] == 68
    assert decision["grid_review_configs"] == 17
    assert decision["exceeding_deployments"] == []


def test_grid_decision_escalates_on_one_percentage_point_and_never_downgrades():
    rows = [{"config": "a", "m": 1, "absolute_difference": 0.009},
            {"config": "b", "m": 4, "absolute_difference": 0.0101}]
    assert grid_decision(rows, "h")["selected_grid_spacing_m"] == 50
    # Exactly one percentage point does not exceed the tolerance.
    rows[1]["absolute_difference"] = 0.01
    assert grid_decision(rows, "h")["selected_grid_spacing_m"] == 100
    # An existing 50 m freeze survives a later in-tolerance review.
    decision = grid_decision(rows, "h", {"selected_grid_spacing_m": 50})
    assert decision["selected_grid_spacing_m"] == 50
    assert "never downgrades" in decision["reason"]


def test_grid_theoretical_coverage_formulas_and_preserved_s1_values():
    """Nearest uses the selected sector; strongest combines sites, never co-site sectors."""
    from scipy.special import ndtr

    from rural_sim.core import (coverage_mask, deploy_sites, grid_xy,
                                median_link_power_dbm_all, nearest_sites,
                                serving_sector_ids, theoretical_area_coverage)
    base = load_config(ROOT / "configs/base.yaml")

    def build(**overrides):
        return SimulationConfig.model_validate(
            base.model_dump(exclude=set(SimulationConfig.model_computed_fields)) | overrides)

    # 1. Preserved phase-one S1-30 m reference values at both resolutions.
    s1 = build()
    expected = {1: (0.412996472100987, 0.4129882713761925),
                4: (0.8622090441207115, 0.8621378600211512),
                16: (0.9951883780153148, 0.9951540960407456),
                64: (0.9999314375085337, 0.9999329525534205)}
    for m, (c100, c50) in expected.items():
        sites, _ = deploy_sites(m)
        assert theoretical_area_coverage(sites, s1, 0.1) == c100
        assert theoretical_area_coverage(sites, s1, 0.05) == c50

    # 2. Nearest association uses the selected serving sector's median power.
    s3 = build(scheme="S3", transmit_power_w=40.0)
    sites, _ = deploy_sites(16)
    xy = grid_xy(0.1)
    median = median_link_power_dbm_all(xy, sites, s3)
    nearest, _ = nearest_sites(xy, sites)
    serving = serving_sector_ids(median, nearest)
    selected = median[np.arange(len(xy)), nearest, serving % 3]
    assert theoretical_area_coverage(sites, s3, 0.1) == ndtr(
        (selected - s3.p_min_dbm) / s3.shadow_std_db).mean()

    # 3. Strongest association takes one maximum per site, then independent sites.
    strongest = build(scheme="S3", transmit_power_w=40.0, association_rule="strongest")
    site_median = median.max(axis=2)
    q_sites = ndtr((site_median - strongest.p_min_dbm) / strongest.shadow_std_db)
    by_sites = (1.0 - np.prod(1.0 - q_sites, axis=1)).mean()
    assert theoretical_area_coverage(sites, strongest, 0.1) == by_sites
    # Treating every co-site sector as an independent draw overstates coverage, so
    # the per-site formula must stay strictly below that (wrong) alternative.
    q_all = ndtr((median - strongest.p_min_dbm) / strongest.shadow_std_db)
    independent = (1.0 - np.prod(1.0 - q_all.reshape(len(xy), -1), axis=1)).mean()
    assert by_sites < independent

    # 4. sigma = 0 is the binary equivalent of both rules.
    zero = build(scheme="S3", transmit_power_w=40.0, shadow_std_db=0.0)
    zero_strongest = build(scheme="S3", transmit_power_w=40.0, association_rule="strongest",
                           shadow_std_db=0.0)
    assert theoretical_area_coverage(sites, zero, 0.1) == coverage_mask(
        selected, zero.p_min_dbm).mean()
    assert theoretical_area_coverage(sites, zero_strongest, 0.1) == coverage_mask(
        site_median, zero_strongest.p_min_dbm).any(axis=1).mean()


def test_paired_differences_use_numeric_ci_and_common_snapshots(tmp_path):
    """Paired rows carry mean +/- t-interval and n over common valid snapshots."""
    runs = {}
    for scheme in ["S1", "S2", "S3"]:
        cfg = _tiny(scheme, activation_probability=0.5)
        cache = ensure_cache(cfg, tmp_path / "cache")
        run_dir = tmp_path / "artifacts" / f"run-{scheme}"
        execute_run(cfg, cache, run_dir, [1, 4], [0, 1], experiment="power_sector", variant=scheme)
        runs[scheme] = run_dir
    out = compare_experiment("power_sector", _tiny(activation_probability=0.5), runs,
                             tmp_path / "artifacts")
    frame = pd.read_csv(out / "paired_differences.csv")
    assert not frame.ci95_half_width.isna().any()
    assert set(frame.n) == {2}
    # The exported bounds are the mean minus/plus its own half-width.
    np.testing.assert_allclose(frame.ci95_low,
                               frame.mean_difference - frame.ci95_half_width, atol=1e-15)
    np.testing.assert_allclose(frame.ci95_high,
                               frame.mean_difference + frame.ci95_half_width, atol=1e-15)
    assert (frame.ci95_low <= frame.mean_difference).all()
    assert (frame.mean_difference <= frame.ci95_high).all()
    # S2 always exceeds S1 in power, so the paired satisfaction effect cannot be negative.
    s2_s1 = frame[frame.comparison == "S2-S1"]
    assert (s2_s1.mean_difference >= 0).all()


@pytest.mark.parametrize("experiment,variants,expected_pairs", [
    ("interference", ["S1-noise_only", "S1-active_only", "S1-full_load"],
     {"S1-noise_only-active_only", "S1-full_load-active_only"}),
    ("demand", ["S1-act0.01", "S1-act0.05", "S1-act0.10", "S1-rate50"],
     {"S1-act0.01-act0.05", "S1-act0.10-act0.05", "S1-rate50-act0.05"}),
])
def test_coverage_invariance_uses_common_snapshots(tmp_path, experiment, variants,
                                                   expected_pairs):
    """Interference modes and activation rates must leave coverage pointwise equal."""
    changes = {"noise_only": {"interference_mode": "noise_only"},
               "active_only": {"interference_mode": "active_only"},
               "full_load": {"interference_mode": "full_load"},
               "act0.01": {"activation_probability": 0.01},
               "act0.05": {"activation_probability": 0.05},
               "act0.10": {"activation_probability": 0.10},
               "rate50": {"required_rate_bps": 50e6}}
    run_dirs = {}
    for variant in variants:
        cfg = _tiny("S1", **changes[variant.split("-", 1)[1]])
        cache = ensure_cache(cfg, tmp_path / "cache")
        run_dir = tmp_path / "artifacts" / variant
        execute_run(cfg, cache, run_dir, [1, 4], [0, 1], experiment=experiment, variant=variant)
        run_dirs[variant] = run_dir
    out = compare_experiment(experiment, _tiny(), run_dirs, tmp_path / "artifacts", variants)
    invariance = pd.read_csv(out / "coverage_invariance.csv")
    assert set(invariance.comparison) == expected_pairs
    checked = invariance[~invariance.exempt]
    assert checked.area_identical.all() and checked.population_identical.all()
    # The 50 Mbps variant is exempt: its receive threshold moves with bandwidth.
    if experiment == "demand":
        exempt = invariance[invariance.exempt]
        assert list(exempt.comparison) == ["S1-rate50-act0.05"]
        assert exempt.area_identical.isna().all()
    paired = pd.read_csv(out / "paired_differences.csv")
    assert set(paired.comparison) == expected_pairs
    assert not paired.ci95_half_width.isna().any()


def test_smoke_identity_is_per_registry_entry(tmp_path, monkeypatch):
    """Config-equivalent aliases of one test config must not share a smoke directory.

    Three *registry entries* are aliases here because this test builds one tiny
    configuration and hands it to three different entry labels (the real matrix
    has the same aliasing at M=1..100).  Those labels are not the base S1
    configuration.  A shared directory would make the second execute_run fail on
    differing experiment/variant labels.

    ``default_run_dir`` returns a path relative to the process working directory,
    so the test chdirs into ``tmp_path`` first: every run directory and every gate
    record it reads stays under the temporary tree, and the test is idempotent.
    """
    monkeypatch.chdir(tmp_path)
    # The smoke scope reaches M=64, so the tiny cache must expose 64 site slots.
    cfg = SimulationConfig(snapshot_count=2, max_sites=max(SMOKE_M), grid_spacing_m=1000.0,
                           activation_probability=0.5)
    cache = ensure_cache(cfg, tmp_path / "cache")
    entries = [("baseline", "S1"), ("power_sector", "S1"), ("tower", "h30")]
    modes = [smoke_mode(experiment, variant) for experiment, variant in entries]
    assert len(set(modes)) == 3
    dirs = [default_run_dir(mode, cfg, cache, SMOKE_M, SMOKE_SNAPSHOTS) for mode in modes]
    # Relative to the temporary working directory, never the repository's artifacts/.
    assert all(not path.is_absolute() and path.parts[0] == "artifacts" for path in dirs)
    assert all(str(path.resolve()).startswith(str(tmp_path.resolve())) for path in dirs)
    assert len({str(path) for path in dirs}) == 3
    for (experiment, variant), run_dir in zip(entries, dirs):
        execute_run(cfg, cache, run_dir, SMOKE_M, SMOKE_SNAPSHOTS, True,
                    experiment=experiment, variant=variant)
        manifest = json.loads((run_dir / "run_manifest.json").read_text(encoding="utf-8"))
        assert (manifest["experiment"], manifest["variant"]) == (experiment, variant)
        assert manifest["status"] == "complete"
        # A second pass resumes in place instead of rejecting the labels.
        execute_run(cfg, cache, run_dir, SMOKE_M, SMOKE_SNAPSHOTS, True,
                    experiment=experiment, variant=variant)
        verify_run(run_dir)
    # The gate consults exactly the directory smoke wrote; a wrong entry is refused.
    from rural_sim.cli import _check_run_gates
    gate_error = pytest.raises(SystemExit)
    with gate_error as error:
        _check_run_gates("tower", "h30", cfg, cache)
    assert "validation" in str(error.value)


def test_partial_coverage_invariance_writes_header_with_zero_rows(tmp_path):
    """Intended pairs with nothing complete still publish the column contract."""
    run_dirs = {}
    # Only one side of each intended pair is run, so no pair can be complete.
    for variant, changes in [("S1-noise_only", {"interference_mode": "noise_only"}),
                             ("S2-noise_only", {"interference_mode": "noise_only"})]:
        cfg = _tiny("S2" if variant.startswith("S2") else "S1", **changes)
        cache = ensure_cache(cfg, tmp_path / "cache")
        run_dir = tmp_path / "artifacts" / variant
        execute_run(cfg, cache, run_dir, [1, 4], [0, 1], experiment="interference", variant=variant)
        run_dirs[variant] = run_dir
    out = compare_experiment("interference", _tiny(), run_dirs, tmp_path / "artifacts",
                            ["S1-noise_only", "S2-noise_only"])
    exported = pd.read_csv(out / "coverage_invariance.csv")
    assert list(exported.columns) == ["comparison", "common_snapshots", "exempt", "area_identical",
                                      "population_identical", "max_area_difference",
                                      "max_population_difference"]
    assert len(exported) == 0
    assert (out / "coverage_invariance.csv").read_text(encoding="utf-8").startswith("comparison,")


def test_thresholds_and_load_distribution_exports(tmp_path):
    """thresholds.csv consolidates scan_summary; load_distribution.csv reports raw loads."""
    run_dirs = {}
    for scheme in ["S1", "S3"]:
        cfg = _tiny(scheme)
        cache = ensure_cache(cfg, tmp_path / "cache")
        run_dir = tmp_path / "artifacts" / f"run-{scheme}"
        execute_run(cfg, cache, run_dir, [1, 4], [0, 1], experiment="demand",
                    variant=f"{scheme}-act0.05")
        run_dirs[f"{scheme}-act0.05"] = run_dir
    # Only the baseline activation entries are compared, so no other run is needed.
    out = compare_experiment("demand", _tiny(), run_dirs, tmp_path / "artifacts",
                             ["S1-act0.05", "S3-act0.05"])
    thresholds = pd.read_csv(out / "thresholds.csv")
    assert list(thresholds.columns) == ["variant", "metric", "m95", "peak", "peak_m", "reached",
                                        "scanned_m_min", "scanned_m_max",
                                        "first_threshold_neighbourhood"]
    assert set(thresholds.variant) == {"S1-act0.05", "S3-act0.05"}
    assert set(thresholds.metric) == {"area_coverage", "population_coverage", "user_satisfaction"}
    assert len(thresholds) == 6
    # A tiny two-M scan is explicitly scoped, so no formal M95 is claimed.
    assert set(thresholds.scanned_m_min) == {1}
    assert set(thresholds.scanned_m_max) == {4}
    assert set(thresholds.reached) <= {0, 1}

    loads = pd.read_csv(out / "load_distribution.csv")
    assert list(loads.columns) == ["variant", "m", "sector_row_count", "idle_fraction", "mean",
                                   "p05", "p25", "median", "p75", "p95", "max"]
    assert set(loads.variant) == {"S1-act0.05", "S3-act0.05"}
    # S3 exports 3 sector rows per site per snapshot, S1 exactly one.
    assert dict(loads[loads.m == 4].set_index("variant").sector_row_count) == {
        "S1-act0.05": 8, "S3-act0.05": 24}
    for row in loads.itertuples():
        assert row.p05 <= row.p25 <= row.median <= row.p75 <= row.p95 <= row.max
        assert 0.0 <= row.idle_fraction <= 1.0
    # long_<experiment>.csv carries the identical idle share.
    long_table = pd.read_csv(out / "long_demand.csv")
    merged = long_table.merge(loads, on=["variant", "m"], suffixes=("_long", "_dist"))
    np.testing.assert_allclose(merged.idle_fraction_long, merged.idle_fraction_dist, atol=0)
    assert (long_table.sector_row_count == merged.sector_row_count_dist).all()


def test_porcelain_status_ignores_published_results_only():
    """Publishing results/ must not move the fingerprint; source edits still do."""
    import hashlib

    clean = " M src/rural_sim/core.py\n M docs/RUNBOOK.md"
    published = clean + "\n M results/README.md\n?? results/stage2/summary.csv"
    # The published variants differ from the clean status only by results/ rows.
    assert filter_export_status(clean) == clean
    assert filter_export_status(published) == clean
    assert hashlib.sha256(filter_export_status(clean).encode()).hexdigest() == hashlib.sha256(
        filter_export_status(published).encode()).hexdigest()
    for raw in (clean, published):
        assert not any(line.split()[-1].startswith("results/")
                       for line in filter_export_status(raw).splitlines())
    # A real source change still reaches the fingerprint through the same status.
    edited = clean + "\n M src/rural_sim/runner.py"
    assert filter_export_status(edited) != filter_export_status(clean)
    assert "runner.py" in filter_export_status(edited)
    # Renaming a source file INTO results/ removes code, so it must be retained.
    assert filter_export_status("R  old.txt -> results/x.csv") == "R  old.txt -> results/x.csv"
    # Renaming inside results/ is publication-only and drops out entirely.
    assert filter_export_status("R  results/a.csv -> results/b.csv") == ""
    # The live fingerprint already applies the filter.
    status = code_version()["status"]
    assert not any(line.split()[-1].startswith("results/") for line in status.splitlines())
