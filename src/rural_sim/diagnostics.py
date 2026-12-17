"""Read-only diagnostics for verified radio deployments (§2 H3, §7, §14.3)."""
import json
import sqlite3

import numpy as np
import pandas as pd

from .cache import _residents
from .core import grid_xy, nearest_sites


def domain_counts(distances2, prefix):
    n = distances2.size
    near = int((distances2 < 1).sum())
    beyond = int((distances2 > 400).sum())
    return {f"{prefix}_n": n, f"{prefix}_near": near, f"{prefix}_beyond": beyond,
            f"{prefix}_near_fraction": near/n, f"{prefix}_beyond_fraction": beyond/n}


def spatial_diagnostics(sites, residents, cfg, probability):
    if cfg.association_rule != "nearest":
        raise ValueError("Fixed service distances require nearest association")
    xy = grid_xy(cfg.grid_spacing_m/1000)
    serving, d2 = nearest_sites(xy, sites)
    _, resident_d2 = nearest_sites(residents, sites)
    outside = np.any(np.abs(xy) > np.sqrt(cfg.central_area_km2)/2, axis=1)
    return {**domain_counts(d2[np.arange(len(xy)), serving], "grid_service"),
            **domain_counts(resident_d2, "resident_site"),
            "outer_cells": int(outside.sum()),
            "outer_area": float(probability.ravel()[outside].mean())}


def _periphery(frame, out):
    rows = []
    for (layout, m), group in frame.groupby(["layout", "m"]):
        values = group.set_index("placement").outer_area
        if {"Grid", "Lloyd"} <= set(values.index):
            rows.append(dict(layout=layout, m=m, grid=values.Grid, lloyd_best=values.Lloyd,
                             difference=values.Lloyd-values.Grid))
    if rows:
        pd.DataFrame(rows).to_csv(out/"periphery.csv", index=False)


def _plot_rates(frame, out):
    import matplotlib.pyplot as plt
    frame.to_csv(out/"active_rate_distribution.csv", index=False)
    fig, ax = plt.subplots(figsize=(8, 5), constrained_layout=True)
    for variant, group in frame.groupby("variant"):
        counts = group.groupby("bin_start_mbps").samples.sum()
        if counts.sum():
            ax.step(counts.index, counts/counts.sum(), where="post", label=variant)
    ax.set(xlabel="Actual rate (Mbps, 5 Mbps bins including zero)",
           ylabel="Share of active user samples across measured M")
    if ax.lines:
        ax.legend(fontsize=8)
    fig.savefig(out/"active_rate_distribution.png", dpi=180)
    plt.close(fig)


def export_diagnostics(experiment, runs, out, measured_m=None):
    if experiment not in {"tower", "placement", "population", "propagation", "interference"}:
        return
    domain, propagation, rates = [], [], []
    for variant, (path, cfg) in runs.items():
        residents = _residents(cfg)
        with sqlite3.connect(path/"results.sqlite") as db:
            sites = pd.read_sql_query("SELECT * FROM sites ORDER BY m,site_slot", db)
            for m, group in sites.groupby("m"):
                if measured_m is not None and m not in measured_m:
                    continue
                directory = path/"coverage"/f"M{m:03d}"
                if experiment == "interference":
                    hist = np.loadtxt(directory/"actual_rate_histogram.csv", delimiter=",", skiprows=1)
                    total = db.execute("SELECT sum(active_count) FROM snapshots WHERE m=?", (int(m),)).fetchone()[0]
                    if hist[:, 1].sum() != total:
                        raise ValueError("Rate samples must include every active user")
                    rates.extend(dict(variant=variant, m=m, bin_start_mbps=x, samples=int(n)) for x,n in hist)
                    continue
                spatial = spatial_diagnostics(group[["x_km","y_km"]].to_numpy(), residents,
                                              cfg, np.load(directory/"probability.npy"))
                domain.append(dict(variant=variant, layout=cfg.population_layout, m=m,
                                   placement=cfg.placement, **spatial))
                if experiment == "propagation":
                    frames = json.loads((directory/"coverage_audit.json").read_text())
                    sinr = [x for row in frames for x in row["sinr_linear"]]
                    failures = db.execute("SELECT avg(failure_coverage), avg(failure_interference), "
                                          "avg(failure_resources) FROM snapshots WHERE m=?", (int(m),)).fetchone()
                    propagation.append(dict(variant=variant, m=m, grouped_samples=len(sinr),
                                            mean_grouped_sinr_linear=np.mean(sinr) if sinr else None,
                                            mean_failure_coverage=failures[0],
                                            mean_failure_interference=failures[1],
                                            mean_failure_resources=failures[2]))
    if rates:
        _plot_rates(pd.DataFrame(rates), out)
    if domain:
        frame = pd.DataFrame(domain)
        frame.to_csv(out/"domain.csv", index=False)
        if experiment in {"population", "placement"}:
            _periphery(frame, out)
    if propagation:
        pd.DataFrame(propagation).to_csv(out/"propagation_diagnostics.csv", index=False)


def verified_load_inputs(run_dir):
    """One row per snapshot, without applying any economic assumptions (§5.5)."""
    from .runner import verify_run
    path = verify_run(run_dir)
    cfg = json.loads((path/"resolved_config.json").read_text())
    if cfg["interference_mode"] != "active_only":
        raise ValueError("Interference extremes are ineligible for cost comparison")
    # The main Lloyd tables already contain only the selected minimum-J trial.
    # Reduce sector rows before joining per-frame counts, including empty frames.
    query = """
    WITH radio AS (
        SELECT l.run_id, l.config_id, l.m, l.snapshot_id, count(*) AS sectors,
               sum(s.p_max_w*l.load_fraction) AS rf_w, min(l.load_fraction) AS min_load,
               max(l.load_fraction) AS max_load, count(DISTINCT b.site_slot) AS sites,
               min(b.height_m) AS height_m, max(b.height_m) AS max_height
        FROM loads l JOIN sectors s USING(run_id,config_id,m,sector_id)
        JOIN sites b USING(run_id,config_id,m,site_slot)
        GROUP BY l.run_id, l.config_id, l.m, l.snapshot_id
    )
    SELECT r.*, f.active_count, f.satisfied_count
    FROM radio r JOIN snapshots f USING(run_id,config_id,m,snapshot_id)
    ORDER BY r.m, r.snapshot_id
    """
    with sqlite3.connect((path/"results.sqlite").resolve().as_uri()+"?mode=ro", uri=True) as db:
        data = pd.read_sql_query(query, db)
    if (not data.sites.eq(data.m).all() or not data.sectors.eq(data.m*cfg["sectors_per_site"]).all()
            or not data.height_m.eq(data.max_height).all() or (data.min_load < 0).any()
            or (data.max_load > 1+1e-12).any()):
        raise RuntimeError("Invalid site or sector load inputs")
    return data.drop(columns=["min_load", "max_load", "max_height"])
