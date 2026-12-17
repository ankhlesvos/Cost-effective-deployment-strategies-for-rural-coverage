"""Rebuild selected §7 exports from verified formal runs without drawing new inputs."""
from pathlib import Path
import json
import shutil
import sqlite3

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

from . import cli
from .cache import _residents
from .config import load_config, resolved_config
from .delivery import INDEX
from .economics import costs, economic_tables, load_radio, rankings
from .publication import write_manifest
from .runner import report, verify_run

MAIN = {"S1": ("baseline","S1"), "S2": ("power_sector","S2"),
        "S3": ("power_sector","S3"), "Lloyd": ("placement","Lloyd"),
        **{f"h{x}": ("tower",f"h{x}") for x in (60,100,150)}}


def economic_figures(frame, out):
    labels = {"S1":"S1 · 1 × 40 W", "S2":"S2 · 1 × 120 W", "S3":"S3 · 3 × 40 W",
              "Lloyd":"S1 Lloyd (best J)", "h60":"S1 60 m", "h100":"S1 100 m", "h150":"S1 150 m"}
    fig, axes = plt.subplots(2, 2, figsize=(13,9), layout="constrained")
    for name, g in frame.groupby("strategy"):
        g = g.sort_values("m")
        for ax, x, y in zip(axes.flat, ["m","m","tco","m"],
                            ["power_w","tco","satisfaction_mean","w_per_satisfied"]):
            ax.plot(g[x], g[y], label=labels[name], linewidth=1.25)
    for ax, name, ylabel in zip(axes.flat, ["Sites", "Sites", "10-year cost (CU)", "Sites"],
                                ["Busy power (W)", "10-year cost (CU)", "Satisfaction", "W / satisfied user"]):
        ax.set(xlabel=name, ylabel=ylabel)
        ax.grid(alpha=.2)
    axes[0,0].legend(fontsize=8, ncol=2)
    fig.savefig(out/"service_cost.png", dpi=170)
    plt.close(fig)
    sens = pd.read_csv(out/"sensitivity.csv")
    fig, axes = plt.subplots(1,2,figsize=(11,6), layout="constrained", sharey=True)
    for ax, target in zip(axes, ["area","population"]):
        t = sens[(sens.scope=="all") & (sens.target==target)]
        pivot = t[t.factor!="baseline"].pivot(index="factor", columns="scale", values="tco")
        for scale, color, label in [(.7,"#19766a","−30%"),(1.3,"#aa4923","+30%")]:
            ax.scatter(pivot[scale],pivot.index,color=color,label=label)
        ax.axvline(t[t.factor=="baseline"].tco.iloc[0], ls="--", color="#45525e", label="Base")
        ax.set(xlabel="Lowest feasible 10-year cost (CU)",title=f"95% {target} coverage")
        ax.legend()
    fig.savefig(out/"sensitivity.png",dpi=160)
    plt.close(fig)


def scene(paths, cfg, out):
    residents = _residents(cfg)
    fig, axes = plt.subplots(1,2,figsize=(10,5), layout="constrained")
    for name, ax in zip(["Grid","Lloyd"],axes):
        with sqlite3.connect(paths[name]/"results.sqlite") as db:
            sites = pd.read_sql_query("SELECT x_km,y_km FROM sites WHERE m=16",db)
        ax.scatter(*residents.T,s=4,color="#207675",alpha=.6)
        ax.scatter(*sites.to_numpy().T,marker="^",s=65,color="#be522a")
        half=np.sqrt(5)
        ax.add_patch(plt.Rectangle((-half,-half),2*half,2*half,fill=False,ls="--"))
        ax.set(xlim=(-5,5),ylim=(-5,5),xlabel="East (km)",ylabel="North (km)",aspect="equal",title=name)
    fig.savefig(out/"sites_m16.png",dpi=160)
    plt.close(fig)


