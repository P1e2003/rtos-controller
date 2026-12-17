#!/usr/bin/env bash
set -Eeuo pipefail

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
    echo "[1/9] Creating virtual environment..."
    python3 -m venv "$VENV_DIR"
fi

if [[ "$NO_INSTALL" -eq 0 ]]; then
    echo "[1/9] Installing dependencies..."
    "$PYTHON" -m pip install -r requirements.txt
else
    echo "[1/9] Skipping dependency installation."
fi

mkdir -p "$OUTPUT_DIR"

echo "[2/9] Ruff lint..."
"$PYTHON" -m ruff check sim/ plots/ tests/

echo "[3/9] Full test suite..."
"$PYTHON" -m pytest -v

echo "[4/9] Soundness tests..."
"$PYTHON" -m pytest tests/test_soundness.py -v

echo "[5/9] Deterministic simulation..."
"$PYTHON" -m sim.runner --out "$OUTPUT_DIR"

echo "[6/9] Jitter and overrun sweep..."
"$PYTHON" -m sim.jitter \
    --scenario scenarios/jitter.yaml \
    --out "$OUTPUT_DIR/jitter_sweep.csv"

echo "[7/9] Optional POSIX demonstration..."

if command -v gcc >/dev/null 2>&1; then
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
        ./posix/pi_demo --mode all --csv > "$OUTPUT_DIR/posix_results.csv"
    else
        echo "SKIPPED: root or CAP_SYS_NICE is required."
    fi
else
    echo "SKIPPED: GCC is not installed."
fi

echo "[8/9] Generating plots..."
"$PYTHON" -m plots.gantt --in "$OUTPUT_DIR" --out "$OUTPUT_DIR"
"$PYTHON" -m plots.curves --in "$OUTPUT_DIR" --out "$OUTPUT_DIR"

echo "[9/9] Generating report..."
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