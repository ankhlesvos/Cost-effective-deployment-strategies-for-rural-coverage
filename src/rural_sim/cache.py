from __future__ import annotations

import hashlib
import json
import shutil
import uuid
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from .config import SimulationConfig

_CACHE_CONTRACT = "ai-onboarding-2026-12-14/seed-path-v1/arrays-v1"
_GENERATION_ORDER = ["population", "activation", "resident_shadow", "grid_shadow"]


@dataclass(frozen=True)
class Cache:
    cache_id: str
    path: Path
    residents_path: Path
    activation_u_path: Path
    activation_mask_path: Path
    resident_shadow_path: Path
    grid_shadow_path: Path
    manifest: dict


def _rng(cfg: SimulationConfig, stream: int, population: bool = False) -> np.random.Generator:
    seed = (cfg.layout_seed if cfg.layout_seed is not None else cfg.master_seed) if population else cfg.master_seed
    return np.random.Generator(
        np.random.PCG64(np.random.SeedSequence(seed, spawn_key=(0, stream)))
    )


def _residents(cfg: SimulationConfig) -> np.ndarray:
    rng = _rng(cfg, 0, population=True)
    if cfg.population_layout == "uniform":
        return (rng.random((cfg.population_count, 2)) - 0.5) * cfg.area_side_km

    half_side = cfg.area_side_km / 2
    half_central = np.sqrt(cfg.central_area_km2) / 2
    band = half_side - half_central
    rectangles = [
        (-half_side, half_side, -half_side, -half_central),
        (-half_side, half_side, half_central, half_side),
        (-half_side, -half_central, -half_central, half_central),
        (half_central, half_side, -half_central, half_central),
    ]
    # Order is normative: bottom, top, left, right.
    probabilities = np.array(
        [2 * half_side * band, 2 * half_side * band, band * 2 * half_central,
         band * 2 * half_central]
    )
    probabilities /= probabilities.sum()
    n_central = round(cfg.population_count * cfg.central_population_fraction)
    xy = np.empty((cfg.population_count, 2), dtype=np.float64)
    for i in range(cfg.population_count):
        if i < n_central:
            x_lo, x_hi, y_lo, y_hi = (
                -half_central, half_central, -half_central, half_central
            )
        else:
            x_lo, x_hi, y_lo, y_hi = rectangles[rng.choice(4, p=probabilities)]
        xy[i] = (rng.uniform(x_lo, x_hi), rng.uniform(y_lo, y_hi))
    return xy


def _save_shadow(path: Path, cfg: SimulationConfig, stream: int, locations: int) -> None:
    rng = _rng(cfg, stream)
    output = np.lib.format.open_memmap(
        path, mode="w+", dtype=np.float64,
        shape=(cfg.snapshot_count, cfg.max_sites, locations),
    )
    for snapshot in range(cfg.snapshot_count):
        output[snapshot] = rng.normal(
            0.0, cfg.shadow_std_db, size=(cfg.max_sites, locations)
        )
    output.flush()
    del output


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _array_record(path: Path) -> dict:
    array = np.load(path, mmap_mode="r")
    return {
        "path": path.name,
        "shape": list(array.shape),
        "dtype": array.dtype.str,
        "order": "C",
        "sha256": _sha256(path),
    }


def _paths(path: Path, cfg: SimulationConfig) -> dict[str, Path]:
    alpha = f"{cfg.activation_probability * 100:03.0f}"
    return {
        "residents_path": path / "residents.npy",
        "activation_u_path": path / "activation_u.npy",
        "activation_mask_path": path / f"activation_a{alpha}.npy",
        "resident_shadow_path": path / "shadow_residents.npy",
        "grid_shadow_path": path / f"shadow_grid_{cfg.grid_spacing_m:g}m.npy",
    }


def _cache_contract(cfg: SimulationConfig) -> dict:
    return {
        "cache_contract": _CACHE_CONTRACT,
        "master_seed": cfg.master_seed,
        "population": {
            "layout": cfg.population_layout,
            "layout_id": f"{cfg.population_layout}:{cfg.layout_seed if cfg.layout_seed is not None else cfg.master_seed}",
            "count": cfg.population_count,
            "area_side_km": cfg.area_side_km,
            "central_area_km2": cfg.central_area_km2,
            "central_population_fraction": cfg.central_population_fraction,
            "layout_seed": cfg.layout_seed if cfg.layout_seed is not None else cfg.master_seed,
        },
        "shapes": {
            "residents": [cfg.population_count, 2],
            "activation_u": [cfg.snapshot_count, cfg.population_count],
            "resident_shadow": [cfg.snapshot_count, cfg.max_sites, cfg.population_count],
            "grid_shadow": [
                cfg.snapshot_count, cfg.max_sites,
                round(cfg.area_side_km * 1000 / cfg.grid_spacing_m) ** 2,
            ],
        },
        "shadow_std_db": cfg.shadow_std_db,
        "grid_spacing_m": cfg.grid_spacing_m,
        "dependencies": {"numpy": np.__version__},
    }


