"""Generate the Issue #10 capstone evaluation report in Markdown."""

from __future__ import annotations

import argparse
import csv
from collections import defaultdict
from pathlib import Path
from typing import Any

from sim.controller import protect_scenario
from sim.loader import load_scenario

DEFAULT_SCENARIOS_DIR = Path(__file__).resolve().parent.parent / "scenarios"

CONTROLLER_SCENARIOS = (
    "pathfinder",
    "chain_blocking",
    "overload",
)


def read_csv(path: Path) -> list[dict[str, str]]:
    """Read a CSV file, returning an empty list if it is unavailable."""
    if not path.is_file():
        return []

    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def number(value: Any, default: float = 0.0) -> float:
    """Convert a value to a number safely."""
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def markdown_table(headers: list[str], rows: list[list[Any]]) -> str:
    """Build a Markdown table."""
    lines = [
        "| " + " | ".join(headers) + " |",
        "| " + " | ".join("---" for _ in headers) + " |",
    ]

    for row in rows:
        cells = [
            str(value).replace("|", "\\|").replace("\n", " ")
            for value in row
        ]
        lines.append("| " + " | ".join(cells) + " |")

    return "\n".join(lines)


def scenario_comparison(rows: list[dict[str, str]]) -> str:
    """Aggregate per-task CSV rows into configuration-level comparisons."""
    grouped: dict[
        tuple[str, str, str, str],
        list[dict[str, str]],
    ] = defaultdict(list)

    for row in rows:
        key = (
            row.get("scenario", ""),
            row.get("scheduler", ""),
            row.get("protocol", ""),
            row.get("epsilon", "0"),
        )
        grouped[key].append(row)

    if not grouped:
        return "_No core scenario results were available._"

    output: list[str] = []

    for scenario in sorted({key[0] for key in grouped}):
        output.append(f"### {scenario.replace('_', ' ').title()}")

        table_rows = []

        for key in sorted(
            grouped,
            key=lambda item: (item[0], item[1], item[2], number(item[3])),
        ):
            if key[0] != scenario:
                continue

            config_rows = grouped[key]

            total_jobs = sum(
                number(row.get("total_jobs"))
                for row in config_rows
            )
            missed_jobs = sum(
                number(row.get("missed_jobs"))
                for row in config_rows
            )

            max_response = max(
                (
                    number(row.get("max_response_time"))
                    for row in config_rows
                ),
                default=0.0,
            )

            max_blocking = max(
                (
                    number(row.get("max_blocking"))
                    for row in config_rows
                ),
                default=0.0,
            )

            inversion_ticks = sum(
                number(row.get("total_inversion_ticks"))
                for row in config_rows
            )

            overhead_ticks = max(
                (
                    number(row.get("overhead_ticks"))
                    for row in config_rows
                ),
                default=0.0,
            )

            accepted = all(
                row.get("admission_accepted", "").strip().lower()
                in ("true", "1", "yes")
                for row in config_rows
            )

            miss_ratio = (
                missed_jobs / total_jobs
                if total_jobs > 0
                else 0.0
            )

            table_rows.append(
                [
                    key[1],
                    key[2],
                    key[3],
                    "Yes" if accepted else "No",
                    int(total_jobs),
                    int(missed_jobs),
                    f"{miss_ratio:.3f}",
                    f"{max_response:.2f}",
                    f"{max_blocking:.2f}",
                    int(inversion_ticks),
                    int(overhead_ticks),
                ]
            )

        output.append(
            markdown_table(
                [
                    "Scheduler",
                    "Protocol",
                    "Epsilon",
                    "Admitted",
                    "Jobs",
                    "Misses",
                    "Miss ratio",
                    "Max response",
                    "Max blocking",
                    "Inversion ticks",
                    "Overhead ticks",
                ],
                table_rows,
            )
        )
        output.append("")

    return "\n".join(output)


def controller_comparison(scenarios_dir: Path) -> str:
    """Evaluate deadline protection independently for each scenario."""
    table_rows = []

    for scenario_name in CONTROLLER_SCENARIOS:
        scenario_path = scenarios_dir / f"{scenario_name}.yaml"

        if not scenario_path.is_file():
            table_rows.append(
                [
                    scenario_name,
                    "Unavailable",
                    "Unavailable",
                    "Unavailable",
                    "Unavailable",
                    "Scenario YAML missing",
                ]
            )
            continue

        config = load_scenario(scenario_path)
        decision = protect_scenario(config)

        before = decision.admission_before
        after = decision.admission_after

        original_configuration = (
            f"{decision.original_scheduler.value} + "
            f"{decision.original_protocol.value}"
        )

        recommended_configuration = (
            f"{decision.recommended_scheduler.value} + "
            f"{decision.recommended_protocol.value}"
        )

        mitigation = (
            f"{decision.strategy.value}; "
            f"kept={', '.join(decision.kept_task_ids) or 'none'}; "
            f"shed={', '.join(decision.shed_task_ids) or 'none'}"
        )

        table_rows.append(
            [
                scenario_name,
                original_configuration,
                "Accepted" if before.accepted else "Rejected",
                recommended_configuration,
                "Accepted" if after.accepted else "Rejected",
                mitigation,
            ]
        )

    return markdown_table(
        [
            "Scenario",
            "Original configuration",
            "Before admission",
            "Recommended configuration",
            "After admission",
            "Mitigation",
        ],
        table_rows,
    )


