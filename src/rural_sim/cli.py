"""Command line and notebook-callable entry points."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess
import sys
from datetime import datetime, timezone

import pandas as pd

from .cache import ensure_cache
from .config import load_config
from .core import deploy_sites, theoretical_area_coverage
from .runner import code_version, default_run_dir, execute_run, report, verify_run
from .config import resolved_config


def validate(config_path):
    Path("artifacts/validation").mkdir(parents=True, exist_ok=True)
    command = [sys.executable, "-m", "pytest", "-q", "--junitxml=artifacts/validation/acceptance.xml"]
    with open("artifacts/validation/acceptance.log", "w", encoding="utf-8") as log:
        result = subprocess.run(command, stdout=log, stderr=subprocess.STDOUT, check=False)
    print(Path("artifacts/validation/acceptance.log").read_text(encoding="utf-8"))
    if result.returncode:
        Path("artifacts/validation/status.json").write_text('{"passed": false}\n', encoding="utf-8")
        raise SystemExit("正式验收失败：禁止完整扫描。详见验收日志；不自动修改公式或验收值。")
    status = {"passed": True, "config_hash": resolved_config(load_config(config_path))["config_hash"],
              "code": code_version()}
    Path("artifacts/validation/status.json").write_text(json.dumps(status, indent=2), encoding="utf-8")
    print("阶段一验收通过")


def grid_review(cfg, root):
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    rows = []
    for m in [1, 4, 16, 64]:
        sites, _ = deploy_sites(m)
        c100 = theoretical_area_coverage(sites, cfg, 0.1)
        c50 = theoretical_area_coverage(sites, cfg, 0.05)
        rows.append({"m": m, "theoretical_area_100m": c100, "theoretical_area_50m": c50,
                     "absolute_difference": abs(c100-c50)})
    frame = pd.DataFrame(rows)
    frame.to_csv(root/"grid_review.csv", index=False)
    selected = 50 if (frame.absolute_difference > 0.01).any() else 100
    decision = {"selected_grid_spacing_m": selected,
                "config_hash": resolved_config(cfg)["config_hash"], "code": code_version(),
                "reason": "任一代表部署差值超过1个百分点" if selected == 50 else "所有代表部署差值均未超过1个百分点",
                "criterion": "max absolute theoretical shadow-probability spatial-mean difference <= 0.01",
                "frozen_at": datetime.now(timezone.utc).isoformat()}
    (root/"grid_resolution.json").write_text(json.dumps(decision, ensure_ascii=False, indent=2), encoding="utf-8")
    print(frame.to_string(index=False))
    print(f"正式分辨率冻结为 {selected} m")
    return selected


def main(argv=None):
    parser = argparse.ArgumentParser(prog="rural-sim", description="S1 phase-one rural coverage simulation")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("validate"); p.add_argument("--config", default="configs/base.yaml")
    p = sub.add_parser("smoke"); p.add_argument("--config", default="configs/base.yaml")
    p = sub.add_parser("grid-review"); p.add_argument("--config", default="configs/base.yaml")
    p = sub.add_parser("run"); p.add_argument("--config", default="configs/base.yaml")
    p.add_argument("--experiment", choices=["baseline"], default="baseline")
    p.add_argument("--resume", action="store_true"); p.add_argument("--run-dir", default=None)
    p.add_argument("--approved", action="store_true", help="explicit authorisation for the full scan")
    p = sub.add_parser("report"); p.add_argument("run_dir"); p.add_argument("--publish", default=None)
    p = sub.add_parser("verify"); p.add_argument("run_dir")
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
    if args.command == "grid-review":
        selected = grid_review(cfg, "artifacts/grid_review")
        if selected != cfg.grid_spacing_m:
            raise SystemExit(f"需将 configs/base.yaml 的 grid_spacing_m 改为 {selected}，生成新缓存后再运行；未启动完整扫描。")
        ensure_cache(cfg)
        return
    cache = ensure_cache(cfg)
    if args.command == "run":
        status_path = Path("artifacts/validation/status.json")
        acceptance = json.loads(status_path.read_text(encoding="utf-8")) if status_path.exists() else {}
        if (not acceptance.get("passed") or acceptance.get("config_hash") != resolved_config(cfg)["config_hash"]
                or acceptance.get("code") != code_version()):
            raise SystemExit("没有通过的验收记录，拒绝完整扫描。先运行 rural-sim validate")
        resolution_path = Path("artifacts/grid_review/grid_resolution.json")
        if not resolution_path.exists():
            raise SystemExit("尚未完成网格复核，拒绝完整扫描。先运行 rural-sim grid-review")
        review = json.loads(resolution_path.read_text(encoding="utf-8"))
        if review["selected_grid_spacing_m"] != cfg.grid_spacing_m or review["config_hash"] != resolved_config(cfg)["config_hash"] or review["code"] != code_version():
            raise SystemExit("配置分辨率未按复核结果冻结，拒绝完整扫描")
        smoke_manifest = default_run_dir("smoke", cfg, cache, [1, 4, 16, 64], [0, 1])/"run_manifest.json"
        if not smoke_manifest.exists():
            raise SystemExit("smoke 未完成，拒绝完整扫描")
        smoke = json.loads(smoke_manifest.read_text(encoding="utf-8"))
        if (smoke["status"] != "complete" or smoke["config_hash"] != resolved_config(cfg)["config_hash"]
                or smoke["code"] != code_version() or smoke.get("snapshot_count") != 2
                or smoke.get("m_values") != [1, 4, 16, 64]):
            raise SystemExit("smoke 与当前配置或代码不一致，拒绝完整扫描")
    if args.command == "smoke":
        execute_run(cfg, cache, default_run_dir("smoke", cfg, cache, [1, 4, 16, 64], [0, 1]),
                    [1, 4, 16, 64], [0, 1], True)
    else:
        run_dir = Path(args.run_dir) if args.run_dir else default_run_dir("baseline", cfg, cache, range(1, 101))
        execute_run(cfg, cache, run_dir, range(1, 101), None, args.resume)


if __name__ == "__main__":
    main()