def _build(cfg: SimulationConfig, path: Path, paths: dict[str, Path]) -> dict:
    files = {}
    writes = {
        "residents": lambda: np.save(paths["residents_path"], _residents(cfg), allow_pickle=False),
        "activation_u": lambda: np.save(
            paths["activation_u_path"],
            _rng(cfg, 1).random((cfg.snapshot_count, cfg.population_count)),
            allow_pickle=False,
        ),
        "resident_shadow": lambda: _save_shadow(
            paths["resident_shadow_path"], cfg, 2, cfg.population_count
        ),
        "grid_shadow": lambda: _save_shadow(
            paths["grid_shadow_path"], cfg, 3,
            round(cfg.area_side_km * 1000 / cfg.grid_spacing_m) ** 2,
        ),
    }
    for name in _GENERATION_ORDER:
        key = {"population": "residents", "activation": "activation_u"}.get(name, name)
        writes[key]()
        files[key] = _array_record(paths[f"{key}_path"])

    np.save(
        paths["activation_mask_path"],
        np.load(paths["activation_u_path"], mmap_mode="r") < cfg.activation_probability,
        allow_pickle=False,
    )
    files["activation_mask"] = {
        **_array_record(paths["activation_mask_path"]),
        "predicate": "activation_u < activation_probability",
        "activation_probability": cfg.activation_probability,
    }
    seeds = {
        name: {
            "entropy": cfg.layout_seed if (name == "population" and cfg.layout_seed is not None) else cfg.master_seed,
            "seed_sequence": "SeedSequence(entropy, spawn_key=(0, k))",
            "spawn_key": [0, k],
            "bit_generator": "PCG64",
            "generator": "numpy.random.Generator",
        }
        for k, name in enumerate(_GENERATION_ORDER)
    }
    return {
        "cache_contract": _cache_contract(cfg),
        "master_seed": cfg.master_seed,
        "layout_seed": cfg.layout_seed if cfg.layout_seed is not None else cfg.master_seed,
        "seeds": seeds,
        "generation_order": _GENERATION_ORDER,
        "array_generation": "snapshot ascending; one (max_sites, N) C-order block per snapshot",
        "population_generation": "resident ID ascending; 0 to n_central-1 central, remainder outer; bottom, top, left, right outer rectangles by area",
        "grid_location_id": "j * n + i; i along x and j along y; C-order",
        "dependencies": {"numpy": np.__version__},
        "files": files,
    }


def ensure_cache(cfg: SimulationConfig, root: Path = Path("artifacts/cache")) -> Cache:
    contract = _cache_contract(cfg)
    digest = hashlib.sha256(
        json.dumps(contract, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    cache_id = digest[:16]
    path = root / cache_id
    paths = _paths(path, cfg)
    manifest_path = path / "manifest.json"
    complete = manifest_path.exists() and all(
        p.is_file() for name, p in paths.items() if name != "activation_mask_path"
    )
    if not complete:
        # Single-writer contract: stage a whole directory before publishing it.
        temporary = root / f".{cache_id}.{uuid.uuid4().hex}.tmp"
        root.mkdir(parents=True, exist_ok=True)
        try:
            temporary.mkdir()
            temporary_paths = _paths(temporary, cfg)
            manifest = _build(cfg, temporary, temporary_paths)
            (temporary / "manifest.json").write_text(
                json.dumps(manifest, indent=2, allow_nan=False) + "\n", encoding="utf-8"
            )
            if path.exists():
                shutil.rmtree(path)
            temporary.replace(path)
        finally:
            if temporary.exists():
                shutil.rmtree(temporary)
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest["cache_contract"] != contract:
        raise RuntimeError("Cache manifest does not match the required random-input contract")
    if not paths["activation_mask_path"].exists():
        np.save(paths["activation_mask_path"],
                np.load(paths["activation_u_path"], mmap_mode="r") < cfg.activation_probability,
                allow_pickle=False)
        manifest["files"]["activation_mask"] = {
            **_array_record(paths["activation_mask_path"]),
            "predicate": "activation_u < activation_probability",
            "activation_probability": cfg.activation_probability,
        }
        manifest_path.write_text(json.dumps(manifest, indent=2, allow_nan=False)+"\n", encoding="utf-8")
    for name, file_path in paths.items():
        if _sha256(file_path) != manifest["files"][name.removesuffix("_path")]["sha256"]:
            raise RuntimeError(f"Cache checksum mismatch: {file_path}; do not reuse it")
    return Cache(
        cache_id=cache_id,
        path=path,
        **paths,
        manifest=manifest,
    )
