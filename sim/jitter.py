"""Deterministic bounded execution-time jitter and WCET overrun sweep."""

from __future__ import annotations

import argparse
import csv
import math
import random
from collections.abc import Callable, Sequence
from dataclasses import replace
from fractions import Fraction
from pathlib import Path

from sim.admission import evaluate_admission
from sim.attribution import apply_miss_causes
from sim.engine import Simulator
from sim.loader import load_scenario
from sim.models import (
    MissCause,
    ProtocolType,
    ScenarioConfig,
    SchedulerType,
    SimulationResult,
    Task,
)

JITTER_COLUMNS = [
    "scheduler",
    "protocol",
    "jitter_amplitude",
    "overrun_pct",
    "seed",
    "admission_accepted",
    "total_jobs",
    "missed_jobs",
    "miss_ratio",
    "overrun_misses",
    "inversion_misses",
]

DEFAULT_OVERRUN_PCTS: tuple[float, ...] = (
    0.0,
    0.05,
    0.10,
    0.15,
    0.20,
    0.30,
    0.40,
    0.50,
)

DEFAULT_SEEDS: tuple[int, ...] = tuple(range(10))

DEFAULT_CONFIGS: tuple[tuple[SchedulerType, ProtocolType], ...] = (
    (SchedulerType.RM, ProtocolType.NONE),
    (SchedulerType.RM, ProtocolType.PIP),
    (SchedulerType.RM, ProtocolType.ICPP),
    (SchedulerType.EDF, ProtocolType.SRP),
)

ExecTimeFn = Callable[[Task, int, random.Random], int]


def _validate_unit_float(name: str, value: float, *, max_val: float | None = None) -> None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{name} must be a finite number")
    if not math.isfinite(value) or value < 0.0:
        raise ValueError(f"{name} must be finite and >= 0.0")
    if max_val is not None and value > max_val:
        raise ValueError(f"{name} must be <= {max_val}")


def make_exec_time_fn(
    jitter_amplitude: float = 1.0,
    overrun_pct: float = 0.0,
) -> ExecTimeFn:
    """Create a deterministic execution-time sampler for Simulator injection.

    - Bounded jitter mode (``overrun_pct == 0.0``):
      samples integer ``C_actual in [max(BCET, floor(C * (1 - alpha))), C]``.
    - Overrun sweep mode (``overrun_pct > 0.0``):
      samples integer ``C_actual in [max(BCET, floor(C * (1 - alpha))), ceil(C * (1 + delta))]``
      (which equals ``[BCET, ceil(C * (1 + delta))]`` at default ``alpha = 1.0``).
    """
    _validate_unit_float("jitter_amplitude", jitter_amplitude, max_val=1.0)
    _validate_unit_float("overrun_pct", overrun_pct)

    alpha = Fraction(str(jitter_amplitude))
    delta = Fraction(str(overrun_pct))

    def _sample(task: Task, _job_index: int, rng: random.Random) -> int:
        bcet = task.bcet if task.bcet is not None else task.C
        scaled_low = math.floor(Fraction(task.C) * (Fraction(1) - alpha))
        low = min(task.C, max(bcet, scaled_low))
        if delta == 0:
            high = task.C
        else:
            high = math.ceil(Fraction(task.C) * (Fraction(1) + delta))
        return rng.randint(low, high)

    return _sample


def execute_jitter_run(
    base_config: ScenarioConfig,
    scheduler: SchedulerType,
    protocol: ProtocolType,
    *,
    jitter_amplitude: float = 1.0,
    overrun_pct: float = 0.0,
    seed: int = 0,
) -> SimulationResult:
    """Run one deterministic jitter/overrun simulation with admission & attribution."""
    exec_time_fn = make_exec_time_fn(
        jitter_amplitude=jitter_amplitude,
        overrun_pct=overrun_pct,
    )
    config = replace(
        base_config,
        scheduler=scheduler,
        protocol=protocol,
        seed=seed,
        jitter_enabled=True,
        overrun_factor=1.0 + overrun_pct,
    )
    admission = evaluate_admission(config)
    simulator = Simulator(config, exec_time_fn=exec_time_fn)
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


