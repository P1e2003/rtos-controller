from __future__ import annotations

import pytest

from sim.engine import ScenarioConfig, Simulator
from sim.models import (
    CriticalSection,
    Job,
    OverloadPolicy,
    ProtocolType,
    SchedulerType,
    Task,
    TickCategory,
)
from sim.protocols import build_mutexes, create_protocol_handler


def _make_job(
    task_id: str,
    base_priority: int,
    preemption_level: int | None = None,
    wcet: int = 4,
    deadline: int = 20,
    release_time: int = 0,
    job_index: int = 0,
) -> Job:
    level = preemption_level if preemption_level is not None else base_priority
    return Job(
        task_id=task_id,
        job_index=job_index,
        release_time=release_time,
        abs_deadline=release_time + deadline,
        wcet=wcet,
        actual_exec=wcet,
        remaining_exec=wcet,
        base_priority=base_priority,
        effective_priority=base_priority,
        preemption_level=level,
    )


def _mars_pathfinder_tasks() -> list[Task]:
    """Staggered Mars Pathfinder scenario where NONE causes H to miss its deadline."""
    return [
        Task(
            id="H",
            C=3,
            T=20,
            D=10,
            phase=1,
            bcet=3,
            sections=(CriticalSection(offset=1, length=1, resource_id="BUS"),),
        ),
        Task(id="M", C=6, T=30, D=30, phase=2, bcet=6),
        Task(
            id="L",
            C=6,
            T=40,
            D=40,
            phase=0,
            bcet=6,
            sections=(CriticalSection(offset=0, length=5, resource_id="BUS"),),
        ),
    ]


def test_none_allows_pathfinder_priority_inversion() -> None:
    tasks = _mars_pathfinder_tasks()
    mutexes = build_mutexes(tasks, {"H": 3, "M": 2, "L": 1})
    handler = create_protocol_handler(ProtocolType.NONE, SchedulerType.RM)

    job_h = _make_job("H", base_priority=30, preemption_level=3)
    job_m = _make_job("M", base_priority=20, preemption_level=2)
    job_l = _make_job("L", base_priority=10, preemption_level=1)

    acquired_l, delta_l = handler.try_acquire(job_l, "BUS", mutexes)
    assert (acquired_l, delta_l) == (True, 0)
    assert job_l.effective_priority == 10

    # Re-acquiring an already-owned mutex must succeed without self-blocking.
    assert handler.try_acquire(job_l, "BUS", mutexes) == (True, 0)
    assert job_l.blocked_on is None

    acquired_h, delta_h = handler.try_acquire(job_h, "BUS", mutexes)
    assert (acquired_h, delta_h) == (False, 0)
    assert job_h.blocked_on == "BUS"
    assert job_l.effective_priority == 10
    assert job_m.effective_priority > job_l.effective_priority
    assert handler.system_ceiling(mutexes) == 0

    # Non-owner release must be a no-op and must not wake waiters.
    assert handler.release(job_m, "BUS", mutexes) == 0
    assert mutexes["BUS"].owner is job_l
    assert job_h.blocked_on == "BUS"

    # End-to-end: under RM + NONE, M preempts L while H waits, causing H_0 to miss.
    result = Simulator(
        ScenarioConfig(
            name="pathfinder_rm_none",
            duration=40,
            scheduler=SchedulerType.RM,
            protocol=ProtocolType.NONE,
            tasks=tasks,
        )
    ).run()
    h0 = next(j for j in result.jobs if j.task_id == "H" and j.job_index == 0)
    assert h0.missed is True
    m_ticks_during_h0 = [
        rec.tick
        for rec in result.trace
        if 2 <= rec.tick < 11 and rec.running_task_id == "M"
    ]
    assert len(m_ticks_during_h0) == 6


