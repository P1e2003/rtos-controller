"""Headless Matplotlib comparative curves and cross-check bar chart generators."""

from __future__ import annotations

import argparse
import csv
import math
import statistics
import sys
from collections import defaultdict
from pathlib import Path

import matplotlib

matplotlib.use("Agg")

import matplotlib.pyplot as plt  # noqa: E402

SERIES_STYLE: dict[tuple[str, str], dict[str, object]] = {
    ("RM", "NONE"): {
        "color": "#d62728",
        "marker": "D",
        "linestyle": ":",
        "label": "RM + NONE (Unadmitted)",
    },
    ("RM", "PIP"): {
        "color": "#ff7f0e",
        "marker": "o",
        "linestyle": "-",
        "label": "RM + PIP",
    },
    ("RM", "ICPP"): {
        "color": "#2ca02c",
        "marker": "s",
        "linestyle": "--",
        "label": "RM + ICPP",
    },
    ("EDF", "SRP"): {
        "color": "#1f77b4",
        "marker": "^",
        "linestyle": "-.",
        "label": "EDF + SRP",
    },
}


def _read_csv_rows(path: Path) -> list[dict[str, str]]:
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def plot_overload_miss_ratio(
    summary_rows: list[dict[str, str]],
    out_path: Path,
) -> Path | None:
    """Plot RM controlled degradation vs. EDF domino miss ratios per task."""
    overload_rows = [
        row for row in summary_rows if row["scenario"].strip().lower() == "overload"
    ]
    if not overload_rows:
        return None

    tasks: list[str] = []
    seen_tasks: set[str] = set()
    by_sched: dict[str, dict[str, float]] = defaultdict(dict)
    for row in overload_rows:
        task_id = row["task_id"].strip()
        if task_id not in seen_tasks:
            seen_tasks.add(task_id)
            tasks.append(task_id)
        sched = row["scheduler"].strip().upper()
        by_sched[sched][task_id] = float(row["miss_ratio"]) * 100.0

    schedulers = [s for s in ("RM", "EDF") if s in by_sched]
    if not schedulers:
        schedulers = sorted(by_sched.keys())

    fig, ax = plt.subplots(figsize=(8.8, 4.8))
    x = list(range(len(tasks)))
    bar_width = 0.36
    palette = {"RM": "#1f77b4", "EDF": "#d62728"}
    labels = {
        "RM": "RM (Controlled Degradation)",
        "EDF": "EDF (Domino Effect)",
    }

    offsets = (
        [-bar_width / 2, bar_width / 2]
        if len(schedulers) == 2
        else [0.0] * len(schedulers)
    )
    for idx, sched in enumerate(schedulers):
        vals = [by_sched[sched].get(t, 0.0) for t in tasks]
        positions = [pos + offsets[idx] for pos in x]
        bars = ax.bar(
            positions,
            vals,
            width=bar_width,
            color=palette.get(sched, "#7f7f7f"),
            label=labels.get(sched, sched),
            edgecolor="white",
            linewidth=0.8,
            zorder=3,
        )
        for bar, val in zip(bars, vals):
            ax.text(
                bar.get_x() + bar.get_width() / 2,
                val + 1.8,
                f"{val:.1f}%",
                ha="center",
                va="bottom",
                fontsize=8.5,
                fontweight="bold",
            )

    ax.set_xticks(x)
    ax.set_xticklabels(tasks, fontsize=10, fontweight="bold")
    ax.set_ylim(0, 114)
    ax.set_ylabel("Deadline-Miss Ratio (%)", fontsize=10, fontweight="bold")
    ax.set_xlabel("Task (Highest → Lowest RM Priority)", fontsize=10, fontweight="bold")
    ax.set_title(
        "Overload Scenario (U > 1) — RM Controlled Degradation vs. EDF Domino Effect",
        fontsize=11.5,
        fontweight="bold",
        pad=10,
    )
    ax.grid(axis="y", linestyle="--", alpha=0.35, zorder=0)
    ax.set_axisbelow(True)
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    ax.legend(frameon=True, loc="upper left", fontsize=9)

    fig.tight_layout()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_path, dpi=180)
    plt.close(fig)
    return out_path