def summarize_jitter_run(
    result: SimulationResult,
    *,
    jitter_amplitude: float,
    overrun_pct: float,
) -> dict[str, object]:
    """Convert one SimulationResult into a canonical jitter_sweep.csv row."""
    cfg = result.config
    total_jobs = len(result.jobs)
    missed_jobs = sum(1 for job in result.jobs if job.missed)
    miss_ratio = round(missed_jobs / total_jobs, 6) if total_jobs > 0 else 0.0
    overrun_misses = sum(
        1
        for job in result.jobs
        if job.missed and job.miss_cause == MissCause.OVERRUN_OR_OVERHEAD_MISS
    )
    inversion_misses = sum(
        1
        for job in result.jobs
        if job.missed
        and job.miss_cause
        in (MissCause.INVERSION_MISS, MissCause.MIXED_OVERLOAD_AND_INVERSION)
    )
    return {
        "scheduler": cfg.scheduler.value,
        "protocol": cfg.protocol.value,
        "jitter_amplitude": jitter_amplitude,
        "overrun_pct": overrun_pct,
        "seed": cfg.seed,
        "admission_accepted": bool(result.admission_accepted),
        "total_jobs": total_jobs,
        "missed_jobs": missed_jobs,
        "miss_ratio": miss_ratio,
        "overrun_misses": overrun_misses,
        "inversion_misses": inversion_misses,
    }


def run_jitter_sweep(
    scenario_path: str | Path,
    out_path: str | Path,
    *,
    jitter_amplitude: float = 1.0,
    overrun_pcts: Sequence[float] = DEFAULT_OVERRUN_PCTS,
    seeds: Sequence[int] = DEFAULT_SEEDS,
    configs: Sequence[tuple[SchedulerType, ProtocolType]] = DEFAULT_CONFIGS,
) -> list[dict[str, object]]:
    """Run the full deterministic jitter/overrun sweep and write canonical CSV."""
    _validate_unit_float("jitter_amplitude", jitter_amplitude, max_val=1.0)
    for pct in overrun_pcts:
        _validate_unit_float("overrun_pct", pct)

    base_config = load_scenario(scenario_path)
    rows: list[dict[str, object]] = []

    for scheduler, protocol in configs:
        for overrun_pct in overrun_pcts:
            for seed in seeds:
                result = execute_jitter_run(
                    base_config,
                    scheduler,
                    protocol,
                    jitter_amplitude=jitter_amplitude,
                    overrun_pct=overrun_pct,
                    seed=seed,
                )
                rows.append(
                    summarize_jitter_run(
                        result,
                        jitter_amplitude=jitter_amplitude,
                        overrun_pct=overrun_pct,
                    )
                )

    dest = Path(out_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with dest.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=JITTER_COLUMNS)
        writer.writeheader()
        writer.writerows(rows)

    return rows


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run deterministic jitter and WCET overrun sweep."
    )
    parser.add_argument(
        "--scenario",
        type=Path,
        default=Path("scenarios/jitter.yaml"),
        help="Path to the jitter YAML scenario definition.",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=Path("outputs/jitter_sweep.csv"),
        help="Output path for the canonical jitter sweep CSV.",
    )
    parser.add_argument(
        "--jitter-amplitude",
        type=float,
        default=1.0,
        help="Bounded jitter amplitude alpha in [0.0, 1.0].",
    )
    parser.add_argument(
        "--seeds",
        type=int,
        default=len(DEFAULT_SEEDS),
        help="Number of deterministic seeds (0..seeds-1) per sweep point.",
    )
    args = parser.parse_args(argv)
    if args.seeds <= 0:
        raise ValueError("--seeds must be a positive integer")

    run_jitter_sweep(
        scenario_path=args.scenario,
        out_path=args.out,
        jitter_amplitude=args.jitter_amplitude,
        seeds=tuple(range(args.seeds)),
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