def test_pip_elevates_holder_and_restores_on_unlock() -> None:
    tasks = _mars_pathfinder_tasks()
    mutexes = build_mutexes(tasks, {"H": 3, "M": 2, "L": 1})
    handler = create_protocol_handler(ProtocolType.PIP, SchedulerType.RM)

    job_h = _make_job("H", base_priority=30, preemption_level=3)
    job_m = _make_job("M", base_priority=20, preemption_level=2)
    job_l = _make_job("L", base_priority=10, preemption_level=1)

    assert handler.try_acquire(job_l, "BUS", mutexes) == (True, 0)
    acquired_h, delta = handler.try_acquire(job_h, "BUS", mutexes)
    assert acquired_h is False
    assert delta == 1
    assert job_l.effective_priority == 30
    assert job_l.effective_priority > job_m.effective_priority

    # Non-owner release must not alter ownership or wake waiters.
    assert handler.release(job_m, "BUS", mutexes) == 0
    assert mutexes["BUS"].owner is job_l
    assert job_h.blocked_on == "BUS"

    release_delta = handler.release(job_l, "BUS", mutexes)
    assert release_delta == 1
    assert job_l.effective_priority == 10
    assert job_h.blocked_on is None
    assert mutexes["BUS"].owner is None
    assert mutexes["BUS"].wait_queue == []

    with pytest.raises(ValueError, match="Unknown resource"):
        handler.try_acquire(job_l, "MISSING", mutexes)


def test_icpp_elevates_immediately_upon_lock() -> None:
    tasks = [
        Task(
            id="H",
            C=2,
            T=10,
            D=10,
            sections=(CriticalSection(offset=0, length=1, resource_id="S"),),
        ),
        Task(id="M", C=3, T=15, D=15),
        Task(
            id="L",
            C=4,
            T=30,
            D=30,
            sections=(CriticalSection(offset=0, length=2, resource_id="S"),),
        ),
    ]
    mutexes = build_mutexes(tasks, {"H": 30, "M": 20, "L": 10})
    handler = create_protocol_handler(ProtocolType.ICPP, SchedulerType.RM)

    job_m = _make_job("M", base_priority=15, preemption_level=20)
    job_l = _make_job("L", base_priority=5, preemption_level=10)

    acquired_l, delta = handler.try_acquire(job_l, "S", mutexes)
    assert acquired_l is True
    assert delta == 1
    assert job_l.effective_priority == 30
    assert job_l.effective_priority > job_m.base_priority
    assert handler.system_ceiling(mutexes) == 0

    release_delta = handler.release(job_l, "S", mutexes)
    assert release_delta == 1
    assert job_l.effective_priority == 5

    with pytest.raises(ValueError, match="ICPP is for Fixed-Priority"):
        create_protocol_handler(ProtocolType.ICPP, SchedulerType.EDF)


def test_srp_system_ceiling_gates_edf_preemption() -> None:
    tasks = [
        Task(
            id="H",
            C=2,
            T=10,
            D=10,
            phase=1,
            sections=(CriticalSection(offset=0, length=1, resource_id="R1"),),
        ),
        Task(
            id="L",
            C=5,
            T=30,
            D=30,
            phase=0,
            sections=(CriticalSection(offset=0, length=4, resource_id="R1"),),
        ),
    ]
    mutexes = build_mutexes(tasks, {"H": 2, "L": 1})
    handler = create_protocol_handler(ProtocolType.SRP, SchedulerType.EDF)

    job_h = _make_job("H", base_priority=2, preemption_level=2, deadline=10)
    job_l = _make_job("L", base_priority=1, preemption_level=1, deadline=30)

    acquired_l, delta_l = handler.try_acquire(job_l, "R1", mutexes)
    assert (acquired_l, delta_l) == (True, 0)
    assert handler.system_ceiling(mutexes) == 2
    assert job_h.preemption_level <= handler.system_ceiling(mutexes)

    handler.release(job_l, "R1", mutexes)
    assert handler.system_ceiling(mutexes) == 0
    assert job_h.preemption_level > handler.system_ceiling(mutexes)
    assert handler.try_acquire(job_h, "R1", mutexes) == (True, 0)
    assert job_h.blocked_on is None
    assert mutexes["R1"].wait_queue == []

    # End-to-end EDF + SRP: L acquires R1 at offset=0 (executed==0), does not stall,
    # gates H until R1 is released at t=4, and H finishes without blocking or missing.
    result = Simulator(
        ScenarioConfig(
            name="edf_srp_gate",
            duration=12,
            scheduler=SchedulerType.EDF,
            protocol=ProtocolType.SRP,
            tasks=tasks,
        )
    ).run()
    assert [rec.running_task_id for rec in result.trace[:6]] == [
        "L",
        "L",
        "L",
        "L",
        "H",
        "H",
    ]
    assert [rec.system_ceiling for rec in result.trace[:6]] == [2, 2, 2, 2, 2, 0]
    assert all(not job.missed for job in result.jobs)


