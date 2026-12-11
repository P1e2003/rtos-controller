"""Per-tick delay attribution and deadline-miss root-cause classification."""

from __future__ import annotations

from collections import Counter, defaultdict

from sim.models import (
    Job,
    MissCause,
    Mutex,
    ScenarioConfig,
    SchedulerType,
    SimulationResult,
    TickCategory,
    TickRecord,
)


def has_higher_base_priority(
    a: Job,
    b: Job,
    scheduler: SchedulerType,
) -> bool:
    """Return True if job *a* has higher base dispatch priority than *b*.

    Classification uses base priority / base EDF deadline only — never
    ``effective_priority`` — so PIP push-through and ICPP/SRP ceiling
    elevation are attributed as protocol blocking, not interference.
    Tie-breaking mirrors ``sim.schedulers._job_sort_key`` so earlier jobs of
    the same task under overload are classified as interference, not blocking.
    """
    if scheduler in (SchedulerType.RM, SchedulerType.DM):
        return (
            -a.base_priority,
            a.task_id,
            a.release_time,
            a.job_index,
        ) < (
            -b.base_priority,
            b.task_id,
            b.release_time,
            b.job_index,
        )

    if scheduler == SchedulerType.EDF:
        return (
            a.abs_deadline,
            a.task_id,
            a.release_time,
            a.job_index,
        ) < (
            b.abs_deadline,
            b.task_id,
            b.release_time,
            b.job_index,
        )

    raise ValueError(f"Unsupported scheduler: {scheduler}")


def classify_tick_for_job(
    job: Job,
    running_job: Job | None,
    is_overhead: bool,
    scheduler: SchedulerType,
    mutexes: dict[str, Mutex],
) -> TickCategory:
    """Classify one active job into exactly one TickCategory for tick *t*."""
    if is_overhead:
        return TickCategory.OVERHEAD

    if running_job is job:
        return TickCategory.RUNNING

    # Idle CPU with active jobs: keep accounting identity with one bucket.
    if running_job is None:
        return TickCategory.INTERFERENCE

    if has_higher_base_priority(running_job, job, scheduler):
        return TickCategory.INTERFERENCE

    # running_job has lower base priority than job.
    if job.blocked_on is not None:
        mutex = mutexes.get(job.blocked_on)
        holder = mutex.owner if mutex is not None else None
        if holder is running_job:
            return TickCategory.DIRECT_BLOCKING
        return TickCategory.INVERSION

    # Ready job delayed by PIP inheritance or ICPP/SRP ceiling elevation.
    return TickCategory.CEILING_OR_PUSH_THROUGH_BLOCKING


def observed_blocking(job: Job) -> int:
    """Total observed blocking ticks counting toward B_i."""
    return (
        job.tick_counts[TickCategory.DIRECT_BLOCKING]
        + job.tick_counts[TickCategory.CEILING_OR_PUSH_THROUGH_BLOCKING]
    )


def classify_miss_cause(
    job: Job,
    *,
    duration: int,
    admission_accepted: bool | None,
    total_utilization: float,
    overhead_epsilon: int,
    scenario_had_overrun: bool = False,
) -> MissCause:
    """Total-function miss-cause classifier; never returns None."""
    inv = job.tick_counts[TickCategory.INVERSION]
    rel_deadline = job.abs_deadline - job.release_time

    if job.finish_time is not None:
        obs_resp = job.finish_time - job.release_time
    else:
        recorded_ticks = sum(job.tick_counts.values())
        if recorded_ticks >= rel_deadline:
            # Aborted or unfinished job: use actual active ticks + remaining work
            # so aborted jobs do not inflate obs_resp with post-abort duration.
            obs_resp = recorded_ticks + job.remaining_exec
        else:
            obs_resp = duration - job.release_time

    if inv > 0:
        if obs_resp - inv <= rel_deadline:
            return MissCause.INVERSION_MISS
        return MissCause.MIXED_OVERLOAD_AND_INVERSION

    if admission_accepted is True and (
        job.actual_exec > job.wcet
        or scenario_had_overrun
        or overhead_epsilon > 0
    ):
        return MissCause.OVERRUN_OR_OVERHEAD_MISS

    if total_utilization > 1.0:
        return MissCause.OVERLOAD_MISS

    return MissCause.SCHEDULABILITY_OR_BLOCKING_MISS


