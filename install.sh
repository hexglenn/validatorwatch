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

# Ask before the build and before any optional add-ons. Reinstalls keep
# existing controls unless the operator explicitly chooses to configure them.
choose_mode() {
  local reply choices="1 or 2" installed=no
  mode=1
  [[ -t 0 ]] || return 0
  if [[ -e /etc/systemd/system/validatorwatch-reboot.socket || -S /run/validatorwatch-reboot.sock ||
        -e /etc/systemd/system/validatorwatch-updates.service ]]; then
    installed=yes
    choices="1, 2 or 3"
  fi
  echo
  echo "Choose a ValidatorWatch installation"
  if [[ $installed == yes ]]; then
    echo "  1) Update monitoring and keep current host controls (default)"
    echo "  2) Update or reconfigure host controls and LAN access (sudo)"
    echo "  3) Remove host controls and LAN HTTPS, keep monitoring (sudo)"
  else
    echo "  1) Standard monitoring (default) - dashboard and terminal, no sudo prompt"
    echo "  2) Monitoring + host controls - Start, Install updates and Restart host (sudo)"
  fi
  echo
  echo "Monitoring uses Docker access. Never expose the dashboard to the internet."
  echo "2 sets geth, beacon and validator to restart=always. Only choose it if"
  echo "these validator keys cannot sign on another machine."
  while read -r -p "Choose $choices [1] " reply; do
    case "$reply" in
      ""|1) return 0 ;;
      2) mode=2; return 0 ;;
      3) if [[ $installed == yes ]]; then
           echo "Remove the host helper, confirmation code and HTTPS certificate?"
           echo "HTTP monitoring, history and Docker restart policies stay unchanged."
           read -r -p "Confirm removal [y/N] " reply || return 0
           case "$reply" in y|Y|yes|YES|Yes) mode=3 ;; esac
           return 0
         fi ;;
    esac
    echo "Enter $choices, or press Enter to keep the default."
  done
  return 0
}
choose_mode

# Choose the HTTP listener before Compose can start it. The optional HTTPS
# host controls use a separate listener and are configured only in mode 2.
choose_http() {
  local current="$1" reply
  http_choice=""
  [[ -n "$current" ]] || http_choice=127.0.0.1
  [[ -t 0 && "$mode" != 3 ]] || return 0
  echo
  echo "HTTP dashboard access (monitoring only)"
  echo "LAN access is unencrypted and has no login. Restrict it to trusted devices with your firewall."
  if [[ -n "$current" ]]; then
    echo "Current HTTP bind: $current. Existing HTTPS controls are separate."
    while read -r -p "Allow LAN monitoring? [Enter=keep, y=LAN, n=local only] " reply; do
      case "$reply" in
        "") return 0 ;;
        y|Y|yes|YES|Yes) http_choice=0.0.0.0; return 0 ;;
        n|N|no|NO|No) http_choice=127.0.0.1; return 0 ;;
      esac
    done
  else
    read -r -p "Allow LAN monitoring? [y/N, default local only] " reply || return 0
    case "$reply" in y|Y|yes|YES|Yes) http_choice=0.0.0.0 ;; esac
  fi
  return 0
}

env_file="${TARGET}/.env"
cd "$TARGET"
if [[ ! -f "$env_file" ]]; then
  # Start with no saved bind so unattended and fresh installs default to local.
  sed '/^BIND_ADDRESS=/d' .env.example > "$env_file"
  chmod 600 "$env_file"
