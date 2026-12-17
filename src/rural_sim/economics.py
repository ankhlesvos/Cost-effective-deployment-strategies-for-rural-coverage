"""§5.5 and §7. CU are scenario assumptions, never observed equipment prices."""
import json
from pathlib import Path
import sqlite3

import numpy as np
import pandas as pd

from .diagnostics import verified_load_inputs

TOWER = {30: 1., 60: 1.3, 100: 1.8, 150: 2.5}
RADIO = {"S1": .5, "S2": 1., "S3": 1.}
BUDGETS = (25, 50, 100, 200, 400, 800)
FACTORS = ("base", "tower", "s1_radio", "s2_radio", "s3_radio", "rent",
           "maintenance", "backhaul", "electricity", "s2_static", "s2_slope")
PV = sum(1.05**(-year) for year in range(1, 11))


def scenarios():
    yield "baseline", 1.
    for factor in FACTORS:
        for scale in (.7, 1.3):
            yield factor, scale


def load_radio(path):
    """Average over all frames, including empty ones, prior to efficiency ratios."""
    path = Path(path)
    frames = verified_load_inputs(path)
    cfg = json.loads((path/"resolved_config.json").read_text())
    means = frames.groupby("m", as_index=False).agg(
        run_id=("run_id","first"), config_id=("config_id","first"),
        sectors=("sectors","first"), height_m=("height_m","first"),
        rf_w=("rf_w","mean"), mean_satisfied=("satisfied_count","mean"),
        frame_count=("snapshot_id","size"))
    with sqlite3.connect((path/"results.sqlite").resolve().as_uri()+"?mode=ro", uri=True) as db:
        summary = pd.read_sql_query("SELECT * FROM summary ORDER BY m", db)
    for key in ("scheme", "placement", "association_rule", "population_layout", "propagation",
                "activation_probability", "required_rate_bps", "transmit_power_w"):
        means[key] = cfg[key]
    return means.merge(summary, on=["run_id","config_id","m"], validate="one_to_one")


def costs(inputs, factor="baseline", scale=1.):
    if (factor, scale) not in set(scenarios()):
        raise ValueError("Unregistered cost scenario")
    f = inputs.copy()
    if not f.height_m.isin(TOWER).all() or not f.scheme.isin(RADIO).all():
        raise ValueError("Unknown tower or radio price")

    def mult(name):
        return scale if name == factor else 1.

    s2 = f.scheme.eq("S2")
    f["idle_w"] = f.sectors * 130. * np.where(s2, mult("s2_static"), 1.)
    dynamic = 4.7 * f.rf_w * np.where(s2, mult("s2_slope"), 1.)
    f["power_w"] = f.idle_w + dynamic
    f["busy_w_km2"] = f.power_w / 100
    f["kwh_year"] = (8760*f.idle_w + 4380*dynamic)/1000
    radio = {k: v*mult(k.lower()+"_radio") for k,v in RADIO.items()}
    f["capex"] = f.m*(mult("base")+f.height_m.map(TOWER)*mult("tower")) + f.sectors*f.scheme.map(radio)
    fixed = .10*mult("rent") + .05*mult("maintenance") + .08*mult("backhaul")
    f["opex_year"] = f.m*fixed + .0001*mult("electricity")*f.kwh_year
    f["tco"] = f.capex + PV*f.opex_year
    denom = f.mean_satisfied.where(f.mean_satisfied > 0)
    f["cu_per_satisfied"] = f.tco/denom
    f["w_per_satisfied"] = f.power_w/denom
    return f


def target_table(frame):
    flags = {key: frame[key+"_mean"] >= .95-1e-12
             for key in ("area", "population", "satisfaction")}
    flags["joint"] = flags["area"] & flags["population"] & flags["satisfaction"]
    rows = []
    for key, mask in flags.items():
        valid = frame[mask].sort_values(["tco","m","strategy"])
        row = dict(target=key, feasible=not valid.empty)
        if not valid.empty:
            best = valid.iloc[0]
            fewest = valid.sort_values(["m","tco","strategy"]).iloc[0]
            row.update(strategy=best.strategy, m=best.m, tco=best.tco, power_w=best.power_w,
                       min_m=fewest.m, min_m_strategy=fewest.strategy, min_m_tco=fewest.tco)
        rows.append(row)
    return pd.DataFrame(rows)


def budget_table(frame, budgets=BUDGETS):
    rows = []
    for budget in budgets:
        for metric in ("population","satisfaction"):
            key = metric+"_mean"
            valid = frame[(frame.tco <= budget) & frame[key].notna()]
            row = dict(metric=metric, budget=budget, feasible=not valid.empty)
            if not valid.empty:
                tied = np.isclose(valid[key], valid[key].max(), rtol=1e-9, atol=0)
                best = valid[tied].sort_values(["tco","m","strategy"]).iloc[0]
                row.update(strategy=best.strategy, m=best.m, value=best[key], tco=best.tco)
            rows.append(row)
    return pd.DataFrame(rows)


def rankings(frame):
    blocks = [target_table(frame).assign(scope="all")]
    for name, group in frame.groupby("strategy"):
        blocks.append(target_table(group).assign(scope=name))
    result = pd.concat(blocks, ignore_index=True)
    if "tco" in result:
        result["rank"] = result.tco.where(result.scope!="all").groupby(result.target).rank(method="min")
    return result


def economic_tables(main, out):
    out.mkdir(parents=True, exist_ok=True)
    base = costs(main)
    base.to_csv(out/"deployments.csv", index=False)
    budget_table(base).to_csv(out/"budgets.csv", index=False)
    tables = [rankings(costs(main, name, scale)).assign(factor=name, scale=scale)
              for name, scale in scenarios()]
    tables[0].to_csv(out/"targets.csv", index=False)
    pd.concat(tables, ignore_index=True).to_csv(out/"sensitivity.csv", index=False)
    return base
