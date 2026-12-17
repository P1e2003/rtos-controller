"""Closed-loop deadline-protection controller and auto-mitigation recommender."""

from __future__ import annotations

import argparse
import json
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from enum import Enum
from pathlib import Path

from sim.admission import AdmissionResult, check_admission
from sim.loader import load_scenario
from sim.models import (
    ProtocolType,
    ScenarioConfig,
    SchedulerType,
    Task,
    validate_task_set,
)


class MitigationStrategy(str, Enum):
    NONE_NEEDED = "NONE_NEEDED"
    PROTOCOL_UPGRADE = "PROTOCOL_UPGRADE"
    SCHEDULER_UPGRADE = "SCHEDULER_UPGRADE"
    LOAD_SHEDDING = "LOAD_SHEDDING"
    UNRECOVERABLE = "UNRECOVERABLE"


@dataclass(frozen=True)
class ControllerDecision:
    original_accepted: bool
    mitigated_accepted: bool
    strategy: MitigationStrategy
    original_scheduler: SchedulerType
    original_protocol: ProtocolType
    recommended_scheduler: SchedulerType
    recommended_protocol: ProtocolType
    kept_task_ids: tuple[str, ...]
    shed_task_ids: tuple[str, ...]
    admission_before: AdmissionResult
    admission_after: AdmissionResult
    explanation: str


def _has_shared_resources(tasks: Sequence[Task]) -> bool:
    counts: dict[str, int] = {}
    for task in tasks:
        for rid in {sec.resource_id for sec in task.sections}:
            counts[rid] = counts.get(rid, 0) + 1
            if counts[rid] >= 2:
                return True
    return False


def _rank_tasks_by_urgency(
    tasks: Sequence[Task],
    scheduler: SchedulerType,
) -> list[Task]:
    """Order tasks highest-criticality first, matching scheduler tie-breaking."""
    if scheduler == SchedulerType.RM:
        return sorted(tasks, key=lambda t: (t.T, t.id))
    return sorted(tasks, key=lambda t: (t.D, t.id))


def _protocol_upgrade_candidates(
    scheduler: SchedulerType,
    protocol: ProtocolType,
) -> list[ProtocolType]:
    if scheduler in (SchedulerType.RM, SchedulerType.DM):
        ladder = (
            ProtocolType.NONE,
            ProtocolType.PIP,
            ProtocolType.ICPP,
            ProtocolType.SRP,
        )
        idx = ladder.index(protocol)
        return list(ladder[idx + 1 :])
    if scheduler == SchedulerType.EDF:
        return [] if protocol == ProtocolType.SRP else [ProtocolType.SRP]
    return []


def _shedding_config_candidates(
    kept_tasks: Sequence[Task],
    scheduler: SchedulerType,
    protocol: ProtocolType,
) -> list[tuple[SchedulerType, ProtocolType]]:
    shared = _has_shared_resources(kept_tasks)
    raw: list[tuple[SchedulerType, ProtocolType]] = []

    if scheduler in (SchedulerType.RM, SchedulerType.DM):
        if not shared:
            raw.append((scheduler, protocol))
        raw.extend(
            [
                (scheduler, ProtocolType.ICPP),
                (scheduler, ProtocolType.SRP),
                (SchedulerType.EDF, ProtocolType.SRP),
            ]
        )
    else:
        if not shared:
            raw.append((SchedulerType.EDF, protocol))
        raw.append((SchedulerType.EDF, ProtocolType.SRP))

    deduped: list[tuple[SchedulerType, ProtocolType]] = []
    for pair in raw:
        if pair not in deduped:
            deduped.append(pair)
    return deduped


