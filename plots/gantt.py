"""Headless Matplotlib color-coded Gantt chart generators for RTOS traces."""

from __future__ import annotations

import argparse
import csv
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

import matplotlib

matplotlib.use("Agg")

import matplotlib.patches as mpatches  # noqa: E402
import matplotlib.pyplot as plt  # noqa: E402

CATEGORY_COLORS: dict[str, str] = {
    "RUNNING": "#2ca02c",
    "DIRECT_BLOCKING": "#ff7f0e",
    "CEILING_OR_PUSH_THROUGH_BLOCKING": "#f2c14e",
    "INVERSION": "#d62728",
    "INTERFERENCE": "#9ecae1",
    "OVERHEAD": "#7f7f7f",
}

CATEGORY_LABELS: dict[str, str] = {
    "RUNNING": "Running",
    "DIRECT_BLOCKING": "Direct Blocking",
    "CEILING_OR_PUSH_THROUGH_BLOCKING": "Ceiling / Push-Through",
    "INVERSION": "Priority Inversion",
    "INTERFERENCE": "Interference",
    "OVERHEAD": "Overhead (ε)",
}

CATEGORY_ORDER: tuple[str, ...] = (
    "RUNNING",
    "DIRECT_BLOCKING",
    "CEILING_OR_PUSH_THROUGH_BLOCKING",
    "INVERSION",
    "INTERFERENCE",
    "OVERHEAD",
)

# Visual priority when multiple jobs of the same task overlap on one tick.
_CATEGORY_PRECEDENCE: dict[str, int] = {
    "RUNNING": 6,
    "OVERHEAD": 5,
    "INVERSION": 4,
    "DIRECT_BLOCKING": 3,
    "CEILING_OR_PUSH_THROUGH_BLOCKING": 2,
    "INTERFERENCE": 1,
}

_TASK_RANK_OVERRIDES: dict[str, int] = {
    "H": 0,
    "M": 1,
    "L2": 2,
    "L1": 3,
    "L": 4,
}


@dataclass(frozen=True)
class TraceData:
    tasks: list[str]
    max_tick: int
    segments_by_task: dict[str, list[tuple[int, int, str]]]
    first_job_end_by_task: dict[str, int]


@dataclass(frozen=True)
class MissInfo:
    missed_jobs: int
    miss_causes: str


def _task_sort_key(task_id: str) -> tuple[int, str]:
    if task_id in _TASK_RANK_OVERRIDES:
        return (_TASK_RANK_OVERRIDES[task_id], task_id)
    return (10, task_id)


def load_trace_csv(path: Path) -> TraceData:
    """Parse a per-tick trace CSV, safely ignoring IDLE sentinel rows."""
    tick_cat: dict[str, dict[int, str]] = defaultdict(dict)
    first_job_last_tick: dict[str, int] = {}
    max_tick = -1

    with path.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            tick = int(row["tick"])
            max_tick = max(max_tick, tick)

            task_id = (row.get("task_id") or "").strip()
            category = (row.get("category") or "").strip()
            if not task_id or category == "IDLE":
                continue
            if category not in CATEGORY_COLORS:
                continue

            existing = tick_cat[task_id].get(tick)
            if existing is None or (
                _CATEGORY_PRECEDENCE.get(category, 0)
                > _CATEGORY_PRECEDENCE.get(existing, 0)
            ):
                tick_cat[task_id][tick] = category

            job_idx_raw = (row.get("job_index") or "").strip()
            if job_idx_raw == "0":
                prev = first_job_last_tick.get(task_id, -1)
                if tick + 1 > prev:
                    first_job_last_tick[task_id] = tick + 1

    tasks = sorted(tick_cat.keys(), key=_task_sort_key)
    segments_by_task: dict[str, list[tuple[int, int, str]]] = {}

    for task_id in tasks:
        per_tick = tick_cat[task_id]
        sorted_ticks = sorted(per_tick.keys())
        segments: list[tuple[int, int, str]] = []
        for t in sorted_ticks:
            cat = per_tick[t]
            if segments and segments[-1][2] == cat and segments[-1][0] + segments[-1][1] == t:
                start, width, prev_cat = segments[-1]
                segments[-1] = (start, width + 1, prev_cat)
            else:
                segments.append((t, 1, cat))
        segments_by_task[task_id] = segments

    return TraceData(
        tasks=tasks,
        max_tick=max(max_tick, 0),
        segments_by_task=segments_by_task,
        first_job_end_by_task=first_job_last_tick,
    )


def load_miss_lookup(
    summary_path: Path,
) -> dict[tuple[str, str, str, int, str], MissInfo]:
    """Load optional per-task deadline miss metadata from core_summary.csv."""
    if not summary_path.exists():
        return {}

    lookup: dict[tuple[str, str, str, int, str], MissInfo] = {}
    with summary_path.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            missed_jobs = int(row.get("missed_jobs") or 0)
            if missed_jobs <= 0:
                continue
            key = (
                row["scenario"].strip().lower(),
                row["scheduler"].strip().lower(),
                row["protocol"].strip().lower(),
                int(row["epsilon"]),
                row["task_id"].strip(),
            )
            lookup[key] = MissInfo(
                missed_jobs=missed_jobs,
                miss_causes=(row.get("miss_causes") or "").strip(),
            )
    return lookup


