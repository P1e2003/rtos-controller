"""Tests for exhaustive per-tick attribution and miss-cause classification."""

from __future__ import annotations

from sim.attribution import (
    AttributionHandler,
    apply_miss_causes,
    classify_miss_cause,
    classify_tick_for_job,
    create_attribution_handler,
    observed_blocking,
    summarize_jobs_by_task,
)
from sim.engine import Simulator
from sim.models import (
    CriticalSection,
    Job,
    MissCause,
    Mutex,
    ProtocolType,
    ScenarioConfig,
    SchedulerType,
    Task,
    TickCategory,
)


def _make_job(
    task_id: str,
    *,
    job_index: int = 0,
    release_time: int = 0,
    abs_deadline: int = 10,
    wcet: int = 3,
    actual_exec: int | None = None,
    remaining_exec: int = 3,
    base_priority: int = 1,
    effective_priority: int | None = None,
    preemption_level: int = 1,
    blocked_on: str | None = None,
    finish_time: int | None = None,
    missed: bool = False,
) -> Job:
    exec_time = actual_exec if actual_exec is not None else wcet
    eff = (
        effective_priority
        if effective_priority is not None
        else base_priority
    )
    return Job(
        task_id=task_id,
        job_index=job_index,
        release_time=release_time,
        abs_deadline=abs_deadline,
        wcet=wcet,
        actual_exec=exec_time,
        remaining_exec=remaining_exec,
        base_priority=base_priority,
        effective_priority=eff,
        preemption_level=preemption_level,
        blocked_on=blocked_on,
        finish_time=finish_time,
        missed=missed,
    )


def _make_config(
    tasks: list[Task],
    *,
    scheduler: SchedulerType = SchedulerType.RM,
    protocol: ProtocolType = ProtocolType.NONE,
    duration: int = 20,
    overhead_epsilon: int = 0,
) -> ScenarioConfig:
    return ScenarioConfig(
        name="attribution_test",
        duration=duration,
        scheduler=scheduler,
        protocol=protocol,
        tasks=tasks,
        overhead_epsilon=overhead_epsilon,
        seed=42,
    )


def test_tick_accounting_identity_exact_sum() -> None:
    tasks = [
        Task(id="A", C=2, T=5, D=5),
        Task(id="B", C=2, T=10, D=10),
    ]
    result = Simulator(_make_config(tasks, duration=10)).run()

    assert isinstance(
        result.jobs[0].tick_counts, dict
    )  # handler loaded via DI
    for job in result.jobs:
        if job.finish_time is None:
            continue
        assert sum(job.tick_counts.values()) == (
            job.finish_time - job.release_time
        )


def test_push_through_and_ceiling_blocking_not_miscounted_as_interference(
) -> None:
    # L elevated (effective high) but lower base; M ready and not blocked.
    job_l = _make_job(
        "L",
        base_priority=1,
        effective_priority=3,
    )
    job_m = _make_job(
        "M",
        base_priority=2,
        effective_priority=2,
        blocked_on=None,
    )

    category = classify_tick_for_job(
        job_m,
        running_job=job_l,
        is_overhead=False,
        scheduler=SchedulerType.RM,
        mutexes={},
    )

    assert category == TickCategory.CEILING_OR_PUSH_THROUGH_BLOCKING
    assert category != TickCategory.INTERFERENCE

    job_m.tick_counts[category] += 1
    job_m.tick_counts[TickCategory.DIRECT_BLOCKING] += 2
    assert observed_blocking(job_m) == 3


def test_pathfinder_inversion_ticks_and_inversion_miss() -> None:
    # Classic Pathfinder under NONE:
    # L holds S; H blocks on S; M preempts L → inversion on H.
    task_l = Task(
        id="L",
        C=5,
        T=20,
        D=20,
        phase=0,
        sections=(CriticalSection(offset=0, length=4, resource_id="S"),),
    )
    task_h = Task(
        id="H",
        C=2,
        T=8,
        D=5,
        phase=1,
        sections=(CriticalSection(offset=0, length=1, resource_id="S"),),
    )
    task_m = Task(
        id="M",
        C=3,
        T=12,
        D=12,
        phase=2,
    )

    result = Simulator(
        _make_config(
            [task_l, task_h, task_m],
            duration=20,
        )
    ).run()

    job_h = next(
        job for job in result.jobs
        if job.task_id == "H" and job.job_index == 0
    )

    assert job_h.tick_counts[TickCategory.INVERSION] > 0
    assert job_h.missed is True

    apply_miss_causes(
        result,
        admission_accepted=False,
        total_utilization=5 / 20 + 2 / 8 + 3 / 12,
    )
    assert job_h.miss_cause == MissCause.INVERSION_MISS

    summary = summarize_jobs_by_task(result)
    assert summary["H"]["total_inversion_ticks"] > 0
    assert summary["H"]["miss_causes"].get("INVERSION_MISS", 0) >= 1


