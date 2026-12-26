#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$SCRIPT_DIR"

echo "=== Catalogue PDF Optimizer — Strict MozJPEG (macOS) ==="

# 1. Require Python 3
if ! command -v python3 >/dev/null 2>&1; then
    echo "ERROR: Python 3 is not installed. Download from https://www.python.org/downloads/"
    exit 1
fi

# 2. Require genuine MozJPEG cjpeg (auto-install via Homebrew if missing)
if [ ! -f "/opt/homebrew/opt/mozjpeg/bin/cjpeg" ] && [ ! -f "/usr/local/opt/mozjpeg/bin/cjpeg" ] && ! command -v cjpeg >/dev/null 2>&1; then
    if command -v brew >/dev/null 2>&1; then
        echo "First-time setup: installing MozJPEG via Homebrew..."
        brew install mozjpeg
    else
        echo "ERROR: MozJPEG is not installed and Homebrew was not found."
        echo "Install Homebrew (https://brew.sh) and run: brew install mozjpeg"
        exit 1
    fi
fi

# 3. One-time virtual environment & package install
VENV_PY="$SCRIPT_DIR/.venv/bin/python"
if [ ! -x "$VENV_PY" ]; then
    echo "First-time setup: installing Python libraries..."
    python3 -m venv "$SCRIPT_DIR/.venv"
    "$VENV_PY" -m pip install --upgrade pip >/dev/null
    "$VENV_PY" -m pip install pymupdf pillow numpy
fi

# 4. Run on passed files/folders, or default to ./masters
if [ "$#" -eq 0 ]; then
    mkdir -p "$SCRIPT_DIR/masters"
    if ! ls "$SCRIPT_DIR/masters"/*.pdf >/dev/null 2>&1; then
        echo ""
        echo "Put your Canva Print (RGB) PDFs inside:"
        echo "  $SCRIPT_DIR/masters/"
        echo "Then run this script again."
        exit 0
    fi
    "$VENV_PY" "$SCRIPT_DIR/build_catalogues.py" "$SCRIPT_DIR/masters" --out-dir "$SCRIPT_DIR/output"
else
    "$VENV_PY" "$SCRIPT_DIR/build_catalogues.py" "$@" --out-dir "$SCRIPT_DIR/output"
fi

echo ""
echo "SUCCESS! Outputs saved in: $SCRIPT_DIR/output"
