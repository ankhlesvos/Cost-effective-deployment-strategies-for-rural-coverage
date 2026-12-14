"""Regression cases for the independent review. No formal radio scan."""
import sqlite3
import subprocess

import numpy as np
import pytest

from s1_reference import baseline_cli as runner, storage, plot
from s1_reference.model import METRICS, simulate


def test_gate_stops_before_cache(monkeypatch, tmp_path):
    def fail_tests(cmd, **kwargs):
        assert cmd[1:3] == ["-m", "pytest"] and kwargs["check"]
        raise subprocess.CalledProcessError(1, cmd)

    monkeypatch.setattr(runner.subprocess, "run", fail_tests)
    monkeypatch.setattr(runner, "cache", lambda *args: pytest.fail("cache accessed"))
    with pytest.raises(subprocess.CalledProcessError):
        runner.run(runner.config(), "baseline", tmp_path, approved=True)
    assert not list(tmp_path.iterdir())


def test_gate_stops_on_smoke_failure(monkeypatch, tmp_path):
    monkeypatch.setattr(runner.subprocess, "run", lambda *a, **k: None)

    def stop(cfg, mode, root, resume):
        assert mode == "smoke" and resume and root == tmp_path
        raise RuntimeError("smoke failed")

    api = runner.run
    monkeypatch.setattr(runner, "run", stop)
    monkeypatch.setattr(runner, "cache", lambda *args: pytest.fail("cache accessed"))
    with pytest.raises(RuntimeError, match="smoke failed"):
        api(runner.config(), "baseline", tmp_path, approved=True)


def test_checkpoint_scope_and_flags(tmp_path):
    db = sqlite3.connect(":memory:")
    storage.setup(db)
    data = dict(
        xy=np.zeros((1, 2)),
        grid=np.zeros((2, 1, 10000)),
        shadow=np.zeros((2, 1, 1)),
        mask=np.ones((2, 1), bool),
    )
    tables, *_ = simulate(1, 2, 100, data)
    metrics = {row[0]: row for row in tables["summary"]}
    assert metrics["population_minus_area"][5:7] == (None, None)
    assert metrics["user_satisfaction"][5:7] == (1, 1)
    assert metrics["area_coverage"][6] is None
    for cid in ("one", "two", "one"):
        folder = tmp_path / cid
        folder.mkdir(exist_ok=True)
        for f in storage.FILES:
            (folder / f).write_text(cid)
        storage.store(db, folder, ("run", cid), 1, tables, 2)
    for cid in ("one", "two"):
        assert storage.valid(db, tmp_path / cid, 1, ("run", cid))
        assert not storage.valid(db, tmp_path / cid, 1, ("foreign", cid))
    assert db.execute("SELECT COUNT(*) FROM loads").fetchone()[0] == 4
    db.close()


def test_summary_integrity():
    db = sqlite3.connect(":memory:")
    storage.setup(db)
    for cid in ("one", "two"):
        db.executemany(
            "INSERT INTO summary(run_id,config_id,m,metric,raw_mean,ci_half) VALUES (?,?,?,?,?,?)",
            [
                ("r", cid, i, name, 0.95 if i == 3 else 0.5, 0.01)
                for i in range(1, 101)
                for name in METRICS
            ],
        )
        storage.finish(db, ("r", cid), True)
    assert db.execute("SELECT COUNT(*) FROM scan_summary").fetchone()[0] == 6
    storage.verify_summary(db, ("r", "one"), True)
    db.execute("UPDATE scan_summary SET m95=7 WHERE config_id='one'")
    with pytest.raises(ValueError, match="scan_summary"):
        storage.verify_summary(db, ("r", "one"), True)
    storage.verify_summary(db, ("r", "two"), True)
    db.close()


@pytest.mark.parametrize("values", [[], [0] * 12, list(range(40001))])
def test_histogram_chunks(values):
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE rates(rate_bps REAL)")
    db.executemany("INSERT INTO rates VALUES (?)", [(v,) for v in values])
    counts, edges = plot.histogram(db, "rates", "rate_bps", 1e6)
    expected, bins = np.histogram(np.array(values) / 1e6, bins=30)
    np.testing.assert_array_equal(counts, expected)
    np.testing.assert_allclose(edges, bins)
    db.close()


@pytest.mark.parametrize("value", [False, None, "false", "true", 1])
def test_approval_requires_true_boolean(value, monkeypatch, tmp_path):
    def forbidden(*args, **kwargs):
        pytest.fail("unapproved request reached test execution")

    monkeypatch.setattr(runner.subprocess, "run", forbidden)
    with pytest.raises(PermissionError):
        runner.run(runner.config(), "baseline", tmp_path, approved=value)
    assert not list(tmp_path.iterdir())


def test_cli_rejects_abbreviated_approval(monkeypatch):
    monkeypatch.setattr("sys.argv", ["s1_reference.baseline_cli", "run", "--app"])
    monkeypatch.setattr(runner, "run", lambda *a, **k: pytest.fail("unexpected run"))
    with pytest.raises(SystemExit) as exc:
        runner.main()
    assert exc.value.code == 2
