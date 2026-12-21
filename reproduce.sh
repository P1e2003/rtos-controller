#!/usr/bin/env bash
set -Eeuo pipefail
export MPLBACKEND=Agg

START_TIME=$SECONDS
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT_DIR"

VENV_DIR="$ROOT_DIR/.venv"
PYTHON="$VENV_DIR/bin/python"
OUTPUT_DIR="$ROOT_DIR/outputs"

NO_INSTALL=0

if [[ "${1:-}" == "--no-install" ]]; then
    NO_INSTALL=1
elif [[ $# -gt 0 ]]; then
    echo "Usage: ./reproduce.sh [--no-install]"
    exit 2
fi

echo "=== RTOS Controller Reproduction Pipeline ==="

if ! command -v python3 >/dev/null 2>&1; then
    echo "ERROR: python3 is required."
    exit 1
fi

python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' || {
    echo "ERROR: Python 3.10 or newer is required."
    exit 1
}

if [[ ! -x "$PYTHON" ]]; then
    if [[ "$NO_INSTALL" -eq 1 ]]; then
        echo "ERROR: .venv does not exist. Run ./reproduce.sh first."
        exit 1
    fi
    echo "[1/8] Creating virtual environment..."
    python3 -m venv "$VENV_DIR"
fi

if [[ "$NO_INSTALL" -eq 0 ]]; then
    echo "[1/8] Installing dependencies..."
    "$PYTHON" -m pip install -r requirements.txt
else
    echo "[1/8] Skipping dependency installation."
fi

mkdir -p "$OUTPUT_DIR"

echo "[2/8] Ruff lint..."
"$PYTHON" -m ruff check sim/ plots/ tests/

echo "[3/8] Full test suite (including 1,000-set soundness sweep)..."
"$PYTHON" -m pytest -v

echo "[4/8] Deterministic simulation..."
"$PYTHON" -m sim.runner --out "$OUTPUT_DIR"

echo "[5/8] Jitter and overrun sweep..."
"$PYTHON" -m sim.jitter \
    --scenario scenarios/jitter.yaml \
    --out "$OUTPUT_DIR/jitter_sweep.csv"

echo "[6/8] Optional POSIX demonstration..."
rm -f "$OUTPUT_DIR/posix_results.csv" "$OUTPUT_DIR/posix_vs_sim.png"

if command -v gcc >/dev/null 2>&1 && command -v make >/dev/null 2>&1; then
    make -C posix

    HAS_CAP_SYS_NICE=0

    if [[ "$(id -u)" -eq 0 ]]; then
        HAS_CAP_SYS_NICE=1
    elif command -v getcap >/dev/null 2>&1; then
        if getcap posix/pi_demo 2>/dev/null | grep -q 'cap_sys_nice'; then
            HAS_CAP_SYS_NICE=1
        fi
    fi

    if [[ "$HAS_CAP_SYS_NICE" -eq 1 ]]; then
        POSIX_TMP="$(mktemp)"
        POSIX_RC=0
        ./posix/pi_demo --mode all --csv > "$POSIX_TMP" || POSIX_RC=$?
        if [[ "$POSIX_RC" -eq 0 && -s "$POSIX_TMP" ]]; then
            mv "$POSIX_TMP" "$OUTPUT_DIR/posix_results.csv"
        elif [[ "$POSIX_RC" -eq 77 ]]; then
            rm -f "$POSIX_TMP"
            echo "SKIPPED: Skipping SCHED_FIFO run without CAP_SYS_NICE (exit 77); run: sudo ./posix/pi_demo --mode all"
        else
            rm -f "$POSIX_TMP"
            echo "ERROR: posix/pi_demo failed with exit code $POSIX_RC" >&2
            exit "$POSIX_RC"
        fi
    else
        echo "SKIPPED: Skipping SCHED_FIFO run without CAP_SYS_NICE; run: sudo ./posix/pi_demo --mode all"
    fi
else
    echo "SKIPPED: GCC or make is not installed."
fi

echo "[7/8] Generating plots..."
"$PYTHON" -m plots.gantt --in "$OUTPUT_DIR" --out "$OUTPUT_DIR"
"$PYTHON" -m plots.curves --in "$OUTPUT_DIR" --out "$OUTPUT_DIR"

echo "[8/8] Generating report..."
"$PYTHON" -m sim.report \
    --in "$OUTPUT_DIR" \
    --out "$OUTPUT_DIR/REPORT_SUMMARY.md"

ELAPSED=$((SECONDS - START_TIME))

echo
echo "=== PIPELINE COMPLETED ==="
echo "Elapsed time: ${ELAPSED} seconds"
echo
echo "Generated artifacts:"
find "$OUTPUT_DIR" -maxdepth 1 -type f -print | sort

if [[ "$ELAPSED" -lt 30 ]]; then
    echo "Runtime target: UNDER 30 SECONDS"
else
    echo "Runtime target: OVER 30 SECONDS"
fi
