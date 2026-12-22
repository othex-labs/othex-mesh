#!/usr/bin/env bash
# install_service.sh
#
# Sets up Othex Mesh as a persistent systemd service running as
# the current user from the current repo directory. No separate service account
# is needed. After installation, git pull and rebuilds work without any sudo -u
# gymnastics.
#
# Run from anywhere inside the repo:
#   bash scripts/setup/install_service.sh

set -e

RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
CYAN='\033[0;36m'
BOLD='\033[1m'
NC='\033[0m'

SERVICE_NAME="othex-mesh"
REPO_DIR="$(cd "$(dirname "$0")/../.." && pwd)"
CURRENT_USER="$(id -un)"
SERVICE_FILE="/etc/systemd/system/${SERVICE_NAME}.service"
# The login and the Bluetooth PIN. Not in the service file: every user of this
# computer can ask systemd what is in that one.
SECRETS_FILE="/etc/${SERVICE_NAME}-secrets.env"
SECRETS_FILE_2="/etc/${SERVICE_NAME}-secrets-2.env"  # takes turns with it: see where they are written
FRONTEND_MODE="build"

echo -e "${BOLD}=== Othex Mesh — Service Installer ===${NC}"
echo

# ── sanity checks ──────────────────────────────────────────────────────────────

if [ "$(uname -s)" != "Linux" ]; then
    echo -e "${RED}Error: this script is for Linux (systemd) only.${NC}"
    exit 1
fi

if ! command -v systemctl &>/dev/null; then
    echo -e "${RED}Error: systemd not found. This script requires a systemd-based Linux system.${NC}"
    exit 1
fi

if ! command -v uv &>/dev/null; then
    echo -e "${RED}Error: 'uv' not found. Install it first:${NC}"
    echo    "  curl -LsSf https://astral.sh/uv/install.sh | sh"
    exit 1
fi

if ! command -v python3 &>/dev/null; then
    echo -e "${RED}Error: python3 is required but was not found.${NC}"
    exit 1
fi

UV_BIN="$(command -v uv)"
UVICORN_BIN="$REPO_DIR/.venv/bin/uvicorn"

echo -e "  Installing as user : ${CYAN}${CURRENT_USER}${NC}"
echo -e "  Repo directory     : ${CYAN}${REPO_DIR}${NC}"
echo -e "  Service name       : ${CYAN}${SERVICE_NAME}${NC}"
echo -e "  uv                 : ${CYAN}${UV_BIN}${NC}"
echo

version_major() {
    local version="$1"
    version="${version#v}"
    printf '%s' "${version%%.*}"
}

require_minimum_version() {
    local tool_name="$1"
    local detected_version="$2"
    local minimum_major="$3"
    local major
    major="$(version_major "$detected_version")"
    if ! [[ "$major" =~ ^[0-9]+$ ]] || [ "$major" -lt "$minimum_major" ]; then
        echo -e "${RED}Error: ${tool_name} ${minimum_major}+ is required for a local frontend build, but found ${detected_version}.${NC}"
        exit 1
    fi
}

# Vite, which builds the web pages, needs Node.js 20.19+ or 22.12+ (not 21).
require_node_version() {
    local major minor
    IFS=. read -r major minor _ <<< "${1#v}"
    if [[ "$major" =~ ^[0-9]+$ && "$minor" =~ ^[0-9]+$ ]]; then
        if [ "$major" -gt 22 ] || { [ "$major" -eq 22 ] && [ "$minor" -ge 12 ]; } ||
            { [ "$major" -eq 20 ] && [ "$minor" -ge 19 ]; }; then
            return 0
        fi
    fi
    echo -e "${RED}Error: Node.js 20.19+ or 22.12+ is required for a local frontend build, but found ${1}.${NC}"
    exit 1
}

# ── transport selection ────────────────────────────────────────────────────────

echo -e "${BOLD}─── Transport ───────────────────────────────────────────────────────${NC}"
echo "How is your MeshCore radio connected?"
echo "  1) Serial — auto-detect port (default)"
echo "  2) Serial — specify port manually"
echo "  3) TCP (network connection)"
echo "  4) BLE (Bluetooth)"
echo
read -rp "Select transport [1-4] (default: 1): " TRANSPORT_CHOICE
TRANSPORT_CHOICE="${TRANSPORT_CHOICE:-1}"
echo