def protect_task_set(
    tasks: Sequence[Task],
    scheduler: SchedulerType,
    protocol: ProtocolType,
    allow_shedding: bool = True,
) -> ControllerDecision:
    """Search a strict, least-disruptive mitigation ladder to restore schedulability.

    Ladder:
      0. Baseline check (`NONE_NEEDED`).
      1. Protocol upgrade with zero task drops (`PROTOCOL_UPGRADE`).
      2. Scheduler upgrade to `EDF + SRP` with zero task drops (`SCHEDULER_UPGRADE`).
      3. Controlled lowest-priority load shedding (`LOAD_SHEDDING`, when enabled).
      4. Otherwise report `UNRECOVERABLE`.
    """
    task_list = list(tasks)
    validate_task_set(task_list)
    all_task_ids = tuple(task.id for task in task_list)

    before = check_admission(task_list, scheduler, protocol)
    if before.accepted:
        return ControllerDecision(
            original_accepted=True,
            mitigated_accepted=True,
            strategy=MitigationStrategy.NONE_NEEDED,
            original_scheduler=scheduler,
            original_protocol=protocol,
            recommended_scheduler=scheduler,
            recommended_protocol=protocol,
            kept_task_ids=all_task_ids,
            shed_task_ids=(),
            admission_before=before,
            admission_after=before,
            explanation=(
                f"Baseline {scheduler.value} + {protocol.value} already passes "
                f"admission control (U={before.total_utilization:.3f}); no mitigation needed."
            ),
        )

    # Step 1: Protocol upgrade (zero task drops).
    for cand_proto in _protocol_upgrade_candidates(scheduler, protocol):
        after = check_admission(task_list, scheduler, cand_proto)
        if after.accepted:
            return ControllerDecision(
                original_accepted=False,
                mitigated_accepted=True,
                strategy=MitigationStrategy.PROTOCOL_UPGRADE,
                original_scheduler=scheduler,
                original_protocol=protocol,
                recommended_scheduler=scheduler,
                recommended_protocol=cand_proto,
                kept_task_ids=all_task_ids,
                shed_task_ids=(),
                admission_before=before,
                admission_after=after,
                explanation=(
                    f"Upgraded protocol {protocol.value} -> {cand_proto.value} "
                    f"under {scheduler.value} with 0 dropped tasks "
                    f"(resolved: {before.rejection_reason})."
                ),
            )

    # Step 2: Scheduler upgrade to EDF + SRP (zero task drops).
    if scheduler != SchedulerType.EDF:
        after = check_admission(task_list, SchedulerType.EDF, ProtocolType.SRP)
        if after.accepted:
            return ControllerDecision(
                original_accepted=False,
                mitigated_accepted=True,
                strategy=MitigationStrategy.SCHEDULER_UPGRADE,
                original_scheduler=scheduler,
                original_protocol=protocol,
                recommended_scheduler=SchedulerType.EDF,
                recommended_protocol=ProtocolType.SRP,
                kept_task_ids=all_task_ids,
                shed_task_ids=(),
                admission_before=before,
                admission_after=after,
                explanation=(
                    f"Upgraded {scheduler.value} + {protocol.value} -> EDF + SRP "
                    f"(Baker's test) with 0 dropped tasks "
                    f"(U={after.total_utilization:.3f}; resolved: {before.rejection_reason})."
                ),
            )

    # Step 3: Controlled load shedding (never sheds the highest-priority task).
    if allow_shedding and len(task_list) > 1:
        ordered = _rank_tasks_by_urgency(task_list, scheduler)
        for drop_count in range(1, len(ordered)):
            kept_subset = ordered[:-drop_count]
            shed_subset = list(reversed(ordered[-drop_count:]))
            kept_id_set = {task.id for task in kept_subset}
            kept_ids = tuple(
                task.id for task in task_list if task.id in kept_id_set
            )
            shed_ids = tuple(task.id for task in shed_subset)

            for cand_sched, cand_proto in _shedding_config_candidates(
                kept_subset, scheduler, protocol
            ):
                after = check_admission(kept_subset, cand_sched, cand_proto)
                if after.accepted:
                    return ControllerDecision(
                        original_accepted=False,
                        mitigated_accepted=True,
                        strategy=MitigationStrategy.LOAD_SHEDDING,
                        original_scheduler=scheduler,
                        original_protocol=protocol,
                        recommended_scheduler=cand_sched,
                        recommended_protocol=cand_proto,
                        kept_task_ids=kept_ids,
                        shed_task_ids=shed_ids,
                        admission_before=before,
                        admission_after=after,
                        explanation=(
                            f"Shed lowest-priority task(s) {', '.join(shed_ids)} "
                            f"to protect critical subset ({', '.join(kept_ids)}) "
                            f"under {cand_sched.value} + {cand_proto.value} "
                            f"(U={before.total_utilization:.3f} -> {after.total_utilization:.3f})."
                        ),
                    )

    # Step 4: Unrecoverable under current constraints.
    reason = (
        "load shedding disabled (--no-shedding)"
        if not allow_shedding
        else "no schedulable mitigation found"
    )
    return ControllerDecision(
        original_accepted=False,
        mitigated_accepted=False,
        strategy=MitigationStrategy.UNRECOVERABLE,
        original_scheduler=scheduler,
        original_protocol=protocol,
        recommended_scheduler=scheduler,
        recommended_protocol=protocol,
        kept_task_ids=all_task_ids,
        shed_task_ids=(),
        admission_before=before,
        admission_after=before,
        explanation=(
            f"Unable to restore admission for {scheduler.value} + {protocol.value} "
            f"({reason}; baseline rejection: {before.rejection_reason})."
        ),
    )


