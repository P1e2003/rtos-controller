
"""Deterministic randomized soundness tests for admission and simulation.

Issue #10: compare admission-control guarantees against actual tick-level
simulation for RM/PIP, RM/ICPP, DM/PIP, DM/ICPP, and EDF/SRP.
"""

from __future__ import annotations

import random
from math import lcm

import pytest

from sim.admission import check_admission
from sim.attribution import observed_blocking
from sim.engine import Simulator
from sim.models import (
    CriticalSection,
    ProtocolType,
    ScenarioConfig,
    SchedulerType,
    Task,
    TickCategory,
)

SEED = 20261123
TASK_SET_COUNT = 1000

PERIODS = (4, 5, 6, 8, 10, 12, 15, 20, 24, 30, 60)

CONFIGURATIONS = (
    (SchedulerType.RM, ProtocolType.PIP),
    (SchedulerType.RM, ProtocolType.ICPP),
    (SchedulerType.DM, ProtocolType.PIP),
    (SchedulerType.DM, ProtocolType.ICPP),
    (SchedulerType.EDF, ProtocolType.SRP),
)


def _is_harmonic(periods: list[int]) -> bool:
    """A period set is harmonic when every larger period is a multiple
    of every smaller period.
    """
    ordered = sorted(periods)
    return all(
        larger % smaller == 0
        for i, smaller in enumerate(ordered)
        for larger in ordered[i + 1 :]
    )


def _generate_periods(
    rng: random.Random,
    task_count: int,
) -> list[int]:
    """Generate periods from the required small-LCM period set."""
    for _ in range(500):
        periods = rng.sample(PERIODS, task_count)
        if lcm(*periods) <= 240:
            return periods

    # Guaranteed fallback: a harmonic period set.
    return [4, 8, 12, 24, 60][:task_count]


