"""SQLite storage, checkpoints, reproducible run manifests, and CSV/figure export."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import platform
import importlib.metadata
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import tempfile

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

from .config import SimulationConfig, resolved_config
from .core import mean_ci95, run_deployment, scan_summary
from .lloyd import LLOYD_TRIALS

# Paired-comparison metric vocabulary: the SQL column each metric is read from.
PAIRED_COLUMNS = {
    "area": "area_coverage",
    "population": "population_coverage",
    "satisfaction": "user_satisfaction",
    "satisfied_count": "satisfied_count",
    "failure_interference": "failure_interference",
    "failure_resources": "failure_resources",
    "mean_interference_mw": "mean_interference_mw",
    "sector_load": "mean_sector_load",
}

PAIRED_KEY = ["m", "snapshot_id"]


def snapshot_frame(snapshots, loads):
    """Snapshot-level comparison frame.

    ``sector_load`` is the per-snapshot mean actual load over every sector of the
    deployment, which makes the association comparison use the same snapshot as
    the coverage and satisfaction pairing.
    """
    frame = snapshots.copy()
    per_snapshot = loads.groupby(PAIRED_KEY, as_index=False).load_fraction.mean()
    return frame.merge(per_snapshot.rename(columns={"load_fraction": "mean_sector_load"}),
                       on=PAIRED_KEY, how="left", validate="one_to_one")


def paired_difference(left, right, column, key=PAIRED_KEY):
    """Mean paired difference over common snapshots where both sides are valid.

    Only snapshots present in both frames and finite on both sides enter the
    difference; ``n`` counts those pairs.  The interval is the 95% t interval of
    the difference series, so it is the uncertainty of the paired effect rather
    than of either mean.  A single usable pair has no interval.
    """
    merged = left[key + [column]].merge(right[key + [column]], on=key, how="inner",
                                        suffixes=("_left", "_right"))
    usable = merged.dropna(subset=[f"{column}_left", f"{column}_right"])
    difference = (usable[f"{column}_left"] - usable[f"{column}_right"]).to_numpy(float)
    mean, n, half_width = mean_ci95(difference)
    return {"mean_difference": mean, "ci95_half_width": half_width,
            "ci95_low": None if half_width is None else mean - half_width,
            "ci95_high": None if half_width is None else mean + half_width, "n": int(n)}


def paired_rows(comparison, left, right, metrics, key=PAIRED_KEY):
    """One row per (comparison, m, metric) with a numeric paired t interval."""
    rows = []
    for m in sorted(set(left.m) & set(right.m)):
        left_m, right_m = left[left.m == m], right[right.m == m]
        for metric in metrics:
            row = {"comparison": comparison, "m": int(m), "metric": metric}
            row |= paired_difference(left_m, right_m, PAIRED_COLUMNS[metric], key)
            rows.append(row)
    return rows


def coverage_invariance_rows(comparison, left, right, key=PAIRED_KEY, check_rate=True):
    """Whether a pair keeps area and population coverage pointwise identical.

    Interference modes and activation rates must not touch coverage; changing the
    *target rate* does, because the receive threshold is derived from it, so such
    a pair is exempt and the row reports ``exempt=True`` instead of a verdict.
    (Bandwidth stays fixed at 20 MHz; only the required rate moves the threshold.)
    """
    columns = key + ["area_coverage", "population_coverage"]
    if check_rate:
        columns += ["area_digest", "population_digest"]
    for frame in (left, right):
        if (frame.empty or not set(columns) <= set(frame) or frame[columns].isna().any().any()
                or frame.duplicated(key).any()):
            raise ValueError("Missing or duplicate pointwise coverage evidence")
    merged = left[columns].merge(right[columns], on=key, how="outer", indicator=True,
                                 validate="one_to_one", suffixes=("_left", "_right"))
    if not merged["_merge"].eq("both").all():
        raise ValueError("Coverage frame keys differ")
    if not check_rate:
        return {"comparison": comparison, "common_snapshots": int(len(merged)),
                "exempt": True, "area_identical": None, "population_identical": None,
                "max_area_difference": None, "max_population_difference": None}
    area = np.abs(merged.area_coverage_left.to_numpy(float)
                  - merged.area_coverage_right.to_numpy(float))
    population = np.abs(merged.population_coverage_left.to_numpy(float)
                        - merged.population_coverage_right.to_numpy(float))
    return {"comparison": comparison, "common_snapshots": int(len(merged)), "exempt": False,
            "area_identical": bool(np.all(area == 0.0) and merged.area_digest_left.eq(merged.area_digest_right).all()),
            "population_identical": bool(np.all(population == 0.0) and merged.population_digest_left.eq(merged.population_digest_right).all()),
            "max_area_difference": float(area.max()) if len(area) else None,
            "max_population_difference": float(population.max()) if len(population) else None}


LOAD_SELECTORS = {
    "sector_row_count": lambda frame: int(len(frame)),
    "idle_fraction": lambda frame: float((frame.is_active == 0).mean()) if len(frame) else None,
    "mean": lambda frame: float(frame.load_fraction.mean()) if len(frame) else None,
    "p05": lambda frame: float(frame.load_fraction.quantile(0.05)) if len(frame) else None,
    "p25": lambda frame: float(frame.load_fraction.quantile(0.25)) if len(frame) else None,
    "median": lambda frame: float(frame.load_fraction.median()) if len(frame) else None,
    "p75": lambda frame: float(frame.load_fraction.quantile(0.75)) if len(frame) else None,
    "p95": lambda frame: float(frame.load_fraction.quantile(0.95)) if len(frame) else None,
    "max": lambda frame: float(frame.load_fraction.max()) if len(frame) else None,
}


def load_distribution_rows(loads):
    """Per-variant, per-M load distribution over sector rows.

    Quantiles are taken over every (snapshot, sector) row, matching the
    specification's idle-sector ratio and load-distribution reporting for the
    demand experiment.  No histogram bins are imposed: the order statistics keep
    the full distribution shape.
    """
    rows = []
    for (m,), frame in loads.groupby(["m"]):
        row = {"m": int(m)}
        row |= {name: selector(frame) for name, selector in LOAD_SELECTORS.items()}
        rows.append(row)
    return rows

SCHEMA = """
CREATE TABLE IF NOT EXISTS snapshots (
 run_id TEXT NOT NULL, config_id TEXT NOT NULL, m INTEGER NOT NULL, snapshot_id INTEGER NOT NULL,
 active_count INTEGER NOT NULL, satisfied_count INTEGER NOT NULL, area_coverage REAL NOT NULL,
 population_coverage REAL NOT NULL, user_satisfaction REAL, failure_coverage INTEGER NOT NULL,
 failure_interference INTEGER NOT NULL, failure_resources INTEGER NOT NULL, q_unlimited REAL,
 total_rate_bps REAL NOT NULL, mean_interference_mw REAL,
 PRIMARY KEY(run_id,config_id,m,snapshot_id));
CREATE TABLE IF NOT EXISTS sectors (
 run_id TEXT NOT NULL, config_id TEXT NOT NULL, m INTEGER NOT NULL, sector_id INTEGER NOT NULL,
 site_slot INTEGER NOT NULL, local_id INTEGER NOT NULL, azimuth_deg REAL NOT NULL,
 p_max_w REAL NOT NULL, gain_peak_dbi REAL NOT NULL, bandwidth_hz REAL NOT NULL,
 PRIMARY KEY(run_id,config_id,m,sector_id));
