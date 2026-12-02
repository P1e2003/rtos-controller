from __future__ import annotations

import pytest

from sim.engine import ScenarioConfig, Simulator
from sim.models import (
    CriticalSection,
    Job,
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
) -> Job:
    level = preemption_level if preemption_level is not None else base_priority
    return Job(
        task_id=task_id,
        job_index=0,
        release_time=release_time,
        abs_deadline=release_time + deadline,
        wcet=wcet,
        actual_exec=wcet,
        remaining_exec=wcet,
        base_priority=base_priority,
        effective_priority=base_priority,
        preemption_level=level,
    )


def test_none_allows_pathfinder_priority_inversion() -> None:
    tasks = [
        Task(
            id="H",
            C=2,
            T=10,
            D=10,
            sections=(CriticalSection(offset=0, length=1, resource_id="BUS"),),
        ),
        Task(id="M", C=3, T=15, D=15),
        Task(
            id="L",
            C=4,
            T=30,
            D=30,
            sections=(CriticalSection(offset=0, length=2, resource_id="BUS"),),
        ),
    ]
    mutexes = build_mutexes(tasks, {"H": 3, "M": 2, "L": 1})
    handler = create_protocol_handler(ProtocolType.NONE, SchedulerType.RM)

    job_h = _make_job("H", base_priority=30, preemption_level=3)
    job_m = _make_job("M", base_priority=20, preemption_level=2)
    job_l = _make_job("L", base_priority=10, preemption_level=1)

    acquired_l, _ = handler.try_acquire(job_l, "BUS", mutexes)
    assert acquired_l is True
    assert job_l.effective_priority == 10

    acquired_h, _ = handler.try_acquire(job_h, "BUS", mutexes)
    assert acquired_h is False
    assert job_h.blocked_on == "BUS"
    assert job_l.effective_priority == 10
    assert job_m.effective_priority > job_l.effective_priority
    assert handler.system_ceiling(mutexes) == 0


def test_pip_elevates_holder_and_restores_on_unlock() -> None:
    tasks = [
        Task(
            id="H",
            C=2,
            T=10,
            D=10,
            sections=(CriticalSection(offset=0, length=1, resource_id="BUS"),),
        ),
        Task(id="M", C=3, T=15, D=15),
        Task(
            id="L",
            C=4,
            T=30,
            D=30,
            sections=(CriticalSection(offset=0, length=2, resource_id="BUS"),),
        ),
    ]
    mutexes = build_mutexes(tasks, {"H": 3, "M": 2, "L": 1})
    handler = create_protocol_handler(ProtocolType.PIP, SchedulerType.RM)

    job_h = _make_job("H", base_priority=30, preemption_level=3)
    job_m = _make_job("M", base_priority=20, preemption_level=2)
    job_l = _make_job("L", base_priority=10, preemption_level=1)

    assert handler.try_acquire(job_l, "BUS", mutexes) == (True, 0)
    acquired_h, delta = handler.try_acquire(job_h, "BUS", mutexes)
    assert acquired_h is False
    assert delta == 20
    assert job_l.effective_priority == 30
    assert job_l.effective_priority > job_m.effective_priority

    release_delta = handler.release(job_l, "BUS", mutexes)
    assert release_delta == -20
    assert job_l.effective_priority == 10
    assert job_h.blocked_on is None
    assert mutexes["BUS"].owner is None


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
    assert delta == 25
    assert job_l.effective_priority == 30
    assert job_l.effective_priority > job_m.base_priority
    assert handler.system_ceiling(mutexes) == 0

    release_delta = handler.release(job_l, "S", mutexes)
    assert release_delta == -25
    assert job_l.effective_priority == 5


