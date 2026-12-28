#!/usr/bin/env bash
# ============================================================================
# TerraSense-Ringserver — Operator Health & Stream Diagnostic Script
# ============================================================================

set -euo pipefail

CONFIG_DIR="/etc/terrasense-hub"
FDSNWS_PORT="8080"
RING_HTTP_PORT="18080"

if [ -f "${CONFIG_DIR}/hub.env" ]; then
    # shellcheck disable=SC1091
    source "${CONFIG_DIR}/hub.env"
fi

echo "=================================================================="
echo "  TerraSense Seismic Hub — Health Check"
echo "=================================================================="

for svc in ringserver.service terrasense-fdsnws.service; do
    if command -v systemctl &>/dev/null; then
        state="$(systemctl is-active "$svc" 2>/dev/null || true)"
        printf "  %-28s : %s\n" "$svc" "${state:-not-installed}"
    fi
done

echo "------------------------------------------------------------------"
echo "  Ringserver Version & Active Streams (${RINGSERVER_HTTP_URL:-http://127.0.0.1:18080}):"
if curl -fsS --max-time 3 "${RINGSERVER_HTTP_URL:-http://127.0.0.1:${RING_HTTP_PORT}}/id" 2>/dev/null; then
    echo ""
    curl -fsS --max-time 3 "${RINGSERVER_HTTP_URL:-http://127.0.0.1:${RING_HTTP_PORT}}/streams" 2>/dev/null || true
else
    echo "  [!] Could not reach Ringserver HTTP status endpoint."
fi

echo ""
echo "------------------------------------------------------------------"
echo "  FDSN StationXML Service (http://127.0.0.1:${FDSNWS_PORT}/healthz):"
if curl -fsS --max-time 3 "http://127.0.0.1:${FDSNWS_PORT}/healthz" 2>/dev/null; then
    echo ""
    echo "  Registered StationXML summary:"
    curl -fsS --max-time 3 "http://127.0.0.1:${FDSNWS_PORT}/fdsnws/station/1/query?level=station&format=text" 2>/dev/null || echo "  (No stations registered yet)"
else
    echo "  [!] Could not reach terrasense-fdsnws on port ${FDSNWS_PORT}."
fi
echo ""
echo "=================================================================="