CREATE TABLE IF NOT EXISTS loads (
 run_id TEXT NOT NULL, config_id TEXT NOT NULL, m INTEGER NOT NULL, snapshot_id INTEGER NOT NULL,
 sector_id INTEGER NOT NULL, candidate_count INTEGER NOT NULL, is_active INTEGER NOT NULL,
 load_fraction REAL NOT NULL, PRIMARY KEY(run_id,config_id,m,snapshot_id,sector_id));
CREATE TABLE IF NOT EXISTS sites (
 run_id TEXT NOT NULL, config_id TEXT NOT NULL, m INTEGER NOT NULL, site_slot INTEGER NOT NULL,
 x_km REAL NOT NULL, y_km REAL NOT NULL, height_m REAL NOT NULL, site_id TEXT NOT NULL,
 PRIMARY KEY(run_id,config_id,m,site_slot));
CREATE TABLE IF NOT EXISTS summary (
 run_id TEXT NOT NULL, config_id TEXT NOT NULL, m INTEGER NOT NULL,
 area_mean REAL, area_n INTEGER, area_ci95_half_width REAL, population_mean REAL,
 population_n INTEGER, population_ci95_half_width REAL, satisfaction_mean REAL,
 satisfaction_n INTEGER, satisfaction_ci95_half_width REAL, q_unlimited_mean REAL,
 failure_coverage_fraction REAL, failure_interference_fraction REAL,
 failure_resources_fraction REAL, satisfied_fraction REAL, mean_load REAL,
 PRIMARY KEY(run_id,config_id,m));
CREATE TABLE IF NOT EXISTS scan_summary (
 run_id TEXT NOT NULL, config_id TEXT NOT NULL, metric TEXT NOT NULL, m95 INTEGER,
 peak REAL, peak_m INTEGER, reached INTEGER NOT NULL, scanned_m_min INTEGER,
 scanned_m_max INTEGER, first_threshold_neighbourhood TEXT,
 PRIMARY KEY(run_id,config_id,metric));
CREATE TABLE IF NOT EXISTS checkpoints (
 run_id TEXT NOT NULL, config_id TEXT NOT NULL, m INTEGER NOT NULL, checksum TEXT,
 PRIMARY KEY(run_id,config_id,m));
CREATE TABLE IF NOT EXISTS lloyd_trials (
 run_id TEXT NOT NULL, config_id TEXT NOT NULL, m INTEGER NOT NULL, trial_id INTEGER NOT NULL,
 seed_path TEXT NOT NULL, initial_xy TEXT NOT NULL, final_xy TEXT NOT NULL, J REAL NOT NULL,
 iterations INTEGER NOT NULL, converged INTEGER NOT NULL, chosen INTEGER NOT NULL,
 degenerate INTEGER NOT NULL, PRIMARY KEY(run_id,config_id,m,trial_id));
CREATE TABLE IF NOT EXISTS lloyd_snapshots (
 run_id TEXT NOT NULL, config_id TEXT NOT NULL, m INTEGER NOT NULL, trial_id INTEGER NOT NULL,
 snapshot_id INTEGER NOT NULL, active_count INTEGER NOT NULL, satisfied_count INTEGER NOT NULL,
 area_coverage REAL NOT NULL, population_coverage REAL NOT NULL, user_satisfaction REAL,
 failure_coverage INTEGER NOT NULL, failure_interference INTEGER NOT NULL,
 failure_resources INTEGER NOT NULL, q_unlimited REAL, total_rate_bps REAL NOT NULL,
 mean_interference_mw REAL, PRIMARY KEY(run_id,config_id,m,trial_id,snapshot_id));
CREATE TABLE IF NOT EXISTS lloyd_loads (
 run_id TEXT NOT NULL, config_id TEXT NOT NULL, m INTEGER NOT NULL, trial_id INTEGER NOT NULL,
 snapshot_id INTEGER NOT NULL, sector_id INTEGER NOT NULL, candidate_count INTEGER NOT NULL,
 is_active INTEGER NOT NULL, load_fraction REAL NOT NULL,
 PRIMARY KEY(run_id,config_id,m,trial_id,snapshot_id,sector_id));
CREATE TABLE IF NOT EXISTS lloyd_trial_summary (
 run_id TEXT NOT NULL, config_id TEXT NOT NULL, m INTEGER NOT NULL, trial_id INTEGER NOT NULL,
 area_mean REAL, area_n INTEGER, area_ci95_half_width REAL, population_mean REAL,
 population_n INTEGER, population_ci95_half_width REAL, satisfaction_mean REAL,
 satisfaction_n INTEGER, satisfaction_ci95_half_width REAL, q_unlimited_mean REAL,
 mean_load REAL, PRIMARY KEY(run_id,config_id,m,trial_id));