def plot_overhead_comparison(
    summary_rows: list[dict[str, str]],
    out_path: Path,
) -> Path | None:
    """Compare context_switches, priority_changes, and overhead_ticks across protocols."""
    overhead_rows = [
        row for row in summary_rows if row["scenario"].strip().lower() == "overhead"
    ]
    if not overhead_rows:
        return None

    # Deduplicate run-level counters (repeated per task row in core_summary.csv).
    run_metrics: dict[tuple[str, str, int], tuple[int, int, int]] = {}
    config_order: list[tuple[str, str]] = []
    seen_configs: set[tuple[str, str]] = set()

    for row in overhead_rows:
        sched = row["scheduler"].strip().upper()
        proto = row["protocol"].strip().upper()
        eps = int(row["epsilon"])
        cfg = (sched, proto)
        if cfg not in seen_configs:
            seen_configs.add(cfg)
            config_order.append(cfg)
        key = (sched, proto, eps)
        if key not in run_metrics:
            run_metrics[key] = (
                int(row["context_switches"]),
                int(row["priority_changes"]),
                int(row["overhead_ticks"]),
            )

    epsilons = sorted({key[2] for key in run_metrics})
    metric_specs = [
        (0, "Context Switches"),
        (1, "Priority Changes"),
        (2, "Overhead Ticks"),
    ]

    fig, axes = plt.subplots(1, 3, figsize=(13.2, 4.6))
    x = list(range(len(config_order)))
    x_labels = [f"{s}\n+{p}" for s, p in config_order]
    eps_colors = {0: "#9ecae1", 1: "#1f77b4"}
    bar_width = 0.36 if len(epsilons) >= 2 else 0.52

    for ax, (metric_idx, metric_title) in zip(axes, metric_specs):
        max_val = 0
        for e_idx, eps in enumerate(epsilons):
            offset = (
                (-bar_width / 2 if e_idx == 0 else bar_width / 2)
                if len(epsilons) == 2
                else 0.0
            )
            vals = [
                run_metrics.get((s, p, eps), (0, 0, 0))[metric_idx]
                for s, p in config_order
            ]
            if vals:
                max_val = max(max_val, max(vals))
            positions = [pos + offset for pos in x]
            bars = ax.bar(
                positions,
                vals,
                width=bar_width,
                color=eps_colors.get(eps, "#ff7f0e"),
                label=f"ε = {eps}",
                edgecolor="white",
                linewidth=0.8,
                zorder=3,
            )
            for bar, val in zip(bars, vals):
                ax.text(
                    bar.get_x() + bar.get_width() / 2,
                    val + max(max_val * 0.025, 0.3),
                    str(val),
                    ha="center",
                    va="bottom",
                    fontsize=8,
                    fontweight="bold",
                )

        ax.set_xticks(x)
        ax.set_xticklabels(x_labels, fontsize=8.5, fontweight="bold")
        ax.set_ylim(0, max(max_val * 1.18, 2.0))
        ax.set_title(metric_title, fontsize=10.5, fontweight="bold")
        ax.grid(axis="y", linestyle="--", alpha=0.35, zorder=0)
        ax.set_axisbelow(True)
        ax.spines["top"].set_visible(False)
        ax.spines["right"].set_visible(False)

    axes[0].set_ylabel("Count", fontsize=10, fontweight="bold")
    handles, labels = axes[0].get_legend_handles_labels()
    fig.suptitle(
        "Overhead Scenario — Protocol Switch, Priority-Change & Overhead Comparison",
        fontsize=12,
        fontweight="bold",
        y=0.98,
    )
    if handles:
        fig.legend(
            handles,
            labels,
            loc="upper center",
            bbox_to_anchor=(0.5, 0.91),
            ncol=len(handles),
            frameon=True,
            fontsize=9,
        )
    fig.subplots_adjust(left=0.06, right=0.98, top=0.79, bottom=0.14, wspace=0.24)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_path, dpi=180)
    plt.close(fig)
    return out_path