def _short_miss_label(miss_info: MissInfo) -> str:
    causes = miss_info.miss_causes
    if "INVERSION" in causes:
        return "MISS (Inversion)"
    if "OVERHEAD" in causes or "OVERRUN" in causes:
        return "MISS (Overhead)"
    if "BLOCKING" in causes or "SCHEDULABILITY" in causes:
        return "MISS (Blocking)"
    return f"MISS ({miss_info.missed_jobs})"


def _render_stacked_gantt(
    panels: list[tuple[str, str, str, int, str, Path]],
    *,
    title: str,
    out_path: Path,
    miss_lookup: dict[tuple[str, str, str, int, str], MissInfo],
) -> Path | None:
    """Render one multi-panel color-coded Gantt figure to PNG."""
    available = [panel for panel in panels if panel[5].exists()]
    if not available:
        return None

    parsed = [(panel, load_trace_csv(panel[5])) for panel in available]
    global_end = max(data.max_tick + 1 for _, data in parsed)
    max_tasks = max(max(len(data.tasks), 1) for _, data in parsed)

    n_panels = len(parsed)
    fig_height = max(3.6, 1.3 + n_panels * (0.65 * max_tasks + 0.75))
    fig, axes = plt.subplots(
        n_panels,
        1,
        figsize=(11.5, fig_height),
        sharex=True,
        squeeze=False,
    )
    flat_axes = [row[0] for row in axes]

    used_categories: set[str] = set()
    any_miss_marker = False

    for ax, (panel, data) in zip(flat_axes, parsed):
        scenario, scheduler, protocol, epsilon, panel_title, _ = panel
        tasks = data.tasks

        for row_idx, task_id in enumerate(tasks):
            for start, width, cat in data.segments_by_task[task_id]:
                used_categories.add(cat)
                ax.broken_barh(
                    [(start, width)],
                    (row_idx - 0.34, 0.68),
                    facecolors=CATEGORY_COLORS[cat],
                    edgecolors="white",
                    linewidth=0.6,
                )

            miss_info = miss_lookup.get(
                (scenario, scheduler, protocol, epsilon, task_id)
            )
            if miss_info is not None:
                any_miss_marker = True
                x_pos = min(
                    data.first_job_end_by_task.get(task_id, data.max_tick + 1),
                    global_end - 0.2,
                )
                ax.plot(
                    x_pos,
                    row_idx,
                    marker="X",
                    markersize=9,
                    color="#7f0000",
                    markeredgecolor="white",
                    markeredgewidth=1.0,
                    zorder=6,
                )
                text_x = x_pos + 0.25 if x_pos < global_end * 0.84 else x_pos - 0.25
                ha = "left" if x_pos < global_end * 0.84 else "right"
                ax.text(
                    text_x,
                    row_idx,
                    _short_miss_label(miss_info),
                    color="#7f0000",
                    fontsize=8,
                    fontweight="bold",
                    va="center",
                    ha=ha,
                    bbox={
                        "boxstyle": "round,pad=0.18",
                        "facecolor": "#fff5f5",
                        "edgecolor": "#d62728",
                        "alpha": 0.92,
                        "linewidth": 0.7,
                    },
                    zorder=7,
                )

        ax.set_yticks(list(range(len(tasks))))
        ax.set_yticklabels(tasks, fontsize=9, fontweight="bold")
        ax.set_ylim(-0.6, max(len(tasks) - 0.4, 0.6))
        ax.invert_yaxis()
        ax.set_xlim(0, global_end)
        ax.grid(axis="x", linestyle="--", alpha=0.35, zorder=0)
        ax.set_axisbelow(True)
        ax.set_title(panel_title, loc="left", fontsize=10, fontweight="bold", pad=5)
        ax.spines["top"].set_visible(False)
        ax.spines["right"].set_visible(False)

    flat_axes[-1].set_xlabel("Simulation Tick", fontsize=10, fontweight="bold")

    legend_handles: list[object] = [
        mpatches.Patch(
            facecolor=CATEGORY_COLORS[cat],
            edgecolor="white",
            label=CATEGORY_LABELS[cat],
        )
        for cat in CATEGORY_ORDER
        if cat in used_categories
    ]
    if any_miss_marker:
        legend_handles.append(
            plt.Line2D(
                [0],
                [0],
                marker="X",
                color="w",
                label="Deadline Miss",
                markerfacecolor="#7f0000",
                markersize=8,
            )
        )

    fig.suptitle(title, fontsize=12.5, fontweight="bold", y=0.985)
    if legend_handles:
        ncol = min(len(legend_handles), 4)
        fig.legend(
            handles=legend_handles,
            loc="upper center",
            bbox_to_anchor=(0.5, 0.945),
            ncol=ncol,
            frameon=True,
            fontsize=8.5,
        )

    top_margin = 0.87 if len(legend_handles) <= 4 else 0.84
    fig.subplots_adjust(
        left=0.08,
        right=0.97,
        top=top_margin,
        bottom=0.08,
        hspace=0.45,
    )

    out_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_path, dpi=180)
    plt.close(fig)
    return out_path