"""

CHECKSUM_TABLES = [("sites", "site_slot"), ("sectors", "sector_id"), ("snapshots", "snapshot_id"),
                   ("loads", "snapshot_id,sector_id"), ("summary", "m")]
LLOYD_CHECKSUM_TABLES = [("lloyd_trials", "trial_id"), ("lloyd_snapshots", "trial_id,snapshot_id"),
                         ("lloyd_loads", "trial_id,snapshot_id,sector_id"),
                         ("lloyd_trial_summary", "trial_id")]


def atomic_json(path, data):
    path = Path(path)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as f:
        json.dump(data, f, ensure_ascii=False, indent=2, allow_nan=False)
        temp = Path(f.name)
    temp.replace(path)


EXPORT_PREFIX = "results/"


def filter_export_status(status):
    """Drop `results/` entries from `git status --porcelain` output.

    ``results/`` holds published exports, not code.  The content fingerprint
    already excludes those files, so the porcelain status must exclude them too:
    otherwise publishing a new ``results/stage2/`` silently changes every run
    directory and invalidates every gate record even though the code is
    identical.  Both tracked modifications (`` M results/README.md``) and
    untracked publications (``?? results/stage2/``) are removed; a rename drops
    only when every path it names lives under ``results/``.  Everything else is
    kept verbatim, so a real source edit still shows up.
    """
    kept = []
    for line in status.splitlines():
        if not line.strip():
            continue
        paths = [part.strip() for part in line[3:].split(" -> ")] if len(line) > 3 else []
        if paths and all(path.startswith(EXPORT_PREFIX) for path in paths):
            continue
        kept.append(line)
    return "\n".join(kept)


def code_version():
    try:
        head = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
        raw_status = subprocess.check_output(["git", "status", "--porcelain"], text=True).strip()
        # Publishing results/ must not change the fingerprint (see filter_export_status).
        status = filter_export_status(raw_status)
        files = subprocess.check_output(["git", "ls-files", "-co", "--exclude-standard"], text=True).splitlines()
        # results/ holds exported outputs, not code: publishing them must not change the fingerprint.
        files = [name for name in files if not name.startswith(EXPORT_PREFIX)]
        digest = hashlib.sha256()
        for name in sorted(files):
            path = Path(name)
            digest.update(name.encode())
            digest.update(path.read_bytes())
        content_sha256 = digest.hexdigest()
    except (OSError, subprocess.CalledProcessError):
        return {"head": None, "status": "unavailable", "status_sha256": None}
    return {"head": head, "status": status, "status_sha256": hashlib.sha256(status.encode()).hexdigest(),
            "content_sha256": content_sha256}


def dependency_versions():
    packages = ("numpy", "scipy", "pandas", "matplotlib", "pyyaml", "pydantic", "pytest")
    return {"python": platform.python_version(),
            **{name: importlib.metadata.version(name) for name in packages}}


def frame_ids(ids, count):
    values = list(range(count) if ids is None else ids)
    if (not values or any(isinstance(i, bool) or not isinstance(i, (int, np.integer))
                          or not 0 <= i < count for i in values)
            or values != sorted(set(values)) or values[0] != 0):
        raise ValueError("Expected increasing unique snapshot IDs including t=0 within cache")
    return list(map(int, values))


def verify_keys(db, run_id, config_id, m, ids, sectors_per_site):
    def keys(table, columns):
        return set(db.execute(f"SELECT {columns} FROM {table} WHERE run_id=? AND config_id=? AND m=?",
                              (run_id, config_id, m)))
    sectors = {(3*i+j, i, j) for i in range(m) for j in range(sectors_per_site)}
    if (keys("sites", "site_slot") != {(i,) for i in range(m)}
            or keys("sectors", "sector_id,site_slot,local_id") != sectors
            or keys("snapshots", "snapshot_id") != {(t,) for t in ids}
            or keys("loads", "snapshot_id,sector_id") != {(t,b) for t in ids for b,_,_ in sectors}
            or keys("summary", "m") != {(m,)}):
        raise RuntimeError(f"Corrupt M={m}: incomplete deployment keys")


def scan_rows(db, run_id, config_id):
    rows = db.execute("SELECT m,area_mean,area_ci95_half_width,population_mean,population_ci95_half_width,"
                      "satisfaction_mean,satisfaction_ci95_half_width FROM summary "
                      "WHERE run_id=? AND config_id=? ORDER BY m", (run_id, config_id)).fetchall()
    for metric, idx in [("area_coverage", 1), ("population_coverage", 3), ("user_satisfaction", 5)]:
        result = scan_summary([r[idx] for r in rows], m_values=[r[0] for r in rows])
        yield (run_id, config_id, metric, result["m95"], result["peak"], result["peak_m"],
               int(result["reached"]), result["scanned_m_min"], result["scanned_m_max"],
               json.dumps(threshold_neighbourhood(rows, idx, idx+1, result["m95"])))


def default_run_dir(mode, cfg, cache, m_values, snapshot_ids=None):
    """Content-addressed run directory: same code, config, cache and scope -> same name.

    Different experiments can never collide, and a code or config change names a new
    directory instead of invalidating an existing one.
    """
    identity = {
        "mode": mode,
        "config_hash": resolved_config(cfg)["config_hash"],
        "cache_id": cache.cache_id,
        "code": code_version(),
        "m_values": [int(m) for m in m_values],
        "snapshot_ids": frame_ids(snapshot_ids, cfg.snapshot_count),
        "dependencies": dependency_versions(),
    }
    digest = hashlib.sha256(
        json.dumps(identity, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    return Path("artifacts") / f"{mode}-{digest[:20]}"


def threshold_neighbourhood(rows, mean_index, ci_index, m95):
    """[m, ci_low, ci_high, overlaps_m95] for the deployments next to M95.

    `overlaps_m95` answers whether the threshold crossing is separated from its
    neighbours: True means the two 95% t intervals intersect, so the crossing at M95
    is not statistically distinguishable from that M.
    """
    if not m95:
        return []
    nearby = [
        [row[0], None if row[ci_index] is None else row[mean_index] - row[ci_index],
         None if row[ci_index] is None else row[mean_index] + row[ci_index], None]
        for row in rows if abs(row[0] - m95) <= 1
    ]
    centre = next(row for row in nearby if row[0] == m95)
    for row in nearby:
        row[3] = (None if centre[1] is None or row[1] is None
                  else max(row[1], centre[1]) <= min(row[2], centre[2]))
    return nearby


def init_database(path):
    with sqlite3.connect(path) as db:
        db.executescript(SCHEMA)
        if "checksum" not in {row[1] for row in db.execute("PRAGMA table_info(checkpoints)")}:
            # Checkpoints written before checksums existed carry no digest: start them over.
            db.execute("DROP TABLE checkpoints")
            db.executescript(SCHEMA)


def deployment_checksum(db, run_id, config_id, m, coverage_dir, placement="Grid"):
    """SHA256 over deployment tables, coverage matrices, frame diagnostics and rates.

    A resume, or a later phase that trusts this deployment without rerunning the radio
    simulation, can recompute it: any edited row or rewritten matrix changes the digest.
    """
    digest = hashlib.sha256()
    tables = list(CHECKSUM_TABLES)
    if placement == "Lloyd":
        tables += LLOYD_CHECKSUM_TABLES
    for table, order in tables:
        rows = db.execute(f"SELECT * FROM {table} WHERE run_id=? AND config_id=? AND m=? ORDER BY {order}",
                          (run_id, config_id, m)).fetchall()
        digest.update(json.dumps(rows, allow_nan=False).encode())
    for name in ["binary_t0.npy", "probability.npy", "coverage_audit.json", "actual_rate_histogram.csv"]:
        path = Path(coverage_dir)/name
        if not path.is_file():
            raise RuntimeError(f"Corrupt M={m}: missing {name}")
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def clear_lloyd_deployment(db, run_id, config_id, m):
    """Remove every trial row for one M; a partial trial set is never resumable."""
    for table, _ in LLOYD_CHECKSUM_TABLES:
        db.execute(f"DELETE FROM {table} WHERE run_id=? AND config_id=? AND m=?",
                   (run_id, config_id, m))


def clear_deployment(db, run_id, config_id, m):
    """Invalidate all SQL rows for a failed or stale deployment."""
    for table, _ in CHECKSUM_TABLES:
        db.execute(f"DELETE FROM {table} WHERE run_id=? AND config_id=? AND m=?",
                   (run_id, config_id, m))
    clear_lloyd_deployment(db, run_id, config_id, m)
    db.execute("DELETE FROM checkpoints WHERE run_id=? AND config_id=? AND m=?",
               (run_id, config_id, m))


def _lloyd_rows(db, table, run_id, config_id, m):
    order = dict(LLOYD_CHECKSUM_TABLES)[table]
    return db.execute(f"SELECT * FROM {table} WHERE run_id=? AND config_id=? AND m=? ORDER BY {order}",
                      (run_id, config_id, m)).fetchall()


def verify_lloyd_deployment(db, run_id, config_id, m, snapshot_ids, cfg):
    """Enforce the complete ten-trial contract, independently of the checksum."""
    trials = _lloyd_rows(db, "lloyd_trials", run_id, config_id, m)
    if len(trials) != LLOYD_TRIALS or [row[3] for row in trials] != list(range(LLOYD_TRIALS)):
        raise RuntimeError(f"Incomplete Lloyd trials for M={m}: expected trial_id 0..9")
    chosen_ids = [row[3] for row in trials if row[10]]
    expected_chosen = min(trials, key=lambda row: (row[7], row[3]))[3]
    if chosen_ids != [expected_chosen]:
        raise RuntimeError(f"Incorrect Lloyd chosen trial for M={m}")
    snapshots = _lloyd_rows(db, "lloyd_snapshots", run_id, config_id, m)
    summaries = _lloyd_rows(db, "lloyd_trial_summary", run_id, config_id, m)
    if len(summaries) != LLOYD_TRIALS or [row[3] for row in summaries] != list(range(LLOYD_TRIALS)):
        raise RuntimeError(f"Incomplete Lloyd trial summaries for M={m}")
    expected_ids = [int(t) for t in snapshot_ids]
    loads = _lloyd_rows(db, "lloyd_loads", run_id, config_id, m)
    expected_loads = {(trial_id, t, 3 * slot + local)
                      for trial_id in range(LLOYD_TRIALS) for t in expected_ids
                      for slot in range(m) for local in range(cfg.sectors_per_site)}
    if {(row[3], row[4], row[5]) for row in loads} != expected_loads:
        raise RuntimeError(f"Incomplete Lloyd sector loads for M={m}")
    for trial_id in range(LLOYD_TRIALS):
        ids = [row[4] for row in snapshots if row[3] == trial_id]
        if ids != expected_ids:
            raise RuntimeError(f"Incomplete Lloyd snapshots for M={m}, trial={trial_id}")
    chosen = trials[expected_chosen]
    sites = db.execute("SELECT x_km,y_km FROM sites WHERE run_id=? AND config_id=? AND m=? "
                       "ORDER BY site_slot", (run_id, config_id, m)).fetchall()
    if sites != [tuple(xy) for xy in json.loads(chosen[6])]:
        raise RuntimeError(f"Lloyd main sites differ from chosen trial for M={m}")
    main_snapshots = db.execute("SELECT * FROM snapshots WHERE run_id=? AND config_id=? AND m=? "
                                "ORDER BY snapshot_id", (run_id, config_id, m)).fetchall()
    chosen_snapshots = [row for row in snapshots if row[3] == expected_chosen]
    # Main and trial rows have one extra trial_id at index 3 in the latter.
    if main_snapshots != [row[:3] + row[4:] for row in chosen_snapshots]:
        raise RuntimeError(f"Lloyd main snapshots differ from chosen trial for M={m}")
    main_loads = db.execute("SELECT * FROM loads WHERE run_id=? AND config_id=? AND m=? "
                            "ORDER BY snapshot_id,sector_id", (run_id, config_id, m)).fetchall()
    chosen_loads = sorted((row for row in loads if row[3] == expected_chosen),
                          key=lambda row: (row[4], row[5]))
    if main_loads != [row[:3] + row[4:] for row in chosen_loads]:
        raise RuntimeError(f"Lloyd main loads differ from chosen trial for M={m}")
    main_summary = db.execute("SELECT * FROM summary WHERE run_id=? AND config_id=? AND m=?",
                              (run_id, config_id, m)).fetchone()
    chosen_summary = next(row for row in summaries if row[3] == expected_chosen)
    if (main_summary[3:13] != chosen_summary[4:14]
            or main_summary[17] != chosen_summary[14]):
        raise RuntimeError(f"Lloyd main summary differs from chosen trial for M={m}")


def verify_scope(db, run_id, config_id, m_values):
    """A run directory owns exactly one run: refuse rows of another run, config or deployment."""
    marks = ",".join("?" * len(m_values))
    tables = ["snapshots", "sectors", "loads", "sites", "summary", "scan_summary", "checkpoints"]
    existing = {row[0] for row in db.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'lloyd_%'")}
    tables += [table for table, _ in LLOYD_CHECKSUM_TABLES if table in existing]
    for table in tables:
        terms = ["config_id IS NOT ?", "run_id IS NOT ?"]
        params = [config_id, run_id]
        if table != "scan_summary":
            terms.append(f"m IS NULL OR m NOT IN ({marks})")
            params.extend(m_values)
        if db.execute(f"SELECT 1 FROM {table} WHERE " + " OR ".join(terms) + " LIMIT 1", params).fetchone():
            raise RuntimeError(f"Unexpected run, config or deployment in {table}")


def _resolve_manifest_path(run_dir, value):
    """Resolve a manifest path against the run's project root instead of the current directory.

    A run directory is laid out as <root>/artifacts/<run_name>, and execute_run stores
    `str(cache.path)`, which is relative whenever ensure_cache used its default relative root
    (`artifacts/cache`). A relative value is therefore read as run_dir.parent.parent / value
    (<root>/artifacts/cache/<id>), so verification does not depend on the caller's cwd; an
    absolute value is used as written. Nothing is normalised or resolve()d: a path that does
    not exist, or that a symlink redirects, must fail as recorded rather than be silently
    re-pointed. run_dir itself may be relative or absolute.
    """
    path = Path(value)
    return path if path.is_absolute() else Path(run_dir).parent.parent / path


def verify_run(run_dir):
    """Recompute the scope and every deployment checksum; raise if anything was altered."""
    run_dir = Path(run_dir)
    manifest = json.loads((run_dir/"run_manifest.json").read_text(encoding="utf-8"))
    if manifest.get("status") != "complete":
        raise RuntimeError("Run is not complete")
    # A directory owns exactly one run: the manifest must name this directory, not another one.
    if manifest.get("run_id") != run_dir.name:
        raise RuntimeError(f"Manifest run_id {manifest.get('run_id')!r} does not match directory {run_dir.name!r}")
    cache_path = manifest.get("cache_path")
    resolved_cache = (_resolve_manifest_path(run_dir, cache_path)
                      if isinstance(cache_path, str) and cache_path else None)
    if resolved_cache is None or not resolved_cache.is_dir():
        raise RuntimeError(f"Manifest cache_path {cache_path!r} is not an existing cache directory "
                           f"(resolved to {resolved_cache})")
    database = run_dir/"results.sqlite"
    if not database.is_file():
        # sqlite3.connect would create an empty database instead of reporting the loss.
        raise RuntimeError(f"Missing results database {database}")
    run_id, config_id = run_dir.name, manifest["config_hash"]
    resolved = json.loads((run_dir/"resolved_config.json").read_text(encoding="utf-8"))
    placement = resolved.get("placement", "Grid")
    if resolved.get("config_hash") != config_id or placement not in {"Grid", "Lloyd"}:
        raise RuntimeError("Resolved configuration does not match the manifest")
    cfg = SimulationConfig.model_validate({k: v for k, v in resolved.items()
                                          if k in SimulationConfig.model_fields})
    if resolved_config(cfg)["config_hash"] != config_id:
        raise RuntimeError("Obsolete association policy or altered configuration")
    if manifest.get("audit_version") != 1:
        raise RuntimeError("Legacy checkpoint lacks pointwise evidence; audit separately before reuse")
    with sqlite3.connect(database) as db:
        existing = {row[0] for row in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'lloyd_%'")}
        if placement == "Lloyd":
            missing = {table for table, _ in LLOYD_CHECKSUM_TABLES} - existing
            if missing:
                raise RuntimeError(f"Missing required Lloyd tables: {sorted(missing)}")
        scope = manifest["m_values"]
        if not scope or scope != sorted(set(scope)) or not 1 <= scope[0] <= scope[-1] <= cfg.max_sites:
            raise RuntimeError("Invalid manifest M scope")
        verify_scope(db, run_id, config_id, scope)
        ids = frame_ids(manifest.get("snapshot_ids"), resolved["snapshot_count"])
        if len(ids) != manifest["snapshot_count"]:
            raise RuntimeError("Manifest snapshot count mismatch")
        for m in manifest["m_values"]:
            verify_keys(db, run_id, config_id, m, ids, cfg.sectors_per_site)
            if placement == "Lloyd":
                if manifest.get("snapshot_ids") is not None:
                    snapshot_ids = manifest["snapshot_ids"]
                else:
                    if manifest["snapshot_count"] != 120:
                        raise RuntimeError("A formal Lloyd deployment requires 120 snapshots per trial")
                    snapshot_ids = list(range(120))
                verify_lloyd_deployment(db, run_id, config_id, m, snapshot_ids, cfg)
            elif any(table in existing and _lloyd_rows(db, table, run_id, config_id, m)
                     for table, _ in LLOYD_CHECKSUM_TABLES):
                raise RuntimeError(f"Unexpected Lloyd rows for Grid M={m}")
            stored = db.execute("SELECT checksum FROM checkpoints WHERE run_id=? AND config_id=? AND m=?",
                                (run_id, config_id, m)).fetchone()
            if not stored or stored[0] != deployment_checksum(db, run_id, config_id, m,
                                                               run_dir/"coverage"/f"M{m:03d}", placement):
                raise RuntimeError(f"Corrupt M={m}; rerun with --resume")
        actual = db.execute("SELECT * FROM scan_summary ORDER BY metric").fetchall()
        if actual != list(scan_rows(db, run_id, config_id)):
            raise RuntimeError("Invalid scan_summary: rebuild from verified summary rows")
    return run_dir


def write_deployment(db, run_id, config_id, result, cfg):
    m = result["m"]
    db.execute("DELETE FROM snapshots WHERE run_id=? AND config_id=? AND m=?", (run_id, config_id, m))
    db.execute("DELETE FROM loads WHERE run_id=? AND config_id=? AND m=?", (run_id, config_id, m))
    db.execute("DELETE FROM sites WHERE run_id=? AND config_id=? AND m=?", (run_id, config_id, m))
    db.execute("DELETE FROM sectors WHERE run_id=? AND config_id=? AND m=?", (run_id, config_id, m))
    db.execute("DELETE FROM summary WHERE run_id=? AND config_id=? AND m=?", (run_id, config_id, m))
    snapshot_sql = """INSERT INTO snapshots(run_id,config_id,m,snapshot_id,active_count,satisfied_count,
      area_coverage,population_coverage,user_satisfaction,failure_coverage,failure_interference,
      failure_resources,q_unlimited,total_rate_bps,mean_interference_mw)
      VALUES (:run_id,:config_id,:m,:snapshot_id,:active_count,:satisfied_count,:area_coverage,
      :population_coverage,:user_satisfaction,:failure_coverage,:failure_interference,:failure_resources,
      :q_unlimited,:total_rate_bps,:mean_interference_mw)"""
    db.executemany(snapshot_sql, [{"run_id": run_id, "config_id": config_id, **r} for r in result["snapshots"]])
    db.executemany("""INSERT INTO loads(run_id,config_id,m,snapshot_id,sector_id,candidate_count,is_active,load_fraction)
      VALUES (:run_id,:config_id,:m,:snapshot_id,:sector_id,:candidate_count,:is_active,:load_fraction)""",
      [{"run_id": run_id, "config_id": config_id, **r} for r in result["loads"]])
    db.executemany("""INSERT INTO sites VALUES (:run_id,:config_id,:m,:site_slot,:x_km,:y_km,:height_m,:site_id)""",
      [{"run_id": run_id, "config_id": config_id, "m": m, "site_slot": slot,
        "x_km": float(xy[0]), "y_km": float(xy[1]), "height_m": cfg.base_station_height_m,
        "site_id": f"M{m:03d}-S{slot:03d}"} for slot, xy in enumerate(result["sites"])])
    db.executemany("INSERT INTO sectors VALUES (?,?,?,?,?,?,?,?,?,?)",
      [(run_id, config_id, m, meta["sector_id"], meta["site_slot"], meta["local_id"],
        meta["azimuth_deg"], meta["p_max_w"], meta["gain_peak_dbi"], meta["bandwidth_hz"])
       for meta in result["sector_meta"]])
    s = pd.DataFrame(result["snapshots"])
    means = {key: mean_ci95(s[column]) for key, column in
             [("area", "area_coverage"), ("population", "population_coverage"), ("satisfaction", "user_satisfaction")]}
    nonempty = s.active_count > 0
    failure_fractions = {name: mean_ci95(s.loc[nonempty, name]/s.loc[nonempty, "active_count"])[0]
                         for name in ["failure_coverage", "failure_interference", "failure_resources"]}
    db.execute("""INSERT INTO summary VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
      (run_id, config_id, m, means["area"][0], means["area"][1], means["area"][2],
       means["population"][0], means["population"][1], means["population"][2],
       means["satisfaction"][0], means["satisfaction"][1], means["satisfaction"][2],
       mean_ci95(s.q_unlimited)[0], failure_fractions["failure_coverage"],
       failure_fractions["failure_interference"], failure_fractions["failure_resources"],
       means["satisfaction"][0],
       float(np.mean([r["load_fraction"] for r in result["loads"]]))))


