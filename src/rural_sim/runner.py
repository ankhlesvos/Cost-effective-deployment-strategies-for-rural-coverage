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
 run_id TEXT NOT NULL, config_id TEXT NOT NULL, m INTEGER NOT NULL,
 PRIMARY KEY(run_id,config_id,m));
"""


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


def init_database(path):
    with sqlite3.connect(path) as db:
        db.executescript(SCHEMA)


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
            for m in m_values:
                done = db.execute("SELECT 1 FROM checkpoints WHERE run_id=? AND config_id=? AND m=?",
                                  (run_dir.name, config_id, m)).fetchone()
                if resume and done:
                    counts = [db.execute(f"SELECT COUNT(*) FROM {table} WHERE run_id=? AND config_id=? AND m=?",
                                         (run_dir.name, config_id, m)).fetchone()[0]
                              for table in ["sites", "sectors"]]
                    ns = db.execute("SELECT COUNT(*) FROM snapshots WHERE run_id=? AND config_id=? AND m=?",
                                    (run_dir.name, config_id, m)).fetchone()[0]
                    nl = db.execute("SELECT COUNT(*) FROM loads WHERE run_id=? AND config_id=? AND m=?",
                                    (run_dir.name, config_id, m)).fetchone()[0]
                    coverage_dir = run_dir/"coverage"/f"M{m:03d}"
                    if counts == [m, m] and ns == len(snapshot_ids or range(cfg.snapshot_count)) and nl == ns*m and all(
                            (coverage_dir/f"{name}.{ext}").is_file() for name in ["binary_t0", "probability"] for ext in ["npy", "png"]):
                        probability = np.load(coverage_dir/"probability.npy")
                        binary = np.load(coverage_dir/"binary_t0.npy")
                        n = round(10000/cfg.grid_spacing_m)
                        area = np.array([r[0] for r in db.execute(
                            "SELECT area_coverage FROM snapshots WHERE run_id=? AND config_id=? AND m=? ORDER BY snapshot_id",
                            (run_dir.name, config_id, m))])
                        if (probability.shape == binary.shape == (n, n) and np.isfinite(probability).all()
                                and np.isin(binary, [False, True]).all()
                                and abs(probability.mean()-area.mean()) < 1e-12):
                            expected_binary = db.execute(
                                "SELECT area_coverage FROM snapshots WHERE run_id=? AND config_id=? AND m=? AND snapshot_id=0",
                                (run_dir.name, config_id, m)).fetchone()[0]
                            if abs(binary.mean()-expected_binary) < 1e-12:
                                continue
                if done:
                    db.execute("DELETE FROM checkpoints WHERE run_id=? AND config_id=? AND m=?",
                               (run_dir.name, config_id, m))
                result = run_deployment(m, cfg, cache, snapshot_ids)
                with db:
                    write_deployment(db, run_dir.name, config_id, result, cfg)
                save_deployment_files(run_dir, result, cfg)
                with db:
                    db.execute("INSERT INTO checkpoints VALUES (?,?,?)",
                               (run_dir.name, config_id, m))
                print(f"M={m:3d} complete", flush=True)
        except BaseException:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            manifest["status"] = "incomplete"
            atomic_json(manifest_path, manifest)
            raise
        rows = db.execute("SELECT m,area_mean,population_mean,satisfaction_mean FROM summary WHERE run_id=? AND config_id=? ORDER BY m",
                          (run_dir.name, config_id)).fetchall()
        complete = len(rows) == len(m_values) and [r[0] for r in rows] == list(m_values)
        if complete:
            db.execute("DELETE FROM scan_summary WHERE run_id=? AND config_id=? AND metric != '_checkpoint'",
                       (run_dir.name, config_id))
            for metric, idx in [("area_coverage", 1), ("population_coverage", 2), ("user_satisfaction", 3)]:
                values = [r[idx] for r in rows]
                summary = scan_summary(values, m_values=[r[0] for r in rows])
                m95 = summary["m95"]
                neighbourhood = list(range(max(1, m95-2), min(100, m95+2)+1)) if m95 else []
                db.execute("INSERT INTO scan_summary VALUES (?,?,?,?,?,?,?,?,?,?)",
                           (run_dir.name, config_id, metric, m95, summary["peak"], summary["peak_m"],
                            summary["reached"], summary["scanned_m_min"], summary["scanned_m_max"],
                            json.dumps(neighbourhood)))
        db.commit()
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["status"] = "complete" if complete else "incomplete"
    manifest["completed_at"] = datetime.now(timezone.utc).isoformat()
    atomic_json(manifest_path, manifest)
    return run_dir


def report(run_dir):
    run_dir = Path(run_dir)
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
    return out
