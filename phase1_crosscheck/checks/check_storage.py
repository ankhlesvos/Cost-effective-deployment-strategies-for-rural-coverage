import json
import sqlite3
import numpy as np
import pytest
from s1_reference.inputs import cache, stream
from s1_reference.baseline_cli import run, config
from s1_reference.radio import grid, nearest, sites, covered, power


def test_cache(tmp_path):
    seed = 20261213
    ref = np.random.SeedSequence(seed).spawn(1)[0].spawn(5)
    for k in range(4):
        np.testing.assert_array_equal(
            stream(seed, k).random(8),
            np.random.Generator(np.random.PCG64(ref[k])).random(8),
        )
    a = cache(tmp_path, seed, 100, 2)
    b = cache(tmp_path, seed, 100, 2)
    c = cache(tmp_path, seed, 50, 2)
    assert a["grid"].mode == "r" and a["grid"].dtype == np.float64
    np.testing.assert_array_equal(a["grid"], b["grid"])
    np.testing.assert_array_equal(a["shadow"], c["shadow"])
    np.testing.assert_array_equal(
        a["shadow"], stream(seed, 2).normal(0, 6, (2, 100, 1000))
    )
    np.testing.assert_array_equal(
        a["grid"], stream(seed, 3).normal(0, 6, (2, 100, 10000))
    )
    np.testing.assert_array_equal(a["mask"], stream(seed, 1).random((2, 1000)) < 0.05)
    s = sites(4)
    xy = grid(100)
    idx, d = nearest(xy, s)
    dist = np.linalg.norm(xy[None] - s[:, None], axis=2)
    full = power(dist, a["grid"][1, :4])
    np.testing.assert_array_equal(
        covered(full[idx, np.arange(len(xy))]),
        covered(power(d, a["grid"][1, idx, np.arange(len(xy))])),
    )
    with open(a["grid"].filename, "r+b") as f:
        f.seek(-1, 2)
        f.write(b"X" if f.read(1) == b"" else b"Y")
    with pytest.raises(ValueError):
        cache(tmp_path, seed, 100, 2)


def test_resume(tmp_path):
    cfg = config()
    dest = run(cfg, "smoke", tmp_path, resume=True)
    db = sqlite3.connect(dest / "results.sqlite")
    from s1_reference.baseline_cli import verify_export

    state = json.loads((dest / "manifest.json").read_text())
    verify_export(db, dest, state)
    with pytest.raises(ValueError, match="Incomplete"):
        verify_export(db, dest, state | {"deployments": [1]})
    with pytest.raises(ValueError, match="identity"):
        verify_export(db, dest, state | {"run_id": "unrelated"})
    db.execute("INSERT INTO loads VALUES ('other','foreign',1,0,0,0,0,0)")
    with pytest.raises(ValueError, match="Unexpected"):
        verify_export(db, dest, state)
    db.rollback()
    rows = db.execute("select * from snapshots order by m,snapshot_id").fetchall()
    assert len(rows) == 8
    assert db.execute("select count(*) from loads").fetchone()[0] == 170
    assert db.execute("select count(*) from sites").fetchone()[0] == 85
    assert not db.execute(
        "select * from loads where load_fraction>1 or load_fraction<0 or (candidate_count=0 and load_fraction!=0)"
    ).fetchall()
    assert not db.execute(
        "select * from snapshots where active_count!=satisfied_count+coverage_fail+interference_fail+resource_fail"
    ).fetchall()
    for m, avg in db.execute("select m,avg(area_coverage) from snapshots group by m"):
        assert np.load(dest / f"M{m:03}/prob.npy").mean() == pytest.approx(avg)
    db.execute("delete from loads where m=4")
    db.commit()
    with pytest.raises(ValueError, match="Corrupt M=4"):
        verify_export(db, dest, state)
    (dest / "M016/prob.npy").unlink()
    stamp = (dest / "M001/prob.npy").stat().st_mtime_ns
    assert run(cfg, "smoke", tmp_path, resume=True) == dest
    assert stamp == (dest / "M001/prob.npy").stat().st_mtime_ns
    assert (dest / "M016/prob.npy").exists()
    assert db.execute("select count(*) from loads").fetchone()[0] == 170
    assert (
        db.execute("select * from snapshots order by m,snapshot_id").fetchall() == rows
    )
    assert json.loads((dest / "manifest.json").read_text())["complete"]
    db.close()


def test_rebuild(tmp_path):
    a = cache(tmp_path / "a", 20261213, 100, 2)
    b = cache(tmp_path / "b", 20261213, 100, 2)
    assert a["manifest"] == b["manifest"]
    assert not a["mask"].flags.writeable
    assert a["xy"].dtype == np.float64


def test_contract(tmp_path):
    from s1_reference.baseline_cli import review_grid
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        type(config())(**(config().model_dump() | {"power_w": 120}))
    with pytest.raises(PermissionError):
        run(config(), "baseline", tmp_path)
    (tmp_path / "grid.json").write_text('{"grid_m":50}')
    assert review_grid(tmp_path)[0] == 50


def test_interrupted(tmp_path, monkeypatch):
    from s1_reference import baseline_cli as runner

    original = runner.simulate

    def interrupt(m, *args):
        if m == 4:
            raise RuntimeError("interrupted")
        return original(m, *args)

    monkeypatch.setattr(runner, "simulate", interrupt)
    with pytest.raises(RuntimeError, match="interrupted"):
        run(config(), "smoke", tmp_path)
    path = next(tmp_path.glob("smoke-*"))
    manifest = json.loads((path / "manifest.json").read_text())
    assert not manifest["complete"] and manifest["completed"] == [1]
    monkeypatch.setattr(runner, "simulate", original)
    assert run(config(), "smoke", tmp_path, resume=True) == path
    assert json.loads((path / "manifest.json").read_text())["complete"]


def test_synthetic_scan_summary():
    """Only SQL aggregation on fictional scalar rows, no radio simulation."""
    from s1_reference.storage import setup, finish
    from s1_reference.model import METRICS

    db = sqlite3.connect(":memory:")
    setup(db)
    for name in METRICS:
        db.executemany(
            "INSERT INTO summary(run_id,config_id,m,metric,raw_mean,ci_half) VALUES (?,?,?,?,?,?)",
            [
                ("r", "c", i, name, 0.95 if i == 12 else 0.9499, 0.02)
                for i in range(1, 101)
            ],
        )
    finish(db, ("r", "c"), True)
    result = db.execute("SELECT m95,nearby_ci FROM scan_summary").fetchall()
    assert len(result) == 3 and all(row[0] == 12 for row in result)
    assert json.loads(result[0][1])[0][-1] is True
    db.close()