def _summary_values(snapshots, loads):
    """Shared summary arithmetic for a main deployment or one Lloyd trial."""
    s = pd.DataFrame(snapshots)
    means = {key: mean_ci95(s[column]) for key, column in
             [("area", "area_coverage"), ("population", "population_coverage"),
              ("satisfaction", "user_satisfaction")]}
    nonempty = s.active_count > 0
    failure_fractions = {name: mean_ci95(s.loc[nonempty, name]/s.loc[nonempty, "active_count"])[0]
                         for name in ["failure_coverage", "failure_interference", "failure_resources"]}
    return {**means, "q_unlimited_mean": mean_ci95(s.q_unlimited)[0],
            "failure_fractions": failure_fractions,
            "mean_load": float(np.mean([r["load_fraction"] for r in loads]))}


def write_lloyd_trials(db, run_id, config_id, m, trials, trial_results, cfg):
    """Persist every trial, not only the minimum-J deployment."""
    from .lloyd import trial_storage_row
    for table in ["lloyd_trials", "lloyd_snapshots", "lloyd_loads", "lloyd_trial_summary"]:
        db.execute(f"DELETE FROM {table} WHERE run_id=? AND config_id=? AND m=?",
                   (run_id, config_id, m))
    db.executemany("""INSERT INTO lloyd_trials VALUES
      (:run_id,:config_id,:m,:trial_id,:seed_path,:initial_xy,:final_xy,:J,:iterations,
       :converged,:chosen,:degenerate)""",
      [{"run_id": run_id, "config_id": config_id, **trial_storage_row(trial)} for trial in trials])
    snapshot_columns = ["active_count", "satisfied_count", "area_coverage", "population_coverage",
                        "user_satisfaction", "failure_coverage", "failure_interference",
                        "failure_resources", "q_unlimited", "total_rate_bps", "mean_interference_mw"]
    snapshot_sql = """INSERT INTO lloyd_snapshots VALUES
      (:run_id,:config_id,:m,:trial_id,:snapshot_id,:active_count,:satisfied_count,:area_coverage,
       :population_coverage,:user_satisfaction,:failure_coverage,:failure_interference,
       :failure_resources,:q_unlimited,:total_rate_bps,:mean_interference_mw)"""
    load_sql = """INSERT INTO lloyd_loads VALUES
      (:run_id,:config_id,:m,:trial_id,:snapshot_id,:sector_id,:candidate_count,:is_active,:load_fraction)"""
    for trial in trials:
        trial_id = trial["trial_id"]
        result = trial_results[trial_id]
        db.executemany(snapshot_sql, [{"run_id": run_id, "config_id": config_id, "m": m,
                                      "trial_id": trial_id, **{key: row[key] for key in
                                      ["snapshot_id"] + snapshot_columns}} for row in result["snapshots"]])
        db.executemany(load_sql, [{"run_id": run_id, "config_id": config_id, "m": m,
                                  "trial_id": trial_id, **row} for row in result["loads"]])
        values = _summary_values(result["snapshots"], result["loads"])
        db.execute("INSERT INTO lloyd_trial_summary VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
          (run_id, config_id, m, trial_id, values["area"][0], values["area"][1], values["area"][2],
           values["population"][0], values["population"][1], values["population"][2],
           values["satisfaction"][0], values["satisfaction"][1], values["satisfaction"][2],
           values["q_unlimited_mean"], values["mean_load"]))


