#!/usr/bin/env bash
# Run manually on the Ubuntu host. install.sh never invokes this script.
set -euo pipefail
cd "$(dirname "$0")"
if [[ $EUID -ne 0 ]]; then echo "Run with sudo." >&2; exit 1; fi
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
umask 077
# Check the actual host without stopping anything or modifying Docker settings.
python3 -I -c 'import runpy; runpy.run_path("reboot_host.py")["preflight"]()'
install -d -o root -g root -m 0700 /etc/validatorwatch
install -o root -g root -m 0700 reboot_host.py /etc/validatorwatch/reboot_host.py
if [[ ! -s /etc/validatorwatch/reboot.code ]]; then
  python3 -I -c 'import secrets; print(secrets.token_hex(16))' > /etc/validatorwatch/reboot.code
fi
chmod 0600 /etc/validatorwatch/reboot.code
cat > /etc/systemd/system/validatorwatch-reboot.socket <<'UNIT'
[Unit]
Description=ValidatorWatch local reboot requests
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
Description=ValidatorWatch ordered shutdown and reboot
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
systemctl daemon-reload
systemctl enable --now validatorwatch-reboot.socket
echo "Enabled. Retrieve your private confirmation code with sudo cat /etc/validatorwatch/reboot.code"
