"""Small independent failure probes. Never touch the published databases."""
import json
import sqlite3

import pandas as pd
import pytest

from rural_sim import runner
from rural_sim.cache import ensure_cache
from rural_sim.config import SimulationConfig


@pytest.fixture
def tiny(tmp_path):
    cfg = SimulationConfig(snapshot_count=3, grid_spacing_m=1000, max_sites=1)
    cache = ensure_cache(cfg, tmp_path / "cache")
    path = runner.execute_run(cfg, cache, tmp_path / "run", [1], [0, 1])
    return cfg, cache, path


def test_frame_identity(tiny):
    cfg, cache, path = tiny
    before = (path / "run_manifest.json").read_bytes()
    for ids in ([0, 2], [1, 0], [0, 0], [0, 3]):
        with pytest.raises((RuntimeError, ValueError)):
            runner.execute_run(cfg, cache, path, [1], ids, resume=True)
        assert before == (path / "run_manifest.json").read_bytes()
    assert runner.default_run_dir("dev", cfg, cache, [1], [0, 1]) != runner.default_run_dir(
        "dev", cfg, cache, [1], [0, 2])


def test_environment_drift(tiny, monkeypatch):
    cfg, cache, path = tiny
    before = (path / "run_manifest.json").read_bytes()
    version = runner.importlib.metadata.version
    monkeypatch.setattr(runner.importlib.metadata, "version",
                        lambda name: "changed" if name == "scipy" else version(name))
    with pytest.raises(RuntimeError):
        runner.execute_run(cfg, cache, path, [1], [0, 1], resume=True)
    assert before == (path / "run_manifest.json").read_bytes()


def test_threshold_integrity(tiny):
    _, _, path = tiny
    with sqlite3.connect(path / "results.sqlite") as db:
        for sql in ["UPDATE scan_summary SET m95=999", "DELETE FROM scan_summary",
                    "UPDATE scan_summary SET first_threshold_neighbourhood='[99]'",
                    "UPDATE scan_summary SET peak_m=999"]:
            db.execute(sql)
            db.commit()
            with pytest.raises(RuntimeError, match="scan_summary"):
                runner.verify_run(path)
            runner.execute_run(*tiny, [1], [0, 1], resume=True)


def test_empty_scan(tmp_path):
    cfg = SimulationConfig(activation_probability=1e-14, snapshot_count=2,
                           grid_spacing_m=1000, max_sites=1)
    path = runner.execute_run(cfg, ensure_cache(cfg, tmp_path/"cache"), tmp_path/"empty", [1])
    runner.verify_run(path)
    runner.report(path)
    with sqlite3.connect(path/"results.sqlite") as db:
        assert db.execute("SELECT peak,peak_m,m95 FROM scan_summary WHERE metric='user_satisfaction'").fetchone() == (None,)*3
        assert db.execute("SELECT satisfaction_n,area_n,mean_load FROM summary").fetchone() == (0,2,0)


def test_swapped_points():
    def frame(bits):
        return pd.DataFrame([dict(m=1, snapshot_id=0, area_coverage=.5,
                                  population_coverage=.5, area_digest=bits, population_digest=bits)])
    left, right = frame("10"), frame("01")
    result = runner.coverage_invariance_rows("swap", left, right)
    assert not result["area_identical"] and not result["population_identical"]
    for bad in (right.iloc[:0], pd.concat([right, right]), right.drop(columns="area_digest")):
        with pytest.raises(ValueError):
            runner.coverage_invariance_rows("bad", left, bad)


def test_release_bytes():
    import hashlib
    from pathlib import Path
    root = Path(__file__).resolve().parents[1] / "results/stage3/placement"
    for row in pd.read_csv(root/"file_manifest.csv").itertuples():
        data = (root/row.file).read_bytes()
        assert len(data) == row.bytes and hashlib.sha256(data).hexdigest() == row.sha256


def test_summary_display(tiny):
    path = runner.report(tiny[-1])
    table = pd.read_csv(path/"summary.csv")
    assert table.area_reached.iloc[0] == (table.area_mean.iloc[0] >= .95-1e-12)
    assert table.area_percent.iloc[0] == f"{table.area_mean.iloc[0]:.2%}"


def test_unsafe_notebook():
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    for path in (root/"notebooks").glob("*.ipynb"):
        for cell in json.loads(path.read_text())["cells"]:
            if cell["cell_type"] == "code":
                assert "--approved" not in "".join(cell["source"])


def test_analysis_notebook_from_both_directories(monkeypatch):
    from pathlib import Path
    import matplotlib.pyplot as plt
    root = Path(__file__).resolve().parents[1]
    monkeypatch.setattr(plt, "show", lambda: None)
    notebook = json.loads((root/"notebooks/integrated_analysis.ipynb").read_text())
    for directory in (root, root/"notebooks"):
        monkeypatch.chdir(directory)
        namespace = {}
        for cell in notebook["cells"]:
            if cell["cell_type"] == "code":
                exec("".join(cell["source"]), namespace)
        plt.close("all")


def test_audit_corruption(tiny):
    path = tiny[-1]
    (path/"coverage/M001/coverage_audit.json").write_text("[]")
    with pytest.raises(RuntimeError, match="Corrupt"):
        runner.verify_run(path)


