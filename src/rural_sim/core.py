"""Shared rural coverage simulation for one-sector and three-sector schemes."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
from pathlib import Path
import numpy as np
from scipy.special import ndtr

DB_TOL = 1e-9
RATE_TOL = 1e-9
DIST2_TOL_KM2 = 1e-12


def hata_path_loss_db(distance_km, height_m=30.0, frequency_mhz=800.0, mobile_height_m=1.5, propagation="karlsson"):
    d = np.asarray(distance_km, dtype=np.float64)
    a_hm = (1.1 * np.log10(frequency_mhz) - 0.7) * mobile_height_m - (1.56 * np.log10(frequency_mhz) - 0.8)
    c_m = 40.94 + 4.78 * np.log10(frequency_mhz / 28.0) ** 2 - 18.33 * np.log10(frequency_mhz)
    if propagation == "classic":
        c_m = 40.94 + 4.78 * np.log10(frequency_mhz) ** 2 - 18.33 * np.log10(frequency_mhz)
    elif propagation != "karlsson":
        raise ValueError(f"Unknown propagation correction: {propagation}")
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


def sector_gain_dbi(theta_deg, peak=15.0, beamwidth=65.0, max_atten=25.0):
    """Vectorised fixed-sector pattern from specification section 4.1."""
    theta = np.asarray(theta_deg, dtype=np.float64)
    folded = (theta + 180.0) % 360.0 - 180.0
    return peak - np.minimum(12.0 * (folded / beamwidth) ** 2, max_atten)


def sector_azimuths_deg(xy, sites_xy, azimuths_deg=(0.0, 120.0, 240.0)):
    """Terminal-minus-sector-centre angles, with coincident terminals at zero."""
    delta = np.asarray(xy, dtype=np.float64)[:, None, :] - np.asarray(sites_xy, dtype=np.float64)[None, :, :]
    bearing = np.degrees(np.arctan2(delta[..., 1], delta[..., 0]))
    bearing = np.where(np.all(delta == 0.0, axis=2), 0.0, bearing)
    return (bearing[..., None] - np.asarray(azimuths_deg, dtype=np.float64) + 180.0) % 360.0 - 180.0


def link_power_dbm_all(xy, sites_xy, cfg, shadow):
    """Return shadowed powers in dBm with shape (positions, sites, local sectors).

    ``shadow`` is indexed as ``(site_slot, position)``; its value is shared by
    all local sectors at a site.  For multiple snapshots, pass one ``(t, site,
    position)`` slice at a time.  S1/S2 are omnidirectional; S3 uses the fixed
    sector pattern and its configured azimuths.
    """
    xy = np.asarray(xy, dtype=np.float64)
    sites_xy = np.asarray(sites_xy, dtype=np.float64)
    shadow = np.asarray(shadow, dtype=np.float64)
    if shadow.shape != (len(sites_xy), len(xy)):
        raise ValueError("shadow must have shape (n_sites, n_positions)")
    distances = np.sqrt(((xy[:, None, :] - sites_xy[None, :, :]) ** 2).sum(axis=2))
    path_loss = hata_path_loss_db(
        distances, cfg.base_station_height_m, cfg.frequency_mhz, cfg.mobile_height_m, cfg.propagation
    )
    if cfg.scheme == "S3":
        gain = sector_gain_dbi(
            sector_azimuths_deg(xy, sites_xy, cfg.sector_azimuths_deg),
            cfg.sector_peak_gain_dbi, cfg.sector_beamwidth_deg,
            cfg.sector_max_attenuation_db,
        )
    else:
        gain = np.full((len(xy), len(sites_xy), 1), cfg.transmit_gain_dbi)
    return (10 * np.log10(1000 * cfg.transmit_power_w) + gain + cfg.receive_gain_dbi
            - path_loss[..., None] - shadow.T[..., None])


def median_link_power_dbm_all(xy, sites_xy, cfg):
    """Shadowless counterpart of :func:`link_power_dbm_all` for association."""
    return link_power_dbm_all(xy, sites_xy, cfg, np.zeros((len(sites_xy), len(xy))))


def serving_sector_ids(median_power_dbm, serving_sites=None):
    """Global sector IDs, with lowest-ID tie breaking at ``DB_TOL``.

    ``serving_sites`` restricts the choice to those sites (nearest
    association); without it, the maximum over every site and local sector is
    used. For strongest association the caller supplies the instantaneous
    rated probe power including the site's shared shadow draw.
    """
    median_power_dbm = np.asarray(median_power_dbm, dtype=np.float64)
    n_positions, n_sites, n_local = median_power_dbm.shape
    if serving_sites is None:
        flat = median_power_dbm.reshape(n_positions, n_sites * n_local)
        best = flat.max(axis=1)
        compact = np.argmax(flat >= best[:, None] - DB_TOL, axis=1)
        return 3 * (compact // n_local) + compact % n_local
    serving_sites = np.asarray(serving_sites, dtype=np.int64)
    local = median_power_dbm[np.arange(n_positions), serving_sites]
    best = local.max(axis=1)
    local_id = np.argmax(local >= best[:, None] - DB_TOL, axis=1)
    return 3 * serving_sites + local_id


def _sector_meta(m, cfg):
    azimuths = cfg.sector_azimuths_deg if cfg.scheme == "S3" else (0.0,)
    peak = cfg.sector_peak_gain_dbi if cfg.scheme == "S3" else cfg.transmit_gain_dbi
    return [{"sector_id": int(3 * slot + local_id),
             "site_slot": int(slot), "local_id": int(local_id),
             "azimuth_deg": float(azimuths[local_id]),
             "p_max_w": float(cfg.transmit_power_w), "gain_peak_dbi": float(peak),
             "bandwidth_hz": float(cfg.bandwidth_hz)}
            for slot in range(m) for local_id in range(cfg.sectors_per_site)]


def site_power_w(sector_loads, cfg):
    """One site's average RF output: sum of rated sector power times its load."""
    loads = np.asarray(sector_loads, dtype=np.float64)
    if loads.shape != (cfg.sectors_per_site,):
        raise ValueError(f"expected {cfg.sectors_per_site} sector loads for {cfg.scheme}")
    return float(cfg.transmit_power_w * loads.sum())