NEED_DIALOUT=false
SERIAL_PORT=""
TCP_HOST=""
TCP_PORT=""
BLE_ADDRESS=""
BLE_PIN=""

case "$TRANSPORT_CHOICE" in
    1)
        echo -e "${GREEN}Serial auto-detect selected.${NC}"
        NEED_DIALOUT=true
        ;;
    2)
        read -rp "Serial port path (default: /dev/ttyUSB0): " SERIAL_PORT
        SERIAL_PORT="${SERIAL_PORT:-/dev/ttyUSB0}"
        echo -e "${GREEN}Serial port: ${SERIAL_PORT}${NC}"
        NEED_DIALOUT=true
        ;;
    3)
        read -rp "TCP host (IP address or hostname): " TCP_HOST
        while [ -z "$TCP_HOST" ]; do
            echo -e "${RED}TCP host is required.${NC}"
            read -rp "TCP host: " TCP_HOST
        done
        read -rp "TCP port (default: 5000): " TCP_PORT
        TCP_PORT="${TCP_PORT:-5000}"
        echo -e "${GREEN}TCP: ${TCP_HOST}:${TCP_PORT}${NC}"
        ;;
    4)
        read -rp "BLE device address (e.g. AA:BB:CC:DD:EE:FF): " BLE_ADDRESS
        while [ -z "$BLE_ADDRESS" ]; do
            echo -e "${RED}BLE address is required.${NC}"
            read -rp "BLE device address: " BLE_ADDRESS
        done
        read -rsp "BLE PIN: " BLE_PIN
        echo
        while [ -z "$BLE_PIN" ]; do
            echo -e "${RED}BLE PIN is required.${NC}"
            read -rsp "BLE PIN: " BLE_PIN
            echo
        done
        echo -e "${GREEN}BLE: ${BLE_ADDRESS}${NC}"
        ;;
    *)
        echo -e "${YELLOW}Invalid selection — defaulting to serial auto-detect.${NC}"
        TRANSPORT_CHOICE=1
        NEED_DIALOUT=true
        ;;
esac
echo

# ── bots ──────────────────────────────────────────────────────────────────────

echo -e "${BOLD}─── Bot System ──────────────────────────────────────────────────────${NC}"
echo -e "${YELLOW}Warning:${NC} The bot system executes arbitrary Python code on the server."
echo    "It is not recommended on untrusted networks. You can always enable"
echo    "it later by editing the service file."
echo
read -rp "Enable bots? [y/N]: " ENABLE_BOTS
ENABLE_BOTS="${ENABLE_BOTS:-N}"
echo

if [[ "$ENABLE_BOTS" =~ ^[Yy] ]]; then
    echo -e "${GREEN}Bots enabled.${NC}"
else
    echo -e "${GREEN}Bots disabled.${NC}"
fi
echo

# ── who may open it ───────────────────────────────────────────────────────────

echo -e "${BOLD}─── Network Access ──────────────────────────────────────────────────${NC}"
echo "Othex Mesh can be opened on this computer only, or by every device that"
echo "can reach this computer. Whoever opens it can read your messages and send"
echo "with your radio, so give it a login before you open it to others."
echo
read -rp "Let other computers open it? [y/N]: " OPEN_TO_NETWORK
OPEN_TO_NETWORK="${OPEN_TO_NETWORK:-N}"
echo

LISTEN_HOST="127.0.0.1"
AUTH_DEFAULT="N"
AUTH_HINT="y/N"
if [[ "$OPEN_TO_NETWORK" =~ ^[Yy] ]]; then
    LISTEN_HOST="0.0.0.0"
fi
if [ "$LISTEN_HOST" != "127.0.0.1" ] || [[ "$ENABLE_BOTS" =~ ^[Yy] ]]; then
    AUTH_DEFAULT="Y"
    AUTH_HINT="Y/n"
fi

echo -e "${BOLD}─── HTTP Basic Auth ─────────────────────────────────────────────────${NC}"
echo "The browser then asks for a username and a password."
if [ "$AUTH_DEFAULT" = "Y" ]; then
    echo "Strongly recommended with your answers above."
fi
echo
AUTH_USERNAME=""
AUTH_PASSWORD=""
read -rp "Set up HTTP Basic Auth? [${AUTH_HINT}]: " ENABLE_AUTH
ENABLE_AUTH="${ENABLE_AUTH:-$AUTH_DEFAULT}"
echo