def generate_gantt_charts(in_dir: Path, out_dir: Path) -> list[Path]:
    """Generate Pathfinder, Chain-Blocking, and Overhead Gantt PNGs."""
    miss_lookup = load_miss_lookup(in_dir / "core_summary.csv")
    generated: list[Path] = []

    pathfinder_panels = [
        (
            "pathfinder",
            "rm",
            "none",
            0,
            "RM + NONE — Priority Inversion Causes Deadline Miss on H",
            in_dir / "pathfinder_rm_none_eps0_trace.csv",
        ),
        (
            "pathfinder",
            "rm",
            "pip",
            0,
            "RM + PIP — Priority Inheritance Eliminates Inversion",
            in_dir / "pathfinder_rm_pip_eps0_trace.csv",
        ),
        (
            "pathfinder",
            "rm",
            "icpp",
            0,
            "RM + ICPP — Immediate Ceiling Bounds Blocking",
            in_dir / "pathfinder_rm_icpp_eps0_trace.csv",
        ),
        (
            "pathfinder",
            "edf",
            "srp",
            0,
            "EDF + SRP — Baker's Stack Resource Policy",
            in_dir / "pathfinder_edf_srp_eps0_trace.csv",
        ),
    ]
    out_pf = _render_stacked_gantt(
        pathfinder_panels,
        title="Mars Pathfinder Scenario — Per-Tick Delay Attribution Gantt",
        out_path=out_dir / "pathfinder_gantt.png",
        miss_lookup=miss_lookup,
    )
    if out_pf is not None:
        generated.append(out_pf)

    chain_panels = [
        (
            "chain_blocking",
            "rm",
            "none",
            0,
            "RM + NONE — Unbounded Priority Inversion",
            in_dir / "chain_blocking_rm_none_eps0_trace.csv",
        ),
        (
            "chain_blocking",
            "rm",
            "pip",
            0,
            "RM + PIP — Double Chain-Blocking (S1 + S2) Misses H Deadline",
            in_dir / "chain_blocking_rm_pip_eps0_trace.csv",
        ),
        (
            "chain_blocking",
            "rm",
            "icpp",
            0,
            "RM + ICPP — Single Critical-Section Blocking Bound (0 Misses)",
            in_dir / "chain_blocking_rm_icpp_eps0_trace.csv",
        ),
        (
            "chain_blocking",
            "edf",
            "srp",
            0,
            "EDF + SRP — Single Critical-Section Blocking Bound (0 Misses)",
            in_dir / "chain_blocking_edf_srp_eps0_trace.csv",
        ),
    ]
    out_cb = _render_stacked_gantt(
        chain_panels,
        title="Multi-Resource Chain-Blocking — PIP Double-Blocking vs. ICPP / SRP",
        out_path=out_dir / "chain_blocking_gantt.png",
        miss_lookup=miss_lookup,
    )
    if out_cb is not None:
        generated.append(out_cb)

    overhead_panels = [
        (
            "overhead",
            "rm",
            "pip",
            0,
            "RM + PIP (ε = 0 — Ideal Zero-Overhead Execution)",
            in_dir / "overhead_rm_pip_eps0_trace.csv",
        ),
        (
            "overhead",
            "rm",
            "pip",
            1,
            "RM + PIP (ε = 1 — Context-Switch Overhead Ticks)",
            in_dir / "overhead_rm_pip_eps1_trace.csv",
        ),
        (
            "overhead",
            "edf",
            "srp",
            1,
            "EDF + SRP (ε = 1 — Fewer Context Switches, 0 Misses)",
            in_dir / "overhead_edf_srp_eps1_trace.csv",
        ),
    ]
    if not any(panel[5].exists() for panel in overhead_panels):
        fallback_overhead = sorted(in_dir.glob("overhead_*_trace.csv"))
        overhead_panels = [
            ("overhead", "rm", "none", 0, path.stem, path)
            for path in fallback_overhead[:3]
        ]

    out_oh = _render_stacked_gantt(
        overhead_panels,
        title="Context-Switch Overhead Scenario — ε = 0 vs. ε = 1 Tick Attribution",
        out_path=out_dir / "overhead_gantt.png",
        miss_lookup=miss_lookup,
    )
    if out_oh is not None:
        generated.append(out_oh)

    return generated


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Render headless Matplotlib Gantt charts from RTOS trace CSVs."
    )
    parser.add_argument(
        "--in",
        dest="in_dir",
        type=Path,
        default=Path("outputs"),
        help="Directory containing trace CSVs and optional core_summary.csv.",
    )
    parser.add_argument(
        "--out",
        dest="out_dir",
        type=Path,
        default=Path("outputs"),
        help="Directory where Gantt PNG figures will be written.",
    )
    args = parser.parse_args(argv)
    generate_gantt_charts(in_dir=args.in_dir, out_dir=args.out_dir)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
