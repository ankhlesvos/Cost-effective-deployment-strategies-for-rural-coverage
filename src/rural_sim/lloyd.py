"""Population-weighted Lloyd planning on the frozen 100 m planning grid.

This module deliberately contains no radio calculations.  Its selected sites
are passed to ``core.run_deployment(..., sites_xy=...)`` so Grid and Lloyd use
exactly the same coverage, association, interference and allocation code.
"""
from __future__ import annotations

import json

import numpy as np

from .core import DIST2_TOL_KM2, grid_xy, nearest_sites

PLANNING_GRID_KM = 0.1
LLOYD_TRIALS = 10
LLOYD_MAX_ITERATIONS = 100
LLOYD_TOLERANCE_KM = 0.001


def planning_grid_and_weights(residents):
    """Return the fixed 10,000 cell centres and their resident-count weights."""
    xy = grid_xy(PLANNING_GRID_KM)
    residents = np.asarray(residents, dtype=np.float64)
    if residents.ndim != 2 or residents.shape[1] != 2 or not np.isfinite(residents).all():
        raise ValueError("residents must be a finite (n, 2) array")
    # Population generation uses [-5, 5); clipping only protects a coordinate
    # on a floating-point outer boundary and does not alter the planning grid.
    indices = np.floor((residents + 5.0) / PLANNING_GRID_KM).astype(np.int64)
    if np.any(indices < 0) or np.any(indices >= 100):
        raise ValueError("resident outside the fixed 10 km planning square")
    location_ids = indices[:, 1] * 100 + indices[:, 0]
    weights = np.bincount(location_ids, minlength=len(xy)).astype(np.float64)
    assert xy.shape == (10000, 2) and weights.shape == (10000,)
    assert weights.sum() == len(residents)
    return xy, weights


def lloyd_seed_path(master_seed, m, trial_id):
    return f"SeedSequence({int(master_seed)}, spawn_key=(0,4,{int(m)},{int(trial_id)}))"


def initial_site_ids(xy, weights, m, master_seed, trial_id):
    """Weighted sampling without replacement, with the specified degenerate fill."""
    weights = np.asarray(weights, dtype=np.float64)
    positive_ids = np.flatnonzero(weights > 0)
    rng = np.random.Generator(
        np.random.PCG64(np.random.SeedSequence(master_seed, spawn_key=(0, 4, m, trial_id)))
    )
    degenerate = len(positive_ids) < m
    if not degenerate:
        selected = rng.choice(
            positive_ids, size=m, replace=False, p=weights[positive_ids] / weights.sum()
        )
    else:
        # Normative call order: take every positive cell in ascending grid ID,
        # then make exactly one uniform without-replacement call for the fill.
        positive = positive_ids.copy()
        remaining = np.setdiff1d(np.arange(len(xy), dtype=np.int64), positive, assume_unique=True)
        fill = rng.choice(remaining, size=m - len(positive), replace=False)
        selected = np.concatenate((positive, fill))
    selected = np.asarray(selected, dtype=np.int64)
    assert len(selected) == m and len(np.unique(selected)) == m
    return selected, degenerate, lloyd_seed_path(master_seed, m, trial_id)


def _reset_empty_sites(xy, weights, proposed, nonempty):
    """Reset empty original site IDs sequentially against current occupied sites."""
    result = proposed.copy()
    placed = [slot for slot in range(len(result)) if nonempty[slot]]
    for slot in range(len(result)):
        if nonempty[slot]:
            continue
        occupied = np.zeros(len(xy), dtype=bool)
        if placed:
            current = result[placed]
            occupied = np.any(np.all(current[:, None, :] == xy[None, :, :], axis=2), axis=0)
        candidates = np.flatnonzero(~occupied)
        if not len(candidates):
            raise RuntimeError("no unoccupied planning cell is available for an empty site")
        if placed:
            _, distances2 = nearest_sites(xy[candidates], result[placed])
            errors = weights[candidates] * distances2.min(axis=1)
        else:
            errors = np.zeros(len(candidates), dtype=np.float64)
        best = errors.max()
        tied = np.flatnonzero(errors >= best - DIST2_TOL_KM2)
        # candidates is ascending, so this is the lowest grid ID within the
        # normative squared-distance tolerance (and also handles all-zero J).
        chosen = candidates[tied[0]]
        result[slot] = xy[chosen]
        placed.append(slot)
    return result