if [[ "$ENABLE_AUTH" =~ ^[Yy] ]]; then
    read -rp "Username: " AUTH_USERNAME
    while [ -z "$AUTH_USERNAME" ] || [[ "$AUTH_USERNAME" == *:* ]]; do
        echo -e "${RED}Username cannot be empty or contain a colon (:).${NC}"
        read -rp "Username: " AUTH_USERNAME
    done
    read -rsp "Password: " AUTH_PASSWORD
    echo
    while [ -z "$AUTH_PASSWORD" ]; do
        echo -e "${RED}Password cannot be empty.${NC}"
        read -rsp "Password: " AUTH_PASSWORD
        echo
    done
    echo -e "${GREEN}Basic Auth configured for user '${AUTH_USERNAME}'.${NC}"
    echo -e "${YELLOW}Note:${NC} Basic Auth credentials are not safe over plain HTTP."
    echo    "See README_ADVANCED.md for HTTPS setup."
elif [ "$LISTEN_HOST" != "127.0.0.1" ]; then
    echo -e "${RED}Warning:${NC} without a login, everybody on your network can read your"
    echo    "messages and send with your radio."
    if [[ "$ENABLE_BOTS" =~ ^[Yy] ]]; then
        echo "Bots are on, so they can also run their own programs on this computer."
    fi
    read -rp "Open it to other computers without a login? [y/N]: " OPEN_WITHOUT_LOGIN
    if [[ ! "${OPEN_WITHOUT_LOGIN:-N}" =~ ^[Yy] ]]; then
        LISTEN_HOST="127.0.0.1"
        echo -e "${GREEN}Only this computer can open it.${NC} Run this script again to change that."
    fi
fi
echo

# ── the service from an earlier run ────────────────────────────────────────────

# Which secrets file does the service from an earlier run use? Asked before anything is
# installed, stopped or written: without a clear answer, its login could be overwritten.
SECRETS_IN_USE="$(sudo sh -c '
    if [ ! -e "$1" ]; then echo none; exit; fi
    grep -qxF -- "EnvironmentFile=$2" "$1"
    case $? in 0) echo first ;; 1) echo other ;; esac
' sh "$SERVICE_FILE" "$SECRETS_FILE")" || SECRETS_IN_USE=""
case "$SECRETS_IN_USE" in
    first|other|none) ;;
    *)
        echo -e "${RED}Error: could not read ${SERVICE_FILE}. Nothing was changed.${NC}"
        exit 1
        ;;
esac

# ── python dependencies ────────────────────────────────────────────────────────

echo -e "${YELLOW}Installing Python dependencies (uv sync)...${NC}"
cd "$REPO_DIR"
uv sync
echo -e "${GREEN}Dependencies ready.${NC}"
echo

# ── frontend assets ────────────────────────────────────────────────────────────

if [ "$FRONTEND_MODE" = "build" ]; then
    if ! command -v node &>/dev/null; then
        echo -e "${RED}Error: node is required for a local frontend build but was not found.${NC}"
        echo -e "${YELLOW}Tip:${NC} Install Node.js 20.19+ or 22.12+ and npm 9+, then re-run the installer."
        exit 1
    fi
    if ! command -v npm &>/dev/null; then
        echo -e "${RED}Error: npm is required for a local frontend build but was not found.${NC}"
        echo -e "${YELLOW}Tip:${NC} Install Node.js 20.19+ or 22.12+ and npm 9+, then re-run the installer."
        exit 1
    fi

    NODE_VERSION="$(node -v)"
    NPM_VERSION="$(npm -v)"
    require_node_version "$NODE_VERSION"
    require_minimum_version "npm" "$NPM_VERSION" 9

    echo -e "${YELLOW}Building frontend locally with Node ${NODE_VERSION} and npm ${NPM_VERSION}...${NC}"
    (
        cd "$REPO_DIR/frontend"
        npm install
        npm run build
    )
fi
echo

# ── data directory ─────────────────────────────────────────────────────────────

mkdir -p "$REPO_DIR/data"

# ── serial port access ─────────────────────────────────────────────────────────