def test_srp_prevents_chain_blocking() -> None:
    tasks = [
        Task(
            id="H",
            C=3,
            T=15,
            D=15,
            phase=2,
            sections=(
                CriticalSection(offset=0, length=1, resource_id="R1"),
                CriticalSection(offset=1, length=1, resource_id="R2"),
            ),
        ),
        Task(
            id="L1",
            C=4,
            T=25,
            D=25,
            phase=1,
            sections=(CriticalSection(offset=0, length=3, resource_id="R1"),),
        ),
        Task(
            id="L2",
            C=4,
            T=40,
            D=40,
            phase=0,
            sections=(CriticalSection(offset=0, length=3, resource_id="R2"),),
        ),
    ]
    result = Simulator(
        ScenarioConfig(
            name="edf_srp_no_chain_blocking",
            duration=15,
            scheduler=SchedulerType.EDF,
            protocol=ProtocolType.SRP,
            tasks=tasks,
        )
    ).run()

    # L2 locks R2 at t=0 raising system ceiling to 3, preventing L1 from starting at t=1.
    # H arrives at t=2, waits only for the remaining 1 tick of L2's critical section,
    # then runs immediately at t=3..5 without being chain-blocked by L1.
    assert [rec.running_task_id for rec in result.trace[:6]] == [
        "L2",
        "L2",
        "L2",
        "H",
        "H",
        "H",
    ]
    h0 = next(j for j in result.jobs if j.task_id == "H" and j.job_index == 0)
    assert h0.finish_time == 6
    assert h0.blocked_on is None
    assert all(not job.missed for job in result.jobs)


