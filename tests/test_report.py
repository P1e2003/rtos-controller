"""Unit tests for the capstone Markdown report generator (sim/report.py)."""

from __future__ import annotations

import csv
from pathlib import Path

import pytest

from sim.jitter import run_jitter_sweep
from sim.report import (
    DEFAULT_SCENARIOS_DIR,
    generate_report,
    main,
    posix_comparison,
    scenario_comparison,
)
from sim.runner import run_all


def _write_posix_csv(path: Path, rows: list[dict[str, str]]) -> None:
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=["protocol", "h_response_ms", "expected_pattern"],
        )
        writer.writeheader()
        writer.writerows(rows)


def test_generate_report_complete_with_sim_and_posix(tmp_path: Path) -> None:
    """Report includes scenario, controller, jitter, and Sim-vs-POSIX tables."""
    core_rows = run_all(scenarios_dir=DEFAULT_SCENARIOS_DIR, out_dir=tmp_path)
    run_jitter_sweep(
        scenario_path=DEFAULT_SCENARIOS_DIR / "jitter.yaml",
        out_path=tmp_path / "jitter_sweep.csv",
        seeds=range(2),
    )
    _write_posix_csv(
        tmp_path / "posix_results.csv",
        [
            {
                "protocol": "PTHREAD_PRIO_NONE",
                "h_response_ms": "100.00",
                "expected_pattern": "unbounded_inversion",
            },
            {
                "protocol": "PTHREAD_PRIO_INHERIT",
                "h_response_ms": "25.00",
                "expected_pattern": "bounded_blocking",
            },
            {
                "protocol": "PTHREAD_PRIO_PROTECT",
                "h_response_ms": "20.00",
                "expected_pattern": "bounded_blocking",
            },
        ],
    )

    out_md = tmp_path / "REPORT_SUMMARY.md"
    report = generate_report(input_dir=tmp_path, output_path=out_md)

    assert out_md.is_file()
    assert out_md.read_text(encoding="utf-8") == report

    # Section 1: all 4 core scenarios rendered
    for heading in ("### Pathfinder", "### Chain Blocking", "### Overload", "### Overhead"):
        assert heading in report

    # Section 2: controller mitigations
    assert "PROTOCOL_UPGRADE" in report
    assert "LOAD_SHEDDING" in report
    assert "Scenario YAML missing" not in report

    # Section 3: jitter summary
    assert "## 3. Jitter and WCET overrun contract-break analysis" in report
    assert "No jitter sweep results were available" not in report

    # Section 4: Simulator vs. POSIX side-by-side comparison
    sim_pathfinder = {
        str(row["protocol"]): float(row["max_response_time"])
        for row in core_rows
        if row["scenario"] == "pathfinder"
        and row["scheduler"] == "RM"
        and row["task_id"] == "H"
        and int(row["epsilon"]) == 0
    }
    sim_none = sim_pathfinder["NONE"]
    sim_pip = sim_pathfinder["PIP"]
    sim_icpp = sim_pathfinder["ICPP"]

    assert f"**{sim_none:.2f} ticks**" in report
    assert "**100.00 ms**" in report
    assert f"PIP / PTHREAD_PRIO_INHERIT | {sim_pip:.2f} ticks" in report
    assert f"ICPP / PTHREAD_PRIO_PROTECT | {sim_icpp:.2f} ticks" in report
    assert f"{sim_none / sim_pip:.2f}x" in report
    assert f"{sim_none / sim_icpp:.2f}x" in report
    assert "25.00 ms | 75.0% | 4.00x" in report
    assert "20.00 ms | 80.0% | 5.00x" in report


def test_generate_report_handles_missing_csvs_gracefully(tmp_path: Path) -> None:
    """Missing core, jitter, and POSIX CSVs produce clean notes without crashing."""
    out_md = tmp_path / "REPORT_SUMMARY.md"
    report = generate_report(input_dir=tmp_path, output_path=out_md)

    assert "_core_summary.csv is missing or contains no data._" in report
    assert "_No jitter sweep results were available._" in report
    assert "_POSIX results are unavailable." in report
    assert "PROTOCOL_UPGRADE" in report
    assert "Scenario YAML missing" not in report


def test_posix_comparison_edge_cases() -> None:
    """Handle missing Simulator core_rows and missing NONE POSIX baseline."""
    posix_only = posix_comparison(
        [
            {"protocol": "PTHREAD_PRIO_NONE", "h_response_ms": "80.0"},
            {"protocol": "PTHREAD_PRIO_INHERIT", "h_response_ms": "20.0"},
        ],
        core_rows=None,
    )
    assert "Unavailable | Unavailable | Unavailable | 20.00 ms | 75.0% | 4.00x" in posix_only

    no_baseline = posix_comparison(
        [{"protocol": "PTHREAD_PRIO_INHERIT", "h_response_ms": "20.0"}]
    )
    assert "PTHREAD_PRIO_NONE baseline was not found" in no_baseline


def test_scenario_comparison_sorts_epsilon_numerically() -> None:
    """Epsilon values sort numerically (2 before 10), not lexicographically."""
    rows = [
        {
            "scenario": "overhead",
            "scheduler": "RM",
            "protocol": "PIP",
            "epsilon": "10",
            "admission_accepted": "True",
            "total_jobs": "5",
            "missed_jobs": "1",
            "max_response_time": "12",
            "max_blocking": "2",
            "total_inversion_ticks": "0",
            "overhead_ticks": "10",
        },
        {
            "scenario": "overhead",
            "scheduler": "RM",
            "protocol": "PIP",
            "epsilon": "2",
            "admission_accepted": "True",
            "total_jobs": "5",
            "missed_jobs": "0",
            "max_response_time": "6",
            "max_blocking": "2",
            "total_inversion_ticks": "0",
            "overhead_ticks": "2",
        },
    ]
    md = scenario_comparison(rows)
    assert md.index("| RM | PIP | 2 |") < md.index("| RM | PIP | 10 |")


def test_report_cli_runs_outside_repo_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CLI resolves default scenarios dir even when invoked from another CWD."""
    monkeypatch.chdir(tmp_path)
    out_md = tmp_path / "nested" / "REPORT_SUMMARY.md"

    rc = main(["--in", str(tmp_path), "--out", str(out_md)])

    assert rc == 0
    content = out_md.read_text(encoding="utf-8")
    assert "Scenario YAML missing" not in content
    assert "PROTOCOL_UPGRADE" in content
    assert "LOAD_SHEDDING" in content
