#!/usr/bin/env bash
# ============================================================================
# TerraSense-Ringserver — One-Command Hub Installer (Pi 4 & Cloud Ubuntu VM)
# ============================================================================
# Builds EarthScope Ringserver v4, sets up the FDSN StationXML Web Service &
# Portal, configures persistent buffers, and enables systemd auto-start units.
#
# Usage:
#   sudo ./scripts/install_hub.sh [options]
#
# Options:
#   --ring-size <size>     Ring buffer size (default: 1G; use 6G-10G in cloud)
#   --api-key <secret>     Shared API key for sensor StationXML uploads
#                          (auto-generated on first install if omitted)
#   --public-host <host>   Hostname/IP displayed on portal (default: auto IP)
#   --write-ip <cidr>      Allowed DataLink publisher CIDR (default: 0.0.0.0/0)
#   --datalink-port <port> Inbound DataLink TCP port (default: 16000)
#   --seedlink-port <port> Outbound SeedLink TCP port (default: 18000)
#   --fdsnws-port <port>   FDSN StationXML & Web Portal port (default: 8080)
#   --enable-ufw           Configure UFW firewall rules (SSH + 16000/18000/8080)
# ============================================================================

set -euo pipefail

if [ "${EUID}" -ne 0 ]; then
    echo "Error: please run with sudo:"
    echo "  sudo $0 $*"
    exit 1
fi

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
RUN_USER="${SUDO_USER:-$USER}"

RING_SIZE="1G"
API_KEY=""
PUBLIC_HOST=""
WRITE_IP_CIDR="0.0.0.0/0"
DATALINK_PORT="16000"
SEEDLINK_PORT="18000"
FDSNWS_PORT="8080"
RING_HTTP_PORT="18080"
SERVER_ID="TerraSense Seismic Network Hub"
ENABLE_UFW="false"

while [ $# -gt 0 ]; do
    case "$1" in
        --ring-size)     RING_SIZE="$2"; shift 2 ;;
        --api-key)       API_KEY="$2"; shift 2 ;;
        --public-host)   PUBLIC_HOST="$2"; shift 2 ;;
        --write-ip)      WRITE_IP_CIDR="$2"; shift 2 ;;
        --datalink-port) DATALINK_PORT="$2"; shift 2 ;;
        --seedlink-port) SEEDLINK_PORT="$2"; shift 2 ;;
        --fdsnws-port)   FDSNWS_PORT="$2"; shift 2 ;;
        --server-id)     SERVER_ID="$2"; shift 2 ;;
        --enable-ufw)    ENABLE_UFW="true"; shift 1 ;;
        -h|--help)
            sed -n '2,21p' "$0"
            exit 0
            ;;
        *)
            echo "Unknown option: $1 (try --help)"
            exit 1
            ;;
    esac
done

if [ -z "$PUBLIC_HOST" ]; then
    PUBLIC_HOST="$(hostname -I 2>/dev/null | awk '{print $1}')"
    PUBLIC_HOST="${PUBLIC_HOST:-127.0.0.1}"
fi

CONFIG_DIR="/etc/terrasense-hub"
DATA_DIR="/var/lib/terrasense-hub"
RING_DIR="${DATA_DIR}/ring"
XML_DIR="${DATA_DIR}/stationxml"
BIN_DIR="${REPO_DIR}/bin"
BUILD_DIR="${REPO_DIR}/build/ringserver-src"

echo "=================================================================="
echo "  TerraSense Ringserver + FDSN StationXML Hub Installer"
echo "=================================================================="
echo "  Repository   : ${REPO_DIR}"
echo "  Service User : ${RUN_USER}"
echo "  Ring Size    : ${RING_SIZE} (${RING_DIR})"
echo "  Public Host  : ${PUBLIC_HOST}"
echo ""

# 1. System dependencies
echo "[1/6] Installing system packages..."
apt-get update -qq
apt-get install -y --no-install-recommends \
    git build-essential ca-certificates curl python3 python3-venv python3-pip

# 2. Build EarthScope Ringserver v4
echo "[2/6] Building EarthScope Ringserver v4..."
mkdir -p "${BIN_DIR}" "${REPO_DIR}/build"
if [ ! -d "${BUILD_DIR}/.git" ]; then
    rm -rf "${BUILD_DIR}"
    git clone --depth 1 https://github.com/EarthScope/ringserver.git "${BUILD_DIR}"
else
    git -C "${BUILD_DIR}" pull --ff-only || true
fi
make -C "${BUILD_DIR}"
cp "${BUILD_DIR}/ringserver" "${BIN_DIR}/ringserver"
chmod 755 "${BIN_DIR}/ringserver"
chown -R "${RUN_USER}:${RUN_USER}" "${BIN_DIR}" "${REPO_DIR}/build"

# 3. Python virtual environment for FDSN StationXML Web Service
echo "[3/6] Setting up Python virtual environment for FDSN StationXML service..."
if [ ! -x "${REPO_DIR}/.venv/bin/python" ]; then
    sudo -u "${RUN_USER}" python3 -m venv "${REPO_DIR}/.venv"
fi
sudo -u "${RUN_USER}" "${REPO_DIR}/.venv/bin/pip" install -q --upgrade pip
sudo -u "${RUN_USER}" "${REPO_DIR}/.venv/bin/pip" install -q -r "${REPO_DIR}/stationxml_service/requirements.txt"