def apply_miss_causes(
    result: SimulationResult,
    *,
    admission_accepted: bool | None = None,
    total_utilization: float | None = None,
) -> None:
    """Post-pass: assign MissCause on every missed job in *result*."""
    duration = result.config.duration
    overhead_epsilon = result.config.overhead_epsilon
    effective_admission = (
        admission_accepted
        if admission_accepted is not None
        else result.admission_accepted
    )
    effective_util = (
        total_utilization
        if total_utilization is not None
        else sum(task.C / task.T for task in result.config.tasks)
    )
    scenario_had_overrun = any(
        job.actual_exec > job.wcet for job in result.jobs
    )

    for job in result.jobs:
        if not job.missed:
            continue
        job.miss_cause = classify_miss_cause(
            job,
            duration=duration,
            admission_accepted=effective_admission,
            total_utilization=effective_util,
            overhead_epsilon=overhead_epsilon,
            scenario_had_overrun=scenario_had_overrun,
        )


def summarize_jobs_by_task(
    result: SimulationResult,
) -> dict[str, dict]:
    """Aggregate per-task miss and attribution metrics from a result."""
    by_task: dict[str, list[Job]] = defaultdict(list)
    for job in result.jobs:
        by_task[job.task_id].append(job)

    summary: dict[str, dict] = {}
    for task_id, jobs in by_task.items():
        total_jobs = len(jobs)
        missed_jobs = sum(1 for job in jobs if job.missed)
        miss_ratio = missed_jobs / total_jobs if total_jobs else 0.0

        response_times: list[int] = []
        for job in jobs:
            if job.finish_time is not None:
                response_times.append(job.finish_time - job.release_time)

        miss_causes: Counter[str] = Counter()
        for job in jobs:
            if job.miss_cause is not None:
                miss_causes[job.miss_cause.value] += 1

        summary[task_id] = {
            "total_jobs": total_jobs,
            "missed_jobs": missed_jobs,
            "miss_ratio": miss_ratio,
            "max_response_time": (
                max(response_times) if response_times else None
            ),
            "max_blocking": max(
                (observed_blocking(job) for job in jobs),
                default=0,
            ),
            "total_inversion_ticks": sum(
                job.tick_counts[TickCategory.INVERSION] for job in jobs
            ),
            "miss_causes": dict(miss_causes),
        }

    return summary


class AttributionHandler:
    """Exhaustive 6-category per-tick attribution handler for the engine."""

    def __init__(self, config: ScenarioConfig) -> None:
        self.config = config

    def record_tick(
        self,
        tick: int,
        active_jobs: list[Job],
        running_job: Job | None,
        is_overhead: bool,
        system_ceiling: int,
        mutexes: dict[str, Mutex],
        scheduler: SchedulerType,
    ) -> TickRecord:
        job_states: dict[str, TickCategory] = {}

        for job in active_jobs:
            category = classify_tick_for_job(
                job,
                running_job,
                is_overhead,
                scheduler,
                mutexes,
            )
            job.tick_counts[category] += 1
            job_states[job.job_id] = category

        return TickRecord(
            tick=tick,
            running_job_id=(
                running_job.job_id
                if running_job is not None and not is_overhead
                else None
            ),
            running_task_id=(
                running_job.task_id
                if running_job is not None and not is_overhead
                else None
            ),
            is_overhead=is_overhead,
            job_states=job_states,
            system_ceiling=system_ceiling,
        )


def create_attribution_handler(config: ScenarioConfig) -> AttributionHandler:
    """Factory used by Simulator dependency injection."""
    return AttributionHandler(config)
