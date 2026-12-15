"""SQLite storage, checkpoints, reproducible run manifests, and CSV/figure export."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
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

from .config import resolved_config
from .core import mean_ci95, run_deployment, scan_summary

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
"""

CHECKSUM_TABLES = [("sites", "site_slot"), ("sectors", "sector_id"), ("snapshots", "snapshot_id"),
                   ("loads", "snapshot_id,sector_id"), ("summary", "m")]


def atomic_json(path, data):
    path = Path(path)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as f:
        json.dump(data, f, ensure_ascii=False, indent=2, allow_nan=False)
        temp = Path(f.name)
    temp.replace(path)


def code_version():
    try:
        head = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
        status = subprocess.check_output(["git", "status", "--porcelain"], text=True).strip()
        files = subprocess.check_output(["git", "ls-files", "-co", "--exclude-standard"], text=True).splitlines()
        # results/ holds exported outputs, not code: publishing them must not change the fingerprint.
        files = [name for name in files if not name.startswith("results/")]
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
        "snapshot_count": len(snapshot_ids) if snapshot_ids is not None else cfg.snapshot_count,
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


def deployment_checksum(db, run_id, config_id, m, coverage_dir):
    """SHA256 over every row of one deployment and its two coverage matrices.

    A resume, or a later phase that trusts this deployment without rerunning the radio
    simulation, can recompute it: any edited row or rewritten matrix changes the digest.
    """
    digest = hashlib.sha256()
    for table, order in CHECKSUM_TABLES:
        rows = db.execute(f"SELECT * FROM {table} WHERE run_id=? AND config_id=? AND m=? ORDER BY {order}",
                          (run_id, config_id, m)).fetchall()
        digest.update(json.dumps(rows, allow_nan=False).encode())
    for name in ["binary_t0.npy", "probability.npy"]:
        digest.update(hashlib.sha256((Path(coverage_dir)/name).read_bytes()).digest())
    return digest.hexdigest()


def verify_scope(db, run_id, config_id, m_values):
    """A run directory owns exactly one run: refuse rows of another run, config or deployment."""
    marks = ",".join("?" * len(m_values))
    for table in ["snapshots", "sectors", "loads", "sites", "summary", "scan_summary", "checkpoints"]:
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
    with sqlite3.connect(database) as db:
        verify_scope(db, run_id, config_id, manifest["m_values"])
        for m in manifest["m_values"]:
            stored = db.execute("SELECT checksum FROM checkpoints WHERE run_id=? AND config_id=? AND m=?",
                                (run_id, config_id, m)).fetchone()
            if not stored or stored[0] != deployment_checksum(db, run_id, config_id, m,
                                                               run_dir/"coverage"/f"M{m:03d}"):
                raise RuntimeError(f"Corrupt M={m}; rerun with --resume")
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
      [(run_id, config_id, m, 3*slot, slot, 0, 0.0, cfg.transmit_power_w,
        cfg.transmit_gain_dbi, cfg.bandwidth_hz) for slot in range(m)])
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


def save_deployment_files(run_dir, result, cfg):
    d = Path(run_dir)/"coverage"/f"M{result['m']:03d}"
    d.mkdir(parents=True, exist_ok=True)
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
        ax.set(xlabel="x (km)", ylabel="y (km)",
               title=f"M={result['m']}: " + ("Snapshot 0 binary coverage" if name == "binary_t0" else "Coverage probability"))
        fig.colorbar(image, ax=ax, label="Covered" if name == "binary_t0" else "Probability")
        fig.savefig(d/f"{name}.png", dpi=160)
        plt.close(fig)