def plot_jitter_miss_curve(
    jitter_rows: list[dict[str, str]],
    out_path: Path,
) -> Path | None:
    """Plot mean deadline-miss ratio vs. overrun % with ±1 std shading."""
    if not jitter_rows:
        return None

    grouped: dict[tuple[str, str], dict[float, list[float]]] = defaultdict(
        lambda: defaultdict(list)
    )
    series_order: list[tuple[str, str]] = []
    seen_series: set[tuple[str, str]] = set()

    for row in jitter_rows:
        key = (row["scheduler"].strip().upper(), row["protocol"].strip().upper())
        if key not in seen_series:
            seen_series.add(key)
            series_order.append(key)
        pct = float(row["overrun_pct"]) * 100.0
        mr = float(row["miss_ratio"]) * 100.0
        grouped[key][pct].append(mr)

    fig, ax = plt.subplots(figsize=(9.5, 5.2))
    max_y = 5.0

    for key in series_order:
        pct_map = grouped[key]
        xs = sorted(pct_map.keys())
        means = [statistics.mean(pct_map[p]) for p in xs]
        stds = [
            statistics.stdev(pct_map[p]) if len(pct_map[p]) > 1 else 0.0 for p in xs
        ]
        lows = [max(0.0, m - s) for m, s in zip(means, stds)]
        highs = [min(100.0, m + s) for m, s in zip(means, stds)]
        if highs:
            max_y = max(max_y, max(highs))

        style = SERIES_STYLE.get(
            key,
            {
                "color": "#7f7f7f",
                "marker": "o",
                "linestyle": "-",
                "label": f"{key[0]} + {key[1]}",
            },
        )
        color = str(style["color"])
        ax.plot(
            xs,
            means,
            color=color,
            marker=str(style["marker"]),
            linestyle=str(style["linestyle"]),
            linewidth=2.0,
            markersize=6,
            label=str(style["label"]),
            zorder=4,
        )
        ax.fill_between(xs, lows, highs, color=color, alpha=0.14, zorder=2)

    ax.axvline(
        0.0,
        color="#333333",
        linestyle="--",
        linewidth=1.4,
        zorder=3,
    )
    ax.text(
        0.8,
        max_y * 0.96,
        "Admission Contract\nBoundary (0% overrun)",
        fontsize=8.5,
        fontweight="bold",
        color="#333333",
        va="top",
        ha="left",
        bbox={
            "boxstyle": "round,pad=0.25",
            "facecolor": "#f8f9fa",
            "edgecolor": "#adb5bd",
            "alpha": 0.9,
        },
    )

    ax.set_xlim(-2.0, max(52.0, max(max(m.keys()) for m in grouped.values()) + 2.0))
    ax.set_ylim(-0.5, min(105.0, max(10.0, math.ceil(max_y * 1.15))))
    ax.set_xlabel("WCET Overrun (%)", fontsize=10, fontweight="bold")
    ax.set_ylabel("Mean Deadline-Miss Ratio (% ± 1 SD)", fontsize=10, fontweight="bold")
    ax.set_title(
        "Jitter & WCET Overrun Sweep — Deadline-Miss Ratio vs. Overrun %",
        fontsize=12,
        fontweight="bold",
        pad=10,
    )
    ax.grid(True, linestyle="--", alpha=0.35, zorder=0)
    ax.set_axisbelow(True)
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    ax.legend(frameon=True, loc="center left", bbox_to_anchor=(0.055, 0.56), fontsize=8.8)

    fig.tight_layout()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_path, dpi=180)
    plt.close(fig)
    return out_path