def lloyd_mean_summary(db, run_id, config_id, m):
    """Equal-weight mean of ten per-trial means, plus between-trial t intervals.

    This is deliberately not a 1200-independent-snapshot calculation.  Empty
    snapshots are excluded within each trial before the ten means are averaged.
    """
    rows = db.execute("""SELECT area_mean,population_mean,satisfaction_mean,q_unlimited_mean,mean_load
      FROM lloyd_trial_summary WHERE run_id=? AND config_id=? AND m=? ORDER BY trial_id""",
      (run_id, config_id, m)).fetchall()
    if len(rows) != LLOYD_TRIALS:
        raise RuntimeError(f"Lloyd M={m} requires exactly ten trial summaries")
    values = np.asarray(rows, dtype=np.float64)
    area, population, satisfaction = [mean_ci95(values[:, i]) for i in range(3)]
    snapshots = pd.read_sql_query("SELECT * FROM lloyd_snapshots WHERE run_id=? AND config_id=? AND m=?",
                                  db, params=(run_id, config_id, m))
    nonempty = snapshots.active_count > 0
    failure = {name: mean_ci95(snapshots.loc[nonempty].groupby("trial_id").apply(
        lambda frame: (frame[name] / frame.active_count).mean(), include_groups=False))[0]
        for name in ["failure_coverage", "failure_interference", "failure_resources"]}
    return {"area": area, "population": population, "satisfaction": satisfaction,
            "q_unlimited": mean_ci95(values[:, 3])[0], "failure": failure,
            "mean_load": float(values[:, 4].mean()), "trial_count": len(rows)}