def jitter_summary(rows: list[dict[str, str]]) -> str:
    """Summarize overrun contract breaks across the jitter sweep."""
    if not rows:
        return "_No jitter sweep results were available._"

    grouped: dict[
        tuple[str, str],
        list[dict[str, str]],
    ] = defaultdict(list)

    for row in rows:
        key = (
            row.get("scheduler", ""),
            row.get("protocol", ""),
        )
        grouped[key].append(row)

    table_rows = []

    for (scheduler, protocol), config_rows in sorted(grouped.items()):
        by_overrun: dict[float, list[dict[str, str]]] = defaultdict(list)

        for row in config_rows:
            overrun = number(row.get("overrun_pct"))
            by_overrun[overrun].append(row)

        first_break = None
        maximum_misses = 0.0
        maximum_ratio = 0.0

        for overrun in sorted(by_overrun):
            sweep_rows = by_overrun[overrun]

            total_jobs = sum(
                number(row.get("total_jobs"))
                for row in sweep_rows
            )
            missed_jobs = sum(
                number(row.get("missed_jobs"))
                for row in sweep_rows
            )

            aggregate_ratio = (
                missed_jobs / total_jobs
                if total_jobs > 0
                else 0.0
            )

            maximum_misses = max(maximum_misses, missed_jobs)
            maximum_ratio = max(maximum_ratio, aggregate_ratio)

            if first_break is None and missed_jobs > 0:
                first_break = (overrun, int(missed_jobs))

        if first_break is None:
            break_text = "No misses observed"
        else:
            break_text = (
                f"{first_break[0]:.0%} "
                f"({first_break[1]} "
                f"{'miss' if first_break[1] == 1 else 'misses'} across seeds)"
            )

        table_rows.append(
            [
                scheduler,
                protocol,
                break_text,
                int(maximum_misses),
                f"{maximum_ratio:.3f}",
            ]
        )

    return markdown_table(
        [
            "Scheduler",
            "Protocol",
            "First observed contract break",
            "Maximum missed jobs",
            "Maximum aggregate miss ratio",
        ],
        table_rows,
    )


def _extract_sim_pathfinder_responses(
    core_rows: list[dict[str, str]] | None,
) -> dict[str, float]:
    """Extract Pathfinder RM Task H (epsilon=0) response times by protocol."""
    if not core_rows:
        return {}

    responses: dict[str, float] = {}
    for row in core_rows:
        if row.get("scenario", "").strip().lower() != "pathfinder":
            continue
        if row.get("scheduler", "").strip().upper() != "RM":
            continue
        if row.get("task_id", "").strip().upper() != "H":
            continue
        if int(round(number(row.get("epsilon"), default=-1.0))) != 0:
            continue

        protocol = row.get("protocol", "").strip().upper()
        response = number(row.get("max_response_time"), default=-1.0)
        if protocol and response > 0:
            responses[protocol] = response

    return responses


