from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Sequence

from sim.models import Job, Mutex, ProtocolType, SchedulerType, Task


def build_mutexes(
    tasks: Sequence[Task], preemption_levels: dict[str, int]
) -> dict[str, Mutex]:
    """Build Mutex objects with ceiling = max_{task accessing r} preemption_level."""
    ceilings: dict[str, int] = {}
    for task in tasks:
        level = preemption_levels[task.id]
        for sec in task.sections:
            rid = sec.resource_id
            ceilings[rid] = max(ceilings.get(rid, 0), level)

    return {
        rid: Mutex(id=rid, ceiling=ceiling)
        for rid, ceiling in sorted(ceilings.items())
    }


class ProtocolHandler(ABC):
    """Base interface for synchronization protocols."""

    @abstractmethod
    def system_ceiling(self, mutexes: dict[str, Mutex]) -> int:
        """Return current system-wide preemption ceiling Pi(t)."""

    @abstractmethod
    def try_acquire(
        self, job: Job, resource_id: str, mutexes: dict[str, Mutex]
    ) -> tuple[bool, int]:
        """Attempt to acquire resource_id for job; return (acquired, priority_changes_delta)."""

    @abstractmethod
    def release(
        self, job: Job, resource_id: str, mutexes: dict[str, Mutex]
    ) -> int:
        """Release resource_id held by job, wake waiters, and return priority_changes_delta."""

    @abstractmethod
    def on_job_abort(self, job: Job, mutexes: dict[str, Mutex]) -> int:
        """Remove aborted job from any wait queue and release held mutexes."""


def _get_mutex(resource_id: str, mutexes: dict[str, Mutex]) -> Mutex:
    mutex = mutexes.get(resource_id)
    if mutex is None:
        raise ValueError(f"Unknown resource: {resource_id}")
    return mutex


def _grant_lock(job: Job, resource_id: str, mutex: Mutex) -> None:
    mutex.owner = job
    job.blocked_on = None
    if resource_id not in job.held_resources:
        job.held_resources.append(resource_id)


def _wake_all_waiters(mutex: Mutex, resource_id: str) -> None:
    """Wake all jobs waiting on mutex so the scheduler dispatches deterministically."""
    for waiter in mutex.wait_queue:
        if waiter.blocked_on == resource_id:
            waiter.blocked_on = None
    mutex.wait_queue.clear()


def _remove_from_wait_queues(job: Job, mutexes: dict[str, Mutex]) -> list[Mutex]:
    """Remove job from every wait queue and return the affected mutexes."""
    affected: list[Mutex] = []
    for mutex in mutexes.values():
        if job in mutex.wait_queue:
            mutex.wait_queue.remove(job)
            affected.append(mutex)
    if job.blocked_on is not None:
        job.blocked_on = None
    return affected


class NoneProtocol(ProtocolHandler):
    """No priority adjustment; blocking without elevation."""

    def system_ceiling(self, mutexes: dict[str, Mutex]) -> int:
        return 0

    def try_acquire(
        self, job: Job, resource_id: str, mutexes: dict[str, Mutex]
    ) -> tuple[bool, int]:
        mutex = _get_mutex(resource_id, mutexes)
        if mutex.owner is None:
            _grant_lock(job, resource_id, mutex)
            return True, 0

        if mutex.owner is job:
            return True, 0

        if job not in mutex.wait_queue:
            mutex.wait_queue.append(job)
        job.blocked_on = resource_id
        return False, 0

    def release(
        self, job: Job, resource_id: str, mutexes: dict[str, Mutex]
    ) -> int:
        mutex = _get_mutex(resource_id, mutexes)
        if mutex.owner is not job:
            return 0

        mutex.owner = None
        if resource_id in job.held_resources:
            job.held_resources.remove(resource_id)

        _wake_all_waiters(mutex, resource_id)
        return 0

    def on_job_abort(self, job: Job, mutexes: dict[str, Mutex]) -> int:
        _remove_from_wait_queues(job, mutexes)
        for rid in list(job.held_resources):
            self.release(job, rid, mutexes)
        return 0


