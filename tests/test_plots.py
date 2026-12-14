from __future__ import annotations

import csv
from pathlib import Path

from plots import curves, gantt
from sim.jitter import JITTER_COLUMNS
from sim.runner import SUMMARY_COLUMNS, TRACE_COLUMNS

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def _write_csv(path: Path, fieldnames: list[str], rows: list[dict[str, object]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def _assert_valid_png(path: Path) -> None:
    assert path.exists(), f"Expected PNG file to exist: {path}"
    data = path.read_bytes()
    assert len(data) > 1000, f"PNG file unexpectedly small ({len(data)} bytes): {path}"
    assert data.startswith(PNG_SIGNATURE), f"Invalid PNG header in {path}"


def test_gantt_renders_pathfinder_chain_blocking_and_overhead_pngs(
    tmp_path: Path,
) -> None:
    in_dir = tmp_path / "in"
    out_dir = tmp_path / "out"

    # Synthetic trace fixtures covering all 6 TickCategories + IDLE sentinel rows.
    pathfinder_none = [
        {"tick": 0, "task_id": "L", "job_index": 0, "category": "RUNNING", "is_overhead": False, "system_ceiling": 0},
        {"tick": 1, "task_id": "H", "job_index": 0, "category": "DIRECT_BLOCKING", "is_overhead": False, "system_ceiling": 0},
        {"tick": 1, "task_id": "L", "job_index": 0, "category": "RUNNING", "is_overhead": False, "system_ceiling": 0},
        {"tick": 2, "task_id": "H", "job_index": 0, "category": "INVERSION", "is_overhead": False, "system_ceiling": 0},
        {"tick": 2, "task_id": "M", "job_index": 0, "category": "RUNNING", "is_overhead": False, "system_ceiling": 0},
        {"tick": 2, "task_id": "L", "job_index": 0, "category": "INTERFERENCE", "is_overhead": False, "system_ceiling": 0},
        {"tick": 3, "task_id": "", "job_index": "", "category": "IDLE", "is_overhead": False, "system_ceiling": 0},
    ]
    pathfinder_pip = [
        {"tick": 0, "task_id": "L", "job_index": 0, "category": "RUNNING", "is_overhead": False, "system_ceiling": 0},
        {"tick": 1, "task_id": "H", "job_index": 0, "category": "DIRECT_BLOCKING", "is_overhead": False, "system_ceiling": 0},
        {"tick": 1, "task_id": "M", "job_index": 0, "category": "CEILING_OR_PUSH_THROUGH_BLOCKING", "is_overhead": False, "system_ceiling": 0},
        {"tick": 1, "task_id": "L", "job_index": 0, "category": "RUNNING", "is_overhead": False, "system_ceiling": 0},
        {"tick": 2, "task_id": "H", "job_index": 0, "category": "RUNNING", "is_overhead": False, "system_ceiling": 0},
    ]
    overhead_eps1 = [
        {"tick": 0, "task_id": "T3", "job_index": 0, "category": "RUNNING", "is_overhead": False, "system_ceiling": 0},
        {"tick": 1, "task_id": "T1", "job_index": 0, "category": "OVERHEAD", "is_overhead": True, "system_ceiling": 0},
        {"tick": 1, "task_id": "T3", "job_index": 0, "category": "OVERHEAD", "is_overhead": True, "system_ceiling": 0},
        {"tick": 2, "task_id": "T1", "job_index": 0, "category": "RUNNING", "is_overhead": False, "system_ceiling": 0},
    ]

    _write_csv(in_dir / "pathfinder_rm_none_eps0_trace.csv", TRACE_COLUMNS, pathfinder_none)
    _write_csv(in_dir / "pathfinder_rm_pip_eps0_trace.csv", TRACE_COLUMNS, pathfinder_pip)
    _write_csv(in_dir / "chain_blocking_rm_pip_eps0_trace.csv", TRACE_COLUMNS, pathfinder_none)
    _write_csv(in_dir / "chain_blocking_rm_icpp_eps0_trace.csv", TRACE_COLUMNS, pathfinder_pip)
    _write_csv(in_dir / "overhead_rm_pip_eps0_trace.csv", TRACE_COLUMNS, pathfinder_pip)
    _write_csv(in_dir / "overhead_rm_pip_eps1_trace.csv", TRACE_COLUMNS, overhead_eps1)

    _write_csv(
        in_dir / "core_summary.csv",
        SUMMARY_COLUMNS,
        [
            {
                "scenario": "pathfinder",
                "scheduler": "RM",
                "protocol": "NONE",
                "epsilon": 0,
                "admission_accepted": False,
                "total_utilization": 0.666667,
                "task_id": "H",
                "total_jobs": 1,
                "missed_jobs": 1,
                "miss_ratio": 1.0,
                "max_response_time": 11,
                "max_blocking": 2,
                "total_inversion_ticks": 6,
                "miss_causes": "INVERSION_MISS",
                "context_switches": 4,
                "lock_ops": 4,
                "priority_changes": 0,
                "overhead_ticks": 0,
            }
        ],
    )

    assert gantt.main(["--in", str(in_dir), "--out", str(out_dir)]) == 0
    _assert_valid_png(out_dir / "pathfinder_gantt.png")
    _assert_valid_png(out_dir / "chain_blocking_gantt.png")
    _assert_valid_png(out_dir / "overhead_gantt.png")


def test_overload_and_overhead_curves_render_valid_png(tmp_path: Path) -> None:
    in_dir = tmp_path / "in"
    out_dir = tmp_path / "out"

    summary_rows = [
        # Overload rows (RM vs EDF)
        {"scenario": "overload", "scheduler": "RM", "protocol": "NONE", "epsilon": 0, "admission_accepted": False, "total_utilization": 1.308333, "task_id": "T1", "total_jobs": 12, "missed_jobs": 0, "miss_ratio": 0.0, "max_response_time": 2, "max_blocking": 0, "total_inversion_ticks": 0, "miss_causes": "", "context_switches": 31, "lock_ops": 0, "priority_changes": 0, "overhead_ticks": 0},
        {"scenario": "overload", "scheduler": "RM", "protocol": "NONE", "epsilon": 0, "admission_accepted": False, "total_utilization": 1.308333, "task_id": "T2", "total_jobs": 8, "missed_jobs": 8, "miss_ratio": 1.0, "max_response_time": 30, "max_blocking": 0, "total_inversion_ticks": 0, "miss_causes": "OVERLOAD_MISS", "context_switches": 31, "lock_ops": 0, "priority_changes": 0, "overhead_ticks": 0},
        {"scenario": "overload", "scheduler": "EDF", "protocol": "NONE", "epsilon": 0, "admission_accepted": False, "total_utilization": 1.308333, "task_id": "T1", "total_jobs": 12, "missed_jobs": 8, "miss_ratio": 0.666667, "max_response_time": 15, "max_blocking": 0, "total_inversion_ticks": 0, "miss_causes": "OVERLOAD_MISS", "context_switches": 20, "lock_ops": 0, "priority_changes": 0, "overhead_ticks": 0},
        {"scenario": "overload", "scheduler": "EDF", "protocol": "NONE", "epsilon": 0, "admission_accepted": False, "total_utilization": 1.308333, "task_id": "T2", "total_jobs": 8, "missed_jobs": 5, "miss_ratio": 0.625, "max_response_time": 16, "max_blocking": 0, "total_inversion_ticks": 0, "miss_causes": "OVERLOAD_MISS", "context_switches": 20, "lock_ops": 0, "priority_changes": 0, "overhead_ticks": 0},
        # Overhead rows (eps=0 vs eps=1, multiple task rows per run)
        {"scenario": "overhead", "scheduler": "RM", "protocol": "PIP", "epsilon": 0, "admission_accepted": True, "total_utilization": 0.75, "task_id": "T1", "total_jobs": 5, "missed_jobs": 0, "miss_ratio": 0.0, "max_response_time": 3, "max_blocking": 1, "total_inversion_ticks": 0, "miss_causes": "", "context_switches": 9, "lock_ops": 26, "priority_changes": 2, "overhead_ticks": 0},
        {"scenario": "overhead", "scheduler": "RM", "protocol": "PIP", "epsilon": 0, "admission_accepted": True, "total_utilization": 0.75, "task_id": "T2", "total_jobs": 4, "missed_jobs": 0, "miss_ratio": 0.0, "max_response_time": 5, "max_blocking": 0, "total_inversion_ticks": 0, "miss_causes": "", "context_switches": 9, "lock_ops": 26, "priority_changes": 2, "overhead_ticks": 0},
        {"scenario": "overhead", "scheduler": "RM", "protocol": "PIP", "epsilon": 1, "admission_accepted": True, "total_utilization": 0.75, "task_id": "T1", "total_jobs": 5, "missed_jobs": 0, "miss_ratio": 0.0, "max_response_time": 6, "max_blocking": 1, "total_inversion_ticks": 0, "miss_causes": "", "context_switches": 16, "lock_ops": 20, "priority_changes": 2, "overhead_ticks": 16},
        {"scenario": "overhead", "scheduler": "EDF", "protocol": "SRP", "epsilon": 0, "admission_accepted": True, "total_utilization": 0.75, "task_id": "T1", "total_jobs": 5, "missed_jobs": 0, "miss_ratio": 0.0, "max_response_time": 3, "max_blocking": 1, "total_inversion_ticks": 0, "miss_causes": "", "context_switches": 9, "lock_ops": 26, "priority_changes": 0, "overhead_ticks": 0},
        {"scenario": "overhead", "scheduler": "EDF", "protocol": "SRP", "epsilon": 1, "admission_accepted": True, "total_utilization": 0.75, "task_id": "T1", "total_jobs": 5, "missed_jobs": 0, "miss_ratio": 0.0, "max_response_time": 5, "max_blocking": 1, "total_inversion_ticks": 0, "miss_causes": "", "context_switches": 11, "lock_ops": 26, "priority_changes": 0, "overhead_ticks": 11},
    ]
    _write_csv(in_dir / "core_summary.csv", SUMMARY_COLUMNS, summary_rows)

    assert curves.main(["--in", str(in_dir), "--out", str(out_dir)]) == 0
    _assert_valid_png(out_dir / "overload_miss_ratio.png")
    _assert_valid_png(out_dir / "overhead_comparison.png")
    assert not (out_dir / "posix_vs_sim.png").exists()


def test_jitter_and_posix_comparison_curves_render_and_skip_gracefully(
    tmp_path: Path,
) -> None:
    in_dir = tmp_path / "in"
    out_no_posix = tmp_path / "out_no_posix"
    out_with_posix = tmp_path / "out_with_posix"

    jitter_rows = [
        {"scheduler": "RM", "protocol": "NONE", "jitter_amplitude": 1.0, "overrun_pct": 0.0, "seed": 0, "admission_accepted": False, "total_jobs": 30, "missed_jobs": 3, "miss_ratio": 0.10, "overrun_misses": 0, "inversion_misses": 3},
        {"scheduler": "RM", "protocol": "NONE", "jitter_amplitude": 1.0, "overrun_pct": 0.0, "seed": 1, "admission_accepted": False, "total_jobs": 30, "missed_jobs": 3, "miss_ratio": 0.10, "overrun_misses": 0, "inversion_misses": 3},
        {"scheduler": "RM", "protocol": "NONE", "jitter_amplitude": 1.0, "overrun_pct": 0.5, "seed": 0, "admission_accepted": False, "total_jobs": 30, "missed_jobs": 6, "miss_ratio": 0.20, "overrun_misses": 0, "inversion_misses": 3},
        {"scheduler": "RM", "protocol": "PIP", "jitter_amplitude": 1.0, "overrun_pct": 0.0, "seed": 0, "admission_accepted": True, "total_jobs": 30, "missed_jobs": 0, "miss_ratio": 0.0, "overrun_misses": 0, "inversion_misses": 0},
        {"scheduler": "RM", "protocol": "PIP", "jitter_amplitude": 1.0, "overrun_pct": 0.5, "seed": 0, "admission_accepted": True, "total_jobs": 30, "missed_jobs": 4, "miss_ratio": 0.133333, "overrun_misses": 4, "inversion_misses": 0},
        {"scheduler": "EDF", "protocol": "SRP", "jitter_amplitude": 1.0, "overrun_pct": 0.0, "seed": 0, "admission_accepted": True, "total_jobs": 30, "missed_jobs": 0, "miss_ratio": 0.0, "overrun_misses": 0, "inversion_misses": 0},
        {"scheduler": "EDF", "protocol": "SRP", "jitter_amplitude": 1.0, "overrun_pct": 0.5, "seed": 0, "admission_accepted": True, "total_jobs": 30, "missed_jobs": 2, "miss_ratio": 0.066667, "overrun_misses": 2, "inversion_misses": 0},
    ]
    _write_csv(in_dir / "jitter_sweep.csv", JITTER_COLUMNS, jitter_rows)

    pathfinder_summary = [
        {"scenario": "pathfinder", "scheduler": "RM", "protocol": "NONE", "epsilon": 0, "admission_accepted": False, "total_utilization": 0.666667, "task_id": "H", "total_jobs": 1, "missed_jobs": 1, "miss_ratio": 1.0, "max_response_time": 11, "max_blocking": 2, "total_inversion_ticks": 6, "miss_causes": "INVERSION_MISS", "context_switches": 4, "lock_ops": 4, "priority_changes": 0, "overhead_ticks": 0},
        {"scenario": "pathfinder", "scheduler": "RM", "protocol": "PIP", "epsilon": 0, "admission_accepted": True, "total_utilization": 0.666667, "task_id": "H", "total_jobs": 1, "missed_jobs": 0, "miss_ratio": 0.0, "max_response_time": 5, "max_blocking": 2, "total_inversion_ticks": 0, "miss_causes": "", "context_switches": 3, "lock_ops": 4, "priority_changes": 2, "overhead_ticks": 0},
        {"scenario": "pathfinder", "scheduler": "RM", "protocol": "ICPP", "epsilon": 0, "admission_accepted": True, "total_utilization": 0.666667, "task_id": "H", "total_jobs": 1, "missed_jobs": 0, "miss_ratio": 0.0, "max_response_time": 5, "max_blocking": 2, "total_inversion_ticks": 0, "miss_causes": "", "context_switches": 3, "lock_ops": 4, "priority_changes": 2, "overhead_ticks": 0},
    ]
    _write_csv(in_dir / "core_summary.csv", SUMMARY_COLUMNS, pathfinder_summary)

    # Without posix_results.csv: jitter renders cleanly, posix_vs_sim skips gracefully.
    assert curves.main(["--in", str(in_dir), "--out", str(out_no_posix)]) == 0
    _assert_valid_png(out_no_posix / "jitter_miss_curve.png")
    assert not (out_no_posix / "posix_vs_sim.png").exists()

    # With posix_results.csv matching posix/pi_demo.c --csv schema: both render cleanly.
    _write_csv(
        in_dir / "posix_results.csv",
        ["protocol", "h_response_ms", "expected_pattern"],
        [
            {"protocol": "PTHREAD_PRIO_NONE", "h_response_ms": "155.42", "expected_pattern": "inversion_gt_120ms"},
            {"protocol": "PTHREAD_PRIO_INHERIT", "h_response_ms": "35.61", "expected_pattern": "bounded_lt_60ms"},
            {"protocol": "PTHREAD_PRIO_PROTECT", "h_response_ms": "35.48", "expected_pattern": "bounded_lt_60ms"},
        ],
    )
    assert curves.main(["--in", str(in_dir), "--out", str(out_with_posix)]) == 0
    _assert_valid_png(out_with_posix / "jitter_miss_curve.png")
    _assert_valid_png(out_with_posix / "posix_vs_sim.png")