def site_electric_power_w(sector_loads, cfg):
    """One site's electric power under P0=130 W and zeta=4.7 per sector."""
    loads = np.asarray(sector_loads, dtype=np.float64)
    if loads.shape != (cfg.sectors_per_site,):
        raise ValueError(f"expected {cfg.sectors_per_site} sector loads for {cfg.scheme}")
    return float((130.0 + 4.7 * cfg.transmit_power_w * loads).sum())


def median_probe_power_dbm(xy, sites_xy, cfg):
    serving, distances2 = nearest_sites(xy, sites_xy)
    distance = np.sqrt(distances2[np.arange(len(xy)), serving])
    return (10*np.log10(1000*cfg.transmit_power_w) + cfg.transmit_gain_dbi + cfg.receive_gain_dbi
            - hata_path_loss_db(distance, cfg.base_station_height_m, cfg.frequency_mhz, cfg.mobile_height_m, cfg.propagation)), serving


def theoretical_area_coverage(sites_xy, cfg, grid_km):
    """Expected area coverage from the median probe power and one shadow draw per site.

    Nearest association uses the median power of the *selected* serving sector
    (nearest site, then strongest local sector by median gain) and the
    single-site shadow probability ``Phi((P_med - P_min) / sigma)``.

    Strongest association first takes, per site, the largest local-sector median
    power, then combines sites as independent shadow draws:
    ``q = 1 - prod_sites (1 - q_site)``.  Sectors of one site share one shadow
    sample, so they are never treated as independent draws.

    ``sigma = 0`` makes both rules binary (a site either always exceeds the
    threshold or never does), matching the equivalent 0/1 shadow probability.
    """
    xy = grid_xy(grid_km)
    if cfg.association_rule == "nearest" and cfg.scheme == "S1":
        # Keep the original S1 floating-point path and reference values intact.
        median_dbm, _ = median_probe_power_dbm(xy, sites_xy, cfg)
    else:
        median_all = median_link_power_dbm_all(xy, sites_xy, cfg)
        if cfg.association_rule == "nearest":
            nearest, _ = nearest_sites(xy, sites_xy)
            serving = serving_sector_ids(median_all, nearest)
            local_id = serving % 3
            median_dbm = median_all[np.arange(len(xy)), nearest, local_id]
        else:
            site_median_dbm = median_all.max(axis=2)
            if cfg.shadow_std_db == 0:
                return float(coverage_mask(site_median_dbm, cfg.p_min_dbm).any(axis=1).mean())
            q_sites = ndtr((site_median_dbm - cfg.p_min_dbm) / cfg.shadow_std_db)
            return float((1.0 - np.prod(1.0 - q_sites, axis=1)).mean())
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


