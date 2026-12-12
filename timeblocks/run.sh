#!/usr/bin/env sh
set -eu

export DATA_DIR="/data"
export OPTIONS_FILE="/data/options.json"
export PORT="8099"

if [ -z "${SUPERVISOR_TOKEN:-}" ] && [ -f "/run/s6/container_environment/SUPERVISOR_TOKEN" ]; then
  SUPERVISOR_TOKEN="$(cat /run/s6/container_environment/SUPERVISOR_TOKEN)"
  export SUPERVISOR_TOKEN
fi

if [ -f "${OPTIONS_FILE}" ]; then
  echo "[TimeBlocks] Načítám konfiguraci z ${OPTIONS_FILE}..."
fi

if [ -n "${SUPERVISOR_TOKEN:-}" ]; then
  echo "[TimeBlocks] SUPERVISOR_TOKEN detekován — připojuji se k Home Assistant API."
else
  echo "[TimeBlocks] VAROVÁNÍ: SUPERVISOR_TOKEN není nastaven — běžím bez HA Supervisoru."
fi

cd /opt/timeblocks
exec uvicorn app.main:app --host 0.0.0.0 --port "${PORT}" --proxy-headers --forwarded-allow-ips="*"