def test_edf_equal_deadline_tie_counts_as_interference() -> None:
    winner = _make_job(
        "A",
        abs_deadline=10,
        base_priority=1,
    )
    loser = _make_job(
        "B",
        abs_deadline=10,
        base_priority=1,
    )

    category = classify_tick_for_job(
        loser,
        running_job=winner,
        is_overhead=False,
        scheduler=SchedulerType.EDF,
        mutexes={},
    )
    assert category == TickCategory.INTERFERENCE


def test_overhead_tick_attributed_to_overhead() -> None:
    job = _make_job("A", base_priority=2)
    category = classify_tick_for_job(
        job,
        running_job=None,
        is_overhead=True,
        scheduler=SchedulerType.RM,
        mutexes={},
    )
    assert category == TickCategory.OVERHEAD

    handler = create_attribution_handler(
        _make_config([Task(id="A", C=1, T=5, D=5)], overhead_epsilon=1)
    )
    assert isinstance(handler, AttributionHandler)

    record = handler.record_tick(
        tick=0,
        active_jobs=[job],
        running_job=job,
        is_overhead=True,
        system_ceiling=0,
        mutexes={},
        scheduler=SchedulerType.RM,
    )
    assert record.is_overhead is True
    assert record.running_job_id is None
    assert job.tick_counts[TickCategory.OVERHEAD] == 1


def test_all_five_miss_causes_reachable_and_exhaustive() -> None:
    duration = 20
    rel_deadline = 5

    # 1) INVERSION_MISS: inv > 0 and obs_resp - inv <= D
    job_inv = _make_job(
        "inv",
        release_time=0,
        abs_deadline=rel_deadline,
        finish_time=8,
        missed=True,
        wcet=2,
        actual_exec=2,
    )
    job_inv.tick_counts[TickCategory.INVERSION] = 4
    assert classify_miss_cause(
        job_inv,
        duration=duration,
        admission_accepted=False,
        total_utilization=0.5,
        overhead_epsilon=0,
    ) == MissCause.INVERSION_MISS

    # 2) MIXED_OVERLOAD_AND_INVERSION: inv > 0 but still late without inv
    job_mixed = _make_job(
        "mixed",
        release_time=0,
        abs_deadline=rel_deadline,
        finish_time=12,
        missed=True,
        wcet=2,
        actual_exec=2,
    )
    job_mixed.tick_counts[TickCategory.INVERSION] = 3
    assert classify_miss_cause(
        job_mixed,
        duration=duration,
        admission_accepted=False,
        total_utilization=0.5,
        overhead_epsilon=0,
    ) == MissCause.MIXED_OVERLOAD_AND_INVERSION

    # 3) OVERRUN_OR_OVERHEAD_MISS
    job_overrun = _make_job(
        "over",
        release_time=0,
        abs_deadline=rel_deadline,
        finish_time=8,
        missed=True,
        wcet=2,
        actual_exec=4,
    )
    assert classify_miss_cause(
        job_overrun,
        duration=duration,
        admission_accepted=True,
        total_utilization=0.5,
        overhead_epsilon=0,
    ) == MissCause.OVERRUN_OR_OVERHEAD_MISS

    job_overhead = _make_job(
        "oh",
        release_time=0,
        abs_deadline=rel_deadline,
        finish_time=8,
        missed=True,
        wcet=2,
        actual_exec=2,
    )
    assert classify_miss_cause(
        job_overhead,
        duration=duration,
        admission_accepted=True,
        total_utilization=0.5,
        overhead_epsilon=1,
    ) == MissCause.OVERRUN_OR_OVERHEAD_MISS

    # 4) OVERLOAD_MISS
    job_overload = _make_job(
        "u",
        release_time=0,
        abs_deadline=rel_deadline,
        finish_time=8,
        missed=True,
        wcet=2,
        actual_exec=2,
    )
    assert classify_miss_cause(
        job_overload,
        duration=duration,
        admission_accepted=False,
        total_utilization=1.2,
        overhead_epsilon=0,
    ) == MissCause.OVERLOAD_MISS

    # 5) SCHEDULABILITY_OR_BLOCKING_MISS
    job_sched = _make_job(
        "sched",
        release_time=0,
        abs_deadline=rel_deadline,
        finish_time=8,
        missed=True,
        wcet=2,
        actual_exec=2,
    )
    assert classify_miss_cause(
        job_sched,
        duration=duration,
        admission_accepted=False,
        total_utilization=0.9,
        overhead_epsilon=0,
    ) == MissCause.SCHEDULABILITY_OR_BLOCKING_MISS

    # Direct blocking vs inversion distinction for completeness
    holder = _make_job("L", base_priority=1)
    blocked = _make_job(
        "H",
        base_priority=3,
        blocked_on="S",
    )
    mutexes = {"S": Mutex(id="S", owner=holder)}
    assert classify_tick_for_job(
        blocked,
        running_job=holder,
        is_overhead=False,
        scheduler=SchedulerType.RM,
        mutexes=mutexes,
    ) == TickCategory.DIRECT_BLOCKING