def export(root, index=INDEX):
    data = json.loads(index.read_text())
    base = load_config("configs/base.yaml")
    runs, records, radio = {}, [], {}
    for experiment in cli.EXPERIMENTS:
        runs[experiment] = {}
        for entry, cfg in cli.experiment_entries(experiment, base):
            path = Path(data["runs"][experiment][entry.variant])
            manifest = json.loads((path/"run_manifest.json").read_text())
            if (manifest["code"] != data["code"] or manifest["snapshot_ids"] is not None
                    or manifest["snapshot_count"] != 120 or not set(entry.m_values) <= set(manifest["m_values"])
                    or manifest["config_hash"] != resolved_config(cfg)["config_hash"]):
                raise ValueError(f"Incompatible run {path}")
            runs[experiment][entry.variant] = path
            records.append(dict(experiment=experiment, variant=entry.variant,
                                measured="1..100" if len(entry.m_values)==100 else "1,4,16,64",
                                **{k:manifest[k] for k in ("run_id","config_hash","cache_id",
                                   "snapshot_count","started_at","completed_at")}))
            if path not in radio and cfg.interference_mode=="active_only":
                radio[path] = load_radio(path)
    root.mkdir(parents=True, exist_ok=False)
    pd.DataFrame(records).to_csv(root/"runs.csv",index=False)
    (root/"version.json").write_text(json.dumps(dict(head=data["code"]["head"],
        content_sha256=data["code"]["content_sha256"],dependencies=manifest["dependencies"]),indent=2)+"\n")
    shutil.copy2("artifacts/grid_review/grid_review.csv", root/"grid_review.csv")
    for experiment, paths in runs.items():
        dest = root/experiment
        dest.mkdir()
        if experiment == "baseline":
            path = paths["S1"]
            exports = report(path)
            for name in ("summary.csv","scan_summary.csv","metrics_vs_m.png","failure_causes.png","mean_sector_load.png"):
                shutil.copy2(exports/name,dest/name)
            for name in ("binary_t0","probability"):
                shutil.copy2(path/"coverage/M016"/f"{name}.png", dest/f"{name}_m16.png")
            continue
        source = cli.compare_experiment(experiment,base,paths,root/"_working",restrict_to_design=True)
        for file in source.iterdir():
            if file.suffix in {".csv",".png"} and file.name != "file_manifest.csv":
                shutil.copy2(file,dest/file.name)
        if experiment in {"association","propagation","population"}:
            measured = pd.concat([costs(radio[p][radio[p].m.isin(cli.SMALL_M)]).assign(strategy=v)
                                  for v,p in paths.items()],ignore_index=True)
            measured.to_csv(dest/"measured_costs.csv",index=False)
            if experiment=="association":
                wide = measured.pivot(index="m", columns="strategy",values="tco")
                pd.DataFrame({s:wide[s+"-strongest"]-wide[s+"-nearest"] for s in ["S1","S2","S3"]}).to_csv(
                    dest/"strongest_minus_nearest_cu.csv")
            if experiment=="propagation":
                pd.concat([rankings(measured[measured.strategy.str.endswith("-"+law)]).assign(law=law)
                           for law in ("karlsson","classic")]).to_csv(dest/"measured_rankings.csv",index=False)
    # This directory was created above as a new, private export work area.
    shutil.rmtree(root/"_working")
    scene(runs["placement"],base,root)
    main = pd.concat([radio[runs[ex][v]].assign(strategy=name)
                      for name,(ex,v) in MAIN.items()],ignore_index=True)
    if len(main)!=700 or not main.frame_count.eq(120).all() or main.duplicated(["strategy","m"]).any():
        raise ValueError("Incomplete main comparison")
    result = economic_tables(main,root/"economics")
    economic_figures(result,root/"economics")
    for directory in [root,*sorted(p for p in root.iterdir() if p.is_dir())]:
        write_manifest(directory,[p.name for p in directory.iterdir() if p.is_file()])


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("destination",type=Path)
    args = parser.parse_args()
    export(args.destination)