def protect_scenario(
    config: ScenarioConfig,
    *,
    allow_shedding: bool = True,
) -> ControllerDecision:
    """Convenience wrapper around protect_task_set for a ScenarioConfig."""
    return protect_task_set(
        config.tasks,
        config.scheduler,
        config.protocol,
        allow_shedding=allow_shedding,
    )


def decision_to_dict(decision: ControllerDecision) -> dict[str, object]:
    """Convert ControllerDecision into a JSON-serializable dictionary."""
    data = asdict(decision)
    data["strategy"] = decision.strategy.value
    data["original_scheduler"] = decision.original_scheduler.value
    data["original_protocol"] = decision.original_protocol.value
    data["recommended_scheduler"] = decision.recommended_scheduler.value
    data["recommended_protocol"] = decision.recommended_protocol.value
    data["kept_task_ids"] = list(decision.kept_task_ids)
    data["shed_task_ids"] = list(decision.shed_task_ids)
    data["admission_before"]["scheduler"] = decision.admission_before.scheduler.value
    data["admission_before"]["protocol"] = decision.admission_before.protocol.value
    data["admission_after"]["scheduler"] = decision.admission_after.scheduler.value
    data["admission_after"]["protocol"] = decision.admission_after.protocol.value
    return data


def format_decision(
    decision: ControllerDecision,
    *,
    scenario_name: str | None = None,
) -> str:
    """Format a concise human-readable protection report for CLI / oral defense."""
    header = (
        f"Deadline-Protection Controller — {scenario_name}"
        if scenario_name
        else "Deadline-Protection Controller"
    )
    lines = [
        header,
        f"  Before:   {decision.original_scheduler.value} + {decision.original_protocol.value} "
        f"| accepted={decision.original_accepted} "
        f"| U={decision.admission_before.total_utilization:.3f}"
        + (
            f" | reason={decision.admission_before.rejection_reason}"
            if decision.admission_before.rejection_reason
            else ""
        ),
        f"  Strategy: {decision.strategy.value}",
        (
            f"  After:    {decision.recommended_scheduler.value} + "
            f"{decision.recommended_protocol.value} "
            f"| accepted={decision.mitigated_accepted} "
            f"| U={decision.admission_after.total_utilization:.3f}"
        ),
        f"  Kept:     {', '.join(decision.kept_task_ids) or '(none)'}",
        f"  Shed:     {', '.join(decision.shed_task_ids) or '(none)'}",
        f"  Summary:  {decision.explanation}",
    ]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Evaluate a scenario YAML and recommend minimal deadline-protection mitigation."
    )
    parser.add_argument(
        "scenario",
        type=Path,
        help="Path to a YAML scenario file.",
    )
    parser.add_argument(
        "--no-shedding",
        action="store_true",
        help="Disallow load shedding when protocol/scheduler upgrades cannot restore admission.",
    )
    parser.add_argument(
        "--json",
        dest="as_json",
        action="store_true",
        help="Output the ControllerDecision as formatted JSON.",
    )
    args = parser.parse_args(argv)

    config = load_scenario(args.scenario)
    decision = protect_scenario(config, allow_shedding=not args.no_shedding)

    if args.as_json:
        print(json.dumps(decision_to_dict(decision), indent=2))
    else:
        print(format_decision(decision, scenario_name=config.name))

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
