"""Non-interactive output, including development diagnostics."""
import os
from pathlib import Path
import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib import font_manager
from matplotlib.patches import Rectangle
import numpy as np
import pandas as pd
from .model import METRICS, FAILURES
from .inputs import write

font = Path("/System/Library/Fonts/STHeiti Light.ttc")
if font.exists():
    font_manager.fontManager.addfont(str(font))
    plt.rcParams["font.family"] = font_manager.FontProperties(
        fname=str(font)
    ).get_name()
    plt.rcParams["axes.unicode_minus"] = False


def save(fig, path):
    temp = path.with_suffix(".tmp")
    try:
        fig.savefig(temp, format="png", dpi=115, bbox_inches="tight")
        os.replace(temp, path)
    finally:
        plt.close(fig)


def maps(folder, tables, binary, prob, diag):
    folder.mkdir(exist_ok=True)
    write(folder / "diagnostics.json", diag)
    xy = np.array([row[1:3] for row in tables["sites"]])
    for name, array in [("binary", binary), ("prob", prob)]:
        tmp = folder / "temp.npy"
        np.save(tmp, array)
        os.replace(tmp, folder / (name + ".npy"))
        fig, ax = plt.subplots(figsize=(5, 4))
        im = ax.imshow(
            array,
            origin="lower",
            extent=(-5, 5, -5, 5),
            interpolation="nearest",
            vmin=0,
            vmax=1,
            cmap="viridis",
        )
        ax.scatter(
            *xy.T, s=22, c="tomato", marker="^", edgecolors="black", linewidths=0.5
        )
        h = np.sqrt(5.0)
        ax.add_patch(Rectangle((-h, -h), 2 * h, 2 * h, fill=False, ls="--", ec="white"))
        ax.set(
            xlabel="x (km)",
            ylabel="y (km)",
            title=f"M = {len(xy)}   |   "
            + ("t = 0" if name == "binary" else "P(coverage)"),
        )
        fig.colorbar(
            im,
            ax=ax,
            label="噪声受限下行信号覆盖（目标 30 Mbps）"
            if font.exists()
            else "Noise-limited DL coverage (30 Mbps)",
        )
        save(fig, folder / (name + ".png"))
        if not np.array_equal(
            array, np.load(folder / (name + ".npy"), allow_pickle=False)
        ):
            raise ValueError("map verification failed")
        if not plt.imread(folder / (name + ".png")).size:
            raise ValueError("empty figure")


def histogram(db, table, col, scale):
    """Use one set of bin edges across all chunks, including constant series."""
    lo, hi = db.execute(f"SELECT MIN({col}), MAX({col}) FROM {table}").fetchone()
    bounds = [] if lo is None else [lo / scale, hi / scale]
    edges = np.histogram_bin_edges(bounds, bins=30)
    counts = np.zeros(30, dtype=np.int64)
    for frame in pd.read_sql_query(f"SELECT {col} FROM {table}", db, chunksize=20000):
        counts += np.histogram(frame[col].to_numpy(dtype=float) / scale, bins=edges)[0]
    return counts, edges


def report(db, dest, mode):
    for table in (
        "summary",
        "snapshots",
        "sites",
        "sectors",
        "loads",
        "rates",
        "scan_summary",
    ):
        if mode != "baseline" and table == "scan_summary":
            continue
        tmp = dest / (table + ".tmp")
        for i, frame in enumerate(
            pd.read_sql_query("SELECT * FROM " + table, db, chunksize=20000)
        ):
            if table == "summary":
                df = frame
            frame.to_csv(tmp, index=False, header=i == 0, mode="a" if i else "w")
        os.replace(tmp, dest / (table + ".csv"))
    fig, axes = plt.subplots(2, 1, figsize=(8, 7), layout="constrained")
    for metric, color in zip(METRICS, ["#2364aa", "#008675", "#c45424"]):
        sub = df[df.metric == metric].sort_values("m")
        x = sub.m if mode == "baseline" else np.arange(len(sub))
        axes[0].errorbar(
            x,
            sub.raw_mean,
            yerr=sub.ci_half,
            fmt="o-" if mode == "baseline" else "o",
            ms=4,
            capsize=3,
            color=color,
            label=metric,
        )
    axes[0].axhline(0.95, color="gray", ls="--")
    axes[0].set(
        title=f"{mode}  |  means and pointwise 95% t intervals", ylabel="Fraction"
    )
    axes[0].legend(fontsize=8)
    base = np.zeros(len(sub))
    for label in FAILURES:
        vals = sub[label + "_fraction"].to_numpy()
        axes[1].bar(x, vals, bottom=base, label=label)
        base += vals
    if mode != "baseline":
        for ax in axes:
            ax.set_xticks(x, labels=sub.m)
            ax.set_xlabel("Sites (M)")
    axes[1].set(xlabel="Sites (M)", ylabel="Fraction of active users")
    axes[1].legend(fontsize=8)
    save(fig, dest / "overview.png")
    fig, axes = plt.subplots(1, 2, figsize=(9, 3), layout="constrained")
    for ax, table, col, scale, title in zip(
        axes,
        ["rates", "loads"],
        ["rate_bps", "load_fraction"],
        [1e6, 1],
        ["Active users (Mbps)", "Sector load"],
    ):
        counts, edges = histogram(db, table, col, scale)
        ax.bar(edges[:-1], counts, width=np.diff(edges), align="edge", color="#2364aa")
        ax.set(title=title, ylabel="Pooled count")
    save(fig, dest / "distributions.png")