class PipProtocol(ProtocolHandler):
    """Dynamic Priority Inheritance Protocol (PIP) for fixed-priority schedulers."""

    def __init__(self, scheduler: SchedulerType) -> None:
        if scheduler == SchedulerType.EDF:
            raise ValueError("PIP is not supported with EDF; use SRP for EDF")
        self.scheduler = scheduler

    def system_ceiling(self, mutexes: dict[str, Mutex]) -> int:
        return 0

    def _compute_eff_priority(self, job: Job, mutexes: dict[str, Mutex]) -> int:
        eff = job.base_priority
        for rid in job.held_resources:
            held_mutex = mutexes.get(rid)
            if held_mutex is not None:
                for waiter in held_mutex.wait_queue:
                    eff = max(eff, waiter.effective_priority)
        return eff

    def _update_priority(self, job: Job, mutexes: dict[str, Mutex]) -> int:
        old_prio = job.effective_priority
        new_prio = self._compute_eff_priority(job, mutexes)
        job.effective_priority = new_prio
        return 1 if new_prio != old_prio else 0

    def try_acquire(
        self, job: Job, resource_id: str, mutexes: dict[str, Mutex]
    ) -> tuple[bool, int]:
        mutex = _get_mutex(resource_id, mutexes)
        if mutex.owner is None:
            _grant_lock(job, resource_id, mutex)
            return True, 0

        if mutex.owner is job:
            return True, 0

        if job not in mutex.wait_queue:
            mutex.wait_queue.append(job)
        job.blocked_on = resource_id

        delta = self._update_priority(mutex.owner, mutexes)
        return False, delta

    def release(
        self, job: Job, resource_id: str, mutexes: dict[str, Mutex]
    ) -> int:
        mutex = _get_mutex(resource_id, mutexes)
        if mutex.owner is not job:
            return 0

        mutex.owner = None
        if resource_id in job.held_resources:
            job.held_resources.remove(resource_id)

        delta = self._update_priority(job, mutexes)
        _wake_all_waiters(mutex, resource_id)
        return delta

    def on_job_abort(self, job: Job, mutexes: dict[str, Mutex]) -> int:
        affected_mutexes = _remove_from_wait_queues(job, mutexes)
        delta = 0
        for rid in list(job.held_resources):
            delta += self.release(job, rid, mutexes)

        seen_owners: set[int] = set()
        for mutex in affected_mutexes:
            owner = mutex.owner
            if owner is not None and owner is not job and id(owner) not in seen_owners:
                seen_owners.add(id(owner))
                delta += self._update_priority(owner, mutexes)
        return delta


class CeilingProtocol(ProtocolHandler):
    """Immediate Ceiling Priority Protocol (ICPP) and Baker's Stack Resource Policy (SRP)."""

    def __init__(self, protocol: ProtocolType, scheduler: SchedulerType) -> None:
        if protocol not in (ProtocolType.ICPP, ProtocolType.SRP):
            raise ValueError(f"Unsupported ceiling protocol: {protocol}")
        if protocol == ProtocolType.ICPP and scheduler == SchedulerType.EDF:
            raise ValueError("ICPP is for Fixed-Priority (RM/DM); use SRP for EDF")
        self.protocol = protocol
        self.scheduler = scheduler

    def system_ceiling(self, mutexes: dict[str, Mutex]) -> int:
        if self.protocol == ProtocolType.ICPP:
            return 0
        return max(
            (mutex.ceiling for mutex in mutexes.values() if mutex.owner is not None),
            default=0,
        )

    def _restore_icpp_priority(self, job: Job, mutexes: dict[str, Mutex]) -> int:
        old_prio = job.effective_priority
        candidates = [job.base_priority] + [
            mutexes[rid].ceiling for rid in job.held_resources if rid in mutexes
        ]
        new_prio = max(candidates)
        job.effective_priority = new_prio
        return 1 if new_prio != old_prio else 0

    def try_acquire(
        self, job: Job, resource_id: str, mutexes: dict[str, Mutex]
    ) -> tuple[bool, int]:
        mutex = _get_mutex(resource_id, mutexes)
        if mutex.owner is None:
            _grant_lock(job, resource_id, mutex)
            if self.protocol == ProtocolType.ICPP:
                old_prio = job.effective_priority
                job.effective_priority = max(job.effective_priority, mutex.ceiling)
                return True, (1 if job.effective_priority != old_prio else 0)
            return True, 0

        if mutex.owner is job:
            return True, 0

        if job not in mutex.wait_queue:
            mutex.wait_queue.append(job)
        job.blocked_on = resource_id
        return False, 0

    def release(
        self, job: Job, resource_id: str, mutexes: dict[str, Mutex]
    ) -> int:
        mutex = _get_mutex(resource_id, mutexes)
        if mutex.owner is not job:
            return 0

        mutex.owner = None
        if resource_id in job.held_resources:
            job.held_resources.remove(resource_id)

        delta = 0
        if self.protocol == ProtocolType.ICPP:
            delta = self._restore_icpp_priority(job, mutexes)

        _wake_all_waiters(mutex, resource_id)
        return delta

    def on_job_abort(self, job: Job, mutexes: dict[str, Mutex]) -> int:
        _remove_from_wait_queues(job, mutexes)
        delta = 0
        for rid in list(job.held_resources):
            delta += self.release(job, rid, mutexes)
        return delta


def create_protocol_handler(
    protocol: ProtocolType, scheduler: SchedulerType
) -> ProtocolHandler:
    """Factory creating the appropriate ProtocolHandler for protocol and scheduler."""
    if protocol == ProtocolType.NONE:
        return NoneProtocol()
    if protocol == ProtocolType.PIP:
        return PipProtocol(scheduler)
    if protocol in (ProtocolType.ICPP, ProtocolType.SRP):
        return CeilingProtocol(protocol, scheduler)
    raise ValueError(f"Unsupported protocol: {protocol}")