def execute_run(cfg, cache, run_dir, m_values, snapshot_ids=None, resume=False):
    run_dir = Path(run_dir)
    run_dir.mkdir(parents=True, exist_ok=True)
    init_database(run_dir/"results.sqlite")
    m_values = list(m_values)
    resolved = resolved_config(cfg)
    config_id = resolved["config_hash"]
    expected_code = code_version()
    manifest_path = run_dir/"run_manifest.json"
    if manifest_path.exists():
        previous = json.loads(manifest_path.read_text(encoding="utf-8"))
        if previous["config_hash"] != config_id or previous["cache_id"] != cache.cache_id:
            raise RuntimeError("Existing run configuration/cache differs; choose a new run directory")
        if previous["code"] != expected_code:
            resume = False
            raise RuntimeError("Code changed since this run started; old checkpoints invalidated. Use a new run directory")
    atomic_json(run_dir/"resolved_config.json", resolved)
    dependencies = {name: importlib.metadata.version(name) for name in
                    ["numpy", "scipy", "pandas", "matplotlib", "pyyaml", "pydantic", "pytest"]}
    atomic_json(manifest_path, {"run_id": run_dir.name, "config_hash": config_id, "cache_id": cache.cache_id,
                                "cache_path": str(cache.path), "cache_manifest": str(cache.path/"manifest.json"),
                                "cache_files": cache.manifest["files"], "dependencies": dependencies,
                                "master_seed": cfg.master_seed, "code": expected_code,
                                "snapshot_count": len(snapshot_ids or range(cfg.snapshot_count)),
                                "m_values": list(m_values),
                                "started_at": datetime.now(timezone.utc).isoformat(), "status": "running"})
    with sqlite3.connect(run_dir/"results.sqlite") as db:
        db.execute("PRAGMA foreign_keys=ON")
        try:
            verify_scope(db, run_dir.name, config_id, m_values)
            for m in m_values:
                coverage_dir = run_dir/"coverage"/f"M{m:03d}"
                stored = db.execute("SELECT checksum FROM checkpoints WHERE run_id=? AND config_id=? AND m=?",
                                    (run_dir.name, config_id, m)).fetchone()
                files = [coverage_dir/f"{name}.{ext}" for name in ["binary_t0", "probability"]
                         for ext in ["npy", "png"]]
                if (resume and stored and all(path.is_file() for path in files)
                        and stored[0] == deployment_checksum(db, run_dir.name, config_id, m, coverage_dir)):
                    continue
                if stored:
                    db.execute("DELETE FROM checkpoints WHERE run_id=? AND config_id=? AND m=?",
                               (run_dir.name, config_id, m))
                result = run_deployment(m, cfg, cache, snapshot_ids)
                with db:
                    write_deployment(db, run_dir.name, config_id, result, cfg)
                save_deployment_files(run_dir, result, cfg)
                with db:
                    db.execute("INSERT INTO checkpoints VALUES (?,?,?,?)",
                               (run_dir.name, config_id, m,
                                deployment_checksum(db, run_dir.name, config_id, m, coverage_dir)))
                print(f"M={m:3d} complete", flush=True)
        except BaseException:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            manifest["status"] = "incomplete"
            atomic_json(manifest_path, manifest)
            raise
        rows = db.execute("SELECT m,area_mean,area_ci95_half_width,population_mean,population_ci95_half_width,"
                          "satisfaction_mean,satisfaction_ci95_half_width FROM summary "
                          "WHERE run_id=? AND config_id=? ORDER BY m",
                          (run_dir.name, config_id)).fetchall()
        complete = len(rows) == len(m_values) and [r[0] for r in rows] == list(m_values)
        if complete:
            db.execute("DELETE FROM scan_summary WHERE run_id=? AND config_id=? AND metric != '_checkpoint'",
                       (run_dir.name, config_id))
            for metric, mean_index, ci_index in [("area_coverage", 1, 2), ("population_coverage", 3, 4),
                                                  ("user_satisfaction", 5, 6)]:
                values = [r[mean_index] for r in rows]
                summary = scan_summary(values, m_values=[r[0] for r in rows])
                m95 = summary["m95"]
                db.execute("INSERT INTO scan_summary VALUES (?,?,?,?,?,?,?,?,?,?)",
                           (run_dir.name, config_id, metric, m95, summary["peak"], summary["peak_m"],
                            summary["reached"], summary["scanned_m_min"], summary["scanned_m_max"],
                            json.dumps(threshold_neighbourhood(rows, mean_index, ci_index, m95))))
        db.commit()
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["status"] = "complete" if complete else "incomplete"
    manifest["completed_at"] = datetime.now(timezone.utc).isoformat()
    atomic_json(manifest_path, manifest)
    return run_dir


def report(run_dir, publish=None):
    """Export CSV and figures; with `publish`, copy that exported set into a tracked directory."""
    run_dir = Path(run_dir)
    if publish:
        # Publishing is refused before any export or copy: an incomplete, altered or foreign
        # run must not leave a half-written exports/ directory or a polluted publish target.
        verify_run(run_dir)
    out = run_dir/"exports"
    out.mkdir(exist_ok=True)
    with sqlite3.connect(run_dir/"results.sqlite") as db:
        for table in ["snapshots", "sectors", "loads", "sites", "summary", "scan_summary"]:
            order = "metric" if table == "scan_summary" else "m" + (",snapshot_id" if table in ("snapshots", "loads") else "")
            # Tables are inserted in their primary-key order; avoid SQLite temp sort files on Windows.
            cursor = db.execute(f"SELECT * FROM {table}")
            frame = pd.DataFrame(cursor.fetchall(), columns=[d[0] for d in cursor.description])
            frame = frame[frame.run_id == run_dir.name]
            frame.to_csv(out/f"{table}.csv", index=False)
    summary = pd.read_csv(out/"summary.csv")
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
            # loads.csv is ~70 MB (606,000 sector rows): it stays in the run database.
            if path.suffix in (".csv", ".png") and path.name != "loads.csv":
                shutil.copy2(path, publish/path.name)
    return out
