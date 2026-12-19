#!/usr/bin/env bash
# Explicit opt-in from install.sh, or run manually on the Ubuntu host.
set -euo pipefail
cd "$(dirname "$0")"
if [[ $EUID -ne 0 ]]; then echo "Run with sudo." >&2; exit 1; fi
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
umask 077
install -d -o root -g root -m 0700 /etc/validatorwatch
# The installer passes --always only after explaining the policy change.
# A manual call without this option retains the old registration-only behavior.
if [[ ${1:-} == --always ]]; then
  shift
  docker inspect --type container geth beacon validator >/dev/null
  docker update --restart always geth
  docker update --restart always beacon
  docker update --restart always validator
fi
if [[ ${1:-} == --lan ]]; then
  python3 -I setup_lan.py "${2:?Supply a LAN IPv4 address with prefix}" "${3:-subnet}"
elif [[ ${1:-} == --local ]]; then
  if [[ -f /etc/validatorwatch/lan.conf ]]; then
    mv /etc/validatorwatch/lan.conf /etc/validatorwatch/lan.disabled
  fi
elif [[ $# -ne 0 ]]; then
  echo "Unknown setup option" >&2
  exit 1
fi
# Register even exited clients. Reboot retains its separate strict preflight.
python3 -I -c 'import runpy; runpy.run_path("reboot_host.py")["enroll"]()'
install -o root -g root -m 0700 reboot_host.py /etc/validatorwatch/reboot_host.py
if [[ ! -s /etc/validatorwatch/reboot.code ]]; then
  python3 -I -c 'import secrets; print(secrets.token_hex(16))' > /etc/validatorwatch/reboot.code
fi
chmod 0600 /etc/validatorwatch/reboot.code
cat > /etc/systemd/system/validatorwatch-reboot.socket <<'UNIT'
[Unit]
Description=ValidatorWatch local host requests
[Socket]
ListenStream=/run/validatorwatch-reboot.sock
SocketMode=0600
Accept=yes
MaxConnections=3
RemoveOnStop=yes
[Install]
WantedBy=sockets.target
UNIT
cat > /etc/systemd/system/validatorwatch-reboot@.service <<'UNIT'
[Unit]
Description=ValidatorWatch guarded start and reboot
[Service]
ExecStart=/usr/bin/python3 -I /etc/validatorwatch/reboot_host.py
StandardInput=socket
StandardOutput=socket
StandardError=journal
NoNewPrivileges=yes
PrivateTmp=yes
ProtectHome=yes
ProtectSystem=full
RuntimeMaxSec=20min
UNIT
chmod 0644 /etc/systemd/system/validatorwatch-reboot.socket /etc/systemd/system/validatorwatch-reboot@.service
# Package management needs a separate service. Keep the socket helper
# sandboxed and give it only one fixed systemd job to start.
if [[ -x /usr/bin/apt-get ]]; then
cat > /etc/systemd/system/validatorwatch-updates.service <<'UNIT'
[Unit]
Description=ValidatorWatch confirmed host package updates
[Service]
Type=oneshot
TimeoutStartSec=infinity
Environment=DEBIAN_FRONTEND=noninteractive
StandardInput=null
StandardOutput=journal
StandardError=journal
ExecStartPre=/usr/bin/python3 -I /etc/validatorwatch/reboot_host.py update-begin
ExecStart=/usr/bin/apt-get -o APT::Update::Error-Mode=any update
ExecStart=/usr/bin/apt-get -y --no-remove -o Dpkg::Options::=--force-confold upgrade
ExecStopPost=/usr/bin/python3 -I /etc/validatorwatch/reboot_host.py update-end
UNIT
chmod 0644 /etc/systemd/system/validatorwatch-updates.service
fi
systemctl daemon-reload
systemctl enable --now validatorwatch-reboot.socket
echo "Enabled. Retrieve your private confirmation code with sudo cat /etc/validatorwatch/reboot.code"