if [ "$NEED_DIALOUT" = true ]; then
    if ! id -nG "$CURRENT_USER" | grep -qw dialout; then
        echo -e "${YELLOW}Adding ${CURRENT_USER} to the 'dialout' group for serial port access...${NC}"
        sudo usermod -aG dialout "$CURRENT_USER"
        echo -e "${GREEN}Done. You may need to log out and back in for this to take effect for${NC}"
        echo -e "${GREEN}manual runs; the service itself handles it via SupplementaryGroups.${NC}"
        echo
    else
        echo -e "${GREEN}User ${CURRENT_USER} is already in the 'dialout' group.${NC}"
        echo
    fi
fi

# ── systemd service file ───────────────────────────────────────────────────────

if sudo systemctl is-active --quiet "$SERVICE_NAME"; then
    echo -e "${YELLOW}${SERVICE_NAME} is currently running; stopping it before applying changes...${NC}"
    sudo systemctl stop "$SERVICE_NAME"
    echo
fi

echo -e "${YELLOW}Writing systemd service file to ${SERVICE_FILE}...${NC}"

# Escape a value for use in a systemd Environment= directive.
# Must handle: % (specifier expansion), " and \ (systemd.syntax unquoting),
# and trailing backslash (line continuation). Wraps in double quotes so
# spaces are preserved.
systemd_escape_env_value() {
    local v="$1"
    v="${v//\\/\\\\}"   # \ → \\  (must be first)
    v="${v//\"/\\\"}"   # " → \"
    v="${v//%/%%}"      # % → %%
    printf '"%s"' "$v"
}

# The same for a line in the file EnvironmentFile= names. No specifiers there, but
# systemd also unescapes $ and ` between double quotes.
env_file_value() {
    local v="$1"
    v="${v//\\/\\\\}"
    v="${v//\"/\\\"}"
    v="${v//\$/\\\$}"
    v="${v//\`/\\\`}"
    printf '"%s"' "$v"
}

# Nothing when there is neither a login nor a PIN.
generate_secrets_file() {
    if [ "$TRANSPORT_CHOICE" = 4 ]; then
        echo "MESHCORE_BLE_PIN=$(env_file_value "$BLE_PIN")"
    fi
    if [[ "$ENABLE_AUTH" =~ ^[Yy] ]]; then
        echo "MESHCORE_BASIC_AUTH_USERNAME=$(env_file_value "$AUTH_USERNAME")"
        echo "MESHCORE_BASIC_AUTH_PASSWORD=$(env_file_value "$AUTH_PASSWORD")"
    fi
}

generate_service_file() {
    echo "[Unit]"
    echo "Description=Othex Mesh"
    echo "After=network.target"
    echo ""
    echo "[Service]"
    echo "Type=simple"
    echo "User=${CURRENT_USER}"
    echo "WorkingDirectory=${REPO_DIR}"
    echo "ExecStart=${UVICORN_BIN} app.main:app --host ${LISTEN_HOST} --port 8000"
    echo "Restart=always"
    echo "RestartSec=5"
    echo "Environment=MESHCORE_DATABASE_PATH=${REPO_DIR}/data/meshcore.db"
    echo "Environment=MESHCORE_OTHEX_PROTECT_RADIO=true"

    # Transport
    case "$TRANSPORT_CHOICE" in
        2) echo "Environment=MESHCORE_SERIAL_PORT=$(systemd_escape_env_value "$SERIAL_PORT")" ;;
        3)
            echo "Environment=MESHCORE_TCP_HOST=$(systemd_escape_env_value "$TCP_HOST")"
            echo "Environment=MESHCORE_TCP_PORT=$(systemd_escape_env_value "$TCP_PORT")"
            ;;
        4)
            echo "Environment=MESHCORE_BLE_ADDRESS=$(systemd_escape_env_value "$BLE_ADDRESS")"
            ;;
    esac

    # Bots
    if [[ ! "$ENABLE_BOTS" =~ ^[Yy] ]]; then
        echo "Environment=MESHCORE_DISABLE_BOTS=true"
    fi

    # Login and Bluetooth PIN
    if [ -n "$(generate_secrets_file)" ]; then
        echo "EnvironmentFile=${SECRETS_FILE}"
    fi

    # Serial group access
    if [ "$NEED_DIALOUT" = true ]; then
        echo "SupplementaryGroups=dialout"
    fi

    echo ""
    echo "[Install]"
    echo "WantedBy=multi-user.target"
}

