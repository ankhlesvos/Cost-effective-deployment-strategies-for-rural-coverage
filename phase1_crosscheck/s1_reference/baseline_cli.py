"""Run from phase1_crosscheck. All modes share the same 120-frame cache."""
import argparse
import csv
import json
import platform
import sqlite3
import subprocess
import sys
import time
from importlib.metadata import version
from pathlib import Path
from typing import Literal
import yaml
from pydantic import BaseModel, ConfigDict, Field
from .inputs import cache, digest, key, write
from .radio import resolution, noise, threshold, CHECK_M
from .model import simulate
from .storage import setup, valid, store, finish, verify_scope, verify_summary
from .plot import maps, report

ROOT = Path(__file__).resolve().parents[1]


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    seed: int = Field(ge=0)
    area_km2: Literal[100]
    population: Literal[1000]
    layout: Literal["80/20"]
    placement: Literal["grid"]
    antenna: Literal["S1"]
    height_m: Literal[30]
    mobile_height_m: Literal[1.5]
    power_w: Literal[40]
    gain_dbi: Literal[8]
    rx_gain_dbi: Literal[0]
    frequency_mhz: Literal[800]
    bandwidth_hz: Literal[20000000]
    nf_db: Literal[7]
    noise_density_dbm_hz: Literal[-174]
    sigma_db: Literal[6]
    target_bps: Literal[30000000]
    active_fraction: Literal[0.05]
    association: Literal["nearest"]
    interference: Literal["active_only"]
    propagation: Literal["karlsson"]
    snapshots: Literal[120]
    slots: Literal[100]


def config(path=ROOT / "s1_baseline.yaml"):
    return Settings.model_validate(yaml.safe_load(Path(path).read_text()))


def provenance():
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=ROOT, text=True).strip("\n")

    files = git("ls-files", "--cached", "--others", "--exclude-standard", "-z").split(
        "\0"
    )
    files = {f: digest(ROOT / f) for f in files if f and (ROOT / f).is_file()}
    status = git("status", "--porcelain", "-uall")
    return dict(
        head=git("rev-parse", "HEAD"),
        status=status,
        dirty_hash=key([status, files]),
        python=platform.python_version(),
        machine=platform.machine(),
        sqlite=sqlite3.sqlite_version,
        dependencies={
            p: version(p)
            for p in (
                "numpy",
                "scipy",
                "pandas",
                "matplotlib",
                "PyYAML",
                "pydantic",
                "pytest",
            )
        },
    )


def review_grid(root):
    root.mkdir(exist_ok=True, parents=True)
    step, rows = resolution()
    decision = root / "grid.json"
    if decision.exists() and json.loads(decision.read_text())["grid_m"] == 50:
        step = 50
    write(
        decision,
        dict(
            grid_m=step, rows=rows, rule="upgrade if any diff_pp > 1; never downgrade"
        ),
    )
    return step, rows