def _generate_task_set(
    rng: random.Random,
    index: int,
) -> list[Task]:
    """Generate one deterministic task set with shared resources."""
    task_count = rng.randint(3, 5)
    periods = _generate_periods(rng, task_count)

    # Keep utilization in a useful schedulability range.
    target_utilization = rng.uniform(0.76, 0.95)

    # Generate execution costs approximately proportional to periods.
    execution_costs = [
        max(1, round(target_utilization * period / task_count))
        for period in periods
    ]

    # Prevent integer rounding from producing overloaded task sets.
    while sum(c / t for c, t in zip(execution_costs, periods)) > 0.99:
        largest = max(
            range(task_count),
            key=lambda i: execution_costs[i] / periods[i],
        )
        if execution_costs[largest] <= 1:
            break
        execution_costs[largest] -= 1

    # Ensure utilization remains inside the intended test range.
    utilization = sum(
        c / t for c, t in zip(execution_costs, periods)
    )
    if utilization < 0.70:
        execution_costs = [
            min(period, cost + 1)
            for cost, period in zip(execution_costs, periods)
        ]

    resource_count = rng.randint(1, min(3, task_count // 2))
    resource_ids = [f"LOCK_{i}" for i in range(resource_count)]

    # Ensure every generated resource is shared by at least two tasks.
    resource_assignment = []
    for resource_index in range(resource_count):
        resource_assignment.extend(
            [resource_ids[resource_index]] * 2
        )

    while len(resource_assignment) < task_count:
        resource_assignment.append(rng.choice(resource_ids))

    rng.shuffle(resource_assignment)

    # Include both synchronous and non-zero release phases.
    synchronous = index % 2 == 0
    tasks = []

    for i, (period, cost) in enumerate(
        zip(periods, execution_costs)
    ):
        # Mix implicit and constrained deadlines.
        if i % 2 == 0:
            deadline = period
        else:
            minimum_deadline = max(cost, (period * 2 + 2) // 3)
            deadline = rng.randint(minimum_deadline, period)

        phase = 0 if synchronous else rng.randint(1, period - 1)

        # One non-nested critical section per task.
        section_length = rng.randint(1, min(cost, 2))
        section_offset = rng.randint(0, cost - section_length)

        section = CriticalSection(
            offset=section_offset,
            length=section_length,
            resource_id=resource_assignment[i],
        )

        tasks.append(
            Task(
                id=f"TS{index}_T{i}",
                C=cost,
                T=period,
                D=deadline,
                phase=phase,
                sections=(section,),
            )
        )

    return tasks


@pytest.fixture(scope="module")
def randomized_task_sets() -> list[list[Task]]:
    """Create 1,000 reproducible randomized task sets."""
    rng = random.Random(SEED)

    return [
        _generate_task_set(rng, index)
        for index in range(TASK_SET_COUNT)
    ]


def test_randomized_admission_soundness(
    randomized_task_sets: list[list[Task]],
) -> None:
    """Check admission guarantees against actual simulation."""

    non_harmonic_admitted: set[int] = set()
    jobs_with_observed_blocking = 0
    admitted_simulations = 0

    for index, tasks in enumerate(randomized_task_sets):
        periods = [task.T for task in tasks]
        hyperperiod = lcm(*periods)

        assert hyperperiod <= 240

        phase_offset = max(task.phase for task in tasks)
        duration = phase_offset + hyperperiod

        utilization = sum(task.C / task.T for task in tasks)
        harmonic = _is_harmonic(periods)

        for scheduler, protocol in CONFIGURATIONS:
            admission = check_admission(
                tasks,
                scheduler,
                protocol,
            )

            # Only accepted task sets carry the guarantees tested below.
            if not admission.accepted:
                continue

            admitted_simulations += 1

            if (
                not harmonic
                and 0.75 <= utilization <= 0.99
            ):
                non_harmonic_admitted.add(index)

            config = ScenarioConfig(
                name=f"soundness_{index}_{scheduler.value}_{protocol.value}",
                duration=duration,
                scheduler=scheduler,
                protocol=protocol,
                tasks=tasks,
                overhead_epsilon=0,
                seed=SEED,
            )

            result = Simulator(config).run()

            # Every released job must meet its deadline.
            assert all(not job.missed for job in result.jobs), (
                f"Deadline miss: task set {index}, "
                f"{scheduler.value}/{protocol.value}, "
                f"jobs={[(j.job_id, j.finish_time, j.abs_deadline) for j in result.jobs if j.missed]}"
            )

            details = {
                detail.task_id: detail
                for detail in admission.details
            }

            for job in result.jobs:
                detail = details[job.task_id]

                # Actual direct and ceiling/push-through blocking
                # must not exceed the admission blocking bound.
                blocking = observed_blocking(job)

                assert blocking <= detail.blocking_bound, (
                    f"Blocking bound exceeded: {job.job_id}, "
                    f"observed={blocking}, "
                    f"bound={detail.blocking_bound}, "
                    f"{scheduler.value}/{protocol.value}"
                )

                if blocking > 0:
                    jobs_with_observed_blocking += 1

                # Protocol-protected simulations must have no inversion.
                assert (
                    job.tick_counts[TickCategory.INVERSION] == 0
                ), (
                    f"Priority inversion detected in {job.job_id}: "
                    f"{scheduler.value}/{protocol.value}"
                )

                # Completed jobs must satisfy exact tick conservation.
                if job.finish_time is not None:
                    accounted_ticks = sum(job.tick_counts.values())
                    response_time = (
                        job.finish_time - job.release_time
                    )

                    assert accounted_ticks == response_time, (
                        f"Tick conservation failed for {job.job_id}: "
                        f"accounted={accounted_ticks}, "
                        f"response={response_time}"
                    )

                    # Fixed-priority response-time analysis must
                    # upper-bound every observed completed response.
                    if scheduler in (
                        SchedulerType.RM,
                        SchedulerType.DM,
                    ):
                        assert detail.response_time is not None

                        assert response_time <= detail.response_time, (
                            f"Response-time bound exceeded: {job.job_id}, "
                            f"observed={response_time}, "
                            f"bound={detail.response_time}, "
                            f"{scheduler.value}/{protocol.value}"
                        )

    # Coverage requirements from Issue #10.
    assert admitted_simulations > 0, (
        "No randomized task sets passed admission."
    )

    assert len(non_harmonic_admitted) >= 50, (
        "Insufficient non-harmonic admitted task sets in the "
        f"0.75-0.99 utilization band: {len(non_harmonic_admitted)}"
    )

    assert jobs_with_observed_blocking >= 100, (
        "Insufficient jobs exhibited observed blocking: "
        f"{jobs_with_observed_blocking}"
    )


def test_generator_covers_required_task_set_properties(
    randomized_task_sets: list[list[Task]],
) -> None:
    """Verify that the generator itself exercises the required cases."""

    assert len(randomized_task_sets) == TASK_SET_COUNT

    assert all(
        3 <= len(tasks) <= 5
        for tasks in randomized_task_sets
    )

    assert any(
        _is_harmonic([task.T for task in tasks])
        for tasks in randomized_task_sets
    )

    assert any(
        not _is_harmonic([task.T for task in tasks])
        for tasks in randomized_task_sets
    )

    assert any(
        all(task.phase == 0 for task in tasks)
        for tasks in randomized_task_sets
    )

    assert any(
        any(task.phase > 0 for task in tasks)
        for tasks in randomized_task_sets
    )

    assert all(
        lcm(*(task.T for task in tasks)) <= 240
        for tasks in randomized_task_sets
    )

    for tasks in randomized_task_sets:
        resource_users: dict[str, set[str]] = {}

        for task in tasks:
            for section in task.sections:
                resource_users.setdefault(
                    section.resource_id, set()
                ).add(task.id)

        assert 1 <= len(resource_users) <= 3

        # Every generated mutex is shared across at least two tasks.
        assert all(
            len(users) >= 2
            for users in resource_users.values()
        )