# The service from an earlier run keeps its own unit and login until the new ones are
# complete: the login goes into the file that one does not use, then the unit is replaced
# in one step.
OLD_SECRETS_FILE="$SECRETS_FILE_2"
if [ "$SECRETS_IN_USE" = first ]; then
    OLD_SECRETS_FILE="$SECRETS_FILE"
    SECRETS_FILE="$SECRETS_FILE_2"
fi
if [ -n "$(generate_secrets_file)" ]; then
    sudo install -m 600 /dev/null "$SECRETS_FILE"
    generate_secrets_file | sudo tee "$SECRETS_FILE" > /dev/null
fi
sudo install -m 644 /dev/null "${SERVICE_FILE}.new"
generate_service_file | sudo tee "${SERVICE_FILE}.new" > /dev/null
sudo mv -f "${SERVICE_FILE}.new" "$SERVICE_FILE"

echo -e "${GREEN}Service file written.${NC}"
if [ -n "$(generate_secrets_file)" ]; then
    echo -e "The login and the Bluetooth PIN are in ${SECRETS_FILE}, readable only by root."
fi
echo

# ── enable and start ───────────────────────────────────────────────────────────

echo -e "${YELLOW}Reloading systemd and applying ${SERVICE_NAME}...${NC}"
sudo systemctl daemon-reload
sudo rm -f "$OLD_SECRETS_FILE"  # systemd needed it until it read the new unit
if [ -z "$(generate_secrets_file)" ]; then
    sudo rm -f "$SECRETS_FILE"
fi
sudo systemctl enable "$SERVICE_NAME"
sudo systemctl start "$SERVICE_NAME"
echo

# ── status check ───────────────────────────────────────────────────────────────

echo -e "${YELLOW}Service status:${NC}"
sudo systemctl status "$SERVICE_NAME" --no-pager -l || true
echo

# ── summary ────────────────────────────────────────────────────────────────────

echo -e "${GREEN}${BOLD}=== Installation complete! ===${NC}"
echo
if [ "$LISTEN_HOST" = "127.0.0.1" ]; then
    echo -e "Othex Mesh is running at ${CYAN}http://127.0.0.1:8000${NC} (this computer only)"
else
    echo -e "Othex Mesh is running at ${CYAN}http://$(hostname -I | awk '{print $1}'):8000${NC}"
fi
echo

case "$TRANSPORT_CHOICE" in
    1) echo -e "  Transport : ${CYAN}Serial (auto-detect)${NC}" ;;
    2) echo -e "  Transport : ${CYAN}Serial (${SERIAL_PORT})${NC}" ;;
    3) echo -e "  Transport : ${CYAN}TCP (${TCP_HOST}:${TCP_PORT})${NC}" ;;
    4) echo -e "  Transport : ${CYAN}BLE (${BLE_ADDRESS})${NC}" ;;
esac
echo -e "  Frontend  : ${GREEN}Built locally${NC}"

if [[ "$ENABLE_BOTS" =~ ^[Yy] ]]; then
    echo -e "  Bots      : ${YELLOW}Enabled${NC}"
else
    echo -e "  Bots      : ${GREEN}Disabled${NC} (edit ${SERVICE_FILE} to enable)"
fi
if [[ "$ENABLE_AUTH" =~ ^[Yy] ]]; then
    echo -e "  Basic Auth: ${GREEN}Enabled (user: ${AUTH_USERNAME})${NC}"
else
    echo -e "  Basic Auth: ${YELLOW}Not configured${NC}"
fi
echo

echo -e "${BOLD}─── Quick Reference ─────────────────────────────────────────────────${NC}"
echo
echo -e "${YELLOW}Update to latest and restart:${NC}"
echo -e "  cd ${REPO_DIR}"
echo -e "  git pull"
echo -e "  uv sync"
echo -e "  cd frontend && npm install && npm run build && cd .."
echo -e "  sudo systemctl restart ${SERVICE_NAME}"
echo
echo -e "${YELLOW}View live logs (useful for troubleshooting):${NC}"
echo -e "  sudo journalctl -u ${SERVICE_NAME} -f"
echo
echo -e "${YELLOW}Service control:${NC}"
echo -e "  sudo systemctl start|stop|restart|status ${SERVICE_NAME}"
echo -e "${BOLD}─────────────────────────────────────────────────────────────────────${NC}"