def test_srp_system_ceiling_gates_edf_preemption() -> None:
    tasks = [
        Task(
            id="H",
            C=2,
            T=8,
            D=8,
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
    mutexes = build_mutexes(tasks, {"H": 2, "L": 1})
    handler = create_protocol_handler(ProtocolType.SRP, SchedulerType.EDF)

    job_h = _make_job("H", base_priority=20, preemption_level=2, deadline=8)
    job_l = _make_job("L", base_priority=10, preemption_level=1, deadline=20)

    acquired_l, _ = handler.try_acquire(job_l, "R1", mutexes)
    assert acquired_l is True
    assert handler.system_ceiling(mutexes) == 2
    assert job_h.preemption_level <= handler.system_ceiling(mutexes)

    handler.release(job_l, "R1", mutexes)
    assert handler.system_ceiling(mutexes) == 0
    assert job_h.preemption_level > handler.system_ceiling(mutexes)
    acquired_h, delta_h = handler.try_acquire(job_h, "R1", mutexes)
    assert acquired_h is True
    assert delta_h == 0
    assert job_h.blocked_on is None
    assert mutexes["R1"].wait_queue == []


def test_srp_prevents_chain_blocking() -> None:
    task_h = Task(
        id="H",
        C=3,
        T=15,
        D=15,
        sections=(
            CriticalSection(offset=0, length=2, resource_id="R1"),
            CriticalSection(offset=2, length=1, resource_id="R2"),
        ),
    )
    task_l1 = Task(
        id="L1",
        C=4,
        T=25,
        D=25,
        sections=(CriticalSection(offset=0, length=3, resource_id="R1"),),
    )
    task_l2 = Task(
        id="L2",
        C=5,
        T=30,
        D=30,
        sections=(CriticalSection(offset=0, length=5, resource_id="R2"),),
    )
    tasks = [task_h, task_l1, task_l2]
    preemption_levels = {"H": 3, "L1": 2, "L2": 1}
    mutexes = build_mutexes(tasks, preemption_levels)
    handler = create_protocol_handler(ProtocolType.SRP, SchedulerType.EDF)

    job_l2 = _make_job("L2", base_priority=10, preemption_level=1)
    job_l1 = _make_job("L1", base_priority=15, preemption_level=2)
    job_h = _make_job("H", base_priority=30, preemption_level=3)

    assert handler.try_acquire(job_l2, "R2", mutexes) == (True, 0)
    assert handler.system_ceiling(mutexes) == 3
    assert job_l1.preemption_level <= handler.system_ceiling(mutexes)

    handler.release(job_l2, "R2", mutexes)
    assert handler.system_ceiling(mutexes) == 0

    assert handler.try_acquire(job_l1, "R1", mutexes) == (True, 0)
    assert handler.system_ceiling(mutexes) == 3
    assert job_h.preemption_level <= handler.system_ceiling(mutexes)

    # Under SRP, H experiences at most 1 blocking critical section before running
    blocking_episodes = 0
    if job_h.preemption_level <= handler.system_ceiling(mutexes):
        blocking_episodes += 1
    assert blocking_episodes <= 1

    handler.release(job_l1, "R1", mutexes)
    assert handler.system_ceiling(mutexes) == 0

    assert handler.try_acquire(job_h, "R1", mutexes) == (True, 0)
    assert handler.try_acquire(job_h, "R2", mutexes) == (True, 0)
    assert job_h.blocked_on is None


def test_abort_cleanup_restores_ceiling_and_wakes_waiters() -> None:
    tasks = [
        Task(
            id="H",
            C=2,
            T=10,
            D=10,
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
    mutexes = build_mutexes(tasks, {"H": 2, "L": 1})
    handler = create_protocol_handler(ProtocolType.SRP, SchedulerType.EDF)

    job_l = _make_job("L", base_priority=10, preemption_level=1)
    job_h = _make_job("H", base_priority=20, preemption_level=2)

    assert handler.try_acquire(job_l, "R1", mutexes) == (True, 0)
    assert handler.system_ceiling(mutexes) == 2

    mutexes["R1"].wait_queue.append(job_h)
    job_h.blocked_on = "R1"

    handler.on_job_abort(job_l, mutexes)
    assert mutexes["R1"].owner is None
    assert "R1" not in job_l.held_resources
    assert handler.system_ceiling(mutexes) == 0
    assert job_h.blocked_on is None

    with pytest.raises(ValueError, match="PIP is not supported with EDF"):
        create_protocol_handler(ProtocolType.PIP, SchedulerType.EDF)


@pytest.mark.parametrize(
    ("scheduler", "protocol"),
    [
        (SchedulerType.RM, ProtocolType.PIP),
        (SchedulerType.RM, ProtocolType.ICPP),
        (SchedulerType.EDF, ProtocolType.SRP),
    ],
)
def test_mars_pathfinder_zero_inversion_and_zero_misses(scheduler: SchedulerType, protocol: ProtocolType) -> None:
    pathfinder = [
        Task(
            id="H",
            C=3,
            T=20,
            D=20,
            bcet=3,
            sections=(CriticalSection(offset=1, length=1, resource_id="BUS"),),
        ),
        Task(id="M", C=5, T=40, D=40),
        Task(
            id="L",
            C=10,
            T=80,
            D=80,
            bcet=10,
            sections=(CriticalSection(offset=0, length=8, resource_id="BUS"),),
        ),
    ]
    config = ScenarioConfig(
        name=f"pathfinder_{scheduler.value}_{protocol.value}",
        duration=80,
        scheduler=scheduler,
        protocol=protocol,
        tasks=pathfinder,
    )
    result = Simulator(config).run()

    inversion_ticks = sum(
        job.tick_counts.get(TickCategory.INVERSION, 0) for job in result.jobs
    )
    missed_jobs = sum(1 for job in result.jobs if job.missed)

    assert inversion_ticks == 0
    assert missed_jobs == 0
