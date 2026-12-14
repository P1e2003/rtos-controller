from __future__ import annotations

import csv
import random
from dataclasses import replace
from pathlib import Path

import pytest

from sim.admission import evaluate_admission
from sim.engine import Simulator
from sim.jitter import (
    DEFAULT_CONFIGS,
    DEFAULT_OVERRUN_PCTS,
    DEFAULT_SEEDS,
    JITTER_COLUMNS,
    execute_jitter_run,
    main,
    make_exec_time_fn,
)
from sim.loader import load_scenario
from sim.models import MissCause, ProtocolType, SchedulerType, Task

SCENARIOS_DIR = Path(__file__).resolve().parent.parent / "scenarios"
JITTER_YAML = SCENARIOS_DIR / "jitter.yaml"


def test_bounded_jitter_within_wcet_has_zero_misses_when_admitted() -> None:
    base = load_scenario(JITTER_YAML)
    admitted_configs = (
        (SchedulerType.RM, ProtocolType.PIP),
        (SchedulerType.RM, ProtocolType.ICPP),
        (SchedulerType.EDF, ProtocolType.SRP),
    )

    observed_variation = False
    for scheduler, protocol in admitted_configs:
        for seed in DEFAULT_SEEDS:
            cfg = replace(
                base,
                scheduler=scheduler,
                protocol=protocol,
                seed=seed,
                jitter_enabled=True,
                overrun_factor=1.0,
            )
            admission = evaluate_admission(cfg)
            assert admission.accepted is True

            sampler = make_exec_time_fn(jitter_amplitude=1.0, overrun_pct=0.0)
            simulator = Simulator(cfg, exec_time_fn=sampler)
            result = simulator.run()

            assert len(result.jobs) > 0
            assert all(not job.missed for job in result.jobs)
            for job in result.jobs:
                task = simulator.tasks_by_id[job.task_id]
                assert task.bcet is not None
                assert task.bcet <= job.actual_exec <= task.C
                if job.actual_exec < task.C:
                    observed_variation = True

            # Verify zero leaked locks after shortened jittered execution.
            for mutex in simulator.mutexes.values():
                if mutex.owner is not None:
                    assert mutex.owner in simulator.active_jobs
            for job in result.jobs:
                if job.finish_time is not None:
                    assert job.held_resources == []

    assert observed_variation is True


def test_overrun_breaks_admission_contract_with_overrun_miss_cause() -> None:
    base = load_scenario(JITTER_YAML)

    for scheduler, protocol in (
        (SchedulerType.RM, ProtocolType.PIP),
        (SchedulerType.RM, ProtocolType.ICPP),
        (SchedulerType.EDF, ProtocolType.SRP),
    ):
        overrun_misses = 0
        non_overrun_misses = 0
        for seed in DEFAULT_SEEDS:
            result = execute_jitter_run(
                base,
                scheduler,
                protocol,
                jitter_amplitude=1.0,
                overrun_pct=0.50,
                seed=seed,
            )
            assert result.admission_accepted is True
            for job in result.jobs:
                if not job.missed:
                    continue
                if job.miss_cause == MissCause.OVERRUN_OR_OVERHEAD_MISS:
                    overrun_misses += 1
                else:
                    non_overrun_misses += 1

        assert overrun_misses > 0
        assert non_overrun_misses == 0


def test_jitter_sweep_is_bit_for_bit_deterministic_for_same_seed(
    tmp_path: Path,
) -> None:
    out_a = tmp_path / "sweep_a.csv"
    out_b = tmp_path / "sweep_b.csv"

    assert main(["--scenario", str(JITTER_YAML), "--out", str(out_a)]) == 0
    assert main(["--scenario", str(JITTER_YAML), "--out", str(out_b)]) == 0

    text_a = out_a.read_text(encoding="utf-8")
    text_b = out_b.read_text(encoding="utf-8")
    assert text_a == text_b

    with out_a.open("r", encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        assert reader.fieldnames == JITTER_COLUMNS
        rows = list(reader)

    expected_rows = (
        len(DEFAULT_CONFIGS) * len(DEFAULT_OVERRUN_PCTS) * len(DEFAULT_SEEDS)
    )
    assert len(rows) == expected_rows

    admitted_zero_rows = [
        row
        for row in rows
        if row["admission_accepted"] == "True" and float(row["overrun_pct"]) == 0.0
    ]
    assert len(admitted_zero_rows) == 3 * len(DEFAULT_SEEDS)
    assert all(int(row["missed_jobs"]) == 0 for row in admitted_zero_rows)

    none_zero_rows = [
        row
        for row in rows
        if row["scheduler"] == "RM"
        and row["protocol"] == "NONE"
        and float(row["overrun_pct"]) == 0.0
    ]
    assert any(int(row["inversion_misses"]) > 0 for row in none_zero_rows)


def test_make_exec_time_fn_exact_bounds_and_validation() -> None:
    task = Task(id="T", C=5, bcet=2, T=20, D=20)

    # Exact rational ceil: 5 * 1.20 == 6 (not 7 from float rounding).
    sampler_overrun = make_exec_time_fn(jitter_amplitude=1.0, overrun_pct=0.20)
    rng = random.Random(7)
    samples = {sampler_overrun(task, i, rng) for i in range(200)}
    assert min(samples) == 2
    assert max(samples) == 6

    # Bounded sub-window: floor(5 * (1 - 0.2)) == 4 -> [4, 5].
    sampler_bounded = make_exec_time_fn(jitter_amplitude=0.2, overrun_pct=0.0)
    rng2 = random.Random(7)
    bounded = {sampler_bounded(task, i, rng2) for i in range(100)}
    assert bounded == {4, 5}

    with pytest.raises(ValueError):
        make_exec_time_fn(jitter_amplitude=1.5, overrun_pct=0.0)
    with pytest.raises(ValueError):
        make_exec_time_fn(jitter_amplitude=1.0, overrun_pct=-0.1)
    with pytest.raises(TypeError):
        make_exec_time_fn(jitter_amplitude=True, overrun_pct=0.0)
