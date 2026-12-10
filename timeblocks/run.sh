#!/usr/bin/env sh
set -eu

export DATA_DIR="/data"
export OPTIONS_FILE="/data/options.json"
export PORT="8099"

if [ -f "${OPTIONS_FILE}" ]; then
  echo "[TimeBlocks] Načítám konfiguraci z ${OPTIONS_FILE}..."
fi

cd /opt/timeblocks
exec uvicorn app.main:app --host 0.0.0.0 --port "${PORT}" --proxy-headers --forwarded-allow-ips="*"
