from __future__ import annotations

import csv
from dataclasses import replace
from pathlib import Path

from sim.attribution import observed_blocking
from sim.loader import load_scenario
from sim.models import (
    MissCause,
    OverloadPolicy,
    ProtocolType,
    SchedulerType,
    SimulationResult,
    TickCategory,
    TickRecord,
)
from sim.runner import (
    SCENARIO_MATRIX,
    SUMMARY_COLUMNS,
    TRACE_COLUMNS,
    build_summary_rows,
    execute_configuration,
    main,
    write_trace_csv,
)

SCENARIOS_DIR = Path(__file__).resolve().parent.parent / "scenarios"


def test_pathfinder_none_misses_with_inversion_and_pip_icpp_srp_pass() -> None:
    base = load_scenario(SCENARIOS_DIR / "pathfinder.yaml")

    none_res = execute_configuration(base, SchedulerType.RM, ProtocolType.NONE, 0)
    h_none = [job for job in none_res.jobs if job.task_id == "H"]
    inversion_ticks = sum(
        job.tick_counts[TickCategory.INVERSION] for job in h_none
    )
    assert inversion_ticks > 0
    assert any(job.missed for job in h_none)
    assert any(
        job.miss_cause == MissCause.INVERSION_MISS for job in h_none if job.missed
    )

    for scheduler, protocol in (
        (SchedulerType.RM, ProtocolType.PIP),
        (SchedulerType.RM, ProtocolType.ICPP),
        (SchedulerType.EDF, ProtocolType.SRP),
    ):
        res = execute_configuration(base, scheduler, protocol, 0)
        total_inv = sum(
            job.tick_counts[TickCategory.INVERSION] for job in res.jobs
        )
        assert total_inv == 0
        assert all(not job.missed for job in res.jobs)


def test_chain_blocking_pip_misses_while_icpp_and_srp_pass() -> None:
    base = load_scenario(SCENARIOS_DIR / "chain_blocking.yaml")

    pip_res = execute_configuration(base, SchedulerType.RM, ProtocolType.PIP, 0)
    h_pip = [job for job in pip_res.jobs if job.task_id == "H"]
    max_pip_blocking = max(observed_blocking(job) for job in h_pip)
    assert max_pip_blocking > 3
    assert any(job.missed for job in h_pip)
    assert any(
        job.miss_cause == MissCause.SCHEDULABILITY_OR_BLOCKING_MISS
        for job in h_pip
        if job.missed
    )

    for scheduler, protocol in (
        (SchedulerType.RM, ProtocolType.ICPP),
        (SchedulerType.EDF, ProtocolType.SRP),
    ):
        res = execute_configuration(base, scheduler, protocol, 0)
        h_jobs = [job for job in res.jobs if job.task_id == "H"]
        assert max(observed_blocking(job) for job in h_jobs) <= 3
        assert all(not job.missed for job in res.jobs)


def test_overload_rm_controlled_degradation_vs_edf_domino() -> None:
    base = load_scenario(SCENARIOS_DIR / "overload.yaml")

    rm_res = execute_configuration(base, SchedulerType.RM, ProtocolType.NONE, 0)
    t1_rm = [job for job in rm_res.jobs if job.task_id == "T1"]
    t4_rm = [job for job in rm_res.jobs if job.task_id == "T4"]
    assert all(not job.missed for job in t1_rm)
    assert any(job.missed for job in t4_rm)

    edf_res = execute_configuration(base, SchedulerType.EDF, ProtocolType.NONE, 0)
    tasks_with_misses = {job.task_id for job in edf_res.jobs if job.missed}
    assert len(tasks_with_misses) >= 2
    assert len(tasks_with_misses & {"T1", "T2"}) >= 1