fi
current_bind=$(awk -F= '/^[[:space:]]*(export[[:space:]]+)?BIND_ADDRESS[[:space:]]*=/ {value=$2} END {print value}' "$env_file")
choose_http "$current_bind"
public_mode=$(awk -F= '/^[[:space:]]*(export[[:space:]]+)?PUBLIC_BEACON_HISTORY[[:space:]]*=/ {value=$2} END {print value}' "$env_file")
case "$public_mode" in fallback|accelerated) ;; *) public_mode=off ;; esac
if [[ -t 0 && "$mode" != 3 ]]; then
  echo
  echo "Optional public history from rpc-beacon.pulsechain.com"
  echo "The provider sees your IP and requested slots/epochs, which may reveal activation time."
  echo "Validator matching stays local. Public records are trusted for historical statistics."
  echo "Y fills gaps in sync committee and first attestation history and speeds up proposal searches."
  echo "Older proposal schedules may require hundreds of thousands of requests."
  case "$public_mode" in
    accelerated) history_prompt="Y/n, Enter keeps enabled" ;;
    fallback) history_prompt="y/n, Enter keeps previous limited access" ;;
    off) history_prompt="y/N, default no" ;;
  esac
  while read -r -p "Use public history? [$history_prompt] " answer; do
    case "$answer" in
      "") break ;;
      n|N|no|No|NO) public_mode=off; break ;;
      y|Y|yes|Yes|YES) public_mode=accelerated; break ;;
    esac
  done
fi
# Preserve unrelated settings. Never execute the contents of .env.
tmp=$(mktemp "${env_file}.XXXXXX")
awk -v choice="$http_choice" -v public_mode="$public_mode" '
  /^[[:space:]]*(export[[:space:]]+)?PUBLIC_BEACON_HISTORY[[:space:]]*=/ {next}
  /^PORT=/ { port=1; if ($0 ~ /^PORT=(8080|8091)[[:space:]]*$/) $0="PORT=8090" }
  /^BEACON_API=/ { api=1; if ($0 == "BEACON_API=http://127.0.0.1:5052") $0="BEACON_API=http://127.0.0.1:3500" }
  choice && /^[[:space:]]*(export[[:space:]]+)?(BIND_ADDRESS|HTTP_LAN_ONLY)[[:space:]]*=/ {next}
  { print }
  END {
    print "PUBLIC_BEACON_HISTORY=" public_mode
    if (!port) print "PORT=8090"
    if (!api) print "BEACON_API=http://127.0.0.1:3500"
    if (choice) {
      print "BIND_ADDRESS=" choice
      print "HTTP_LAN_ONLY=1"
    }
  }' "$env_file" > "$tmp"
mv -- "$tmp" "$env_file"
# Compose would otherwise let an exported wildcard override local-only.
unset BIND_ADDRESS HTTP_LAN_ONLY PUBLIC_BEACON_HISTORY
docker compose up -d --build

