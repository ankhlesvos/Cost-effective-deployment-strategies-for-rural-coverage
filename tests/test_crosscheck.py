"""Cross-validation against the independent S1 implementation on branch feature/phase1-crosscheck.

The reference numbers live in reference/s1_crosscheck/results (see its README). This test
compares the newest completed full scan under artifacts/ with them, so a change in the
core algorithm cannot silently move the published phase-one results.
"""
import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

ROOT = Path(__file__).parents[1]
REFERENCE = ROOT / "reference" / "s1_crosscheck" / "results"


def latest_full_scan():
    """Newest completed M=1..100, R=120 run under artifacts/, or None."""
    runs = []
    for manifest_path in (ROOT / "artifacts").glob("*/run_manifest.json"):
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if (manifest.get("status") == "complete"
                and manifest.get("m_values") == list(range(1, 101))
                and manifest.get("snapshot_count") == 120):
            runs.append((manifest.get("completed_at", ""), manifest_path.parent))
    return max(runs)[1] if runs else None


def test_matches_independent_s1_implementation():
    run_dir = latest_full_scan()
    if run_dir is None:
        pytest.skip("no completed full scan under artifacts/")
    ours = pd.read_csv(run_dir / "exports" / "summary.csv").sort_values("m")
    theirs = pd.read_csv(REFERENCE / "curves_with_ci.csv").sort_values("m")
    assert list(ours.m) == list(theirs.m) == list(range(1, 101))

    def half_width(metric):
        return theirs[f"{metric}_hi"] - theirs[f"{metric}_lo"]

    pairs = [
        ("area_mean", theirs["area_coverage"]),
        ("population_mean", theirs["population_coverage"]),
        ("satisfaction_mean", theirs["user_satisfaction"]),
        ("area_ci95_half_width", half_width("area_coverage") / 2),
        ("population_ci95_half_width", half_width("population_coverage") / 2),
        ("satisfaction_ci95_half_width", half_width("user_satisfaction") / 2),
        ("failure_coverage_fraction", theirs["coverage_fail"]),
        ("failure_interference_fraction", theirs["interference_fail"]),
        ("failure_resources_fraction", theirs["resource_fail"]),
        ("mean_load", theirs["mean_load"]),
        # Derived export columns: absent in runs exported before they were added.
        ("population_minus_area_mean", theirs["population_minus_area"]),
        ("population_minus_area_ci95_half_width", half_width("population_minus_area") / 2),
        ("idle_fraction", theirs["idle_fraction"]),
        ("mean_throughput_mbps", theirs["mean_throughput_mbps"]),
    ]
    compared = 0
    for column, expected in pairs:
        if column not in ours:
            continue
        compared += 1
        assert np.allclose(ours[column].to_numpy(float), expected.to_numpy(float),
                           rtol=0, atol=1e-12), column
    assert compared >= 10


def test_reference_scan_summary_thresholds():
    """The published M95 values are the ones the phase-one conclusions quote."""
    summary = pd.read_csv(REFERENCE / "scan_summary.csv").set_index("metric")
    assert summary.loc["area_coverage", "m95"] == 9
    assert summary.loc["population_coverage", "m95"] == 8
    assert pd.isna(summary.loc["user_satisfaction", "m95"])
    assert summary.loc["user_satisfaction", "peak_m"] == 62