def plot_posix_vs_sim(
    posix_rows: list[dict[str, str]],
    summary_rows: list[dict[str, str]],
    out_path: Path,
) -> Path | None:
    """Plot normalized Pathfinder H latency (NONE=1.0x): Simulator vs. Linux SCHED_FIFO."""
    posix_by_proto: dict[str, float] = {}
    for row in posix_rows:
        proto = row["protocol"].strip().upper()
        posix_by_proto[proto] = float(row["h_response_ms"])

    posix_base = posix_by_proto.get("PTHREAD_PRIO_NONE")
    if posix_base is None or posix_base <= 0:
        print(
            "[plots.curves] Skipping posix_vs_sim.png: missing positive PTHREAD_PRIO_NONE baseline.",
            file=sys.stderr,
        )
        return None

    posix_norm = [
        posix_by_proto.get("PTHREAD_PRIO_NONE", 0.0) / posix_base,
        posix_by_proto.get("PTHREAD_PRIO_INHERIT", 0.0) / posix_base,
        posix_by_proto.get("PTHREAD_PRIO_PROTECT", 0.0) / posix_base,
    ]
    posix_raw = [
        posix_by_proto.get("PTHREAD_PRIO_NONE", 0.0),
        posix_by_proto.get("PTHREAD_PRIO_INHERIT", 0.0),
        posix_by_proto.get("PTHREAD_PRIO_PROTECT", 0.0),
    ]

    sim_by_proto: dict[str, float] = {}
    for row in summary_rows:
        if (
            row["scenario"].strip().lower() == "pathfinder"
            and row["scheduler"].strip().upper() == "RM"
            and row["task_id"].strip() == "H"
        ):
            sim_by_proto[row["protocol"].strip().upper()] = float(
                row["max_response_time"]
            )

    sim_base = sim_by_proto.get("NONE")
    has_sim = sim_base is not None and sim_base > 0
    sim_norm = (
        [
            sim_by_proto.get("NONE", 0.0) / sim_base,
            sim_by_proto.get("PIP", 0.0) / sim_base,
            sim_by_proto.get("ICPP", 0.0) / sim_base,
        ]
        if has_sim and sim_base is not None
        else []
    )
    sim_raw = (
        [
            sim_by_proto.get("NONE", 0.0),
            sim_by_proto.get("PIP", 0.0),
            sim_by_proto.get("ICPP", 0.0),
        ]
        if has_sim
        else []
    )

    categories = [
        "NONE\n(Baseline)",
        "PIP /\nPRIO_INHERIT",
        "ICPP /\nPRIO_PROTECT",
    ]
    x = list(range(len(categories)))
    fig, ax = plt.subplots(figsize=(9.0, 4.9))

    if has_sim:
        bar_width = 0.34
        sim_bars = ax.bar(
            [pos - bar_width / 2 for pos in x],
            sim_norm,
            width=bar_width,
            color="#1f77b4",
            label="Python Simulator (ticks)",
            edgecolor="white",
            linewidth=0.8,
            zorder=3,
        )
        posix_bars = ax.bar(
            [pos + bar_width / 2 for pos in x],
            posix_norm,
            width=bar_width,
            color="#2ca02c",
            label="Linux SCHED_FIFO (ms)",
            edgecolor="white",
            linewidth=0.8,
            zorder=3,
        )
        for bar, val, raw in zip(sim_bars, sim_norm, sim_raw):
            ax.text(
                bar.get_x() + bar.get_width() / 2,
                val + 0.025,
                f"{val:.2f}×\n({raw:.0f}t)",
                ha="center",
                va="bottom",
                fontsize=8.2,
                fontweight="bold",
            )
    else:
        bar_width = 0.48
        posix_bars = ax.bar(
            x,
            posix_norm,
            width=bar_width,
            color="#2ca02c",
            label="Linux SCHED_FIFO (ms)",
            edgecolor="white",
            linewidth=0.8,
            zorder=3,
        )

    for bar, val, raw in zip(posix_bars, posix_norm, posix_raw):
        ax.text(
            bar.get_x() + bar.get_width() / 2,
            val + 0.025,
            f"{val:.2f}×\n({raw:.1f}ms)",
            ha="center",
            va="bottom",
            fontsize=8.2,
            fontweight="bold",
        )

    ax.axhline(1.0, color="#666666", linestyle="--", linewidth=1.0, alpha=0.7, zorder=2)
    ax.set_xticks(x)
    ax.set_xticklabels(categories, fontsize=9.5, fontweight="bold")
    ax.set_ylim(0, max(1.24, max(posix_norm + sim_norm) * 1.24))
    ax.set_ylabel("Normalized H Latency (NONE = 1.0×)", fontsize=10, fontweight="bold")
    ax.set_title(
        "Pathfinder Cross-Check — Python Simulator vs. Linux SCHED_FIFO",
        fontsize=11.5,
        fontweight="bold",
        pad=10,
    )
    ax.grid(axis="y", linestyle="--", alpha=0.35, zorder=0)
    ax.set_axisbelow(True)
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    ax.legend(frameon=True, loc="upper right", fontsize=9)

    fig.tight_layout()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_path, dpi=180)
    plt.close(fig)
    return out_path


def generate_curves(in_dir: Path, out_dir: Path) -> list[Path]:
    """Generate comparative bar charts and curves from available CSV outputs."""
    generated: list[Path] = []
    summary_path = in_dir / "core_summary.csv"
    jitter_path = in_dir / "jitter_sweep.csv"
    posix_path = in_dir / "posix_results.csv"

    summary_rows = _read_csv_rows(summary_path) if summary_path.exists() else []
    if summary_rows:
        out_ov = plot_overload_miss_ratio(
            summary_rows, out_dir / "overload_miss_ratio.png"
        )
        if out_ov is not None:
            generated.append(out_ov)

        out_oh = plot_overhead_comparison(
            summary_rows, out_dir / "overhead_comparison.png"
        )
        if out_oh is not None:
            generated.append(out_oh)

    if jitter_path.exists():
        jitter_rows = _read_csv_rows(jitter_path)
        out_jit = plot_jitter_miss_curve(
            jitter_rows, out_dir / "jitter_miss_curve.png"
        )
        if out_jit is not None:
            generated.append(out_jit)

    if posix_path.exists():
        posix_rows = _read_csv_rows(posix_path)
        out_px = plot_posix_vs_sim(
            posix_rows, summary_rows, out_dir / "posix_vs_sim.png"
        )
        if out_px is not None:
            generated.append(out_px)
    else:
        print(
            "[plots.curves] Info: posix_results.csv not found; skipping posix_vs_sim.png.",
            file=sys.stderr,
        )

    return generated


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Render headless Matplotlib comparative curves and cross-check plots."
    )
    parser.add_argument(
        "--in",
        dest="in_dir",
        type=Path,
        default=Path("outputs"),
        help="Directory containing core_summary.csv, jitter_sweep.csv, and optional posix_results.csv.",
    )
    parser.add_argument(
        "--out",
        dest="out_dir",
        type=Path,
        default=Path("outputs"),
        help="Directory where curve PNG figures will be written.",
    )
    args = parser.parse_args(argv)
    generate_curves(in_dir=args.in_dir, out_dir=args.out_dir)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