def simulate_service(active, person_ok, serving, power_mw, noise_mw, required_rate_bps=30e6,
                     bandwidth_hz=20e6, interference_mode="active_only", sector_ids=None):
    """One SINR calculation per grouped user, then SINR-descending allocation.

    ``power_mw`` has shape ``(n_people, n_global_sectors)`` and ``serving``
    contains global IDs ``3 * site_slot + local_id``.  When those IDs are
    gapped (S1/S2), pass the matrix columns' IDs as ``sector_ids``; by default
    they are ``0..n_sectors-1``, which preserves the original S1 call form.
    Interference uses a fixed set determined before allocation: no non-serving sectors for
    ``noise_only``, candidate-nonempty sectors for ``active_only``, and every
    non-serving sector for ``full_load``.  The last mode changes interference
    only: activity flags and allocated-fraction loads still reflect real demand.
    """
    if interference_mode not in {"noise_only", "active_only", "full_load"}:
        raise ValueError(f"unknown interference_mode: {interference_mode}")
    active = np.asarray(active, dtype=bool)
    person_ok = np.asarray(person_ok, dtype=bool)
    serving = np.asarray(serving, dtype=np.int64)
    power_mw = np.asarray(power_mw, dtype=np.float64)
    n_people, n_sectors = power_mw.shape
    if sector_ids is not None:
        sector_ids = np.asarray(sector_ids, dtype=np.int64)
        if sector_ids.shape != (n_sectors,) or np.any(sector_ids[1:] <= sector_ids[:-1]):
            raise ValueError("sector_ids must be sorted, unique, and match power_mw columns")
        compact_serving = np.searchsorted(sector_ids, serving)
        if (np.any(compact_serving >= n_sectors)
                or np.any(sector_ids[np.minimum(compact_serving, n_sectors - 1)] != serving)):
            raise ValueError("serving contains an ID absent from sector_ids")
        serving = compact_serving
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
        if interference_mode == "noise_only":
            interference[group] = 0.0
        else:
            active_mask = is_active if interference_mode == "active_only" else np.ones(n_sectors, dtype=bool)
            interferers = np.flatnonzero(active_mask & (np.arange(n_sectors) != b))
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
    peak = float(np.max(values[finite])) if finite.size else None
    return {"m95": int(m_values[reached[0]]) if len(reached) else None,
            "reached": bool(len(reached)), "peak": peak,
            "peak_m": int(m_values[finite[np.argmax(values[finite])]]) if finite.size else None,
            "scanned_m_min": int(m_values.min()), "scanned_m_max": int(m_values.max())}


def coverage_digest(mask):
    """Fingerprint ordered booleans including the unpadded length."""
    return hashlib.sha256(len(mask).to_bytes(8, "big") + np.packbits(mask).tobytes()).hexdigest()


def _frame_audit(m, t, grid_ok, person_ok, service):
    grouped = np.flatnonzero(np.isfinite(service.interference_mw))
    return {"m": int(m), "snapshot_id": int(t),
            "grouped_ids": grouped.tolist(),
            "interference_mw": service.interference_mw[grouped].tolist(),
            "sinr_linear": service.sinr[grouped].tolist(),
            "area_digest": coverage_digest(grid_ok),
            "population_digest": coverage_digest(person_ok)}


def run_deployment(m, cfg, cache, snapshots=None, sites_xy=None):
    """Evaluate one M; return plain arrays ready for single-writer SQLite storage.

    ``sites_xy`` is the explicit-site internal entry point used by Lloyd.  The
    ordinary Grid call keeps its original positional signature and arithmetic.
    """
    from .config import SimulationConfig
    if not isinstance(cfg, SimulationConfig):
        raise TypeError("cfg must be SimulationConfig")
    if cfg.placement == "Lloyd" and sites_xy is None:
        from .lloyd import plan_lloyd_trials
        trials = plan_lloyd_trials(m, np.load(cache.residents_path, mmap_mode="r"), cfg.master_seed)
        chosen = next(trial for trial in trials if trial["chosen"])
        result = run_deployment(m, cfg, cache, snapshots, chosen["final_xy"])
        result["lloyd_trials"] = trials
        return result
    if (cfg.scheme != "S1" or cfg.association_rule != "nearest"
            or cfg.interference_mode != "active_only"):
        return _run_deployment_sectors(m, cfg, cache, snapshots, sites_xy)
    if sites_xy is None:
        sites, integer_xy = deploy_sites(m)
    else:
        sites = np.asarray(sites_xy, dtype=np.float64)
        if not isinstance(m, (int, np.integer)) or not 1 <= m <= 100 or sites.shape != (m, 2):
            raise ValueError("sites_xy must have shape (m, 2) for integer m in 1..100")
        if not np.isfinite(sites).all():
            raise ValueError("sites_xy must contain only finite coordinates")
        integer_xy = None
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
                                               cfg.base_station_height_m, cfg.frequency_mhz, cfg.mobile_height_m, cfg.propagation))
    hits = np.zeros(len(xy), dtype=np.int64)
    binary_t0 = None
    rows, load_rows = [], []
    rate_samples = []
    audit = []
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
        audit.append(_frame_audit(m, t, grid_ok, person_ok, service))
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
            "actual_rate_bps_active": np.asarray(rate_samples, dtype=np.float64),
            "sector_meta": _sector_meta(m, cfg), "coverage_audit": audit}


