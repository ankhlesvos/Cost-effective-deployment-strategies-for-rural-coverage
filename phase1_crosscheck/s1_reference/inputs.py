"""PCG64 random contract v8 §13.4. Cached arrays are always read-only."""
import hashlib
import json
import os
import tempfile
from pathlib import Path
import numpy as np


def stream(seed, k):
    return np.random.Generator(
        np.random.PCG64(np.random.SeedSequence(seed, spawn_key=(0, k)))
    )


def residents(rng):
    h = np.sqrt(5.0)
    low = [[-5, -5], [-5, h], [-5, -h], [h, -h]]
    high = [[5, -h], [5, 5], [-h, h], [5, h]]
    weights = np.prod(np.subtract(high, low), axis=1) / 80
    xy = np.empty((1000, 2))
    xy[:800] = rng.uniform(-h, h, (800, 2))
    for i in range(800, 1000):
        j = rng.choice(4, p=weights)
        xy[i] = rng.uniform(low[j], high[j])
    return xy


def digest(path):
    with open(path, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def key(obj):
    return hashlib.sha256(
        json.dumps(obj, sort_keys=True, allow_nan=False).encode()
    ).hexdigest()


def write(path, obj):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, indent=2, ensure_ascii=False, allow_nan=False))
    os.replace(tmp, path)


def cache(root, seed, step, r=120):
    names = dict(
        xy="residents",
        u="activation_u",
        mask="activation_a005",
        shadow="shadow_residents",
        grid=f"shadow_grid_{step}m",
    )
    shapes = dict(
        xy=[1000, 2],
        u=[r, 1000],
        mask=[r, 1000],
        shadow=[r, 100, 1000],
        grid=[r, 100, (10000 // step) ** 2],
    )
    spec = dict(
        contract="v8-1",
        layout="80/20",
        seed=seed,
        shapes=shapes,
        slots=100,
        numpy=np.__version__,
        step_m=step,
        order="snapshot,site_slot,location_id (C)",
        dtype="float64 except mask bool",
        sigma_db=6,
        files=names,
        generator="Generator(PCG64(SeedSequence(seed, spawn_key=(0,k))))",
        streams=dict(population=0, activation=1, resident_shadow=2, grid_shadow=3),
    )
    root = Path(root) / "cache"
    root.mkdir(exist_ok=True, parents=True)
    folder = root / key(spec)
    if not folder.exists():
        with tempfile.TemporaryDirectory(dir=root) as temp:
            stage = Path(temp) / "data"
            stage.mkdir()
            u = stream(seed, 1).random(shapes["u"])
            for label, data in [
                ("xy", residents(stream(seed, 0))),
                ("u", u),
                ("mask", u < 0.05),
            ]:
                np.save(stage / names[label], data)
            for k, label in [(2, "shadow"), (3, "grid")]:
                rng = stream(seed, k)
                arr = np.lib.format.open_memmap(
                    stage / (names[label] + ".npy"),
                    mode="w+",
                    dtype=np.float64,
                    shape=tuple(shapes[label]),
                )
                for i in range(r):
                    arr[i] = rng.normal(0, 6, arr.shape[1:])
                arr.flush()
                del arr
            write(
                stage / "manifest.json",
                dict(
                    spec=spec, sha256={p.name: digest(p) for p in stage.glob("*.npy")}
                ),
            )
            stage.rename(folder)
    manifest = json.loads((folder / "manifest.json").read_text())
    result = dict(path=folder, manifest=manifest)
    for label, name in names.items():
        path = folder / (name + ".npy")
        if manifest["spec"] != spec or digest(path) != manifest["sha256"][path.name]:
            raise ValueError(f"Cache mismatch: {path}")
        arr = np.load(path, mmap_mode="r")
        if list(arr.shape) != shapes[label] or arr.dtype != np.dtype(
            bool if label == "mask" else float
        ):
            raise ValueError(path)
        result[label] = arr
    return result