def lloyd_snapshot_equal_weight_frame(db, run_id, config_id, m):
    """Secondary diagnostic: equal trials within each snapshot, then R samples."""
    frame = pd.read_sql_query("""SELECT snapshot_id,avg(area_coverage) AS area_coverage,
      avg(population_coverage) AS population_coverage,avg(user_satisfaction) AS user_satisfaction,
      avg(q_unlimited) AS q_unlimited FROM lloyd_snapshots
      WHERE run_id=? AND config_id=? AND m=? GROUP BY snapshot_id ORDER BY snapshot_id""",
      db, params=(run_id, config_id, m))
    return frame


def lloyd_equal_weight_rows(db, run_id, config_id, m_values):
    """Normative ten-trial means, with uncertainty over trials, not snapshots."""
    rows = []
    for m in m_values:
        mean = lloyd_mean_summary(db, run_id, config_id, m)
        row = {"m": int(m), "trial_count": mean["trial_count"]}
        for metric in ["area", "population", "satisfaction"]:
            row[f"{metric}_mean"], row[f"{metric}_n"], row[f"{metric}_ci95_half_width"] = mean[metric]
        row["q_unlimited_mean"] = mean["q_unlimited"]
        row["mean_load"] = mean["mean_load"]
        for failure, value in mean["failure"].items():
            row[f"{failure}_fraction"] = value
        rows.append(row)
    return rows


def lloyd_snapshot_summary_rows(db, run_id, config_id, m_values):
    """Secondary equal-trial-within-snapshot diagnostics, explicitly not primary CI."""
    rows = []
    for m in m_values:
        frame = lloyd_snapshot_equal_weight_frame(db, run_id, config_id, m)
        row = {"m": int(m), "snapshot_count": len(frame)}
        for metric, column in [("area", "area_coverage"), ("population", "population_coverage"),
                               ("satisfaction", "user_satisfaction"), ("q_unlimited", "q_unlimited")]:
            mean, n, half = mean_ci95(frame[column])
            row[f"{metric}_mean"], row[f"{metric}_n"], row[f"{metric}_ci95_half_width"] = mean, n, half
        rows.append(row)
    return rows


def save_deployment_files(run_dir, result, cfg, label=None):
    d = Path(run_dir)/"coverage"/f"M{result['m']:03d}"
    d.mkdir(parents=True, exist_ok=True)
    atomic_json(d/"coverage_audit.json", result["coverage_audit"])
    edges = np.arange(0, 205, 5)
    np.savetxt(d/"actual_rate_histogram.csv",
               np.column_stack((edges[:-1], np.histogram(result["actual_rate_bps_active"]/1e6, bins=edges)[0])),
               delimiter=",", header="rate_mbps_bin_start,active_user_samples", comments="", fmt="%.0f,%d")
    for name, matrix in [("binary_t0", result["binary_t0"]), ("probability", result["probability"])]:
        with tempfile.NamedTemporaryFile(dir=d, suffix=".npy", delete=False) as f:
            np.save(f, matrix)
            temp = Path(f.name)
        temp.replace(d/f"{name}.npy")
        fig, ax = plt.subplots(figsize=(7, 6), constrained_layout=True)
        image = ax.imshow(matrix, origin="lower", extent=(-5, 5, -5, 5), cmap="RdYlGn",
                          vmin=0, vmax=1, interpolation="nearest")
        ax.plot(result["sites"][:, 0], result["sites"][:, 1], "k^", ms=4, label="Sites")
        h = np.sqrt(20)/2
        ax.add_patch(plt.Rectangle((-h, -h), 2*h, 2*h, fill=False, edgecolor="blue", lw=1))
        # The baseline title is retained byte-for-byte; labels carry no numeric data.
        prefix = "M={m:03d}".format(m=result["m"])
        if label is not None:
            prefix += f" {label}"
        ax.set(xlabel="x (km)", ylabel="y (km)",
               title=prefix + ": " + ("Snapshot 0 binary coverage" if name == "binary_t0" else "Coverage probability"))
        fig.colorbar(image, ax=ax, label="Covered" if name == "binary_t0" else "Probability")
        fig.savefig(d/f"{name}.png", dpi=160)
        plt.close(fig)


