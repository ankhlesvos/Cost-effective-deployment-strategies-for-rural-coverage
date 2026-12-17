"""Numerical acceptance checks on the frozen public delivery, independent of simulation code."""
import hashlib
from pathlib import Path
import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]/"results"/"final"


def test_release_inventory_and_hashes():
    for parent in (ROOT, *[p for p in ROOT.iterdir() if p.is_dir()]):
        index = pd.read_csv(parent/"file_manifest.csv")
        assert set(index.file) == {p.name for p in parent.iterdir() if p.is_file()} - {"file_manifest.csv"}
        for row in index.itertuples():
            data = (parent/row.file).read_bytes()
            assert len(data) == row.bytes
            assert hashlib.sha256(data).hexdigest() == row.sha256
    runs = pd.read_csv(ROOT/"runs.csv")
    assert len(runs) == 47 and runs.snapshot_count.eq(120).all()
    assert not runs.duplicated(["experiment","variant"]).any()
    assert runs.groupby("config_hash").run_id.nunique().eq(1).all()
    assert runs.groupby("run_id").config_hash.nunique().eq(1).all()
    for name in ("interference","demand","association","population","propagation"):
        values = pd.read_csv(ROOT/name/f"compare_{name}.csv")
        assert set(values.m) == {1,4,16,64} and values.n.eq(120).all()
    for name in ("interference","demand"):
        audit = pd.read_csv(ROOT/name/"coverage_invariance.csv")
        checked = audit[~audit.exempt]
        assert len(checked)==6 and checked.common_snapshots.eq(480).all()
        assert checked.area_identical.eq(True).all() and checked.population_identical.eq(True).all()


def test_independent_cost_identity():
    data = pd.read_csv(ROOT/"economics/deployments.csv")
    assert len(data)==700 and data.frame_count.eq(120).all()
    assert data.groupby("strategy").m.nunique().eq(100).all()
    assert data.association_rule.eq("nearest").all() and data.propagation.eq("karlsson").all()
    assert data.population_layout.eq("80_20").all() and data.activation_probability.eq(.05).all()
    assert data.required_rate_bps.eq(30e6).all()
    n = data.m*np.where(data.scheme=="S3",3,1)
    rf = n*data.mean_load*np.where(data.scheme=="S2",120.,40.)
    np.testing.assert_allclose(data.rf_w, rf, rtol=1e-10, atol=1e-12)
    power = 130*n + 4.7*rf
    energy = 4.38*(power+130*n)
    capex = data.m*(1+data.height_m.map({30:1,60:1.3,100:1.8,150:2.5}))+n*np.where(data.scheme=="S1",.5,1.)
    opex = .23*data.m+energy/10000
    tco = capex+opex*(1-1.05**-10)/.05
    for actual, expected in [(data.power_w,power),(data.kwh_year,energy),
                             (data.capex,capex),(data.opex_year,opex),(data.tco,tco)]:
        np.testing.assert_allclose(actual, expected, rtol=1e-10, atol=1e-12)
    targets = pd.read_csv(ROOT/"economics/targets.csv")
    for row in targets.query("scope=='all'").itertuples():
        cols = ["area_mean","population_mean","satisfaction_mean"] if row.target=="joint" else [row.target+"_mean"]
        ok = (data[cols]>=.95-1e-12).all(axis=1)
        assert row.feasible == ok.any()
        if row.feasible:
            assert np.isclose(row.tco,tco[ok].min()) and row.min_m==data.m[ok].min()
    for row in pd.read_csv(ROOT/"economics/budgets.csv").itertuples():
        group = data[data.tco<=row.budget]
        assert row.feasible == (not group.empty)
        if row.feasible:
            metric = group[row.metric+"_mean"]
            ties = group[(metric.max()-metric)<=1e-9*metric.max()]
            assert np.isclose(row.tco,ties.tco.min())
    sensitivity = pd.read_csv(ROOT/"economics/sensitivity.csv")
    assert len(sensitivity)==23*8*4


def test_published_baseline_and_paired_differences():
    b = pd.read_csv(ROOT/"baseline/summary.csv")
    reference = pd.read_csv(ROOT.parents[1]/"reference/s1_crosscheck/results/curves_with_ci.csv")
    assert b.m.tolist()==reference.m.tolist()==list(range(1,101))
    for label,metric in [("area","area_coverage"),("population","population_coverage"),("satisfaction","user_satisfaction")]:
        np.testing.assert_allclose(b[label+"_mean"],reference[metric],atol=1e-12,rtol=0)
        np.testing.assert_allclose(b[label+"_ci95_half_width"],(reference[metric+"_hi"]-reference[metric+"_lo"])/2,
                                   atol=1e-12,rtol=0)
    pairs = pd.read_csv(ROOT/"association/paired_differences.csv")
    summary = pd.read_csv(ROOT/"association/compare_association.csv").set_index(["variant","m","metric"])
    for row in pairs[pairs.metric.isin(["area","population","satisfaction"])].itertuples():
        scheme = row.comparison.split("-")[0]
        a = summary.loc[(scheme+"-strongest",row.m,row.metric),"mean"]
        b = summary.loc[(scheme+"-nearest",row.m,row.metric),"mean"]
        assert row.n==120 and abs((a-b)-row.mean_difference)<1e-12
        if row.metric!="satisfaction":
            assert row.mean_difference>=-1e-12


def test_read_only_notebook(monkeypatch):
    import json
    repo = ROOT.parents[1]
    monkeypatch.chdir(repo/"notebooks")
    notebook = json.loads((repo/"notebooks/final_analysis.ipynb").read_text())
    scope = {}
    for cell in notebook["cells"]:
        if cell["cell_type"] == "code":
            exec("".join(cell["source"]), scope)
