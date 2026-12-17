"""Approved batch execution. Every registry entry has its own gate; SQL writes stay serial."""
import argparse
from concurrent.futures import ProcessPoolExecutor
import json
from pathlib import Path
import subprocess
import sys

from . import cli
from .cache import _cache_contract, ensure_cache
from .config import load_config, resolved_config
from .runner import (atomic_json, code_version, default_run_dir, execute_run,
                     report, verify_run)

INDEX = Path("artifacts/final_runs.json")


def entries(base):
    # Longest first so every compatible sparse comparison can select from a full run.
    caches = {}
    tasks = []
    for name in cli.EXPERIMENTS:
        for entry, cfg in cli.experiment_entries(name, base):
            key = (json.dumps(_cache_contract(cfg), sort_keys=True), cfg.activation_probability)
            if key not in caches:
                caches[key] = ensure_cache(cfg)
            tasks.append((name, entry, cfg, caches[key]))
    cli._check_shared_streams([cache.manifest["files"] for cache in caches.values()])
    return sorted(tasks, key=lambda x: -len(x[1].m_values))


def smoke(tasks):
    for name, entry, cfg, cache in tasks:
        label = cli.smoke_mode(name, entry.variant)
        path = default_run_dir(label, cfg, cache, cli.SMOKE_M, cli.SMOKE_SNAPSHOTS)
        print("smoke", label, flush=True)
        execute_run(cfg, cache, path, cli.SMOKE_M, cli.SMOKE_SNAPSHOTS, True,
                    experiment=name, variant=entry.variant)
        verify_run(path)


def batch(tasks, approved):
    if not approved:
        raise SystemExit("Full scans require --approved")
    start = code_version()
    if not start.get("content_sha256"):
        raise RuntimeError("Cannot establish Git fingerprint")
    for name, entry, cfg, cache in tasks:
        cli._check_run_gates(name, entry.variant, cfg, cache)
        verify_run(default_run_dir(cli.smoke_mode(name, entry.variant), cfg, cache,
                                  cli.SMOKE_M, cli.SMOKE_SNAPSHOTS))
    sources, runs = {}, {}
    with ProcessPoolExecutor(max_workers=4) as executor:
        for name, entry, cfg, cache in tasks:
            if code_version() != start:
                raise RuntimeError("Workspace changed since validation")
            cli._check_run_gates(name, entry.variant, cfg, cache)
            key = resolved_config(cfg)["config_hash"], cache.cache_id
            if key in sources and set(entry.m_values) <= sources[key][1]:
                path = sources[key][0]
                print("reuse", name, entry.variant, path, flush=True)
            else:
                mode = "baseline" if name == "baseline" else f"{name}-{entry.variant}"
                path = default_run_dir(mode, cfg, cache, entry.m_values)
                print("formal", name, entry.variant, path, flush=True)
                execute_run(cfg, cache, path, entry.m_values, resume=True, experiment=name,
                            variant=entry.variant, executor=executor)
                verify_run(path)
                sources[key] = path, set(entry.m_values)
                if name == "baseline":
                    report(path)
                    subprocess.run([sys.executable, "-m", "pytest", "-q",
                                    "tests/test_crosscheck.py"], check=True)
            runs.setdefault(name, {})[entry.variant] = str(path)
    if code_version() != start:
        raise RuntimeError("Workspace changed during execution")
    atomic_json(INDEX, {"code": start, "runs": runs})


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("step", choices=("smoke", "run"))
    parser.add_argument("--approved", action="store_true")
    args = parser.parse_args()
    if args.step == "run" and not args.approved:
        parser.error("Full scans require --approved")
    tasks = entries(load_config("configs/base.yaml"))
    if args.step == "smoke":
        smoke(tasks)
    else:
        batch(tasks, args.approved)


if __name__ == "__main__":
    main()
