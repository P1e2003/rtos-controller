from __future__ import annotations

import argparse
import csv
from dataclasses import replace
from fractions import Fraction
from pathlib import Path

from sim.admission import evaluate_admission
from sim.attribution import apply_miss_causes, observed_blocking
from sim.engine import Simulator
from sim.loader import load_scenario
from sim.models import (
    ProtocolType,
    ScenarioConfig,
    SchedulerType,
    SimulationResult,
    TickCategory,
)

TRACE_COLUMNS = [
    "tick",
    "task_id",
    "job_index",
    "category",
    "is_overhead",
    "system_ceiling",
]

SUMMARY_COLUMNS = [
    "scenario",
    "scheduler",
    "protocol",
    "epsilon",
    "admission_accepted",
    "total_utilization",
    "task_id",
    "total_jobs",
    "missed_jobs",
    "miss_ratio",
    "max_response_time",
    "max_blocking",
    "total_inversion_ticks",
    "miss_causes",
    "context_switches",
    "lock_ops",
    "priority_changes",
    "overhead_ticks",
]

SCENARIO_MATRIX: dict[str, list[tuple[SchedulerType, ProtocolType, int]]] = {
    "pathfinder": [
        (SchedulerType.RM, ProtocolType.NONE, 0),
        (SchedulerType.RM, ProtocolType.PIP, 0),
        (SchedulerType.RM, ProtocolType.ICPP, 0),
        (SchedulerType.EDF, ProtocolType.SRP, 0),
    ],
    "chain_blocking": [
        (SchedulerType.RM, ProtocolType.NONE, 0),
        (SchedulerType.RM, ProtocolType.PIP, 0),
        (SchedulerType.RM, ProtocolType.ICPP, 0),
        (SchedulerType.EDF, ProtocolType.SRP, 0),
    ],
    "overload": [
        (SchedulerType.RM, ProtocolType.NONE, 0),
        (SchedulerType.EDF, ProtocolType.NONE, 0),
    ],
    "overhead": [
        (SchedulerType.RM, ProtocolType.NONE, 0),
        (SchedulerType.RM, ProtocolType.NONE, 1),
        (SchedulerType.RM, ProtocolType.PIP, 0),
        (SchedulerType.RM, ProtocolType.PIP, 1),
        (SchedulerType.RM, ProtocolType.ICPP, 0),
        (SchedulerType.RM, ProtocolType.ICPP, 1),
        (SchedulerType.EDF, ProtocolType.SRP, 0),
        (SchedulerType.EDF, ProtocolType.SRP, 1),
    ],
}


def compute_total_utilization(config: ScenarioConfig) -> float:
    """Compute exact rational utilization rounded cleanly for CSV export."""
    total = sum(
        (Fraction(task.C, task.T) for task in config.tasks),
        start=Fraction(0, 1),
    )
    return round(float(total), 6)


def execute_configuration(
    base_config: ScenarioConfig,
    scheduler: SchedulerType,
    protocol: ProtocolType,
    epsilon: int,
) -> SimulationResult:
    """Run admission control, simulation, and miss-cause attribution."""
    config = replace(
        base_config,
        scheduler=scheduler,
        protocol=protocol,
        overhead_epsilon=epsilon,
    )
    admission = evaluate_admission(config)
    simulator = Simulator(config)
    result = simulator.run()
    result.admission_accepted = admission.accepted

    exact_util = float(
        sum(
            (Fraction(task.C, task.T) for task in config.tasks),
            start=Fraction(0, 1),
        )
    )
    apply_miss_causes(
        result,
        admission_accepted=admission.accepted,
        total_utilization=exact_util,
    )
    return result


def trace_filename(result: SimulationResult) -> str:
    """Build canonical per-tick trace filename."""
    cfg = result.config
    return (
        f"{cfg.name.lower()}_"
        f"{cfg.scheduler.value.lower()}_"
        f"{cfg.protocol.value.lower()}_"
        f"eps{cfg.overhead_epsilon}_trace.csv"
    )