def compute_deployment(m, cfg, cache, snapshot_ids):
    """Pure worker. Cache reads only, no database, output files or random stream changes."""
    if cfg.placement == "Lloyd":
        from .lloyd import plan_lloyd_trials
        trials = plan_lloyd_trials(m, np.load(cache.residents_path, mmap_mode="r"),
                                   cfg.master_seed)
        trial_results = {
            trial["trial_id"]: run_deployment(m, cfg, cache, snapshot_ids,
                                              trial["final_xy"])
            for trial in trials
        }
        chosen = next(trial for trial in trials if trial["chosen"])
        result = trial_results[chosen["trial_id"]]
        result["lloyd_trials"] = trials
        expected_snapshots = len(result["snapshots"])
        for trial_id, trial_result in trial_results.items():
            if (len(trial_result["snapshots"]) != expected_snapshots
                    or len(trial_result["loads"]) != expected_snapshots * m * cfg.sectors_per_site):
                raise RuntimeError(f"Incomplete Lloyd radio result for M={m}, trial={trial_id}")
    else:
        result = run_deployment(m, cfg, cache, snapshot_ids)
        trial_results = None
    return result, trial_results


def execute_run(cfg, cache, run_dir, m_values, snapshot_ids=None, resume=False,
                experiment=None, variant=None, executor=None):
    run_dir = Path(run_dir)
    run_dir.mkdir(parents=True, exist_ok=True)
    m_values = list(m_values)
    if (not m_values or any(isinstance(m, bool) or not isinstance(m, (int, np.integer))
                            or not 1 <= m <= min(100, cfg.max_sites) for m in m_values)
            or m_values != sorted(set(m_values))):
        raise ValueError("Invalid M range")
    m_values = list(map(int, m_values))
    ids = frame_ids(snapshot_ids, cfg.snapshot_count)
    if snapshot_ids is not None:
        snapshot_ids = ids
    dependencies = dependency_versions()
    started = datetime.now(timezone.utc).isoformat()
    if cfg.placement == "Lloyd" and snapshot_ids is None and cfg.snapshot_count != 120:
        raise ValueError("A formal Lloyd run requires snapshot_count=120; use explicit snapshot_ids for smoke/tests")
    resolved = resolved_config(cfg)
    config_id = resolved["config_hash"]
    expected_code = code_version()
    manifest_path = run_dir/"run_manifest.json"
    labels = {
        "experiment": "baseline" if experiment is None else experiment,
        "variant": "S1" if variant is None else variant,
    }
    if manifest_path.exists():
        previous = json.loads(manifest_path.read_text(encoding="utf-8"))
        if (previous.get("audit_version") != 1 or previous["run_id"] != run_dir.name
                or previous["m_values"] != m_values
                or previous["snapshot_count"] != len(ids)
                or frame_ids(previous.get("snapshot_ids"), cfg.snapshot_count) != ids
                or previous.get("dependencies") != dependencies):
            raise RuntimeError("Existing scope or dependencies differ; choose a new run directory")
        started = previous["started_at"]
        if previous["config_hash"] != config_id or previous["cache_id"] != cache.cache_id:
            raise RuntimeError("Existing run configuration/cache differs; choose a new run directory")
        if previous["code"] != expected_code:
            resume = False
            raise RuntimeError("Code changed since this run started; old checkpoints invalidated. Use a new run directory")
        if any(previous.get(key, value) != value for key, value in labels.items()):
            raise RuntimeError("Existing run experiment/variant labels differ; choose a new run directory")
    elif (run_dir/"results.sqlite").exists():
        raise RuntimeError("Refusing to overwrite database without manifest")
    if (run_dir/"results.sqlite").exists():
        with sqlite3.connect(run_dir/"results.sqlite") as db:
            verify_scope(db, run_dir.name, config_id, m_values)
    init_database(run_dir/"results.sqlite")
    atomic_json(run_dir/"resolved_config.json", resolved)
    atomic_json(manifest_path, {"audit_version": 1, "run_id": run_dir.name, "config_hash": config_id, "cache_id": cache.cache_id,
                                "cache_path": str(cache.path), "cache_manifest": str(cache.path/"manifest.json"),
                                "cache_files": cache.manifest["files"], "dependencies": dependencies,
                                "master_seed": cfg.master_seed, "code": expected_code,
                                 "snapshot_count": len(snapshot_ids) if snapshot_ids is not None else cfg.snapshot_count,
                                 "snapshot_ids": None if snapshot_ids is None else [int(t) for t in snapshot_ids],
                                "m_values": list(m_values),
                                **labels,
                                "started_at": started, "status": "running"})
    with sqlite3.connect(run_dir/"results.sqlite") as db:
        db.execute("PRAGMA foreign_keys=ON")
        try:
            verify_scope(db, run_dir.name, config_id, m_values)
            pending = {}
            existing = {row[0] for row in db.execute("SELECT m FROM checkpoints")} if resume else set()
            for index, m in enumerate(m_values):
                # Keep at most four deployments in flight. Validate checkpoints before reuse.
                if executor is not None:
                    for upcoming in m_values[index:index+4]:
                        if upcoming not in existing and upcoming not in pending:
                            pending[upcoming] = executor.submit(compute_deployment, upcoming, cfg, cache, snapshot_ids)
                coverage_dir = run_dir/"coverage"/f"M{m:03d}"
                stored = db.execute("SELECT checksum FROM checkpoints WHERE run_id=? AND config_id=? AND m=?",
                                    (run_dir.name, config_id, m)).fetchone()
                files = [coverage_dir/f"{name}.{ext}" for name in ["binary_t0", "probability"]
                         for ext in ["npy", "png"]]
                try:
                    complete_files = all(path.is_file() for path in files + [
                        coverage_dir/"coverage_audit.json", coverage_dir/"actual_rate_histogram.csv"])
                    if resume and stored and complete_files:
                        try:
                            verify_keys(db, run_dir.name, config_id, m, ids, cfg.sectors_per_site)
                        except RuntimeError:
                            stored = None
                    if resume and stored and complete_files and cfg.placement == "Lloyd":
                        expected_snapshots = (list(range(cfg.snapshot_count)) if snapshot_ids is None
                                              else [int(t) for t in snapshot_ids])
                        try:
                            verify_lloyd_deployment(db, run_dir.name, config_id, m, expected_snapshots, cfg)
                        except RuntimeError:
                            stored = None  # a partial trial set cannot be resumed; rebuild it below
                    if (resume and stored and complete_files
                            and stored[0] == deployment_checksum(db, run_dir.name, config_id, m,
                                                                 coverage_dir, cfg.placement)):
                        continue
                    with db:
                        clear_deployment(db, run_dir.name, config_id, m)
                    if m in pending:
                        result, trial_results = pending.pop(m).result()
                    else:
                        result, trial_results = compute_deployment(m, cfg, cache, snapshot_ids)
                    with db:
                        write_deployment(db, run_dir.name, config_id, result, cfg)
                        if trial_results is not None:
                            write_lloyd_trials(db, run_dir.name, config_id, m, result["lloyd_trials"], trial_results, cfg)
                    figure_label = None if experiment in (None, "baseline") else " ".join(
                        [cfg.scheme, cfg.association_rule, cfg.interference_mode])
                    save_deployment_files(run_dir, result, cfg, figure_label)
                    with db:
                        db.execute("INSERT INTO checkpoints VALUES (?,?,?,?)",
                                   (run_dir.name, config_id, m,
                                    deployment_checksum(db, run_dir.name, config_id, m, coverage_dir,
                                                        cfg.placement)))
                except BaseException:
                    with db:
                        clear_deployment(db, run_dir.name, config_id, m)
                    raise
                print(f"M={m:3d} complete", flush=True)
        except BaseException:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            manifest["status"] = "incomplete"
            atomic_json(manifest_path, manifest)
            raise
        rows = db.execute("SELECT m FROM summary WHERE run_id=? AND config_id=? ORDER BY m",
                          (run_dir.name, config_id)).fetchall()
        complete = len(rows) == len(m_values) and [r[0] for r in rows] == list(m_values)
        if complete:
            db.execute("DELETE FROM scan_summary WHERE run_id=? AND config_id=?", (run_dir.name, config_id))
            db.executemany("INSERT INTO scan_summary VALUES (?,?,?,?,?,?,?,?,?,?)",
                           scan_rows(db, run_dir.name, config_id))
        db.commit()
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["status"] = "complete" if complete else "incomplete"
    manifest["completed_at"] = datetime.now(timezone.utc).isoformat()
    atomic_json(manifest_path, manifest)
    return run_dir