def run(cfg, mode, root=ROOT / "artifacts", resume=False, *, approved=False):
    if mode == "baseline" and approved is not True:
        raise PermissionError("Full scan requires explicit approval")
    if mode == "baseline":
        subprocess.run([sys.executable, "-m", "pytest", "-q"], check=True, cwd=ROOT)
        run(cfg, "smoke", root, resume=True)
    start = time.perf_counter()
    r = {"smoke": 2, "pilot": 30, "baseline": 120}[mode]
    ms = list(range(1, 101)) if mode == "baseline" else list(CHECK_M)
    root = Path(root)
    step, rows = review_grid(root)
    resolved = dict(
        **cfg.model_dump(),
        grid_m=step,
        noise_dbm=float(noise()),
        p_min_dbm=float(threshold()),
        frames_used=r,
    )
    cid = key(resolved)
    data = cache(root, cfg.seed, step)
    identity = dict(
        mode=mode,
        config_id=cid,
        code=provenance(),
        cache_id=data["path"].name,
        cache_hash=key(data["manifest"]),
        deployments=ms,
    )
    rid = mode + "-" + key(identity)[:20]
    dest = root / rid
    dest.mkdir(exist_ok=True)
    meta = dest / "manifest.json"
    if meta.exists() and not resume:
        raise FileExistsError(f"{dest} exists; use --resume")
    state = dict(
        **identity,
        run_id=rid,
        complete=False,
        completed=[],
        seed=cfg.seed,
        cache_path=str(data["path"].resolve()),
        checksums=data["manifest"]["sha256"],
        grid_m=step,
        frames_used=r,
    )
    db = sqlite3.connect(dest / "results.sqlite")
    try:
        setup(db)
        verify_scope(db, (rid, cid), ms)
        write(meta, state)
        write(dest / "resolved_config.json", dict(**resolved, config_id=cid))
        with (dest / "grid.csv").open("w", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=rows[0].keys())
            writer.writeheader()
            writer.writerows(rows)
        for m in ms:
            folder = dest / f"M{m:03}"
            if not (resume and valid(db, folder, m, (rid, cid))):
                tables, binary, prob, diag = simulate(m, r, step, data)
                maps(folder, tables, binary, prob, diag)
                store(db, folder, (rid, cid), m, tables, r)
            state["completed"].append(m)
            write(meta, state)
        finish(db, (rid, cid), mode == "baseline")
        report(db, dest, mode)
        if mode != "baseline":
            with (dest / "acceptance.csv").open("w", newline="") as log:
                cursor = db.execute(
                    "SELECT * FROM loads ORDER BY m,snapshot_id,sector_id"
                )
                out = csv.writer(log)
                out.writerow([col[0] for col in cursor.description])
                out.writerows(cursor)
        state.update(complete=True, elapsed_s=time.perf_counter() - start)
        write(meta, state)
    finally:
        db.close()
    return dest


def verify_export(db, folder, state):
    mode = state["mode"]
    formal = mode == "baseline"
    ms = list(range(1, 101)) if formal else list(CHECK_M)
    ids = (state["run_id"], state["config_id"])
    if not state["complete"] or state["deployments"] != ms or state["completed"] != ms:
        raise ValueError("Incomplete run")
    identity = {
        k: state[k]
        for k in ("mode", "config_id", "code", "cache_id", "cache_hash", "deployments")
    }
    if ids[0] != mode + "-" + key(identity)[:20]:
        raise ValueError("Invalid run identity")
    resolved = json.loads((folder / "resolved_config.json").read_text())
    if resolved.pop("config_id") != ids[1] or key(resolved) != ids[1]:
        raise ValueError("Invalid resolved config")
    verify_scope(db, ids, ms)
    for m in ms:
        if not valid(db, folder / f"M{m:03}", m, ids):
            raise ValueError(f"Corrupt M={m}, use --resume")
    verify_summary(db, ids, formal)


def main():
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument(
        "action", choices=["validate", "smoke", "pilot", "run", "report"]
    )
    parser.add_argument("folder", nargs="?", type=Path)
    parser.add_argument("--config", default=ROOT / "s1_baseline.yaml")
    parser.add_argument("--experiment", choices=["baseline"], default="baseline")
    parser.add_argument("--resume", action="store_true")
    parser.add_argument(
        "--approved",
        action="store_true",
        help="Only after explicit approval for full scan",
    )
    args = parser.parse_args()
    if args.action == "report":
        if not args.folder:
            parser.error("specify run directory")
        state = json.loads((args.folder / "manifest.json").read_text())
        if not state["complete"]:
            parser.error("incomplete run")
        db = sqlite3.connect(
            (args.folder / "results.sqlite").resolve().as_uri() + "?mode=ro", uri=True
        )
        try:
            try:
                verify_export(db, args.folder, state)
            except ValueError as exc:
                parser.error(str(exc))
            report(db, args.folder, state["mode"])
        finally:
            db.close()
        return
    cfg = config(args.config)
    if args.action == "validate":
        print(cfg, review_grid(ROOT / "artifacts"))
        return
    if args.action == "run":
        if not args.approved:
            parser.error("Full scan requires explicit approval (--approved)")
    print(
        run(
            cfg,
            "baseline" if args.action == "run" else args.action,
            resume=args.resume,
            approved=args.approved,
        )
    )


if __name__ == "__main__":
    main()
