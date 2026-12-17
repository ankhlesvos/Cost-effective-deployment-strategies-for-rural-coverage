"""Command line and notebook-callable entry points."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from datetime import datetime, timezone
from typing import NamedTuple

import pandas as pd

from .cache import _residents, ensure_cache
from .config import SimulationConfig, load_config, resolved_config
from .core import deploy_sites, mean_ci95, scan_summary, theoretical_area_coverage
from .runner import (code_version, coverage_invariance_rows, default_run_dir, execute_run,
                     load_distribution_rows, paired_rows, report, snapshot_frame,
                     threshold_neighbourhood, verify_run)

# Column contract of coverage_invariance.csv; kept explicit so a partial
# comparison can still publish a readable header with zero rows.
COVERAGE_INVARIANCE_COLUMNS = ["comparison", "common_snapshots", "exempt", "area_identical",
                               "population_identical", "max_area_difference",
                               "max_population_difference"]


SMALL_M = [1, 4, 16, 64]
SMOKE_M = [1, 4, 16, 64]
SMOKE_SNAPSHOTS = [0, 1]

# Stage-2 grid review: the formal scan compares 100 m and 50 m theoretical
# shadow-probability area coverage for every radio configuration that a formal
# Stage-2 scan will use.  M values are the four review deployments from §13.11.
GRID_REVIEW_M = [1, 4, 16, 64]
GRID_REVIEW_GRIDS_M = [100.0, 50.0]
GRID_REVIEW_TOLERANCE = 0.01
GRID_REVIEW_RULE = ("stage3-expanded-v2: 50 m if any |100 m - 50 m theoretical area coverage| "
                    "> 0.01, else 100 m; an existing 50 m decision is never downgraded")



class GridReviewConfig(NamedTuple):
    label: str
    overrides: dict


# Twelve radio configurations: S1 nearest at four tower heights, S2/S3 nearest,
# S1/S2/S3 strongest association, and S1/S2/S3 nearest at 50 Mbps.
GRID_REVIEW_CONFIGS = [
    GridReviewConfig("S1-nearest-30Mbps-h30", {"scheme": "S1", "transmit_power_w": 40.0,
                                               "base_station_height_m": 30.0}),
    GridReviewConfig("S1-nearest-30Mbps-h60", {"scheme": "S1", "transmit_power_w": 40.0,
                                               "base_station_height_m": 60.0}),
    GridReviewConfig("S1-nearest-30Mbps-h100", {"scheme": "S1", "transmit_power_w": 40.0,
                                                "base_station_height_m": 100.0}),
    GridReviewConfig("S1-nearest-30Mbps-h150", {"scheme": "S1", "transmit_power_w": 40.0,
                                                "base_station_height_m": 150.0}),
    GridReviewConfig("S2-nearest-30Mbps-h30", {"scheme": "S2", "transmit_power_w": 120.0,
                                               "base_station_height_m": 30.0}),
    GridReviewConfig("S3-nearest-30Mbps-h30", {"scheme": "S3", "transmit_power_w": 40.0,
                                               "base_station_height_m": 30.0}),
    GridReviewConfig("S1-strongest-30Mbps-h30", {"scheme": "S1", "transmit_power_w": 40.0,
                                                 "base_station_height_m": 30.0,
                                                 "association_rule": "strongest"}),
    GridReviewConfig("S2-strongest-30Mbps-h30", {"scheme": "S2", "transmit_power_w": 120.0,
                                                 "base_station_height_m": 30.0,
                                                 "association_rule": "strongest"}),
    GridReviewConfig("S3-strongest-30Mbps-h30", {"scheme": "S3", "transmit_power_w": 40.0,
                                                 "base_station_height_m": 30.0,
                                                 "association_rule": "strongest"}),
    GridReviewConfig("S1-nearest-50Mbps-h30", {"scheme": "S1", "transmit_power_w": 40.0,
                                               "base_station_height_m": 30.0,
                                               "required_rate_bps": 50e6}),
    GridReviewConfig("S2-nearest-50Mbps-h30", {"scheme": "S2", "transmit_power_w": 120.0,
                                               "base_station_height_m": 30.0,
                                               "required_rate_bps": 50e6}),
    GridReviewConfig("S3-nearest-50Mbps-h30", {"scheme": "S3", "transmit_power_w": 40.0,
                                               "base_station_height_m": 30.0,
                                               "required_rate_bps": 50e6}),
]


GRID_REVIEW_CONFIGS.extend(
    GridReviewConfig(f"{scheme}-classic", {"scheme": scheme, "propagation": "classic",
                                          "transmit_power_w": 120.0 if scheme == "S2" else 40.0})
    for scheme in ("S1", "S2", "S3")
)
GRID_REVIEW_CONFIG_COUNT = len(GRID_REVIEW_CONFIGS) + 2  # Lloyd for both populations


class ExperimentEntry(NamedTuple):
    name: str
    overrides: dict
    m_values: list[int]

    @property
    def variant(self):
        return self.name


def _factor_entries(schemes, factors, m_values):
    return [ExperimentEntry(scheme if len(factors) == 1 else factor if len(schemes) == 1 else f"{scheme}-{factor}",
                            {"scheme": scheme, "transmit_power_w": {"S2": 120.0}.get(scheme, 40.0),
                             **overrides}, list(m_values))
            for scheme in schemes for factor, overrides in factors]


# Explicit Stage-2 registry; configs/stage2.yaml publishes the same executable matrix.
EXPERIMENTS = {
    "baseline": [ExperimentEntry("S1", {}, list(range(1, 101)))],
    "power_sector": _factor_entries(["S1", "S2", "S3"], [("default", {})], range(1, 101)),
    "tower": _factor_entries(["S1"], [("h30", {"base_station_height_m": 30.0}),
                                      ("h60", {"base_station_height_m": 60.0}),
                                      ("h100", {"base_station_height_m": 100.0}),
                                      ("h150", {"base_station_height_m": 150.0})], range(1, 101)),
    "interference": _factor_entries(["S1", "S2", "S3"],
                                   [(mode, {"interference_mode": mode})
                                    for mode in ["noise_only", "active_only", "full_load"]], SMALL_M),
    "association": _factor_entries(["S1", "S2", "S3"],
                                  [(rule, {"association_rule": rule})
                                   for rule in ["nearest", "strongest"]], SMALL_M),
    "demand": _factor_entries(["S1", "S2", "S3"],
                             [("act0.01", {"activation_probability": 0.01}),
                              ("act0.05", {"activation_probability": 0.05}),
                              ("act0.10", {"activation_probability": 0.10}),
                               ("rate50", {"required_rate_bps": 50e6})], SMALL_M),
    "population": [ExperimentEntry(f"{layout}-{placement}",
                                   {"population_layout": layout, "placement": placement}, SMALL_M)
                   for layout in ("80_20", "uniform") for placement in ("Grid", "Lloyd")],
    "propagation": _factor_entries(["S1", "S2", "S3"],
                                   [(law, {"propagation": law}) for law in ("karlsson", "classic")],
                                   SMALL_M),
    "placement": [ExperimentEntry("Grid", {}, list(range(1, 101))),
                  ExperimentEntry("Lloyd", {"placement": "Lloyd"}, list(range(1, 101)))],
}


def experiment_config(base, entry):
    """Construct and validate every entry from the selected base YAML."""
    inputs = base.model_dump(exclude=set(SimulationConfig.model_computed_fields))
    return SimulationConfig.model_validate(inputs | entry.overrides)


def experiment_entries(experiment, base, variant=None):
    entries = EXPERIMENTS[experiment]
    if variant is not None:
        entries = [entry for entry in entries if entry.variant == variant]
        if not entries:
            raise SystemExit(f"Unknown variant {variant!r} for {experiment}; choices: "
                             + ", ".join(entry.variant for entry in EXPERIMENTS[experiment]))
    return [(entry, experiment_config(base, entry)) for entry in entries]


def run_cache(cfg, root="artifacts/cache"):
    # Each entry is sequential: its cache view holds only the selected activation
    # mask in the manifest while all large arrays remain the same physical files.
    return ensure_cache(cfg, Path(root))


def _check_shared_streams(files):
    for name in ("activation_u", "resident_shadow", "grid_shadow"):
        if len({record[name]["sha256"] for record in files}) > 1:
            raise RuntimeError(f"Unpaired random input: {name}")


def _prepare_entries(experiment, base, variant):
    prepared = []
    for entry, cfg in experiment_entries(experiment, base, variant):
        cache = run_cache(cfg)
        prepared.append((entry, cfg, cache))
    cache_ids = {cache.cache_id for _, _, cache in prepared}
    if experiment == "population":
        _check_shared_streams([cache.manifest["files"] for _, _, cache in prepared])
    elif len(cache_ids) != 1:
        raise RuntimeError(f"Stage-2 entries must share one cache; got {sorted(cache_ids)}")
    return prepared


def smoke_mode(experiment, variant):
    """Smoke run-directory mode for one registry entry.

    Several registry entries are configuration-equivalent by construction
    (baseline/S1, power_sector/S1, tower/h30, interference/S1-active_only,
    association/S1-nearest and demand/S1-act0.05 all share the base S1 hash).
    A bare ``smoke`` mode would therefore put all of them in one directory, and
    ``execute_run`` refuses to reuse a directory whose experiment/variant labels
    differ.  Naming the entry keeps one directory per entry, so every gate record
    stays individually identified and can never be silently inherited by an
    alias.
    """
    return f"smoke-{experiment}-{variant}"


def _check_run_gates(experiment, variant, cfg, cache):
    current_code = code_version()
    status_path = Path("artifacts/validation/status.json")
    acceptance = json.loads(status_path.read_text(encoding="utf-8")) if status_path.exists() else {}
    # Validation is code-level (the complete test suite covers every scheme), not
    # an approval of one particular variant's base YAML hash.
    if not acceptance.get("passed") or acceptance.get("code") != current_code:
        raise SystemExit("No current-code validation record; run rural-sim validate first")

    resolution_path = Path("artifacts/grid_review/grid_resolution.json")
    review = json.loads(resolution_path.read_text(encoding="utf-8")) if resolution_path.exists() else {}
    # The frozen resolution comes from the expanded review and is
    # shared by every scheme, tower height, association rule and bandwidth.
    expected_rows = GRID_REVIEW_CONFIG_COUNT * len(GRID_REVIEW_M)
    if (review.get("selected_grid_spacing_m") != cfg.grid_spacing_m
            or review.get("code") != current_code):
        raise SystemExit("No current-code frozen grid review; run rural-sim grid-review first")
    if (review.get("grid_review_rows") != expected_rows
            or review.get("grid_review_configs") != GRID_REVIEW_CONFIG_COUNT
            or review.get("rule") != GRID_REVIEW_RULE):
        raise SystemExit(f"Grid review record is not the current expanded review "
                         f"({expected_rows} rows over {GRID_REVIEW_CONFIG_COUNT} configurations); "
                         "rerun rural-sim grid-review")

    smoke_path = (default_run_dir(smoke_mode(experiment, variant), cfg, cache, SMOKE_M,
                                  SMOKE_SNAPSHOTS) / "run_manifest.json")
    smoke = json.loads(smoke_path.read_text(encoding="utf-8")) if smoke_path.exists() else {}
    if (smoke.get("status") != "complete"
            or smoke.get("config_hash") != resolved_config(cfg)["config_hash"]
            or smoke.get("code") != current_code
            or smoke.get("snapshot_count") != 2
            or smoke.get("m_values") != SMOKE_M
            or smoke.get("experiment") != experiment
            or smoke.get("variant") != variant):
        raise SystemExit(f"No current-code smoke for {experiment}/{variant} "
                         f"({cfg.scheme}, {resolved_config(cfg)['config_hash'][:12]}); "
                         f"run smoke for this experiment/variant first")


_METRICS = {
    "area": ("area_coverage", "area_mean", "area_ci95_half_width", "area_n"),
    "population": ("population_coverage", "population_mean", "population_ci95_half_width", "population_n"),
    "satisfaction": ("user_satisfaction", "satisfaction_mean", "satisfaction_ci95_half_width", "satisfaction_n"),
}

# Per-experiment paired designs.  Each entry is (comparison label, left variant,
# right variant, metrics) and every difference is left minus right.
_PAIRED_METRICS = {
    "three": ["area", "population", "satisfaction"],
    "interference": ["satisfaction", "satisfied_count", "failure_interference",
                     "failure_resources", "mean_interference_mw"],
    "association": ["area", "population", "satisfaction", "sector_load"],
    "demand": ["satisfaction", "sector_load"],
}

def _paired_design(experiment):
    """Comparison triples for one experiment, resolved against its variants."""
    if experiment == "population":
        return [(f"{a}-minus-{b}", a, b, _PAIRED_METRICS["three"]) for a, b in
                [("uniform-Grid", "80_20-Grid"), ("uniform-Lloyd", "80_20-Lloyd"),
                 ("uniform-Lloyd", "uniform-Grid"), ("80_20-Lloyd", "80_20-Grid")]]
    if experiment == "propagation":
        return [(f"{scheme}-classic-karlsson", f"{scheme}-classic", f"{scheme}-karlsson",
                 _PAIRED_METRICS["three"] + ["failure_interference", "failure_resources"])
                for scheme in ("S1", "S2", "S3")]
    if experiment == "power_sector":
        return [(label, left, right, _PAIRED_METRICS["three"])
                for label, left, right in [("S2-S1", "S2", "S1"), ("S3-S2", "S3", "S2"),
                                           ("S3-S1", "S3", "S1")]]
    if experiment == "tower":
        return [(f"h{height}-h30", f"h{height}", "h30", _PAIRED_METRICS["three"])
                for height in [60, 100, 150]]
    if experiment == "interference":
        # Within each scheme: the modes differ only in the interference term.
        return [(f"{scheme}-{left}-{right}", f"{scheme}-{left}", f"{scheme}-{right}",
                 _PAIRED_METRICS["interference"])
                for scheme in ["S1", "S2", "S3"]
                for left, right in [("noise_only", "active_only"), ("full_load", "active_only")]]
    if experiment == "association":
        return [(f"{scheme}-strongest-nearest", f"{scheme}-strongest", f"{scheme}-nearest",
                 _PAIRED_METRICS["association"]) for scheme in ["S1", "S2", "S3"]]
    if experiment == "demand":
        return [(f"{scheme}-{left}-{right}", f"{scheme}-{left}", f"{scheme}-{right}",
                 _PAIRED_METRICS["demand"])
                for scheme in ["S1", "S2", "S3"]
                for left, right in [("act0.01", "act0.05"), ("act0.10", "act0.05"),
                                    ("rate50", "act0.05")]]
    if experiment == "placement":
        return [("Lloyd_best-Grid", "Lloyd_best", "Grid", _PAIRED_METRICS["three"])]
    return []


def _comparison_summary(run_dir, expected_hash):
    verify_run(run_dir)
    manifest = json.loads((run_dir / "run_manifest.json").read_text(encoding="utf-8"))
    if manifest["config_hash"] != expected_hash:
        raise RuntimeError(f"Run {run_dir} does not match the registry configuration")
    with sqlite3.connect(run_dir / "results.sqlite") as db:
        summary = pd.read_sql_query("SELECT * FROM summary ORDER BY m", db)
        snapshots = pd.read_sql_query("SELECT * FROM snapshots ORDER BY m,snapshot_id", db)
        loads = pd.read_sql_query("SELECT m,snapshot_id,sector_id,is_active,load_fraction "
                                  "FROM loads ORDER BY m,snapshot_id,sector_id", db)
        thresholds = pd.read_sql_query("SELECT * FROM scan_summary ORDER BY metric", db)
    audit = [row for m in summary.m
             for row in json.loads((Path(run_dir)/"coverage"/f"M{m:03d}"/"coverage_audit.json").read_text())]
    columns = ["m", "snapshot_id", "area_digest", "population_digest"]
    snapshots = snapshots.merge(pd.DataFrame(audit)[columns], on=["m", "snapshot_id"], how="left",
                                validate="one_to_one")
    return summary, snapshot_frame(snapshots, loads), loads, thresholds


def _lloyd_comparison_data(run_dir):
    """Read the stored ten-trial Lloyd results without creating mean snapshots."""
    with sqlite3.connect(Path(run_dir) / "results.sqlite") as db:
        trial_summary = pd.read_sql_query(
            "SELECT * FROM lloyd_trial_summary ORDER BY m,trial_id", db)
        trial_snapshots = pd.read_sql_query(
            "SELECT * FROM lloyd_snapshots ORDER BY m,trial_id,snapshot_id", db)
        trial_loads = pd.read_sql_query(
            "SELECT * FROM lloyd_loads ORDER BY m,trial_id,snapshot_id,sector_id", db)
        trials = pd.read_sql_query("SELECT * FROM lloyd_trials ORDER BY m,trial_id", db)
    return trial_summary, trial_snapshots, trial_loads, trials


def _lloyd_mean_summary_frame(trial_summary):
    """Equal-weight trial means and between-trial t intervals for each M."""
    rows = []
    for m, group in trial_summary.groupby("m", sort=True):
        if len(group) != 10:
            raise RuntimeError(f"Lloyd M={m} requires exactly ten trial summaries")
        row = {"m": int(m), "trial_count": int(len(group))}
        for metric, column in [("area", "area_mean"), ("population", "population_mean"),
                               ("satisfaction", "satisfaction_mean")]:
            mean, n, half = mean_ci95(group[column])
            row[f"{metric}_mean"] = mean
            row[f"{metric}_n"] = n
            row[f"{metric}_ci95_half_width"] = half
        row["q_unlimited_mean"] = mean_ci95(group.q_unlimited_mean)[0]
        row["mean_load"] = float(group.mean_load.mean())
        rows.append(row)
    return pd.DataFrame(rows)


def _lloyd_mean_thresholds(mean_summary):
    """Scan the equal-weight mean curve, retaining the usual threshold metadata."""
    rows = []
    if mean_summary.empty:
        return pd.DataFrame(columns=["metric", "m95", "peak", "peak_m", "reached",
                                     "scanned_m_min", "scanned_m_max",
                                     "first_threshold_neighbourhood"])
    m_values = mean_summary.m.astype(int).tolist()
    for metric, mean_column, ci_column in [
            ("area_coverage", "area_mean", "area_ci95_half_width"),
            ("population_coverage", "population_mean", "population_ci95_half_width"),
            ("user_satisfaction", "satisfaction_mean", "satisfaction_ci95_half_width")]:
        values = mean_summary[mean_column].to_numpy(float)
        summary = scan_summary(values, m_values=m_values)
        # threshold_neighbourhood expects the summary-table tuple layout.
        tuple_rows = [(int(row.m), row.area_mean, row.area_ci95_half_width,
                       row.population_mean, row.population_ci95_half_width,
                       row.satisfaction_mean, row.satisfaction_ci95_half_width)
                      for row in mean_summary.itertuples()]
        mean_index, ci_index = {"area_coverage": (1, 2), "population_coverage": (3, 4),
                                "user_satisfaction": (5, 6)}[metric]
        rows.append({"metric": metric, "m95": summary["m95"], "peak": summary["peak"],
                     "peak_m": summary["peak_m"], "reached": int(summary["reached"]),
                     "scanned_m_min": summary["scanned_m_min"],
                     "scanned_m_max": summary["scanned_m_max"],
                     "first_threshold_neighbourhood": json.dumps(
                         threshold_neighbourhood(tuple_rows, mean_index, ci_index, summary["m95"]))})
    return pd.DataFrame(rows)


def _trial_valid_means(trial_snapshots):
    """Per-trial failure fractions and interference over valid snapshots only."""
    rows = []
    for (m, trial_id), group in trial_snapshots.groupby(["m", "trial_id"], sort=True):
        nonempty = group[group.active_count > 0]
        row = {"m": int(m), "trial_id": int(trial_id),
               "snapshot_count": int(len(group)),
               "valid_snapshot_count": int(len(nonempty))}
        for name in ["failure_coverage", "failure_interference", "failure_resources"]:
            row[f"{name}_mean"] = float(group[name].mean())
            row[f"{name}_fraction"] = (float((nonempty[name] / nonempty.active_count).mean())
                                        if len(nonempty) else None)
        valid_interference = group[group.mean_interference_mw.notna()]
        row["mean_interference_mw"] = (float(valid_interference.mean_interference_mw.mean())
                                       if len(valid_interference) else None)
        rows.append(row)
    return pd.DataFrame(rows)


def _lloyd_trial_diagnostics(trial_summary, trial_snapshots, trial_loads, trials):
    """One diagnostic row per stored (M, trial), including raw idle proportions."""
    valid = _trial_valid_means(trial_snapshots)
    load_rows = []
    for (m, trial_id), group in trial_loads.groupby(["m", "trial_id"], sort=True):
        load_rows.append({"m": int(m), "trial_id": int(trial_id),
                          "sector_row_count": int(len(group)),
                          "idle_fraction": float((group.is_active == 0).mean()),
                          "mean_sector_load": float(group.load_fraction.mean())})
    loads = pd.DataFrame(load_rows)
    frame = trials.merge(trial_summary, on=["run_id", "config_id", "m", "trial_id"],
                         how="left", suffixes=("", "_summary"), validate="one_to_one")
    frame = frame.merge(valid, on=["m", "trial_id"], how="left", validate="one_to_one")
    frame = frame.merge(loads, on=["m", "trial_id"], how="left", validate="one_to_one")
    return frame


def _lloyd_mean_long_rows(trial_summary, trial_snapshots, trial_loads):
    """Long-table rows using trial means, never fabricated mean snapshots."""
    valid = _trial_valid_means(trial_snapshots)
    rows = []
    for m, summary_group in trial_summary.groupby("m", sort=True):
        snapshots_m = trial_snapshots[trial_snapshots.m == m]
        loads_m = trial_loads[trial_loads.m == m]
        valid_m = valid[valid.m == m]
        idle_by_trial = loads_m.groupby("trial_id").apply(
            lambda frame: float((frame.is_active == 0).mean()), include_groups=False)
        row = {"m": int(m), "trial_count": int(len(summary_group)),
               "nominal_snapshot_count": int(snapshots_m.snapshot_id.nunique()),
               "snapshot_rows": int(len(snapshots_m)),
               "independent_unit": "trial", "sector_row_count": int(len(loads_m)),
               "idle_fraction": float(idle_by_trial.mean()),
               "mean_sector_load": float(summary_group.mean_load.mean()),
               "mean_interference_mw": float(valid_m.mean_interference_mw.mean()),
               "failure_interference_mean": float(valid_m.failure_interference_mean.mean()),
               "failure_resources_mean": float(valid_m.failure_resources_mean.mean()),
               "failure_interference_fraction": float(valid_m.failure_interference_fraction.mean()),
               "failure_resources_fraction": float(valid_m.failure_resources_fraction.mean())}
        for metric, column in [("area", "area_mean"), ("population", "population_mean"),
                               ("satisfaction", "satisfaction_mean")]:
            row[f"{metric}_mean"] = float(summary_group[column].mean())
        rows.append(row)
    return rows


def _lloyd_mean_load_samples(trial_loads):
    """Average load over snapshots within each (trial, sector), then distribute."""
    samples = (trial_loads.groupby(["m", "trial_id", "sector_id"], as_index=False)
               .agg(load_fraction=("load_fraction", "mean")))
    return samples


def _lloyd_mean_paired_rows(grid, trial_snapshots, metrics):
    """Pair each trial with Grid on common valid snapshots, then pair trials."""
    rows = []
    for m in sorted(set(grid.m) & set(trial_snapshots.m)):
        grid_m = grid[grid.m == m]
        trials_m = trial_snapshots[trial_snapshots.m == m]
        for metric in metrics:
            column = {"area": "area_coverage", "population": "population_coverage",
                      "satisfaction": "user_satisfaction"}[metric]
            trial_differences = []
            for trial_id, trial in trials_m.groupby("trial_id", sort=True):
                merged = grid_m[["m", "snapshot_id", column]].merge(
                    trial[["m", "snapshot_id", column]], on=["m", "snapshot_id"],
                    suffixes=("_grid", "_lloyd"), how="inner")
                merged = merged.dropna(subset=[f"{column}_grid", f"{column}_lloyd"])
                if len(merged):
                    trial_differences.append(float((merged[f"{column}_lloyd"]
                                                    - merged[f"{column}_grid"]).mean()))
            mean, n, half = mean_ci95(trial_differences)
            rows.append({"comparison": "Lloyd_mean-Grid", "m": int(m), "metric": metric,
                         "mean_difference": mean, "ci95_half_width": half,
                         "ci95_low": None if half is None else mean - half,
                         "ci95_high": None if half is None else mean + half,
                         "n": int(n), "ci_basis": "paired_t", "paired_unit": "trial"})
    return rows


def compare_experiment(experiment, base=None, run_dirs=None, artifacts_root=Path("artifacts"),
                       variants=None, restrict_to_design=False):
    """Export a verified comparison; run_dirs is an optional test/notebook override.

    ``variants`` restricts the export to a subset, which is how a partially run
    experiment (for example only the S1 interference entries) is compared
    without inventing rows for missing runs.
    """
    if experiment not in EXPERIMENTS:
        raise ValueError(f"Unknown experiment {experiment!r}")
    base = load_config("configs/base.yaml") if base is None else base
    entries = [(entry, cfg) for entry, cfg in experiment_entries(experiment, base)
               if variants is None or entry.variant in variants]
    if variants is not None:
        unknown = set(variants) - {entry.variant for entry, _ in experiment_entries(experiment, base)}
        if unknown:
            raise ValueError(f"Unknown variants for {experiment}: {sorted(unknown)}")
    if run_dirs is None:
        run_dirs = {entry.variant: default_run_dir("baseline" if experiment == "baseline" else f"{experiment}-{entry.variant}", cfg,
                                                   run_cache(cfg), entry.m_values)
                    for entry, cfg in entries}
    results, rows, snapshots, all_loads, all_thresholds = {}, [], {}, {}, {}
    placement_lloyd = None
    manifests = []
    for entry, cfg in entries:
        if entry.variant not in run_dirs:
            raise RuntimeError(f"Missing completed run for {experiment}/{entry.variant}: {run_dirs.get(entry.variant)}")
        run_dir = Path(run_dirs[entry.variant])
        summary, snapshot, loads, thresholds = _comparison_summary(
            run_dir, resolved_config(cfg)["config_hash"])
        manifests.append(json.loads((run_dir/"run_manifest.json").read_text()))
        if restrict_to_design:
            # One verified full scan may supply the prescribed four measured points.
            info = manifests[-1]
            if (info["snapshot_ids"] is not None or info["snapshot_count"] != 120
                    or not set(entry.m_values) <= set(info["m_values"])):
                raise RuntimeError("Run does not cover the complete formal design")
            if info["m_values"] != entry.m_values:
                summary, snapshot, loads = [table[table.m.isin(entry.m_values)].copy()
                                            for table in (summary, snapshot, loads)]
                thresholds = _lloyd_mean_thresholds(summary)
                info["m_values"] = entry.m_values
        results[entry.variant] = summary
        snapshots[entry.variant] = snapshot
        all_loads[entry.variant] = loads
        all_thresholds[entry.variant] = thresholds
        for metric, (_, mean, ci, n) in _METRICS.items():
            rows.extend({"variant": entry.variant, "m": int(row.m), "metric": metric,
                         "mean": getattr(row, mean), "ci95_half_width": getattr(row, ci),
                         "n": int(getattr(row, n))} for row in summary.itertuples())
        if experiment == "placement" and entry.variant == "Lloyd":
            # The registry/run label remains Lloyd; exports distinguish the chosen
            # main deployment from the separate ten-trial equal-weight aggregate.
            results["Lloyd_best"] = results.pop("Lloyd")
            snapshots["Lloyd_best"] = snapshots.pop("Lloyd")
            all_loads["Lloyd_best"] = all_loads.pop("Lloyd")
            all_thresholds["Lloyd_best"] = all_thresholds.pop("Lloyd")
            for row in rows:
                if row["variant"] == "Lloyd":
                    row["variant"] = "Lloyd_best"
            trial_summary, trial_snapshots, trial_loads, trials = _lloyd_comparison_data(run_dir)
            mean_summary = _lloyd_mean_summary_frame(trial_summary)
            results["Lloyd_mean"] = mean_summary
            all_thresholds["Lloyd_mean"] = _lloyd_mean_thresholds(mean_summary)
            placement_lloyd = (trial_summary, trial_snapshots, trial_loads, trials)
            for metric, (_, mean, ci, n) in _METRICS.items():
                rows.extend({"variant": "Lloyd_mean", "m": int(row.m), "metric": metric,
                             "mean": getattr(row, mean), "ci95_half_width": getattr(row, ci),
                             "n": int(getattr(row, n))} for row in mean_summary.itertuples())
    if len({(tuple(item["m_values"]), tuple(item["snapshot_ids"] or range(item["snapshot_count"])))
            for item in manifests}) > 1:
        raise RuntimeError("Unpaired M or snapshot IDs")
    _check_shared_streams([item["cache_files"] for item in manifests])
    if experiment != "population" and len({item["cache_id"] for item in manifests}) > 1:
        raise RuntimeError("Comparison requires one shared cache")
    invariance = _validate_coverage(experiment, snapshots)
    out = Path(artifacts_root) / f"{experiment}-compare"
    out.mkdir(parents=True, exist_ok=True)
    frame = pd.DataFrame(rows, columns=["variant", "m", "metric", "mean", "ci95_half_width", "n"])
    frame.to_csv(out / f"compare_{experiment}.csv", index=False, lineterminator="\n")
    from .diagnostics import export_diagnostics
    export_diagnostics(experiment, {entry.variant: (Path(run_dirs[entry.variant]), cfg)
                                    for entry, cfg in entries}, out, measured_m=set(frame.m))
    _long_table(experiment, snapshots, all_loads, out)
    _threshold_table(all_thresholds, out)
    _load_distribution(all_loads, out)
    _comparison_figure(experiment, results, out)
    _paired_exports(experiment, snapshots, out, invariance)
    if placement_lloyd is not None:
        trial_summary, trial_snapshots, trial_loads, trials = placement_lloyd
        _lloyd_trial_diagnostics(trial_summary, trial_snapshots, trial_loads, trials).to_csv(
            out / "lloyd_trial_diagnostics.csv", index=False)
        _placement_mean_exports(snapshots["Grid"], trial_summary, trial_snapshots,
                                trial_loads, out)
    if experiment == "placement":
        from .publication import write_manifest
        names = ["compare_placement.csv", "compare_placement.png", "domain.csv",
                 "load_distribution.csv", "long_placement.csv", "thresholds.csv"]
        if placement_lloyd is not None:
            names += ["lloyd_trial_diagnostics.csv", "paired_differences.csv", "periphery.csv"]
        write_manifest(out, names)
    return out


def _placement_mean_exports(grid, trial_summary, trial_snapshots, trial_loads, out):
    """Append Lloyd_mean long/load/paired exports using only stored trial data."""
    long_path = out / "long_placement.csv"
    long_frame = pd.read_csv(long_path)
    mean_rows = _lloyd_mean_long_rows(trial_summary, trial_snapshots, trial_loads)
    pd.concat([long_frame, pd.DataFrame(mean_rows).assign(variant="Lloyd_mean")],
              ignore_index=True).to_csv(long_path, index=False)

    load_path = out / "load_distribution.csv"
    load_frame = pd.read_csv(load_path)
    samples = _lloyd_mean_load_samples(trial_loads)
    mean_load_rows = []
    for m, group in samples.groupby("m", sort=True):
        values = group.load_fraction
        row = {"m": int(m), "sector_row_count": int(len(group)),
               "mean": float(values.mean()), "p05": float(values.quantile(0.05)),
               "p25": float(values.quantile(0.25)), "median": float(values.median()),
               "p75": float(values.quantile(0.75)), "p95": float(values.quantile(0.95)),
               "max": float(values.max())}
        raw = trial_loads[trial_loads.m == m]
        idle = raw.groupby("trial_id").apply(
            lambda frame: float((frame.is_active == 0).mean()), include_groups=False)
        mean_load_rows.append({"variant": "Lloyd_mean", **row, "idle_fraction": float(idle.mean()),
                               "sample_unit": "trial_sector_snapshot_mean"})
    pd.concat([load_frame, pd.DataFrame(mean_load_rows)], ignore_index=True).to_csv(load_path, index=False)

    paired_path = out / "paired_differences.csv"
    paired = pd.read_csv(paired_path)
    mean_paired = _lloyd_mean_paired_rows(grid, trial_snapshots, _PAIRED_METRICS["three"])
    pd.concat([paired, pd.DataFrame(mean_paired)], ignore_index=True).to_csv(paired_path, index=False)


def _long_table(experiment, snapshots, all_loads, out):
    """Per-variant summary for every scheme/factor of the comparison, if present.

    ``idle_fraction`` is the share of idle sector rows (``is_active == 0``) over
    every (snapshot, sector) row, i.e. the same value ``load_distribution.csv``
    reports for that variant and M.
    """
    rows = []
    for variant, frame in snapshots.items():
        loads = all_loads[variant]
        for m, group in frame.groupby("m"):
            load_m = loads[loads.m == m]
            rows.append({"variant": variant, "m": int(m), "snapshots": int(len(group)),
                         "sector_row_count": int(len(load_m)),
                         "idle_fraction": (float((load_m.is_active == 0).mean())
                                           if len(load_m) else None),
                         "area_mean": float(group.area_coverage.mean()),
                         "population_mean": float(group.population_coverage.mean()),
                         "satisfaction_mean": float(group.user_satisfaction.mean())
                         if group.user_satisfaction.notna().any() else None,
                         "mean_sector_load": float(group.mean_sector_load.mean()),
                         "mean_interference_mw": float(group.mean_interference_mw.mean())
                         if group.mean_interference_mw.notna().any() else None,
                         "failure_interference_mean": float(group.failure_interference.mean()),
                         "failure_resources_mean": float(group.failure_resources.mean())})
    pd.DataFrame(rows).to_csv(out / f"long_{experiment}.csv", index=False)


THRESHOLD_COLUMNS = ["variant", "metric", "m95", "peak", "peak_m", "reached",
                     "scanned_m_min", "scanned_m_max", "first_threshold_neighbourhood"]


def _threshold_table(all_thresholds, out):
    """Consolidate every run's scan_summary into one thresholds.csv.

    Small-M comparisons keep their explicit ``scanned_m_min``/``scanned_m_max``:
    an m95 of None with ``reached == 0`` means "not reached inside the scanned
    range", never a formal M95 of the full curve.
    """
    rows = []
    for variant, frame in all_thresholds.items():
        for row in frame.itertuples():
            rows.append({"variant": variant, "metric": row.metric, "m95": row.m95,
                         "peak": row.peak, "peak_m": row.peak_m, "reached": int(row.reached),
                         "scanned_m_min": row.scanned_m_min, "scanned_m_max": row.scanned_m_max,
                         "first_threshold_neighbourhood": row.first_threshold_neighbourhood})
    pd.DataFrame(rows, columns=THRESHOLD_COLUMNS).to_csv(out / "thresholds.csv", index=False)


def _load_distribution(all_loads, out):
    """Per variant, M: idle share and order statistics of the raw sector loads."""
    rows = []
    for variant, loads in all_loads.items():
        for row in load_distribution_rows(loads):
            rows.append({"variant": variant, **row})
    frame = pd.DataFrame(rows, columns=["variant", "m", "sector_row_count", "idle_fraction",
                                       "mean", "p05", "p25", "median", "p75", "p95", "max"])
    frame.to_csv(out / "load_distribution.csv", index=False)


def _paired_exports(experiment, snapshots, out, invariance):
    """Write paired_differences.csv (and coverage_invariance.csv where defined)."""
    # A partial comparison (some variants not run yet) exports only complete pairs
    # instead of failing or inventing the missing side.
    design = [triple for triple in _paired_design(experiment)
              if triple[1] in snapshots and triple[2] in snapshots]
    rows = []
    for label, left, right, metrics in design:
        rows.extend(paired_rows(label, snapshots[left], snapshots[right], metrics))
    columns = ["comparison", "m", "metric", "mean_difference", "ci95_half_width",
               "ci95_low", "ci95_high", "n"]
    if experiment == "placement":
        columns += ["ci_basis", "paired_unit"]
        for row in rows:
            row["ci_basis"] = "paired_t"
            row["paired_unit"] = "snapshot"
    if rows:
        pd.DataFrame(rows, columns=columns).to_csv(out / "paired_differences.csv", index=False)
    if _coverage_invariance_design(experiment):
        # A partial comparison may leave every intended pair incomplete: still
        # publish the contract's header so a reader sees "no pairs yet" rather
        # than an unreadable 2-byte file.
        pd.DataFrame(invariance, columns=COVERAGE_INVARIANCE_COLUMNS).to_csv(
            out / "coverage_invariance.csv", index=False)


def _validate_coverage(experiment, snapshots):
    rows = []
    for scheme in ("S1", "S2", "S3"):
        for left, right, check in _coverage_invariance_design(experiment):
            a, b = f"{scheme}-{left}", f"{scheme}-{right}"
            if a in snapshots and b in snapshots:
                row = coverage_invariance_rows(f"{a}-{right}", snapshots[a], snapshots[b],
                                               check_rate=check)
                if check and not (row["area_identical"] and row["population_identical"]):
                    raise RuntimeError(f"Pointwise coverage mismatch: {a} versus {b}")
                rows.append(row)
    return rows


def _coverage_invariance_design(experiment):
    """(left, right, check_rate) triples whose coverage must stay identical."""
    if experiment == "interference":
        return [("noise_only", "active_only", True), ("full_load", "active_only", True)]
    if experiment == "demand":
        # Raising the target rate to 50 Mbps moves the receive threshold, so its
        # coverage is allowed to differ; the activation-only pairs are not.
        return [("act0.01", "act0.05", True), ("act0.10", "act0.05", True),
                ("rate50", "act0.05", False)]
    return []


def _comparison_figure(experiment, results, out):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    small = experiment in {"interference", "association", "demand"}
    metrics = ["satisfaction"] if small else list(_METRICS)
    fig, axes = plt.subplots(1, len(metrics), figsize=(6 * len(metrics), 4.5),
                             sharey=True, constrained_layout=True)
    axes = [axes] if len(metrics) == 1 else list(axes)
    for ax, metric in zip(axes, metrics):
        for variant, frame in results.items():
            _, mean, ci, _ = _METRICS[metric]
            ax.errorbar(frame.m, frame[mean], yerr=frame[ci], marker="o", ms=4,
                        lw=0.7 if small else 1.0, alpha=0.75, capsize=2, label=variant)
        ax.axhline(0.95, color="black", ls="--", lw=0.8)
        ax.set(xlabel="Number of sites M", ylabel="Mean (95% t CI)", title=metric, ylim=(0, 1.03))
        ax.grid(alpha=0.2)
    axes[0].legend(fontsize=8)
    if small:
        fig.suptitle("Only measured M values; light lines are visual guides, not interpolation")
    fig.savefig(out / f"compare_{experiment}.png", dpi=180)
    plt.close(fig)


def _run_experiment(args, base):
    prepared = _prepare_entries(args.experiment, base, args.variant)
    if args.run_dir and len(prepared) != 1:
        raise SystemExit("--run-dir requires --variant with exactly one entry")
    # Preflight every gate before any entry starts; no partial scan from a late
    # missing smoke or validation record.
    for entry, cfg, cache in prepared:
        _check_run_gates(args.experiment, entry.variant, cfg, cache)
    run_dirs = {}
    for entry, cfg, cache in prepared:
        mode = "baseline" if args.experiment == "baseline" else f"{args.experiment}-{entry.variant}"
        run_dir = (Path(args.run_dir) if args.run_dir else
                   default_run_dir(mode, cfg, cache, entry.m_values))
        execute_run(cfg, cache, run_dir, entry.m_values, None, args.resume,
                    experiment=args.experiment, variant=entry.variant)
        report(run_dir)
        run_dirs[entry.variant] = run_dir
        print(f"{args.experiment} {entry.variant}: complete {run_dir}", flush=True)
    return run_dirs


def acceptance_diagnostics():
    from .core import simulate_service
    rows = []
    for case, active in [("partial", [True, True]), ("idle", [True, False])]:
        result = simulate_service(active, [True, True], [0, 1], [[3, 2], [1, 126]], 1)
        for i, load in enumerate(result.loads):
            rows.append({"case": case, "sector": i, "candidate_count": int(result.candidate_counts[i]),
                         "active": bool(result.is_active[i]), "load": float(load)})
    return rows


def validate(config_path):
    Path("artifacts/validation").mkdir(parents=True, exist_ok=True)
    command = [sys.executable, "-m", "pytest", "-q", "--junitxml=artifacts/validation/acceptance.xml"]
    with open("artifacts/validation/acceptance.log", "w", encoding="utf-8") as log:
        print(json.dumps(acceptance_diagnostics()), file=log, flush=True)
        result = subprocess.run(command, stdout=log, stderr=subprocess.STDOUT, check=False)
    print(Path("artifacts/validation/acceptance.log").read_text(encoding="utf-8"))
    if result.returncode:
        Path("artifacts/validation/status.json").write_text('{"passed": false}\n', encoding="utf-8")
        raise SystemExit("正式验收失败：禁止完整扫描。详见验收日志；不自动修改公式或验收值。")
    status = {"passed": True, "config_hash": resolved_config(load_config(config_path))["config_hash"],
              "code": code_version()}
    Path("artifacts/validation/status.json").write_text(json.dumps(status, indent=2), encoding="utf-8")
    print("回归测试通过（当前代码与配置）")


def grid_review_config(base, spec):
    """Build one review configuration from the selected base YAML."""
    inputs = base.model_dump(exclude=set(SimulationConfig.model_computed_fields))
    return SimulationConfig.model_validate(inputs | spec.overrides)


def grid_review_rows(base):
    """Review each distinct radio geometry, including both minimum-J Lloyd layouts."""
    from .lloyd import plan_lloyd_trials
    rows = []
    for spec in GRID_REVIEW_CONFIGS:
        cfg = grid_review_config(base, spec)
        for m in GRID_REVIEW_M:
            sites, _ = deploy_sites(m)
            coverage = {grid: theoretical_area_coverage(sites, cfg, grid / 1000.0)
                        for grid in GRID_REVIEW_GRIDS_M}
            rows.append({"config": spec.label, "scheme": cfg.scheme, "placement": cfg.placement,
                         "association_rule": cfg.association_rule,
                         "base_station_height_m": float(cfg.base_station_height_m),
                         "required_rate_bps": float(cfg.required_rate_bps),
                         "m": int(m),
                         "theoretical_area_100m": coverage[100.0],
                         "theoretical_area_50m": coverage[50.0],
                         "absolute_difference": abs(coverage[100.0] - coverage[50.0]),
                         "config_hash": resolved_config(cfg)["config_hash"]})
    for layout in ("80_20", "uniform"):
        spec = GridReviewConfig("Lloyd", {"placement": "Lloyd", "population_layout": layout})
        cfg = grid_review_config(base, spec)
        residents = _residents(cfg)
        for m in GRID_REVIEW_M:
            trials = plan_lloyd_trials(m, residents, cfg.master_seed)
            chosen = next(trial for trial in trials if trial["chosen"])
            coverage = {grid: theoretical_area_coverage(chosen["final_xy"], cfg, grid / 1000.0)
                        for grid in GRID_REVIEW_GRIDS_M}
            label = "S1-Lloyd-30Mbps-h30" if layout == "80_20" else "S1-Lloyd-uniform"
            rows.append({"config": label, "scheme": cfg.scheme, "placement": "Lloyd",
                         "association_rule": cfg.association_rule,
                         "base_station_height_m": float(cfg.base_station_height_m),
                         "required_rate_bps": float(cfg.required_rate_bps), "m": int(m),
                         "theoretical_area_100m": coverage[100.0], "theoretical_area_50m": coverage[50.0],
                         "absolute_difference": abs(coverage[100.0] - coverage[50.0]),
                         "chosen_trial": chosen["trial_id"], "J": chosen["J"],
                         "config_hash": resolved_config(cfg)["config_hash"]})
    return rows


def grid_decision(rows, config_hash, previous=None):
    """Freeze 50 m when any deployment exceeds one percentage point; never downgrade.

    ``previous`` is the existing decision record.  Once 50 m has been frozen the
    rule keeps it even if a later review happens to fall inside the tolerance,
    because area results computed at 50 m must not silently fall back to 100 m.
    """
    exceeded = [row for row in rows if row["absolute_difference"] > GRID_REVIEW_TOLERANCE]
    previously_50m = bool(previous and previous.get("selected_grid_spacing_m") == 50)
    selected = 50 if (exceeded or previously_50m) else 100
    if exceeded:
        reason = "at least one review deployment differs by more than 0.01"
    elif previously_50m:
        reason = "an earlier review already froze 50 m; the rule never downgrades"
    else:
        reason = "every review deployment stays within 0.01"
    worst = max(rows, key=lambda row: row["absolute_difference"])
    return {"selected_grid_spacing_m": selected,
            "reason": reason,
            "rule": GRID_REVIEW_RULE,
            "criterion": "max absolute theoretical shadow-probability area difference <= 0.01",
            "grid_review_rows": len(rows),
            "grid_review_configs": GRID_REVIEW_CONFIG_COUNT,
            "grid_review_m": list(GRID_REVIEW_M),
            "grid_review_grids_m": list(GRID_REVIEW_GRIDS_M),
            "max_absolute_difference": float(worst["absolute_difference"]),
            "exceeding_deployments": [[row["config"], row["m"], float(row["absolute_difference"])]
                                      for row in exceeded],
            "previously_selected_grid_spacing_m": (previous or {}).get("selected_grid_spacing_m"),
            "config_hash": config_hash,
            "code": code_version(),
            "frozen_at": datetime.now(timezone.utc).isoformat()}


def grid_review(cfg, root):
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    rows = grid_review_rows(cfg)
    frame = pd.DataFrame(rows)
    frame.to_csv(root / "grid_review.csv", index=False)
    decision_path = root / "grid_resolution.json"
    previous = None
    if decision_path.exists():
        previous = json.loads(decision_path.read_text(encoding="utf-8"))
    decision = grid_decision(rows, resolved_config(cfg)["config_hash"], previous)
    decision_path.write_text(json.dumps(decision, ensure_ascii=False, indent=2) + "\n",
                             encoding="utf-8")
    print(frame.to_string(index=False))
    print(f"grid review: {len(rows)} rows over {GRID_REVIEW_CONFIG_COUNT} configurations; "
          f"max |100m-50m| = {decision['max_absolute_difference']:.6g}")
    print(f"formal resolution frozen at {decision['selected_grid_spacing_m']} m "
          f"({decision['reason']})")
    return decision["selected_grid_spacing_m"]


def main(argv=None):
    parser = argparse.ArgumentParser(prog="rural-sim", description="Reproducible rural coverage experiments")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("validate"); p.add_argument("--config", default="configs/base.yaml")
    p = sub.add_parser("smoke"); p.add_argument("--config", default="configs/base.yaml")
    p.add_argument("--experiment", choices=list(EXPERIMENTS), default="baseline")
    p.add_argument("--variant", default=None)
    p = sub.add_parser("grid-review"); p.add_argument("--config", default="configs/base.yaml")
    p = sub.add_parser("run"); p.add_argument("--config", default="configs/base.yaml")
    p.add_argument("--experiment", choices=list(EXPERIMENTS), default="baseline")
    p.add_argument("--variant", default=None)
    p.add_argument("--resume", action="store_true"); p.add_argument("--run-dir", default=None)
    p.add_argument("--approved", action="store_true", help="explicit authorisation for the full scan")
    p = sub.add_parser("report"); p.add_argument("run_dir"); p.add_argument("--publish", default=None)
    p = sub.add_parser("verify"); p.add_argument("run_dir")
    p = sub.add_parser("compare"); p.add_argument("--experiment", choices=list(EXPERIMENTS), required=True)
    p.add_argument("--config", default="configs/base.yaml")
    args = parser.parse_args(argv)
    if args.command == "run" and args.approved is not True:
        raise SystemExit("完整扫描需要显式授权：加上 --approved")
    if args.command == "validate":
        validate(args.config); return
    if args.command == "report":
        report(args.run_dir, args.publish); return
    if args.command == "verify":
        verify_run(args.run_dir); print(f"{args.run_dir} 校验通过"); return
    cfg = load_config(args.config)
    if args.command == "compare":
        out = compare_experiment(args.experiment, cfg)
        print(f"Comparison exported to {out}")
        return
    if args.command == "grid-review":
        selected = grid_review(cfg, "artifacts/grid_review")
        if selected != cfg.grid_spacing_m:
            raise SystemExit(f"需将 configs/base.yaml 的 grid_spacing_m 改为 {selected}，生成新缓存后再运行；未启动完整扫描。")
        ensure_cache(cfg)
        return
    if args.command == "run":
        _run_experiment(args, cfg)
        return
    for entry, entry_cfg, cache in _prepare_entries(args.experiment, cfg, args.variant):
        # One smoke directory per registry entry, even when two entries are
        # configuration-equivalent aliases (see smoke_mode).
        execute_run(entry_cfg, cache,
                    default_run_dir(smoke_mode(args.experiment, entry.variant), entry_cfg, cache,
                                    SMOKE_M, SMOKE_SNAPSHOTS),
                    SMOKE_M, SMOKE_SNAPSHOTS, True, experiment=args.experiment, variant=entry.variant)
        print(f"smoke {args.experiment} {entry.variant}: complete config_hash="
              f"{resolved_config(entry_cfg)['config_hash']}", flush=True)


if __name__ == "__main__":
    main()
