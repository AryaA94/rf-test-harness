"""Histograms of fleet results with limit lines (matplotlib, PNG output)."""

from __future__ import annotations

import io
from pathlib import Path

import matplotlib

matplotlib.use("Agg")  # no display needed; must come before pyplot is imported

import matplotlib.pyplot as plt
import numpy as np
from matplotlib.axes import Axes

from rftest.stats import ParamStats

SERIES = "#257de0"
TEXT = "#191919"
TEXT_SECONDARY = "#666666"
GRID = "#e5e5e5"
SURFACE = "#ffffff"


def histogram_png(param: ParamStats, *, dpi: int = 110) -> bytes:
    """One histogram of the measured values with dashed limit lines and a mean line."""
    fig, ax = plt.subplots(figsize=(5.2, 3.0), dpi=dpi)
    fig.patch.set_facecolor(SURFACE)
    values = np.asarray(param.values)
    if values.size:
        bins = min(30, max(5, int(np.sqrt(values.size)) * 2))
        ax.hist(values, bins=bins, color=SERIES, edgecolor=SURFACE, linewidth=2, zorder=2)
    for bound, name in ((param.low, "LSL"), (param.high, "USL")):
        if bound is not None:
            ax.axvline(bound, color=TEXT, linestyle="--", linewidth=1.5, zorder=3)
            ax.annotate(
                f"{name} {bound:g}",
                xy=(bound, 1.0),
                xycoords=("data", "axes fraction"),
                xytext=(3, -12),
                textcoords="offset points",
                color=TEXT,
                fontsize=8,
            )
    if param.mean is not None:
        ax.axvline(param.mean, color=TEXT_SECONDARY, linestyle=":", linewidth=1.5, zorder=3)
    # Out-of-spec units are few and would be one-unit-high slivers: mark each one.
    outside = [v for v in values if not _inside(v, param.low, param.high)]
    if outside:
        ax.plot(
            outside,
            [0] * len(outside),
            linestyle="none",
            marker="^",
            markersize=8,
            color=TEXT,
            clip_on=False,
            zorder=4,
        )
    title = f"{param.key.label} ({param.unit}), n={param.n_measured}"
    if param.cpk is not None:
        title += f", Cpk={param.cpk:.2f}"
    notes = ["dashed: limits"]
    if param.mean is not None:
        notes.append(f"dotted: mean {param.mean:.2f}")
    notes.append(f"▲ out of spec: {len(outside)}")
    fig.suptitle(title, fontsize=9, color=TEXT, x=0.02, ha="left")
    ax.set_title("  ·  ".join(notes), fontsize=8, color=TEXT_SECONDARY, loc="left")
    ax.set_xlabel(param.unit, fontsize=8, color=TEXT_SECONDARY)
    ax.set_ylabel("units", fontsize=8, color=TEXT_SECONDARY)
    ax.tick_params(colors=TEXT_SECONDARY, labelsize=8)
    ax.grid(axis="y", color=GRID, linewidth=0.8, zorder=0)
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    for side in ("left", "bottom"):
        ax.spines[side].set_color(GRID)
    _include_limits(ax, param)
    fig.tight_layout()
    buffer = io.BytesIO()
    fig.savefig(buffer, format="png", facecolor=SURFACE)
    plt.close(fig)
    return buffer.getvalue()


def _inside(value: float, low: float | None, high: float | None) -> bool:
    return (low is None or value >= low) and (high is None or value <= high)


def _include_limits(ax: Axes, param: ParamStats) -> None:
    """Widen the x range so both limits and all values are visible."""
    points = [v for v in (param.low, param.high, param.minimum, param.maximum) if v is not None]
    if not points:
        return
    lo, hi = min(points), max(points)
    pad = 0.08 * (hi - lo or 1.0)
    ax.set_xlim(lo - pad, hi + pad)


def save_histograms(params: list[ParamStats], out_dir: str | Path) -> list[Path]:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    paths = []
    for param in params:
        path = out / f"hist_{param.key.label.replace('@', '_')}.png"
        path.write_bytes(histogram_png(param))
        paths.append(path)
    return paths