def test_group_diagnostics_and_rate_distribution(tmp_path):
    from rural_sim.cli import compare_experiment, acceptance_diagnostics
    cfg = SimulationConfig(snapshot_count=2, grid_spacing_m=1000, max_sites=1)
    groups = acceptance_diagnostics()
    assert [row["candidate_count"] for row in groups] == [1, 1, 1, 0]
    assert [row["load"] for row in groups] == pytest.approx([1, .25, .75, 0])
    path = runner.execute_run(cfg, ensure_cache(cfg, tmp_path/"cache"), tmp_path/"active",
                              [1], [0,1], experiment="interference", variant="S1-active_only")
    runs = {"S1-active_only": path}
    out = compare_experiment("interference", cfg, runs, tmp_path, list(runs))
    assert (out/"active_rate_distribution.png").is_file()
    table = pd.read_csv(out/"active_rate_distribution.csv")
    with sqlite3.connect(path/"results.sqlite") as db:
        assert table.samples.sum() == db.execute("SELECT sum(active_count) FROM snapshots").fetchone()[0]


def test_extracted_loads_do_not_duplicate_satisfaction(tmp_path):
    from rural_sim.diagnostics import verified_load_inputs
    cfg = SimulationConfig(scheme="S3", snapshot_count=2, grid_spacing_m=1000, max_sites=1)
    path = runner.execute_run(cfg, ensure_cache(cfg, tmp_path/"cache"), tmp_path/"s3", [1])
    frame = verified_load_inputs(path)
    with sqlite3.connect(path/"results.sqlite") as db:
        expected = db.execute("SELECT satisfied_count FROM snapshots ORDER BY snapshot_id").fetchall()
        assert frame.satisfied_count.tolist() == [x[0] for x in expected]
        assert frame.sectors.tolist() == [3,3]
        assert frame.rf_w.sum() == pytest.approx(db.execute("SELECT 40*sum(load_fraction) FROM loads").fetchone()[0])
        db.execute("DELETE FROM loads WHERE snapshot_id=1 AND sector_id=2")
    with pytest.raises(RuntimeError, match="Corrupt"):
        verified_load_inputs(path)


def test_published_baseline_independent_curves():
    from pathlib import Path
    import numpy as np
    root = Path(__file__).resolve().parents[1]
    ref = pd.read_csv(root/"reference/s1_crosscheck/results/curves_with_ci.csv").set_index("m")
    public = pd.read_csv(root/"results/summary.csv").set_index("m")
    assert set(public.index) == set(ref.index) == set(range(1,101))
    for label, source in [("area","area_coverage"), ("population","population_coverage"),
                          ("satisfaction","user_satisfaction")]:
        for suffix, expected in [("mean",ref[source]), ("ci95_half_width",(ref[source+"_hi"]-ref[source+"_lo"])/2)]:
            np.testing.assert_allclose(public[label+"_"+suffix], expected.loc[public.index], rtol=0, atol=1e-12)


def test_legacy_and_configuration_mismatch(tiny):
    path = tiny[-1]
    manifest = path/"run_manifest.json"
    old = manifest.read_bytes()
    data = json.loads(old)
    del data["audit_version"]
    manifest.write_text(json.dumps(data))
    with pytest.raises(RuntimeError, match="Legacy"):
        runner.verify_run(path)
    manifest.write_bytes(old)
    resolved = path/"resolved_config.json"
    data = json.loads(resolved.read_text())
    data["association_rule"] = "strongest"
    resolved.write_text(json.dumps(data))
    with pytest.raises(RuntimeError, match="Obsolete"):
        runner.verify_run(path)


def test_publication_manifest_normalizes_only_text(tmp_path):
    import hashlib
    from rural_sim.publication import write_manifest
    (tmp_path/"a.csv").write_bytes(b"a,b\r\n1,2\r\n")
    (tmp_path/"a.png").write_bytes(b"\r\n")
    write_manifest(tmp_path, ["a.csv", "a.png"])
    data = pd.read_csv(tmp_path/"file_manifest.csv").set_index("file")
    assert (tmp_path/"a.csv").read_bytes() == b"a,b\n1,2\n"
    assert (tmp_path/"a.png").read_bytes() == b"\r\n"
    for name in data.index:
        assert data.loc[name, "sha256"] == hashlib.sha256((tmp_path/name).read_bytes()).hexdigest()


def test_python_version_changes_identity(tiny, monkeypatch):
    cfg, cache, path = tiny
    before = runner.default_run_dir("dev", cfg, cache, [1])
    monkeypatch.setattr(runner.platform, "python_version", lambda: "different")
    assert before != runner.default_run_dir("dev", cfg, cache, [1])
    with pytest.raises(RuntimeError, match="dependencies"):
        runner.execute_run(cfg, cache, path, [1], [0,1], resume=True)


def test_wrong_grid_keys_even_with_fresh_checksum(tiny):
    _, _, path = tiny
    manifest = json.loads((path/"run_manifest.json").read_text())
    with sqlite3.connect(path/"results.sqlite") as db:
        db.execute("UPDATE snapshots SET snapshot_id=2 WHERE snapshot_id=1")
        db.execute("UPDATE loads SET snapshot_id=2 WHERE snapshot_id=1")
        checksum = runner.deployment_checksum(db, path.name, manifest["config_hash"], 1,
                                              path/"coverage/M001")
        db.execute("UPDATE checkpoints SET checksum=?", (checksum,))
    with pytest.raises(RuntimeError, match="keys"):
        runner.verify_run(path)