def strongest_probe(median, shadow, chunk=2048):
    """Select the winning probe in each position block using global sector IDs."""
    probe = np.empty(len(median))
    for start in range(0, len(median), chunk):
        block = slice(start, start + chunk)
        power = median[block] - shadow[:, block].T[..., None]
        winner = serving_sector_ids(power)
        probe[block] = power[np.arange(len(power)), winner // 3, winner % 3]
    return probe


def _run_deployment_sectors(m, cfg, cache, snapshots, sites_xy=None):
    """Generic S2/S3 and association/interference-comparison deployment path."""
    if sites_xy is None:
        sites, integer_xy = deploy_sites(m)
    else:
        sites = np.asarray(sites_xy, dtype=np.float64)
        if not isinstance(m, (int, np.integer)) or not 1 <= m <= 100 or sites.shape != (m, 2):
            raise ValueError("sites_xy must have shape (m, 2) for integer m in 1..100")
        if not np.isfinite(sites).all():
            raise ValueError("sites_xy must contain only finite coordinates")
        integer_xy = None
    snapshots = np.arange(cfg.snapshot_count) if snapshots is None else np.asarray(snapshots, dtype=np.int64)
    residents = np.load(cache.residents_path, mmap_mode="r")
    activation = np.load(cache.activation_mask_path, mmap_mode="r")
    resident_shadow = np.load(cache.resident_shadow_path, mmap_mode="r")
    grid_shadow = np.load(cache.grid_shadow_path, mmap_mode="r")
    xy = grid_xy(cfg.grid_spacing_m / 1000.0)

    grid_median_all = median_link_power_dbm_all(xy, sites, cfg)
    resident_median_all = median_link_power_dbm_all(residents, sites, cfg)
    if cfg.association_rule == "nearest":
        grid_sites, _ = nearest_sites(xy, sites)
        resident_sites, _ = nearest_sites(residents, sites)
        grid_serving = serving_sector_ids(grid_median_all, grid_sites)
        resident_serving = serving_sector_ids(resident_median_all, resident_sites)
        grid_median = grid_median_all[np.arange(len(xy)), grid_sites, grid_serving % 3]
    resident_median_all = resident_median_all.reshape(len(residents), -1)
    sector_ids = np.array([meta["sector_id"] for meta in _sector_meta(m, cfg)], dtype=np.int64)
    hits = np.zeros(len(xy), dtype=np.int64)
    binary_t0 = None
    rows, load_rows = [], []
    rate_samples = []
    audit = []
    location_ids = np.arange(len(xy))
    resident_ids = np.arange(len(residents))
    for t in snapshots:
        if cfg.association_rule == "nearest":
            grid_probe = grid_median - np.asarray(grid_shadow[t, grid_sites, location_ids])
        else:
            grid_probe = strongest_probe(grid_median_all, grid_shadow[t, :m])
        grid_ok = coverage_mask(grid_probe, cfg.p_min_dbm)
        resident_power_all = (resident_median_all
                              - np.repeat(np.asarray(resident_shadow[t, :m, :]).T,
                                          cfg.sectors_per_site, axis=1))
        if cfg.association_rule == "strongest":
            resident_serving = serving_sector_ids(resident_power_all.reshape(len(residents), m, -1))
        compact_resident_serving = (resident_serving // 3) * cfg.sectors_per_site + resident_serving % 3
        person_ok = coverage_mask(
            resident_power_all[resident_ids, compact_resident_serving], cfg.p_min_dbm
        )
        service = simulate_service(
            activation[t], person_ok, resident_serving,
            10.0 ** (resident_power_all / 10.0), cfg.noise_mw,
            cfg.required_rate_bps, cfg.bandwidth_hz, cfg.interference_mode, sector_ids,
        )
        hits += grid_ok
        audit.append(_frame_audit(m, t, grid_ok, person_ok, service))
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
        for b, sector_id in enumerate(sector_ids):
            load_rows.append({"m": m, "snapshot_id": int(t), "sector_id": int(sector_id),
                              "candidate_count": int(service.candidate_counts[b]),
                              "is_active": int(service.is_active[b]),
                              "load_fraction": float(service.loads[b])})
    probability = hits / len(snapshots)
    assert abs(probability.mean() - np.mean([r["area_coverage"] for r in rows])) < 1e-12
    return {"m": m, "sites": sites, "integer_xy": integer_xy, "snapshots": rows,
            "loads": load_rows, "probability": probability.reshape(round(10000/cfg.grid_spacing_m), -1),
            "binary_t0": binary_t0.reshape(round(10000/cfg.grid_spacing_m), -1),
            "actual_rate_bps_active": np.asarray(rate_samples, dtype=np.float64),
            "sector_meta": _sector_meta(m, cfg), "coverage_audit": audit}
