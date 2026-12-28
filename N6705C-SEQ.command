#!/bin/bash
cd "$(dirname "$0")" || exit 1
if [ -x ".venv/bin/python" ]; then
    PYTHON=".venv/bin/python"
elif command -v python3 >/dev/null 2>&1; then
    PYTHON="python3"
elif command -v python >/dev/null 2>&1; then
    PYTHON="python"
else
    echo "Python 3.11+ was not found. Install Python and add it to PATH, or create a .venv in this folder." >&2
    exit 1
fi
exec "$PYTHON" -m n6705c_seq.webgui
