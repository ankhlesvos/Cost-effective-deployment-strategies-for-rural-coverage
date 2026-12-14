"""Phase-one S1 rural coverage simulation."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import numpy as np
from scipy.special import ndtr

DB_TOL = 1e-9
RATE_TOL = 1e-9
DIST2_TOL_KM2 = 1e-12


def hata_path_loss_db(distance_km, height_m=30.0, frequency_mhz=800.0, mobile_height_m=1.5):
    d = np.asarray(distance_km, dtype=np.float64)
    a_hm = (1.1 * np.log10(frequency_mhz) - 0.7) * mobile_height_m - (1.56 * np.log10(frequency_mhz) - 0.8)
    c_m = 40.94 + 4.78 * np.log10(frequency_mhz / 28.0) ** 2 - 18.33 * np.log10(frequency_mhz)
    at_one = (69.55 + 26.16 * np.log10(frequency_mhz) - 13.82 * np.log10(height_m)
              - a_hm - c_m)
    slope_3d = np.sqrt(d * d + ((height_m - mobile_height_m) / 1000.0) ** 2)
    near = at_one + 20.0 * np.log10(slope_3d / np.sqrt(1.0 + ((height_m - mobile_height_m) / 1000.0) ** 2))
    far = at_one + (44.9 - 6.55 * np.log10(height_m)) * np.log10(np.maximum(d, 1.0))
    return np.where(d < 1.0, near, far)


def grid_xy(grid_km=0.1):
    n = round(10.0 / grid_km)
    axis = -5.0 + (np.arange(n, dtype=np.float64) + 0.5) * grid_km
    x, y = np.meshgrid(axis, axis, indexing="xy")
    return np.column_stack((x.ravel(), y.ravel()))


def deploy_sites(m: int):
    """Return (x, y, ix, iy), with slots sorted by y then x."""
    if not isinstance(m, (int, np.integer)) or not 1 <= m <= 100:
        raise ValueError("m must be an integer in 1..100")
    p = int(np.ceil(np.sqrt(m)))
    q = int(np.ceil(m / p))
    candidates = [(2*c+1-p, 2*r+1-q) for r in range(q) for c in range(p)]
    candidates.sort(key=lambda v: (v[0]**2*q*q + v[1]**2*p*p, v[0], v[1]))
    kept = sorted(candidates[:m], key=lambda v: (v[1], v[0]))
    return np.array([(5*ix/p, 5*iy/q) for ix, iy in kept], dtype=np.float64), np.array(kept, dtype=np.int64)


def nearest_sites(xy, sites_xy, chunk=2048):
    """Serving slot per point (lowest slot on ties) and the squared-distance matrix.

    Points are processed in chunks of rows so the intermediate array stays
    (chunk, sites) instead of (points, sites, 2); the arithmetic is unchanged.
    """
    xy = np.asarray(xy, dtype=np.float64)
    sites_xy = np.asarray(sites_xy, dtype=np.float64)
    distances2 = np.empty((len(xy), len(sites_xy)), dtype=np.float64)
    serving = np.empty(len(xy), dtype=np.int64)
    for start in range(0, len(xy), chunk):
        stop = start + chunk
        block = ((xy[start:stop, None, 0] - sites_xy[None, :, 0]) ** 2
                 + (xy[start:stop, None, 1] - sites_xy[None, :, 1]) ** 2)
        distances2[start:stop] = block
        best = block.min(axis=1)
        tied = block <= best[:, None] + DIST2_TOL_KM2
        serving[start:stop] = np.argmax(tied, axis=1)
    return serving, distances2


def coverage_mask(probe_power_dbm, p_min_dbm):
    return np.asarray(probe_power_dbm) >= p_min_dbm - DB_TOL


def median_probe_power_dbm(xy, sites_xy, cfg):
    serving, distances2 = nearest_sites(xy, sites_xy)
    distance = np.sqrt(distances2[np.arange(len(xy)), serving])
    return (10*np.log10(1000*cfg.transmit_power_w) + cfg.transmit_gain_dbi + cfg.receive_gain_dbi
            - hata_path_loss_db(distance, cfg.base_station_height_m, cfg.frequency_mhz, cfg.mobile_height_m)), serving


def theoretical_area_coverage(sites_xy, cfg, grid_km):
    xy = grid_xy(grid_km)
    median_dbm, _ = median_probe_power_dbm(xy, sites_xy, cfg)
    if cfg.shadow_std_db == 0:
        return float(coverage_mask(median_dbm, cfg.p_min_dbm).mean())
    return float(ndtr((median_dbm - cfg.p_min_dbm) / cfg.shadow_std_db).mean())


@dataclass
class ServiceResult:
    active_count: int
    satisfied_count: int
    failure_coverage: int
    failure_interference: int
    failure_resources: int
    q_unlimited: float | None
    user_satisfaction: float | None
    loads: np.ndarray
    candidate_counts: np.ndarray
    is_active: np.ndarray
    actual_rate_bps: np.ndarray
    sinr: np.ndarray
    interference_mw: np.ndarray
    mean_interference_mw: float | None
    total_rate_bps: float


def simulate_service(active, person_ok, serving, power_mw, noise_mw, required_rate_bps=30e6, bandwidth_hz=20e6):
    """One SINR calculation per grouped user, then SINR-descending allocation."""
    active = np.asarray(active, dtype=bool)
    person_ok = np.asarray(person_ok, dtype=bool)
    serving = np.asarray(serving, dtype=np.int64)
    power_mw = np.asarray(power_mw, dtype=np.float64)
    n_people, n_sectors = power_mw.shape
    ids = np.flatnonzero(active)
    eligible = ids[person_ok[ids]]
    groups = [eligible[serving[eligible] == b] for b in range(n_sectors)]
    candidate_counts = np.array([len(g) for g in groups], dtype=np.int64)
    is_active = candidate_counts > 0
    sinr = np.zeros(n_people, dtype=np.float64)
    rate = np.zeros(n_people, dtype=np.float64)
    interference = np.full(n_people, np.nan, dtype=np.float64)
    for b, group in enumerate(groups):
        if not len(group):
            continue
        interferers = np.flatnonzero(is_active & (np.arange(n_sectors) != b))
        interference[group] = power_mw[np.ix_(group, interferers)].sum(axis=1)
        sinr[group] = power_mw[group, b] / (noise_mw + interference[group])
        rate[group] = bandwidth_hz * np.log2(1.0 + sinr[group])
    allocation = np.zeros(n_people, dtype=np.float64)
    loads = np.zeros(n_sectors, dtype=np.float64)
    for b, group in enumerate(groups):
        if not len(group):
            continue
        order = np.lexsort((group, -sinr[group]))
        remaining = 1.0
        for n in group[order]:
            required = required_rate_bps / rate[n] if rate[n] > 0 else np.inf
            allocation[n] = min(required, remaining)
            remaining = max(0.0, remaining - allocation[n])
        loads[b] = 1.0 - remaining
    actual = allocation * rate
    satisfied = active & person_ok & (actual >= (1.0-RATE_TOL)*required_rate_bps)
    unlimited = active & person_ok & (rate >= (1.0-RATE_TOL)*required_rate_bps)
    failure_interference = active & person_ok & ~unlimited
    failure_resources = active & person_ok & unlimited & ~satisfied
    count = int(active.sum())
    assert loads.min(initial=0) >= 0 and loads.max(initial=0) <= 1 + 1e-12
    assert np.allclose(loads, [allocation[g].sum() for g in groups], rtol=0, atol=1e-12)
    assert np.all(loads[~is_active] == 0)
    assert np.all(np.isnan(interference[active & ~person_ok]))
    assert int((active & ~person_ok).sum() + satisfied.sum() + failure_interference.sum() + failure_resources.sum()) == count
    if count:
        assert 0 <= satisfied.sum() <= unlimited.sum() <= (active & person_ok).sum() <= count
    return ServiceResult(
        active_count=count, satisfied_count=int(satisfied.sum()),
        failure_coverage=int((active & ~person_ok).sum()),
        failure_interference=int(failure_interference.sum()), failure_resources=int(failure_resources.sum()),
        q_unlimited=float(unlimited.sum()/count) if count else None,
        user_satisfaction=float(satisfied.sum()/count) if count else None,
        loads=loads, candidate_counts=candidate_counts, is_active=is_active,
        actual_rate_bps=actual, sinr=sinr, interference_mw=interference,
        mean_interference_mw=float(interference[eligible].mean()) if len(eligible) else None,
        total_rate_bps=float(actual[active].sum()),
    )


def mean_ci95(values):
    values = np.asarray(values, dtype=np.float64)
    values = values[np.isfinite(values)]
    if not len(values):
        return None, 0, None
    mean = float(values.mean())
    if len(values) < 2:
        return mean, len(values), None
    from scipy.stats import t
    return mean, len(values), float(t.ppf(0.975, len(values)-1) * values.std(ddof=1) / np.sqrt(len(values)))


def scan_summary(values, target=0.95, m_values=None):
    values = np.asarray(values, dtype=np.float64)
    m_values = np.arange(1, len(values)+1) if m_values is None else np.asarray(m_values)
    assert len(m_values) == len(values)
    reached = np.flatnonzero(values >= target - 1e-12)
    finite = np.flatnonzero(np.isfinite(values))
    peak = float(np.max(values[finite]))
    return {"m95": int(m_values[reached[0]]) if len(reached) else None,
            "reached": bool(len(reached)), "peak": peak,
            "peak_m": int(m_values[finite[np.argmax(values[finite])]]),
            "scanned_m_min": int(m_values.min()), "scanned_m_max": int(m_values.max())}


def run_deployment(m, cfg, cache, snapshots=None):
    """Evaluate one M; return plain arrays ready for single-writer SQLite storage."""
    from .config import SimulationConfig
    if not isinstance(cfg, SimulationConfig):
        raise TypeError("cfg must be SimulationConfig")
    sites, integer_xy = deploy_sites(m)
    snapshots = np.arange(cfg.snapshot_count) if snapshots is None else np.asarray(snapshots, dtype=np.int64)
    residents = np.load(cache.residents_path, mmap_mode="r")
    activation = np.load(cache.activation_mask_path, mmap_mode="r")
    resident_shadow = np.load(cache.resident_shadow_path, mmap_mode="r")
    grid_shadow = np.load(cache.grid_shadow_path, mmap_mode="r")
    xy = grid_xy(cfg.grid_spacing_m / 1000.0)
    grid_median, grid_serving = median_probe_power_dbm(xy, sites, cfg)
    resident_median, resident_serving = median_probe_power_dbm(residents, sites, cfg)
    resident_median_all = (10*np.log10(1000*cfg.transmit_power_w) + cfg.transmit_gain_dbi + cfg.receive_gain_dbi
                           - hata_path_loss_db(np.sqrt(((residents[:, None, :]-sites[None, :, :])**2).sum(axis=2)),
                                               cfg.base_station_height_m, cfg.frequency_mhz, cfg.mobile_height_m))
    hits = np.zeros(len(xy), dtype=np.int64)
    binary_t0 = None
    rows, load_rows = [], []
    rate_samples = []
    location_ids = np.arange(len(xy))
    for t in snapshots:
        grid_probe = grid_median - np.asarray(grid_shadow[t, grid_serving, location_ids])
        grid_ok = coverage_mask(grid_probe, cfg.p_min_dbm)
        resident_shadow_t = np.asarray(resident_shadow[t, :m, :])
        resident_power_all = resident_median_all.T - resident_shadow_t
        person_ok = coverage_mask(resident_power_all[resident_serving, np.arange(len(residents))], cfg.p_min_dbm)
        service = simulate_service(activation[t], person_ok, resident_serving,
                                   10.0**(resident_power_all.T/10.0), cfg.noise_mw,
                                   cfg.required_rate_bps, cfg.bandwidth_hz)
        hits += grid_ok
        rate_samples.extend(service.actual_rate_bps[np.asarray(activation[t], dtype=bool)].tolist())
        if t == 0:
            binary_t0 = grid_ok.copy()
        rows.append({"m": m, "snapshot_id": int(t), "active_count": service.active_count,
                     "satisfied_count": service.satisfied_count,
                     "area_coverage": float(grid_ok.mean()), "population_coverage": float(person_ok.mean()),
                     "user_satisfaction": service.user_satisfaction,
                     "failure_coverage": service.failure_coverage,
                     "failure_interference": service.failure_interference,
                     "failure_resources": service.failure_resources,
                     "q_unlimited": service.q_unlimited, "total_rate_bps": service.total_rate_bps,
                     "mean_interference_mw": service.mean_interference_mw})
        for b in range(m):
            load_rows.append({"m": m, "snapshot_id": int(t), "sector_id": 3*b,
                              "candidate_count": int(service.candidate_counts[b]),
                              "is_active": int(service.is_active[b]), "load_fraction": float(service.loads[b])})
    probability = hits / len(snapshots)
    assert abs(probability.mean() - np.mean([r["area_coverage"] for r in rows])) < 1e-12
    return {"m": m, "sites": sites, "integer_xy": integer_xy, "snapshots": rows,
            "loads": load_rows, "probability": probability.reshape(round(10000/cfg.grid_spacing_m), -1),
            "binary_t0": binary_t0.reshape(round(10000/cfg.grid_spacing_m), -1),
            "actual_rate_bps_active": np.asarray(rate_samples, dtype=np.float64)}