def posix_comparison(
    rows: list[dict[str, str]],
    core_rows: list[dict[str, str]] | None = None,
) -> str:
    """Compare Python simulator and Linux SCHED_FIFO latency reductions vs NONE."""
    if not rows:
        return (
            "_POSIX results are unavailable. The Linux SCHED_FIFO "
            "comparison was skipped or posix_results.csv was not generated._"
        )

    posix_responses: dict[str, float] = {}

    for row in rows:
        protocol = row.get("protocol", "").strip().upper()
        response = number(row.get("h_response_ms"), default=-1.0)

        if protocol and response > 0:
            posix_responses[protocol] = response

    posix_none = posix_responses.get("PTHREAD_PRIO_NONE")

    if posix_none is None:
        return (
            "_POSIX comparison unavailable: a valid "
            "PTHREAD_PRIO_NONE baseline was not found._"
        )

    sim_responses = _extract_sim_pathfinder_responses(core_rows)
    sim_none = sim_responses.get("NONE")

    table_rows = []

    for sim_protocol, posix_protocol in (
        ("PIP", "PTHREAD_PRIO_INHERIT"),
        ("ICPP", "PTHREAD_PRIO_PROTECT"),
    ):
        sim_val = sim_responses.get(sim_protocol)
        if sim_none is not None and sim_val is not None:
            sim_reduction = ((sim_none - sim_val) / sim_none) * 100.0
            sim_speedup = sim_none / sim_val
            sim_cells = [
                f"{sim_val:.2f} ticks",
                f"{sim_reduction:.1f}%",
                f"{sim_speedup:.2f}x",
            ]
        else:
            sim_cells = ["Unavailable", "Unavailable", "Unavailable"]

        posix_val = posix_responses.get(posix_protocol)
        if posix_val is not None:
            posix_reduction = ((posix_none - posix_val) / posix_none) * 100.0
            posix_speedup = posix_none / posix_val
            posix_cells = [
                f"{posix_val:.2f} ms",
                f"{posix_reduction:.1f}%",
                f"{posix_speedup:.2f}x",
            ]
        else:
            posix_cells = ["Unavailable", "Unavailable", "Unavailable"]

        table_rows.append(
            [
                f"{sim_protocol} / {posix_protocol}",
                *sim_cells,
                *posix_cells,
            ]
        )

    baseline_parts = [f"Linux SCHED_FIFO NONE baseline: **{posix_none:.2f} ms**"]
    if sim_none is not None:
        baseline_parts.insert(
            0,
            f"Python simulator (Pathfinder RM, Task H) NONE baseline: "
            f"**{sim_none:.2f} ticks**",
        )

    return (
        " | ".join(baseline_parts)
        + "\n\n"
        + markdown_table(
            [
                "Protocol (Simulator / POSIX)",
                "Sim H response",
                "Sim reduction vs NONE",
                "Sim speedup",
                "POSIX H response",
                "POSIX reduction vs NONE",
                "POSIX speedup",
            ],
            table_rows,
        )
        + "\n\n"
        "_Note: POSIX measurements depend on the Linux scheduler and "
        "VM/hypervisor timing jitter. They are a real-OS cross-check "
        "alongside the deterministic Python simulator, not a replacement for it._"
    )


def generate_report(
    input_dir: Path,
    output_path: Path,
    scenarios_dir: Path = DEFAULT_SCENARIOS_DIR,
) -> str:
    """Generate and write the complete capstone Markdown report."""
    core_rows = read_csv(input_dir / "core_summary.csv")
    jitter_rows = read_csv(input_dir / "jitter_sweep.csv")
    posix_rows = read_csv(input_dir / "posix_results.csv")

    sections = [
        "# RTOS Controller — Capstone Evaluation Report",
        "",
        "## 1. Core scenario comparison",
        "",
        (
            scenario_comparison(core_rows)
            if core_rows
            else "_core_summary.csv is missing or contains no data._"
        ),
        "",
        "## 2. Deadline-protection controller",
        "",
        controller_comparison(scenarios_dir),
        "",
        "## 3. Jitter and WCET overrun contract-break analysis",
        "",
        jitter_summary(jitter_rows),
        "",
        "## 4. Simulator vs. Linux POSIX SCHED_FIFO comparison",
        "",
        posix_comparison(posix_rows, core_rows),
        "",
        "## 5. Reproducibility notes",
        "",
        "- Core simulator results are generated from deterministic scenarios.",
        "- Admission results indicate whether a task set passes the configured admission test.",
        "- Jitter and overrun results are empirical sweeps, not unconditional schedulability guarantees.",
        "- Jitter results aggregate missed jobs across the available seeds at each overrun level.",
        "- POSIX measurements are environment-dependent and may vary under VM scheduling.",
        "- Missing optional result files are reported rather than treated as successful experiments.",
        "",
    ]

    report = "\n".join(sections)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(report, encoding="utf-8")

    return report


def main(argv: list[str] | None = None) -> int:
    """Run the report generator from the command line."""
    parser = argparse.ArgumentParser(
        description="Generate the RTOS capstone evaluation Markdown report."
    )

    parser.add_argument(
        "--in",
        dest="input_dir",
        type=Path,
        default=Path("outputs"),
        help="Directory containing core_summary.csv, jitter_sweep.csv, "
        "and optional posix_results.csv.",
    )

    parser.add_argument(
        "--out",
        type=Path,
        default=Path("outputs/REPORT_SUMMARY.md"),
        help="Destination Markdown report path.",
    )

    parser.add_argument(
        "--scenarios-dir",
        type=Path,
        default=DEFAULT_SCENARIOS_DIR,
        help="Directory containing the controller scenario YAML files.",
    )

    args = parser.parse_args(argv)

    generate_report(
        input_dir=args.input_dir,
        output_path=args.out,
        scenarios_dir=args.scenarios_dir,
    )

    print(f"Report written to: {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