def report(run_dir, publish=None):
    """Export CSV and figures; with `publish`, copy that exported set into a tracked directory."""
    run_dir = Path(run_dir)
    verify_run(run_dir)
    out = run_dir/"exports"
    out.mkdir(exist_ok=True)
    cfg = json.loads((run_dir/"resolved_config.json").read_text(encoding="utf-8"))
    with sqlite3.connect(run_dir/"results.sqlite") as db:
        tables = ["snapshots", "sectors", "loads", "sites", "summary", "scan_summary"]
        if cfg["placement"] == "Lloyd":
            tables += [table for table, _ in LLOYD_CHECKSUM_TABLES]
            m_values = [int(m) for m in pd.read_sql_query("SELECT m FROM summary ORDER BY m", db).m]
            pd.DataFrame(lloyd_equal_weight_rows(db, run_dir.name, cfg["config_hash"], m_values)).to_csv(
                out/"lloyd_equal_weight_summary.csv", index=False)
            pd.DataFrame(lloyd_snapshot_summary_rows(db, run_dir.name, cfg["config_hash"], m_values)).to_csv(
                out/"lloyd_snapshot_summary.csv", index=False)
        for table in tables:
            order = "metric" if table == "scan_summary" else "m" + (",snapshot_id" if table in ("snapshots", "loads") else "")
            # Tables are inserted in their primary-key order; avoid SQLite temp sort files on Windows.
            cursor = db.execute(f"SELECT * FROM {table}")
            frame = pd.DataFrame(cursor.fetchall(), columns=[d[0] for d in cursor.description])
            frame = frame[frame.run_id == run_dir.name]
            if table == "summary":
                numeric_summary = frame.sort_values("m")
            frame.to_csv(out/f"{table}.csv", index=False)
    summary = numeric_summary.copy()
    for metric in ("area", "population", "satisfaction"):
        means = summary[f"{metric}_mean"].astype(float)
        summary[f"{metric}_mean"] = means
        summary[f"{metric}_ci95_half_width"] = summary[f"{metric}_ci95_half_width"].astype(float)
        summary[f"{metric}_percent"] = means.map(lambda x: f"{x:.2%}" if pd.notna(x) else "无有效样本")
        summary[f"{metric}_reached"] = (means >= .95 - 1e-12).astype("boolean").where(means.notna())
    # Derived readings added to the export only; the database tables stay the numeric source.
    snapshots = pd.read_csv(out/"snapshots.csv")
    loads = pd.read_csv(out/"loads.csv")
    difference = {m: mean_ci95(group.population_coverage - group.area_coverage)
                  for m, group in snapshots.groupby("m")}
    summary["population_minus_area_mean"] = summary.m.map({m: v[0] for m, v in difference.items()})
    summary["population_minus_area_ci95_half_width"] = summary.m.map({m: v[2] for m, v in difference.items()})
    summary["idle_fraction"] = summary.m.map(loads.groupby("m").is_active.apply(lambda s: float((s == 0).mean())))
    summary["mean_throughput_mbps"] = summary.m.map(snapshots.groupby("m").total_rate_bps.mean() / 1e6)
    summary.to_csv(out/"summary.csv", index=False)
    fig, ax = plt.subplots(figsize=(8, 5), constrained_layout=True)
    for name, column, ci in [("Area coverage", "area_mean", "area_ci95_half_width"),
                             ("Population coverage", "population_mean", "population_ci95_half_width"),
                             ("User satisfaction", "satisfaction_mean", "satisfaction_ci95_half_width")]:
        ax.errorbar(summary.m, summary[column], yerr=summary[ci], marker=".", ms=3, lw=1, label=name)
    ax.axhline(0.95, color="black", ls="--", lw=1, label="95% target")
    ax.set(xlabel="Number of sites M", ylabel="Mean (95% t CI)", ylim=(0, 1.03))
    ax.legend(); ax.grid(alpha=.2)
    fig.savefig(out/"metrics_vs_m.png", dpi=180)
    plt.close(fig)
    failures = summary[["m", "failure_coverage_fraction", "failure_interference_fraction", "failure_resources_fraction", "satisfied_fraction"]].copy()
    failures = failures.astype(float)
    fig, ax = plt.subplots(figsize=(9, 5), constrained_layout=True)
    bottom = np.zeros(len(failures))
    for column, label in [("satisfied_fraction", "Satisfied"), ("failure_coverage_fraction", "Insufficient coverage"),
                          ("failure_interference_fraction", "Interference-limited"), ("failure_resources_fraction", "Insufficient time resources")]:
        ax.bar(failures.m, failures[column], bottom=bottom, label=label)
        bottom += failures[column].fillna(0).to_numpy()
    ax.set(xlabel="Number of sites M", ylabel="Fraction of active users", ylim=(0, 1))
    ax.legend(fontsize=8)
    fig.savefig(out/"failure_causes.png", dpi=180)
    plt.close(fig)
    fig, ax = plt.subplots(figsize=(8, 4), constrained_layout=True)
    ax.plot(summary.m, summary.mean_load, marker=".", ms=3)
    ax.set(xlabel="Number of sites M", ylabel="Mean actual sector load", ylim=(0, 1))
    ax.grid(alpha=.2); fig.savefig(out/"mean_sector_load.png", dpi=180)
    plt.close(fig)
    if publish:
        publish = Path(publish)
        publish.mkdir(parents=True, exist_ok=True)
        for path in sorted(out.iterdir()):
            # Raw load/snapshot tables stay in the run database, not published copies.
            if (path.suffix in (".csv", ".png")
                    and path.name not in {"loads.csv", "lloyd_loads.csv", "lloyd_snapshots.csv"}):
                shutil.copy2(path, publish/path.name)
    return out
