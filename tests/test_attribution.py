"""Tests for exhaustive per-tick attribution and miss-cause classification."""

from __future__ import annotations

import pytest

from sim.attribution import (
    AttributionHandler,
    apply_miss_causes,
    classify_miss_cause,
    classify_tick_for_job,
    create_attribution_handler,
    has_higher_base_priority,
    observed_blocking,
    summarize_jobs_by_task,
)
from sim.engine import Simulator
from sim.models import (
    CriticalSection,
    Job,
    MissCause,
    Mutex,
    OverloadPolicy,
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
    overload_policy: OverloadPolicy = OverloadPolicy.CONTINUE,
) -> ScenarioConfig:
    return ScenarioConfig(
        name="attribution_test",
        duration=duration,
        scheduler=scheduler,
        protocol=protocol,
        tasks=tasks,
        overhead_epsilon=overhead_epsilon,
        overload_policy=overload_policy,
        seed=42,
    )


def test_tick_accounting_identity_exact_sum() -> None:
    tasks = [
        Task(id="A", C=2, T=5, D=5),
        Task(id="B", C=2, T=10, D=10),
    ]
    for overhead_epsilon in (0, 1):
        result = Simulator(
            _make_config(tasks, duration=15, overhead_epsilon=overhead_epsilon)
        ).run()

        assert isinstance(result.jobs[0].tick_counts, dict)
        for job in result.jobs:
            if job.finish_time is not None:
                assert sum(job.tick_counts.values()) == (
                    job.finish_time - job.release_time
                )
            else:
                assert sum(job.tick_counts.values()) == (
                    result.config.duration - job.release_time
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


@pytest.mark.parametrize(
    ("scheduler", "protocol"),
    [
        (SchedulerType.RM, ProtocolType.PIP),
        (SchedulerType.RM, ProtocolType.ICPP),
        (SchedulerType.RM, ProtocolType.SRP),
        (SchedulerType.EDF, ProtocolType.SRP),
    ],
)
def test_push_through_and_ceiling_blocking_end_to_end_with_protocols(
    scheduler: SchedulerType,
    protocol: ProtocolType,
) -> None:
    pytest.importorskip("sim.protocols")
    tasks = [
        Task(
            id="H",
            C=3,
            T=20,
            D=10,
            phase=1,
            sections=(CriticalSection(offset=1, length=1, resource_id="BUS"),),
        ),
        Task(id="M", C=6, T=30, D=30, phase=2),
        Task(
            id="L",
            C=6,
            T=40,
            D=40,
            phase=0,
            sections=(CriticalSection(offset=0, length=5, resource_id="BUS"),),
        ),
    ]
    result = Simulator(
        _make_config(tasks, scheduler=scheduler, protocol=protocol, duration=40)
    ).run()

    job_m = next(j for j in result.jobs if j.task_id == "M" and j.job_index == 0)
    assert job_m.tick_counts[TickCategory.CEILING_OR_PUSH_THROUGH_BLOCKING] > 0
    assert observed_blocking(job_m) > 0
    assert all(
        job.tick_counts[TickCategory.INVERSION] == 0 for job in result.jobs
    )
    for job in result.jobs:
        if job.finish_time is not None:
            assert sum(job.tick_counts.values()) == (
                job.finish_time - job.release_time
            )


def test_pathfinder_inversion_ticks_and_inversion_miss() -> None:
    # Classic Pathfinder under NONE:
    # L holds S; H blocks on S; M preempts L -> inversion on H.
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


def test_aborted_pathfinder_job_classified_as_inversion_miss() -> None:
    # Under OverloadPolicy.ABORT, H_0 is aborted at abs_deadline=6 (finish_time=None)
    # even when total simulation duration is long (100 ticks).
    tasks = [
        Task(
            id="L",
            C=5,
            T=40,
            D=40,
            phase=0,
            sections=(CriticalSection(offset=0, length=4, resource_id="S"),),
        ),
        Task(
            id="H",
            C=2,
            T=20,
            D=5,
            phase=1,
            sections=(CriticalSection(offset=0, length=1, resource_id="S"),),
        ),
        Task(id="M", C=3, T=30, D=30, phase=2),
    ]
    result = Simulator(
        _make_config(
            tasks,
            duration=100,
            overload_policy=OverloadPolicy.ABORT,
        )
    ).run()

    job_h0 = next(
        job for job in result.jobs if job.task_id == "H" and job.job_index == 0
    )
    assert job_h0.missed is True
    assert job_h0.finish_time is None
    assert sum(job_h0.tick_counts.values()) == (
        job_h0.abs_deadline - job_h0.release_time
    )
    assert job_h0.tick_counts[TickCategory.INVERSION] == 3

    apply_miss_causes(result, admission_accepted=False)
    assert job_h0.miss_cause == MissCause.INVERSION_MISS


def test_same_task_overload_backlog_counts_as_interference() -> None:
    # Two active jobs of the same task under RM overload must classify the
    # newer job waiting on the earlier job as INTERFERENCE, never blocking.
    earlier = _make_job(
        "L", job_index=0, release_time=0, abs_deadline=10, base_priority=1
    )
    later = _make_job(
        "L", job_index=1, release_time=10, abs_deadline=20, base_priority=1
    )
    assert has_higher_base_priority(earlier, later, SchedulerType.RM) is True
    assert (
        classify_tick_for_job(
            later,
            running_job=earlier,
            is_overhead=False,
            scheduler=SchedulerType.RM,
            mutexes={},
        )
        == TickCategory.INTERFERENCE
    )

    # End-to-end lock-free overload scenario under RM + CONTINUE:
    # zero mutexes -> observed_blocking must be 0 for every job.
    overload_tasks = [
        Task(id="H", C=4, T=5, D=5),
        Task(id="L", C=4, T=6, D=6),
    ]
    result = Simulator(
        _make_config(overload_tasks, scheduler=SchedulerType.RM, duration=20)
    ).run()
    assert all(observed_blocking(job) == 0 for job in result.jobs)
    apply_miss_causes(result, admission_accepted=False)
    assert any(job.miss_cause == MissCause.OVERLOAD_MISS for job in result.jobs)


def test_higher_priority_overrun_causes_overrun_miss_on_victim() -> None:
    # Admission-accepted RM set (T_H=6 < T_L=8, U = 2/6 + 3/8 = 0.71 <= 1.0,
    # overhead_epsilon = 0): H overruns its WCET (2 -> 6), causing L (within
    # its WCET 3) to miss its deadline at t=8.
    tasks = [
        Task(id="H", C=2, T=6, D=6),
        Task(id="L", C=3, T=8, D=8),
    ]

    def overrun_h(task: Task, job_index: int, rng: object) -> int:
        if task.id == "H" and job_index == 0:
            return 6
        return task.C

    result = Simulator(
        _make_config(tasks, scheduler=SchedulerType.RM, duration=12),
        exec_time_fn=overrun_h,
    ).run()
    result.admission_accepted = True

    job_l0 = next(
        job for job in result.jobs if job.task_id == "L" and job.job_index == 0
    )
    assert job_l0.missed is True
    assert job_l0.actual_exec == job_l0.wcet

    # apply_miss_causes defaults admission_accepted & total_utilization from result.
    apply_miss_causes(result)
    assert job_l0.miss_cause == MissCause.OVERRUN_OR_OVERHEAD_MISS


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