def test_abort_cleanup_restores_ceiling_and_wakes_waiters() -> None:
    tasks = [
        Task(
            id="H1",
            C=2,
            T=10,
            D=10,
            sections=(CriticalSection(offset=0, length=1, resource_id="R1"),),
        ),
        Task(
            id="H2",
            C=2,
            T=12,
            D=12,
            sections=(CriticalSection(offset=0, length=1, resource_id="R1"),),
        ),
        Task(
            id="L",
            C=4,
            T=20,
            D=20,
            sections=(CriticalSection(offset=0, length=2, resource_id="R1"),),
        ),
    ]
    mutexes = build_mutexes(tasks, {"H1": 3, "H2": 2, "L": 1})
    srp_handler = create_protocol_handler(ProtocolType.SRP, SchedulerType.EDF)

    job_l = _make_job("L", base_priority=10, preemption_level=1)
    job_h1 = _make_job("H1", base_priority=30, preemption_level=3)
    job_h2 = _make_job("H2", base_priority=20, preemption_level=2)

    assert srp_handler.try_acquire(job_l, "R1", mutexes) == (True, 0)
    assert srp_handler.system_ceiling(mutexes) == 3

    mutexes["R1"].wait_queue.extend([job_h1, job_h2])
    job_h1.blocked_on = "R1"
    job_h2.blocked_on = "R1"

    srp_handler.on_job_abort(job_l, mutexes)
    assert mutexes["R1"].owner is None
    assert "R1" not in job_l.held_resources
    assert srp_handler.system_ceiling(mutexes) == 0
    assert job_h1.blocked_on is None
    assert job_h2.blocked_on is None
    assert mutexes["R1"].wait_queue == []

    # Under PIP, aborting a blocked high-priority waiter must restore the owner's priority.
    pip_mutexes = build_mutexes(tasks, {"H1": 3, "H2": 2, "L": 1})
    pip_handler = create_protocol_handler(ProtocolType.PIP, SchedulerType.RM)
    pip_l = _make_job("L", base_priority=10, preemption_level=1)
    pip_h1 = _make_job("H1", base_priority=30, preemption_level=3)
    assert pip_handler.try_acquire(pip_l, "R1", pip_mutexes) == (True, 0)
    assert pip_handler.try_acquire(pip_h1, "R1", pip_mutexes) == (False, 1)
    assert pip_l.effective_priority == 30

    abort_delta = pip_handler.on_job_abort(pip_h1, pip_mutexes)
    assert abort_delta == 1
    assert pip_l.effective_priority == 10
    assert pip_h1.blocked_on is None
    assert pip_mutexes["R1"].wait_queue == []

    # End-to-end OverloadPolicy.ABORT: aborting Waiter #1 on release tick must not strand Waiter #2.
    abort_tasks = [
        Task(
            id="H1",
            C=2,
            T=30,
            D=3,
            phase=1,
            sections=(CriticalSection(offset=0, length=2, resource_id="R1"),),
        ),
        Task(
            id="H2",
            C=2,
            T=30,
            D=15,
            phase=2,
            sections=(CriticalSection(offset=0, length=1, resource_id="R1"),),
        ),
        Task(
            id="L",
            C=5,
            T=40,
            D=40,
            phase=0,
            sections=(CriticalSection(offset=0, length=4, resource_id="R1"),),
        ),
    ]
    abort_result = Simulator(
        ScenarioConfig(
            name="abort_waiter_does_not_strand_second_waiter",
            duration=15,
            scheduler=SchedulerType.RM,
            protocol=ProtocolType.PIP,
            overload_policy=OverloadPolicy.ABORT,
            tasks=abort_tasks,
        )
    ).run()
    h1_job = next(j for j in abort_result.jobs if j.task_id == "H1")
    h2_job = next(j for j in abort_result.jobs if j.task_id == "H2")
    assert h1_job.missed is True
    assert h2_job.missed is False
    assert h2_job.finish_time is not None

    with pytest.raises(ValueError, match="PIP is not supported with EDF"):
        create_protocol_handler(ProtocolType.PIP, SchedulerType.EDF)


@pytest.mark.parametrize(
    ("scheduler", "protocol", "expect_priority_changes"),
    [
        (SchedulerType.RM, ProtocolType.PIP, True),
        (SchedulerType.RM, ProtocolType.ICPP, True),
        (SchedulerType.RM, ProtocolType.SRP, False),
        (SchedulerType.EDF, ProtocolType.SRP, False),
    ],
)
def test_mars_pathfinder_zero_inversion_and_zero_misses(
    scheduler: SchedulerType,
    protocol: ProtocolType,
    expect_priority_changes: bool,
) -> None:
    config = ScenarioConfig(
        name=f"pathfinder_{scheduler.value}_{protocol.value}",
        duration=40,
        scheduler=scheduler,
        protocol=protocol,
        tasks=_mars_pathfinder_tasks(),
    )
    result = Simulator(config).run()

    inversion_ticks = sum(
        job.tick_counts.get(TickCategory.INVERSION, 0) for job in result.jobs
    )
    missed_jobs = sum(1 for job in result.jobs if job.missed)

    assert inversion_ticks == 0
    assert missed_jobs == 0

    # H_0 arrives at t=1 and must complete by its deadline t=11 without M preempting L's CS.
    h0 = next(j for j in result.jobs if j.task_id == "H" and j.job_index == 0)
    assert h0.finish_time is not None and h0.finish_time <= h0.abs_deadline
    m_ticks_before_h0_finish = [
        rec.tick
        for rec in result.trace
        if 2 <= rec.tick < h0.finish_time and rec.running_task_id == "M"
    ]
    assert m_ticks_before_h0_finish == []

    if expect_priority_changes:
        assert result.priority_changes >= 2
    else:
        assert result.priority_changes == 0