port="8090"
bind="127.0.0.1"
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
# Only an explicit interactive choice of 2 can enter this path.
offer_controls() {
  local reply address
  local -a addresses=() options=(--always)
  echo "Host controls use the same private confirmation code for all actions."
  if [[ "$port" != 8091 ]] && command -v openssl >/dev/null && command -v ip >/dev/null; then
    mapfile -t addresses < <(python3 -I ops/setup_lan.py --list)
  fi
  if (( ${#addresses[@]} )); then
    echo "Leave HTTPS off to use controls locally or over SSH. This does not change HTTP monitoring."
    printf 'Available private addresses: %s\n' "${addresses[@]}"
    read -r -p "Enable LAN HTTPS controls on 8091? [y/N, No disables existing LAN HTTPS] " reply || return 0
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
  echo "Authorizing host controls. Enter your sudo password in this terminal if prompted."
  sudo bash ops/enable-reboot.sh "${options[@]}" || return 1
  # Reload only the monitoring container to pick up the TLS configuration.
  docker compose restart validatorwatch || return 1
}
if [[ "$mode" == 2 ]]; then
  offer_controls || echo "Host setup incomplete. Monitoring is running. Check the messages above and verify Docker restart policies." >&2
elif [[ "$mode" == 3 ]]; then
  sudo bash ops/remove-controls.sh || die "Removal incomplete. Check the messages above."
  docker compose restart validatorwatch || die "Restart ValidatorWatch to close the HTTPS listener."
  echo "Host controls and LAN HTTPS removed. HTTP monitoring remains available."
else
  echo "Monitoring installed. Host controls and LAN settings left unchanged."
fi

# ~/validatorwatch is the checkout directory. Link to the tracked client so
# every checkout update also updates the command, without installing as root.
offer_terminal() {
  local bin="$HOME/.local/bin" client="$PWD/watch.py" reply current profile
  local -a profiles=()
  if ! command -v python3 >/dev/null; then
    echo "Terminal monitoring requires Python 3."
    return 0
  fi
  current=$(command -v validatorwatch || true)
  if [[ -n "$current" && ! "$current" -ef "$client" ]] ||
     [[ ( -e "$bin/validatorwatch" || -L "$bin/validatorwatch" ) && ! "$bin/validatorwatch" -ef "$client" ]]; then
    echo "Existing validatorwatch command kept. Run python3 \"$client\" for this checkout."
    return 0
  fi
  if [[ -n "$current" && -x "$client" ]]; then
    echo "Terminal command already available: validatorwatch"
    return 0
  fi

  # Avoid creating a higher-priority login file that would mask a user's profile.
  if [[ ":${PATH}:" != *":$bin:"* ]]; then
    case "${SHELL:-bash}" in
      zsh|*/zsh) profiles=("${ZDOTDIR:-$HOME}/.zshrc") ;;
      bash|*/bash)
        profiles=("$HOME/.bashrc")
        for profile in "$HOME/.bash_profile" "$HOME/.bash_login" "$HOME/.profile"; do
          if [[ -f "$profile" || "$profile" == "$HOME/.profile" ]]; then
            profiles+=("$profile")
            break
          fi
        done ;;
      sh|*/sh|dash|*/dash|ksh|*/ksh) profiles=("$HOME/.profile") ;;
    esac
  fi
  if [[ -t 0 ]]; then
    echo "The terminal shortcut uses ~/.local/bin/validatorwatch. No sudo needed."
    if (( ${#profiles[@]} )); then
      printf 'Add ~/.local/bin to PATH in %s if needed.\n' "${profiles[@]}"
    fi
    read -r -p "Install the validatorwatch command for this user? [Y/n] " reply || return 0
    case "$reply" in
      ""|y|Y|yes|YES|Yes) ;;
      *) echo "Terminal setup skipped. Existing settings kept."; return 0 ;;
    esac
  else
    # Preserve unattended installs' existing shortcut behavior without editing profiles.
    profiles=()
  fi
  mkdir -p "$bin" || return 1
  chmod u+x "$client" || return 1
  if [[ ! "$bin/validatorwatch" -ef "$client" ]]; then
    ln -s "$client" "$bin/validatorwatch" || return 1
  fi
  for profile in "${profiles[@]}"; do
    if [[ -f "$profile" ]] && grep -Fqx '# ValidatorWatch terminal PATH' "$profile"; then
      continue
    fi
    cat >> "$profile" <<'VW_PATH' || return 1

# ValidatorWatch terminal PATH
case ":${PATH}:" in
  *":$HOME/.local/bin:"*) ;;
  *) export PATH="${PATH}:$HOME/.local/bin" ;;
esac
VW_PATH
  done
  if [[ ":${PATH}:" == *":$bin:"* ]]; then
    echo "Terminal command ready: validatorwatch"
  elif (( ${#profiles[@]} )); then
    echo "Next login: type validatorwatch"
    echo 'For this shell now: export PATH="$PATH:$HOME/.local/bin" && validatorwatch'
  else
    echo 'Terminal: ~/.local/bin/validatorwatch (add ~/.local/bin to your shell PATH to use validatorwatch)'
  fi
}
offer_terminal || echo "Terminal setup incomplete. Run python3 \"$PWD/watch.py\" instead." >&2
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
