"""One deployment at a time. No DB or plotting in the numerical core."""
import numpy as np
from .radio import grid, sites, nearest, distances2, power, covered, mw, service
from .stats import interval

METRICS = ("area_coverage", "population_coverage", "user_satisfaction")
FAILURES = ("coverage_fail", "interference_fail", "resource_fail")


def simulate(m, r, step, data):
    s = sites(m)
    xy = data["xy"]
    g = grid(step)
    gi, gd = nearest(g, s)
    ids, _ = nearest(xy, s)
    dist = np.sqrt(distances2(xy, s))
    grid_dbm, person_dbm = power(gd), power(dist)
    hits = np.zeros(len(g), dtype=np.int32)
    side = 10000 // step
    snapshots, loads, rates = [], [], []
    for t in range(r):
        gok = covered(grid_dbm - data["grid"][t, gi, np.arange(len(g))])
        if t == 0:
            binary = gok.reshape(side, side)
        hits += gok
        links = person_dbm - data["shadow"][t, :m]
        ok = covered(links[ids, np.arange(len(xy))])
        active = data["mask"][t]
        a = service(active, ok, ids, mw(links))
        snapshots.append(
            (
                t,
                a["active"],
                a["satisfied"],
                float(gok.mean()),
                float(ok.mean()),
                a["sat"],
                *a["fail"],
                a["q"],
                a["total"],
                a["mean_i"],
            )
        )
        loads.extend(
            (t, 3 * b, int(a["count"][b]), int(a["on"][b]), float(a["load"][b]))
            for b in range(m)
        )
        rates.extend((t, int(i), float(a["rates"][i])) for i in np.flatnonzero(active))
    prob = hits.reshape(side, side) / r
    if not np.isclose(
        prob.mean(), np.mean([row[3] for row in snapshots]), rtol=0, atol=1e-12
    ):
        raise ArithmeticError("coverage map mean")
    tables = dict(
        snapshots=snapshots,
        loads=loads,
        rates=rates,
        sites=[
            (i, float(x), float(y), 30, f"M{m:03}-S{i:03}")
            for i, (x, y) in enumerate(s)
        ],
        sectors=[(3 * i, i, 0, None, 40, 8, 20000000) for i in range(m)],
    )
    metrics = {name: [row[j] for row in snapshots] for j, name in enumerate(METRICS, 3)}
    metrics["population_minus_area"] = [row[4] - row[3] for row in snapshots]
    summary = []
    for name, values in metrics.items():
        avg, n, half = interval(values)
        summary.append(
            (
                name,
                avg,
                n,
                half,
                None if avg is None else f"{avg:.4%}",
                None
                if avg is None or name not in METRICS
                else int(avg >= 0.95 - 1e-12),
                None
                if name != "user_satisfaction" or half is None
                else int(half <= 0.01),
            )
        )
    failures = [
        interval(row[j] / row[1] for row in snapshots if row[1])[0] for j in (6, 7, 8)
    ]
    load = float(np.mean([row[-1] for row in loads]))
    tables["summary"] = [(*row, *failures, load) for row in summary]
    diagnostics = {
        k: {
            "near_fraction": float((d < 1).mean()),
            "over20_fraction": float((d > 20).mean()),
        }
        for k, d in [("grid_serving", gd), ("resident_all", dist)]
    }
    return tables, binary, prob, diagnostics
