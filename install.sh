#!/usr/bin/env bash
# Install or update ValidatorWatch. Safe to run again.
#
#   ~/validatorwatch/install.sh
#
# Run from a checkout, it updates that checkout. Otherwise it clones into
# ~/validatorwatch. It writes .env if you do not already have one, then
# starts the dashboard. Later runs pull and rebuild. Legacy defaults are migrated in place.
#
# The clone URL defaults to GitHub. Set VALIDATORWATCH_REPO to use a
# different URL.
#
#   VALIDATORWATCH_DIR=/opt/validatorwatch ./install.sh
#   VALIDATORWATCH_REPO='https://example.com/validatorwatch.git' ./install.sh
#
# This does not start the No-IP updater.

set -euo pipefail

# GitHub unless VALIDATORWATCH_REPO is set.
REPO_URL="${VALIDATORWATCH_REPO:-https://github.com/hexglenn/validatorwatch}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if [[ -n "${VALIDATORWATCH_DIR:-}" ]]; then
  TARGET="${VALIDATORWATCH_DIR}"
elif [[ -f "${SCRIPT_DIR}/app/main.py" && -f "${SCRIPT_DIR}/docker-compose.yml" ]]; then
  TARGET="${SCRIPT_DIR}"
else
  TARGET="${HOME}/validatorwatch"
fi

die() {
  echo "error: $*" >&2
  exit 1
}

if ! command -v docker >/dev/null 2>&1; then
  die "Docker is not installed. Install Docker Engine, then run this again."
fi

if ! docker compose version >/dev/null 2>&1; then
  die "Docker Compose is not available. Install the Docker Compose plugin (the 'docker compose' command), then run this again."
fi

if ! command -v git >/dev/null 2>&1; then
  die "git is not installed. Install git, then run this again."
fi

if ! docker info >/dev/null 2>&1; then
  die "Docker is installed, but this user cannot talk to the Docker daemon. Start Docker, or add this user to the docker group, then run this again."
fi

if [[ -d "${TARGET}/.git" ]]; then
  echo "Updating ${TARGET}"
  if git -C "$TARGET" rev-parse --verify '@{upstream}' >/dev/null 2>&1; then
    git -C "$TARGET" pull --ff-only
  else
    echo "Local branch has no upstream. Using current files."
  fi
elif [[ "$TARGET" == "$SCRIPT_DIR" && -f "$TARGET/app/main.py" ]]; then
  echo "Installing from local archive. Git update skipped."
elif [[ -e "${TARGET}" ]]; then
  die "${TARGET} already exists and is not a ValidatorWatch git checkout. Set VALIDATORWATCH_DIR, or move that directory aside."
else
  echo "Cloning ${REPO_URL} into ${TARGET}"
  git clone "${REPO_URL}" "${TARGET}"
fi

env_file="${TARGET}/.env"
if [[ -f "${env_file}" ]]; then
  # Preserve custom endpoints, comments and unrelated settings. Never source .env.
  tmp=$(mktemp "${env_file}.XXXXXX")
  awk '
    /^PORT=/ { port=1; if ($0 ~ /^PORT=(8080|8091)[[:space:]]*$/) $0="PORT=8090" }
    /^BEACON_API=/ { api=1; if ($0 == "BEACON_API=http://127.0.0.1:5052") $0="BEACON_API=http://127.0.0.1:3500" }
    { print }
    END {
      if (!port) print "PORT=8090"
      if (!api) print "BEACON_API=http://127.0.0.1:3500"
    }' "$env_file" > "$tmp"
  mv -- "$tmp" "$env_file"
else
  cat > "${env_file}" << 'EOF'
CONTAINER_GETH=geth
CONTAINER_BEACON=beacon
CONTAINER_VALIDATOR=validator
CONTAINER_MEVBOOST=mev-boost
BIND_ADDRESS=0.0.0.0
PORT=8090
GETH_P2P_PORT=30303
BEACON_P2P_PORT=12000,13000
BEACON_API=http://127.0.0.1:3500
EOF
  chmod 600 "${env_file}"
  echo "Wrote ${env_file}"
fi

cd "${TARGET}"
docker compose up -d --build

port="8090"
bind="0.0.0.0"
while IFS= read -r line || [[ -n "${line}" ]]; do
  case "${line}" in
    ''|\#*) continue ;;
  esac
  key="${line%%=*}"
  value="${line#*=}"
  value="${value%"${value##*[![:space:]]}"}"
  value="${value#"${value%%[![:space:]]*}"}"
  case "${key}" in
    PORT) port="${value}" ;;
    BIND_ADDRESS) bind="${value}" ;;
  esac
done < "${env_file}"

lan_ip="$(hostname -I 2>/dev/null | awk '{print $1}' || true)"

echo
echo "ValidatorWatch is running."
# Use ~/.local/bin because ~/validatorwatch is already the checkout directory.
# Keep unrelated commands intact and support shells that have not reloaded PATH.
terminal="$HOME/.local/bin/validatorwatch"
if command -v python3 >/dev/null && mkdir -p "$HOME/.local/bin" && chmod u+x "$PWD/watch.py"; then
  if [[ ! -e "$terminal" && ! -L "$terminal" ]]; then
    ln -s "$PWD/watch.py" "$terminal" || echo "Could not link $terminal"
  fi
  if [[ "$terminal" -ef "$PWD/watch.py" ]]; then
    echo "Terminal: ~/.local/bin/validatorwatch (or validatorwatch with ~/.local/bin on PATH)"
  else
    echo "Terminal: python3 $TARGET/watch.py (existing command kept)"
  fi
