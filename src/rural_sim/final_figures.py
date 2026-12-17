"""Reproducible summary figures from the selected final CSVs. No simulation calls."""
from pathlib import Path
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

from .publication import write_manifest

COLORS = ("#146c68","#24579c","#b64b2a","#685596","#82702a","#507783","#a04364")


def finish(fig, folder, name):
    for ax in fig.axes:
        ax.spines[["top","right"]].set_visible(False)
        ax.grid(axis="y", alpha=.18)
        ax.set_axisbelow(True)
    fig.savefig(folder/name, dpi=170, bbox_inches="tight")
    plt.close(fig)


def paired_plot(root, out):
    frame = pd.read_csv(root/"association/paired_differences.csv")
    fig, axes = plt.subplots(1,3,figsize=(12,4),layout="constrained")
    for ax, metric in zip(axes, ["area","population","satisfaction"]):
        for i,(label,g) in enumerate(frame[frame.metric==metric].groupby("comparison")):
            g = g.sort_values("m")
            ax.errorbar(np.arange(4)+(i-1)*.12, g.mean_difference*100, yerr=g.ci95_half_width*100,
                        color=COLORS[i], marker="o", capsize=3, label=label[:2], linestyle="none")
        ax.axhline(0,color=".4",lw=.8)
        ax.set(title=metric.capitalize(), xlabel="Sites", xticks=range(4), xticklabels=[1,4,16,64])
    axes[0].set_ylabel("Difference (percentage points)")
    axes[0].legend()
    fig.suptitle("Shadowed strongest minus nearest  |  paired 95% t intervals")
    finish(fig,out,"association_delta.png")


def service_plot(root, out):
    table = pd.read_csv(root/"economics/deployments.csv")
    fig, axes = plt.subplots(1,2,figsize=(12,4.7),layout="constrained")
    for i,(name,group) in enumerate(table.groupby("strategy")):
        g = group.sort_values("m")
        axes[0].plot(g.m,g.satisfaction_mean*100,lw=1.2,c=COLORS[i],label=name)
        axes[1].plot(g.tco,g.satisfaction_mean*100,lw=1.2,c=COLORS[i],label=name)
    for ax, label in zip(axes,["Sites","Discounted 10-year cost (CU)"]):
        ax.set(xlabel=label,ylabel="Mean satisfaction (%)",ylim=(0,100))
        ax.axhline(95,color=".4",ls="--",lw=1)
    axes[1].legend(ncol=2,fontsize=8)
    fig.suptitle("Busy-hour service  |  nearest association, 5% activity, 30 Mbps")
    finish(fig,out,"service_frontier.png")


def load_plot(root, out):
    table = pd.read_csv(root/"power_sector/load_distribution.csv")
    fig, axes = plt.subplots(1,3,figsize=(12,4),layout="constrained",sharey=True)
    for i,(name,group) in enumerate(table.groupby("variant")):
        ax = axes[i]
        g = group.sort_values("m")
        ax.fill_between(g.m,g.p25,g.p75,color=COLORS[i],alpha=.2,label="25th–75th percentile")
        ax.plot(g.m,g["mean"],color=COLORS[i],label="Mean load")
        ax.plot(g.m,g.idle_fraction,color="#303942",ls="--",label="Idle share")
        ax.set(title=name, xlabel="Sites", ylim=(-.02,1.02))
    axes[0].set_ylabel("Fraction")
    axes[-1].legend(fontsize=8, loc="upper right")
    fig.suptitle("Actual sector use across all sector–snapshot pairs")
    finish(fig,out,"loads.png")


def render(root):
    root = Path(root)
    out = root/"figures"
    out.mkdir(exist_ok=True)
    with plt.rc_context({"font.size":10, "axes.titleweight":"bold", "axes.labelcolor":"#293545"}):
        paired_plot(root,out)
        service_plot(root,out)
        load_plot(root,out)
    write_manifest(out,["association_delta.png","service_frontier.png","loads.png"])


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("directory",type=Path)
    render(parser.parse_args().directory)
