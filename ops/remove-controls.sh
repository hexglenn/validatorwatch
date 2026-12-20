#!/usr/bin/env bash
# Invoked only after explicit interactive confirmation in install.sh.
set -euo pipefail
[[ $EUID -eq 0 ]] || { echo "Run with sudo." >&2; exit 1; }
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
umask 077

# Serialize with Start, Restart and update requests. APT runs independently
# after queuing, so also check its systemd state before touching the units.
exec 9>>/run/validatorwatch-reboot.lock
flock -n 9 || { echo "Host action in progress. Retry later." >&2; exit 1; }
units=/etc/systemd/system
if [[ -f "$units/validatorwatch-updates.service" ]]; then
  state=$(systemctl show -p ActiveState --value validatorwatch-updates.service)
  case "$state" in
    inactive|failed) ;;
    *) echo "Update service is busy. Retry after it finishes." >&2; exit 1 ;;
  esac
fi
if [[ -f "$units/validatorwatch-reboot.socket" || -S /run/validatorwatch-reboot.sock ]]; then
  systemctl disable --now validatorwatch-reboot.socket
fi

# Remove only files owned by this feature. Never prune or stop validator
# clients, change their restart policies, or remove the history volume.
rm -f -- "$units/validatorwatch-reboot.socket" "$units/validatorwatch-reboot@.service" \
  "$units/validatorwatch-updates.service" /run/validatorwatch-updates.status
rm -f -- /etc/validatorwatch/{reboot_host.py,reboot.code,containers.json,lan.conf,lan.disabled,lan.crt,lan.key}
systemctl daemon-reload