# 4. Storage directories & configuration files
echo "[4/6] Writing configuration files to ${CONFIG_DIR}..."
mkdir -p "${CONFIG_DIR}" "${RING_DIR}" "${XML_DIR}"
chown -R "${RUN_USER}:${RUN_USER}" "${DATA_DIR}"

# Preserve existing API and Admin keys on re-installs
ADMIN_KEY=""
if [ -f "${CONFIG_DIR}/hub.env" ]; then
    if [ -z "$API_KEY" ]; then
        API_KEY="$(grep -E '^STATIONXML_API_KEY=' "${CONFIG_DIR}/hub.env" | head -n1 | cut -d'=' -f2- || true)"
    fi
    ADMIN_KEY="$(grep -E '^STATIONXML_ADMIN_KEY=' "${CONFIG_DIR}/hub.env" | head -n1 | cut -d'=' -f2- || true)"
fi
if [ -z "$API_KEY" ]; then
    API_KEY="$(python3 -c 'import secrets; print(secrets.token_urlsafe(24))')"
fi
if [ -z "$ADMIN_KEY" ]; then
    ADMIN_KEY="$(python3 -c 'import secrets; print(secrets.token_urlsafe(28))')"
fi

# Render ring.conf from template
sed \
    -e "s|__RING_DIR__|${RING_DIR}|g" \
    -e "s|__RING_SIZE__|${RING_SIZE}|g" \
    -e "s|__SERVER_ID__|${SERVER_ID}|g" \
    -e "s|__DATALINK_PORT__|${DATALINK_PORT}|g" \
    -e "s|__SEEDLINK_PORT__|${SEEDLINK_PORT}|g" \
    -e "s|__RING_HTTP_PORT__|${RING_HTTP_PORT}|g" \
    -e "s|__WRITE_IP_CIDR__|${WRITE_IP_CIDR}|g" \
    "${REPO_DIR}/config/ring.conf.template" > "${CONFIG_DIR}/ring.conf"

cat > "${CONFIG_DIR}/hub.env" <<EOF
FDSNWS_HOST=0.0.0.0
FDSNWS_PORT=${FDSNWS_PORT}
STATIONXML_STORAGE_DIR=${XML_DIR}
STATIONXML_API_KEY=${API_KEY}
STATIONXML_ADMIN_KEY=${ADMIN_KEY}
PUBLIC_SEEDLINK_HOST=${PUBLIC_HOST}
PUBLIC_SEEDLINK_PORT=${SEEDLINK_PORT}
RINGSERVER_HTTP_URL=http://127.0.0.1:${RING_HTTP_PORT}
RINGSERVER_SEEDLINK_HOST=127.0.0.1
RINGSERVER_SEEDLINK_PORT=${SEEDLINK_PORT}
FDSN_SOURCE=TerraSense Seismic Network
FDSN_SENDER=CrisisLab-TerraSense
EOF
chmod 640 "${CONFIG_DIR}/hub.env"
chown root:"${RUN_USER}" "${CONFIG_DIR}/hub.env"

# 5. Systemd services
echo "[5/6] Installing and starting systemd services..."
# Stop any manual foreground ringserver or old unit cleanly if needed
sed \
    -e "s|__RUN_USER__|${RUN_USER}|g" \
    -e "s|__INSTALL_DIR__|${REPO_DIR}|g" \
    "${REPO_DIR}/systemd/ringserver.service" > /etc/systemd/system/ringserver.service

sed \
    -e "s|__RUN_USER__|${RUN_USER}|g" \
    -e "s|__INSTALL_DIR__|${REPO_DIR}|g" \
    "${REPO_DIR}/systemd/terrasense-fdsnws.service" > /etc/systemd/system/terrasense-fdsnws.service

systemctl daemon-reload
systemctl enable ringserver.service terrasense-fdsnws.service
systemctl restart ringserver.service
systemctl restart terrasense-fdsnws.service

# 6. Optional UFW firewall rules
if [ "${ENABLE_UFW}" = "true" ]; then
    echo "[6/6] Configuring UFW firewall rules..."
    apt-get install -y --no-install-recommends ufw
    ufw allow OpenSSH
    ufw allow "${DATALINK_PORT}/tcp" comment "TerraSense DataLink Ingest"
    ufw allow "${SEEDLINK_PORT}/tcp" comment "TerraSense SeedLink Stream"
    ufw allow "${FDSNWS_PORT}/tcp"   comment "TerraSense FDSN StationXML Portal"
    ufw --force enable
else
    echo "[6/6] Skipping UFW setup (pass --enable-ufw on cloud VMs if desired)."
fi

sleep 2
echo ""
echo "=================================================================="
echo "  TerraSense Seismic Hub Installed & Running!"
echo "=================================================================="
echo "  ringserver.service        : $(systemctl is-active ringserver.service)"
echo "  terrasense-fdsnws.service : $(systemctl is-active terrasense-fdsnws.service)"
echo ""
echo "  Sensor DataLink Push Target : ${PUBLIC_HOST}:${DATALINK_PORT}"
echo "  Client SeedLink Pull Target : ${PUBLIC_HOST}:${SEEDLINK_PORT}"
echo "  Web Portal & StationXML     : http://${PUBLIC_HOST}:${FDSNWS_PORT}/"
echo "  FDSN StationWS Endpoint     : http://${PUBLIC_HOST}:${FDSNWS_PORT}/fdsnws/station/1/query"
echo ""
echo "  Sensor Upload API Key (X-API-Key):"
echo "    ${API_KEY}"
echo "  (Saved in ${CONFIG_DIR}/hub.env)"
echo "=================================================================="