def lloyd_iteration(xy, weights, sites):
    """One nearest-partition/weighted-centroid update, including empty resets."""
    serving, _ = nearest_sites(xy, sites)
    proposed = np.asarray(sites, dtype=np.float64).copy()
    nonempty = np.zeros(len(sites), dtype=bool)
    for slot in range(len(sites)):
        members = serving == slot
        total_weight = weights[members].sum()
        if total_weight > 0:
            proposed[slot] = (xy[members] * weights[members, None]).sum(axis=0) / total_weight
            nonempty[slot] = True
    return _reset_empty_sites(xy, weights, proposed, nonempty)


def final_site_order(sites, origin_ids=None):
    """y, x ascending; exact coordinate ties retain original initial site ID order."""
    sites = np.asarray(sites, dtype=np.float64)
    origin_ids = np.arange(len(sites)) if origin_ids is None else np.asarray(origin_ids, dtype=np.int64)
    return np.lexsort((origin_ids, sites[:, 0], sites[:, 1]))


def weighted_objective(xy, weights, sites):
    serving, distances2 = nearest_sites(xy, sites)
    return float(np.dot(weights, distances2[np.arange(len(xy)), serving]))


def lloyd_from_initial(xy, weights, initial_xy, max_iterations=LLOYD_MAX_ITERATIONS,
                       tolerance_km=LLOYD_TOLERANCE_KM):
    """Optimise one supplied initialisation; useful for independent small-grid tests."""
    xy = np.asarray(xy, dtype=np.float64)
    weights = np.asarray(weights, dtype=np.float64)
    sites = np.asarray(initial_xy, dtype=np.float64).copy()
    if xy.ndim != 2 or xy.shape[1] != 2 or weights.shape != (len(xy),):
        raise ValueError("xy and weights have incompatible shapes")
    if sites.ndim != 2 or sites.shape[1] != 2 or not len(sites):
        raise ValueError("initial_xy must be a nonempty (m, 2) array")
    if max_iterations < 1 or tolerance_km < 0:
        raise ValueError("max_iterations must be positive and tolerance_km non-negative")
    converged = False
    iterations = 0
    for iterations in range(1, max_iterations + 1):
        updated = lloyd_iteration(xy, weights, sites)
        displacement = np.sqrt(((updated - sites) ** 2).sum(axis=1)).max()
        sites = updated
        if displacement < tolerance_km:
            converged = True
            break
    order = final_site_order(sites)
    sites = sites[order]
    return {"final_xy": sites, "J": weighted_objective(xy, weights, sites),
            "iterations": int(iterations), "converged": bool(converged)}


def choose_lloyd_trial(trials):
    """Minimum exact J, then minimum trial_id; radio metrics never participate."""
    chosen = min(trials, key=lambda trial: (trial["J"], trial["trial_id"]))
    for trial in trials:
        trial["chosen"] = trial is chosen
    return chosen


def plan_lloyd_trials(m, residents, master_seed):
    """Run the ten deterministic initialisations for one M on the frozen grid."""
    if not isinstance(m, (int, np.integer)) or not 1 <= m <= 100:
        raise ValueError("m must be an integer in 1..100")
    xy, weights = planning_grid_and_weights(residents)
    trials = []
    for trial_id in range(LLOYD_TRIALS):
        ids, degenerate, seed_path = initial_site_ids(xy, weights, m, master_seed, trial_id)
        initial_xy = xy[ids]
        result = lloyd_from_initial(xy, weights, initial_xy)
        trials.append({"m": int(m), "trial_id": trial_id, "seed_path": seed_path,
                       "initial_xy": initial_xy, "initial_grid_ids": ids,
                       "degenerate": bool(degenerate), **result})
    choose_lloyd_trial(trials)
    return trials


def trial_storage_row(trial):
    """JSON coordinate columns are deterministic and contain no NumPy objects."""
    return {key: value for key, value in {
        "m": trial["m"], "trial_id": trial["trial_id"], "seed_path": trial["seed_path"],
        "initial_xy": json.dumps(trial["initial_xy"].tolist(), separators=(",", ":")),
        "final_xy": json.dumps(trial["final_xy"].tolist(), separators=(",", ":")),
        "J": float(trial["J"]), "iterations": trial["iterations"],
        "converged": int(trial["converged"]), "chosen": int(trial["chosen"]),
        "degenerate": int(trial["degenerate"]),
    }.items()}
