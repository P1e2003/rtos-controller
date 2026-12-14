from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

from sim.controller import (
    MitigationStrategy,
    decision_to_dict,
    main,
    protect_scenario,
    protect_task_set,
)
from sim.engine import Simulator
from sim.loader import load_scenario
from sim.models import ProtocolType, SchedulerType, Task

SCENARIOS_DIR = Path(__file__).resolve().parent.parent / "scenarios"


def test_controller_returns_none_needed_for_admitted_set() -> None:
    cfg = load_scenario(SCENARIOS_DIR / "pathfinder.yaml")
    decision = protect_task_set(
        cfg.tasks, SchedulerType.RM, ProtocolType.ICPP
    )

    assert decision.original_accepted is True
    assert decision.mitigated_accepted is True
    assert decision.strategy == MitigationStrategy.NONE_NEEDED
    assert decision.recommended_scheduler == SchedulerType.RM
    assert decision.recommended_protocol == ProtocolType.ICPP
    assert decision.kept_task_ids == tuple(t.id for t in cfg.tasks)
    assert decision.shed_task_ids == ()
    assert decision.admission_before.accepted is True
    assert decision.admission_after.accepted is True


def test_controller_upgrades_pathfinder_none_to_pip_or_icpp() -> None:
    cfg = load_scenario(SCENARIOS_DIR / "pathfinder.yaml")
    decision = protect_scenario(cfg)

    assert decision.original_accepted is False
    assert decision.mitigated_accepted is True
    assert decision.strategy == MitigationStrategy.PROTOCOL_UPGRADE
    assert decision.recommended_scheduler == SchedulerType.RM
    assert decision.recommended_protocol in (
        ProtocolType.PIP,
        ProtocolType.ICPP,
    )
    assert decision.shed_task_ids == ()
    assert len(decision.kept_task_ids) == len(cfg.tasks)

    # Closed-loop simulation confirms 0 deadline misses after mitigation.
    mitigated_cfg = replace(
        cfg,
        scheduler=decision.recommended_scheduler,
        protocol=decision.recommended_protocol,
    )
    res = Simulator(mitigated_cfg).run()
    assert all(not job.missed for job in res.jobs)


def test_controller_upgrades_chain_blocking_pip_to_icpp() -> None:
    cfg = load_scenario(SCENARIOS_DIR / "chain_blocking.yaml")
    decision = protect_scenario(cfg)

    assert decision.original_accepted is False
    assert decision.mitigated_accepted is True
    assert decision.strategy == MitigationStrategy.PROTOCOL_UPGRADE
    assert decision.recommended_scheduler == SchedulerType.RM
    assert decision.recommended_protocol == ProtocolType.ICPP
    assert decision.shed_task_ids == ()

    mitigated_cfg = replace(
        cfg,
        scheduler=decision.recommended_scheduler,
        protocol=decision.recommended_protocol,
    )
    res = Simulator(mitigated_cfg).run()
    assert all(not job.missed for job in res.jobs)


def test_controller_upgrades_non_harmonic_rm_to_edf_srp() -> None:
    # Non-harmonic U = 3/10 + 4/13 + 4/15 = 0.8744: rejected by RM (R3=18 > D3=15),
    # accepted by EDF + SRP via Baker's test with zero dropped tasks.
    tasks = [
        Task(id="T1", C=3, T=10, D=10),
        Task(id="T2", C=4, T=13, D=13),
        Task(id="T3", C=4, T=15, D=15),
    ]
    decision = protect_task_set(tasks, SchedulerType.RM, ProtocolType.NONE)

    assert decision.original_accepted is False
    assert decision.mitigated_accepted is True
    assert decision.strategy == MitigationStrategy.SCHEDULER_UPGRADE
    assert decision.recommended_scheduler == SchedulerType.EDF
    assert decision.recommended_protocol == ProtocolType.SRP
    assert decision.shed_task_ids == ()
    assert decision.kept_task_ids == ("T1", "T2", "T3")
    assert decision.admission_after.accepted is True


def test_controller_sheds_lowest_priority_task_under_overload() -> None:
    cfg = load_scenario(SCENARIOS_DIR / "overload.yaml")
    decision = protect_scenario(cfg, allow_shedding=True)

    assert decision.original_accepted is False
    assert decision.mitigated_accepted is True
    assert decision.strategy == MitigationStrategy.LOAD_SHEDDING
    assert decision.shed_task_ids == ("T4", "T3")
    assert decision.kept_task_ids == ("T1", "T2")
    assert decision.admission_after.accepted is True

    # Closed-loop simulation on the protected subset confirms 0 deadline misses.
    kept_tasks = [t for t in cfg.tasks if t.id in decision.kept_task_ids]
    mitigated_cfg = replace(
        cfg,
        tasks=kept_tasks,
        scheduler=decision.recommended_scheduler,
        protocol=decision.recommended_protocol,
    )
    res = Simulator(mitigated_cfg).run()
    assert len(res.jobs) > 0
    assert all(not job.missed for job in res.jobs)


def test_controller_respects_no_shedding_flag() -> None:
    cfg = load_scenario(SCENARIOS_DIR / "overload.yaml")
    decision = protect_scenario(cfg, allow_shedding=False)

    assert decision.original_accepted is False
    assert decision.mitigated_accepted is False
    assert decision.strategy == MitigationStrategy.UNRECOVERABLE
    assert decision.shed_task_ids == ()
    assert decision.kept_task_ids == tuple(t.id for t in cfg.tasks)
    assert decision.admission_after.accepted is False


def test_controller_cli_text_and_json_output(capsys) -> None:
    assert main([str(SCENARIOS_DIR / "pathfinder.yaml")]) == 0
    text_out = capsys.readouterr().out
    assert "PROTOCOL_UPGRADE" in text_out
    assert "RM + PIP" in text_out

    assert main([str(SCENARIOS_DIR / "overload.yaml"), "--json"]) == 0
    json_out = capsys.readouterr().out
    payload = json.loads(json_out)
    assert payload["strategy"] == "LOAD_SHEDDING"
    assert payload["mitigated_accepted"] is True
    assert payload["kept_task_ids"] == ["T1", "T2"]
    assert payload["shed_task_ids"] == ["T4", "T3"]

    # Ensure decision_to_dict round-trips cleanly through json.dumps.
    cfg = load_scenario(SCENARIOS_DIR / "chain_blocking.yaml")
    serialized = json.dumps(decision_to_dict(protect_scenario(cfg)))
    assert '"PROTOCOL_UPGRADE"' in serialized

    assert (
        main([str(SCENARIOS_DIR / "overload.yaml"), "--no-shedding", "--json"])
        == 0
    )
    no_shed_payload = json.loads(capsys.readouterr().out)
    assert no_shed_payload["strategy"] == "UNRECOVERABLE"
    assert no_shed_payload["mitigated_accepted"] is False