def test_overhead_epsilon_increases_overhead_ticks_and_tracks_ops() -> None:
    base = load_scenario(SCENARIOS_DIR / "overhead.yaml")

    res_eps0 = execute_configuration(base, SchedulerType.RM, ProtocolType.PIP, 0)
    res_eps1 = execute_configuration(base, SchedulerType.RM, ProtocolType.PIP, 1)
    srp_eps1 = execute_configuration(base, SchedulerType.EDF, ProtocolType.SRP, 1)

    assert res_eps0.overhead_ticks == 0
    assert res_eps1.overhead_ticks > 0
    assert res_eps1.context_switches > 0
    assert res_eps1.lock_ops > 0
    assert any(
        job.miss_cause == MissCause.OVERRUN_OR_OVERHEAD_MISS
        for job in res_eps1.jobs
        if job.missed
    )
    assert srp_eps1.context_switches < res_eps1.context_switches
    assert srp_eps1.priority_changes == 0
    assert all(not job.missed for job in srp_eps1.jobs)


def test_runner_cli_exports_expected_csv_schemas(tmp_path: Path) -> None:
    out_a = tmp_path / "run_a"
    out_b = tmp_path / "run_b"

    assert main(["--out", str(out_a), "--scenarios-dir", str(SCENARIOS_DIR)]) == 0
    assert main(["--out", str(out_b), "--scenarios-dir", str(SCENARIOS_DIR)]) == 0

    summary_a = out_a / "core_summary.csv"
    summary_b = out_b / "core_summary.csv"
    assert summary_a.exists()
    assert summary_a.read_text(encoding="utf-8") == summary_b.read_text(
        encoding="utf-8"
    )

    with summary_a.open("r", encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        assert reader.fieldnames == SUMMARY_COLUMNS
        rows = list(reader)
        assert len(rows) > 0
        scenarios_seen = {row["scenario"] for row in rows}
        assert scenarios_seen == set(SCENARIO_MATRIX.keys())

    expected_traces = sum(len(runs) for runs in SCENARIO_MATRIX.values())
    trace_files = sorted(out_a.glob("*_trace.csv"))
    assert len(trace_files) == expected_traces

    for trace_file in trace_files:
        with trace_file.open("r", encoding="utf-8", newline="") as f:
            reader = csv.DictReader(f)
            assert reader.fieldnames == TRACE_COLUMNS
            trace_rows = list(reader)
            assert len(trace_rows) > 0


def test_summary_abort_response_time_and_numeric_trace_ordering(
    tmp_path: Path,
) -> None:
    base = load_scenario(SCENARIOS_DIR / "pathfinder.yaml")
    abort_cfg = replace(base, overload_policy=OverloadPolicy.ABORT, duration=50)
    abort_res = execute_configuration(
        abort_cfg, SchedulerType.RM, ProtocolType.NONE, 0
    )
    rows_by_task = {
        row["task_id"]: row for row in build_summary_rows(abort_res)
    }
    assert rows_by_task["H"]["missed_jobs"] == 1
    assert rows_by_task["H"]["max_response_time"] == 8

    synthetic = SimulationResult(
        config=base,
        jobs=[],
        trace=[
            TickRecord(
                tick=0,
                running_job_id="T1_2",
                running_task_id="T1",
                is_overhead=False,
                job_states={
                    "T1_10": TickCategory.INTERFERENCE,
                    "T1_2": TickCategory.RUNNING,
                },
                system_ceiling=0,
            ),
            TickRecord(
                tick=1,
                running_job_id=None,
                running_task_id=None,
                is_overhead=False,
                job_states={},
                system_ceiling=0,
            ),
        ],
    )
    trace_path = tmp_path / "synthetic_trace.csv"
    write_trace_csv(synthetic, trace_path)
    with trace_path.open("r", encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))

    assert [(row["tick"], row["task_id"], row["job_index"], row["category"]) for row in rows] == [
        ("0", "T1", "2", "RUNNING"),
        ("0", "T1", "10", "INTERFERENCE"),
        ("1", "", "", "IDLE"),
    ]
