"""Phase 1 A07. Horizontal distances in km, power in dBm unless marked."""
import math
import numpy as np
from scipy.special import ndtr

W = 20_000_000
TARGET = 30_000_000
SIGMA = 6.0
CHECK_M = (1, 4, 16, 64)


def noise():
    return -174 + 10 * np.log10(W) + 7


def mw(dbm):
    return np.power(10.0, np.asarray(dbm) / 10)


def threshold(target=TARGET):
    return noise() + 10 * np.log10(2 ** (target / W) - 1)


def loss(d):
    d = np.asarray(d, dtype=float)
    f = np.log10(800)
    h = np.log10(30)
    a = (1.1 * f - 0.7) * 1.5 - (1.56 * f - 0.8)
    cm = 40.94 + 4.78 * np.log10(800 / 28) ** 2 - 18.33 * f
    base = 69.55 + 26.16 * f - 13.82 * h - a - cm
    far = (44.9 - 6.55 * h) * np.log10(np.maximum(d, 1))
    near = 20 * np.log10(np.hypot(d, 0.0285) / np.hypot(1, 0.0285))
    return base + np.where(d < 1, near, far)


def power(d, shadow=0.0):
    return 10 * np.log10(40000) + 8 - loss(d) - shadow


def covered(dbm, p_min=None):
    return np.asarray(dbm) >= (threshold() if p_min is None else p_min) - 1e-9


def grid(step):
    axis = -5 + (np.arange(10000 // step) + 0.5) * (step / 1000)
    return np.stack(np.meshgrid(axis, axis, indexing="xy"), axis=-1).reshape(-1, 2)


def sites(m):
    p = math.ceil(math.sqrt(m))
    q = math.ceil(m / p)
    candidates = [
        (x * x * q * q + y * y * p * p, x, y)
        for x in range(1 - p, p, 2)
        for y in range(1 - q, q, 2)
    ]
    return np.array(
        sorted(
            [(5 * x / p, 5 * y / q) for _, x, y in sorted(candidates)[:m]],
            key=lambda pair: pair[::-1],
        )
    )


def distances2(xy, s):
    return (s[:, 0, None] - xy[:, 0]) ** 2 + (s[:, 1, None] - xy[:, 1]) ** 2


def nearest(xy, s):
    ids, dist = [], []
    for i in range(0, len(xy), 2048):
        d2 = distances2(xy[i : i + 2048], s)
        idx = (d2 <= d2.min(axis=0) + 1e-12).argmax(axis=0)
        ids.append(idx)
        dist.append(np.sqrt(d2[idx, np.arange(len(idx))]))
    return np.concatenate(ids), np.concatenate(dist)


def resolution():
    rows = []
    for m in CHECK_M:
        values = {}
        for step in (100, 50):
            _, d = nearest(grid(step), sites(m))
            values[f"area_{step}m"] = float(
                ndtr((power(d) - threshold()) / SIGMA).mean()
            )
        rows.append(
            dict(
                m=m,
                **values,
                diff_pp=100 * abs(values["area_100m"] - values["area_50m"]),
            )
        )
    return (50 if any(row["diff_pp"] > 1 for row in rows) else 100), rows


def service(active, ok, ids, p):
    """p[slot,resident] in mW. Freeze interferers before allocating airtime."""
    m, n = p.shape
    users = np.flatnonzero(active & ok)
    groups = ids[users]
    count = np.bincount(groups, minlength=m)
    on = count > 0
    interference, sinr, share = np.zeros((3, n))
    # Exclude serving links before summing to avoid cancellation.
    others = p[:, users] * on[:, None]
    others[groups, np.arange(len(users))] = 0
    interference[users] = others.sum(axis=0)
    sinr[users] = p[groups, users] / (mw(noise()) + interference[users])
    exclusive = W * np.log1p(sinr) / np.log(2)
    load = np.zeros(m)
    for i in users[np.lexsort((users, -sinr[users]))]:
        b = ids[i]
        need = TARGET / exclusive[i] if exclusive[i] > 0 else np.inf
        share[i] = min(need, 1 - load[b])
        load[b] += share[i]
    rates = exclusive * share
    cutoff = TARGET * (1 - 1e-9)
    satisfied = int((rates >= cutoff).sum())
    potential = int((exclusive >= cutoff).sum())
    total_active = int(active.sum())
    fail = (total_active - len(users), len(users) - potential, potential - satisfied)
    if not (
        0 <= satisfied <= potential <= len(users) <= total_active
        and sum(fail) + satisfied == total_active
        and np.all((load >= 0) & (load <= 1))
        and not np.any(load[~on])
        and np.allclose(load, np.bincount(ids, share, minlength=m), rtol=0, atol=1e-12)
    ):
        raise ArithmeticError("allocation or outcome invariant")
    return dict(
        active=total_active,
        satisfied=satisfied,
        fail=fail,
        sat=satisfied / total_active if total_active else None,
        q=potential / total_active if total_active else None,
        total=float(rates.sum()),
        rates=rates,
        load=load,
        share=share,
        on=on,
        sinr=sinr,
        count=count,
        interference=interference,
        mean_i=float(interference[users].mean()) if len(users) else None,
    )