else
  echo "Terminal dashboard needs Python 3. Run python3 $TARGET/watch.py when ready."
fi
if [[ "${bind}" == "0.0.0.0" || "${bind}" == "::" ]]; then
  echo "On this machine:  http://127.0.0.1:${port}"
  if [[ -n "${lan_ip}" ]]; then
    echo "From your LAN:    http://${lan_ip}:${port}"
  fi
else
  echo "Open: http://${bind}:${port}"
fi
echo
echo "Logs:   cd ${TARGET} && docker compose logs -f validatorwatch"
echo "Stop:   cd ${TARGET} && docker compose stop"
echo "Update: bash ${TARGET}/install.sh"
echo
echo "Container names and ports are in ${env_file}."
echo "Edit that file, then run the update command above."
echo "The No-IP updater was not started."

# A stopped container or occupied port is reason enough to avoid a duplicate.
offer_mev() {
  local inventory listeners reply dest="$HOME/mev-boost"
  inventory=$(docker ps -a --format '{{.Names}} {{.Image}} {{.Ports}}') || return 1
  if grep -Eiq 'mev|18550' <<< "$inventory" || command -v mev-boost >/dev/null ||
     [[ -e "$dest" ]] || systemctl list-unit-files --no-legend 2>/dev/null | grep -i mev >/dev/null; then
    echo "Found an MEV installation or existing directory. Skipping setup."
    return
  fi
  listeners=$(ss -H -ltn 'sport = :18550') || return 1
  command -v curl >/dev/null || return 1
  if [[ -n "$listeners" ]] || curl -s --max-time 3 -o /dev/null http://127.0.0.1:18550/eth/v1/builder/status; then
    echo "Port 18550 is in use. Skipping MEV setup."
    return
  fi
  [[ -t 0 ]] || return 0
  read -r -p "Install Vouchrun MEV-Boost with the Vouch relay? [y/N] " reply || return 0
  case "$reply" in y|Y|yes|YES|Yes) ;; *) return 0 ;; esac
  # Stage both downloads before creating the final directory. Never replace existing files.
  (
    stage=$(mktemp -d "$HOME/.mev-stage.XXXXXX") || exit 1
    trap 'rm -f "$stage/docker-compose.yml" "$stage/mev-boost-config.example.yaml"; rmdir "$stage"' EXIT
    cd "$stage" || exit 1
    for file in docker-compose.yml mev-boost-config.example.yaml; do
      curl -fsSLO "https://raw.githubusercontent.com/Vouchrun/mev-boost/pulse/ops/$file" || exit 1
    done
    docker compose config --quiet || exit 1
    mkdir "$dest" && mv docker-compose.yml mev-boost-config.example.yaml "$dest/" && cd "$dest" || exit 1
    docker compose up -d || exit 1
    echo "Check builder settings on both beacon and validator before relying on MEV."
  )
}
offer_mev || echo "MEV check or setup failed. Check ss, curl, Docker and ~/mev-boost." >&2

# Never request sudo for an unattended update or a declined prompt. Ask again
# on every interactive run so new Docker IDs can be registered deliberately.
offer_controls() {
  local reply address
  local -a addresses=() options=(--always)
  [[ -t 0 ]] || return 0
  echo "Host controls register the current containers and set geth, beacon and validator to restart=always."
  echo "These clients can start on Docker restart or boot. Verify no other machine is signing these keys."
  read -r -p "Install/update Start and Restart controls with sudo? [y/N] " reply || return 0
  case "$reply" in y|Y|yes|YES|Yes) ;; *) echo "Keeping existing settings."; return 0 ;; esac
  if [[ "$port" != 8091 ]] && command -v openssl >/dev/null && command -v ip >/dev/null; then
    mapfile -t addresses < <(python3 -I ops/setup_lan.py --list)
  fi
  if (( ${#addresses[@]} )); then
    printf 'Available private addresses: %s\n' "${addresses[@]}"
    read -r -p "Enable direct LAN HTTPS on port 8091? [y/N, No selects local/SSH only] " reply || return 0
    case "$reply" in
      y|Y|yes|YES|Yes)
        read -r -p "Host address including prefix [${addresses[0]}]: " address || return 0
        options+=(--lan "${address:-${addresses[0]}}")
        echo "Default access is this host's subnet only. Other private networks need routing and firewall access."
        read -r -p "Allow HTTPS from all private LAN subnets, including routed VLANs? [y/N] " reply || return 0
        case "$reply" in
          y|Y|yes|YES|Yes) options+=(private) ;;
          *) options+=(subnet) ;;
        esac
        ;;
      *) options+=(--local) ;;
    esac
  else
    echo "LAN setup unavailable. Check openssl, ip, a private IPv4 address and HTTP port (8091 is reserved for HTTPS)."
    echo "Keeping any existing LAN configuration."
  fi
  sudo bash ops/enable-reboot.sh "${options[@]}" || return 1
  # Reload only the monitoring container to pick up the TLS configuration.
  docker compose restart validatorwatch || return 1
}
offer_controls || echo "Host setup incomplete. Check the messages above and verify Docker restart policies." >&2
