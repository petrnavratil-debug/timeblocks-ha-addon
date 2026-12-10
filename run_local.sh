#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR/timeblocks"

export DATA_DIR="$SCRIPT_DIR/timeblocks/data"
mkdir -p "$DATA_DIR"

echo "Spouštím TimeBlocks na http://127.0.0.1:8099 ..."
if [ -x ".venv/bin/uvicorn" ]; then
  exec .venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8099 --reload
else
  exec uv run --python 3.12 --with-requirements app/requirements.txt \
    uvicorn app.main:app --host 127.0.0.1 --port 8099 --reload
fi