def write_trace_csv(result: SimulationResult, out_path: Path) -> None:
    """Export per-tick trace rows matching the canonical CSV contract.

    Idle ticks (no active jobs) emit a sentinel row with empty ``task_id`` and
    ``job_index`` and ``category="IDLE"`` so downstream plotters preserve the
    full timeline; consumers should handle ``IDLE`` rows before parsing
    ``job_index`` as an integer.
    """
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=TRACE_COLUMNS)
        writer.writeheader()
        for record in result.trace:
            if not record.job_states:
                writer.writerow(
                    {
                        "tick": record.tick,
                        "task_id": "",
                        "job_index": "",
                        "category": "IDLE",
                        "is_overhead": record.is_overhead,
                        "system_ceiling": record.system_ceiling,
                    }
                )
                continue

            ordered_jobs = sorted(
                (
                    (*job_key.rsplit("_", 1), category)
                    for job_key, category in record.job_states.items()
                ),
                key=lambda item: (item[0], int(item[1])),
            )
            for task_id, job_index_str, category in ordered_jobs:
                writer.writerow(
                    {
                        "tick": record.tick,
                        "task_id": task_id,
                        "job_index": int(job_index_str),
                        "category": category.value,
                        "is_overhead": record.is_overhead,
                        "system_ceiling": record.system_ceiling,
                    }
                )


def build_summary_rows(result: SimulationResult) -> list[dict[str, object]]:
    """Aggregate per-task metrics for core_summary.csv."""
    cfg = result.config
    total_util = compute_total_utilization(cfg)
    rows: list[dict[str, object]] = []

    for task in cfg.tasks:
        task_jobs = [job for job in result.jobs if job.task_id == task.id]
        total_jobs = len(task_jobs)
        missed_jobs = sum(1 for job in task_jobs if job.missed)
        miss_ratio = round(missed_jobs / total_jobs, 6) if total_jobs > 0 else 0.0

        response_times = [
            (
                job.finish_time - job.release_time
                if job.finish_time is not None
                else sum(job.tick_counts.values())
            )
            for job in task_jobs
        ]
        max_response_time = max(response_times, default=0)

        max_blocking = max((observed_blocking(job) for job in task_jobs), default=0)

        total_inversion_ticks = sum(
            job.tick_counts[TickCategory.INVERSION] for job in task_jobs
        )

        unique_causes = sorted(
            {
                job.miss_cause.value
                for job in task_jobs
                if job.missed and job.miss_cause is not None
            }
        )
        if missed_jobs > 0 and not unique_causes:
            unique_causes = ["UNKNOWN_MISS"]

        rows.append(
            {
                "scenario": cfg.name,
                "scheduler": cfg.scheduler.value,
                "protocol": cfg.protocol.value,
                "epsilon": cfg.overhead_epsilon,
                "admission_accepted": bool(result.admission_accepted),
                "total_utilization": total_util,
                "task_id": task.id,
                "total_jobs": total_jobs,
                "missed_jobs": missed_jobs,
                "miss_ratio": miss_ratio,
                "max_response_time": max_response_time,
                "max_blocking": max_blocking,
                "total_inversion_ticks": total_inversion_ticks,
                "miss_causes": ";".join(unique_causes),
                "context_switches": result.context_switches,
                "lock_ops": result.lock_ops,
                "priority_changes": result.priority_changes,
                "overhead_ticks": result.overhead_ticks,
            }
        )

    return rows


def run_all(
    scenarios_dir: Path = Path("scenarios"),
    out_dir: Path = Path("outputs"),
) -> list[dict[str, object]]:
    """Run all core YAML scenarios across their evaluation matrices and write CSVs."""
    out_dir.mkdir(parents=True, exist_ok=True)
    all_summary_rows: list[dict[str, object]] = []

    for scenario_name, runs in SCENARIO_MATRIX.items():
        yaml_path = scenarios_dir / f"{scenario_name}.yaml"
        base_config = load_scenario(yaml_path)

        for scheduler, protocol, epsilon in runs:
            result = execute_configuration(
                base_config=base_config,
                scheduler=scheduler,
                protocol=protocol,
                epsilon=epsilon,
            )
            write_trace_csv(result, out_dir / trace_filename(result))
            all_summary_rows.extend(build_summary_rows(result))

    summary_path = out_dir / "core_summary.csv"
    with summary_path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=SUMMARY_COLUMNS)
        writer.writeheader()
        writer.writerows(all_summary_rows)

    return all_summary_rows


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run deterministic RTOS scenarios and export canonical CSV tables."
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=Path("outputs"),
        help="Directory where trace and summary CSV files will be written.",
    )
    parser.add_argument(
        "--scenarios-dir",
        type=Path,
        default=Path("scenarios"),
        help="Directory containing core YAML scenario definitions.",
    )
    args = parser.parse_args(argv)
    run_all(scenarios_dir=args.scenarios_dir, out_dir=args.out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
