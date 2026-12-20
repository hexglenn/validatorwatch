"""Exercise shell setup in a disposable home without running Docker or sudo."""
import os
from pathlib import Path
import shutil
import subprocess

import pytest


def test_terminal_login(tmp_path):
    bash = shutil.which("bash") if os.name != "nt" else r"C:\Program Files\Git\bin\bash.exe"
    if not bash or not Path(bash).exists():
        pytest.skip("Bash unavailable")
    script = Path("install.sh").read_text(encoding="utf8")
    function = script[script.index("offer_terminal() {"):script.index("\noffer_terminal ||")]
    # Supply interactive answers by pipe instead of requiring a real terminal.
    function = function.replace("[[ -t 0 ]]", '[[ "$interactive" == yes ]]')
    test = r"""
set -euo pipefail
export HOME="$PWD/test user" SHELL=/bin/bash PATH=/usr/bin:/bin
mkdir -p "$HOME/validatorwatch"
cd "$HOME/validatorwatch"
printf '#!/bin/bash\necho client "$@"\n' > watch.py
python3() { return 0; }
# Git Bash may emulate symlinks with a copy. Use a hard link in that test only.
if [[ $OSTYPE == msys* ]]; then
    ln() { command ln "$2" "$3"; }
fi
interactive=yes
offer_terminal <<< n
[[ ! -e "$HOME/.local/bin/validatorwatch" && ! -e "$HOME/.profile" ]]
echo 'export ORIGINAL=kept' > "$HOME/.profile"
offer_terminal <<< ""
offer_terminal <<< Y
[[ $(grep -c '^# ValidatorWatch terminal PATH' "$HOME/.profile") == 1 ]]
[[ $(grep -c '^# ValidatorWatch terminal PATH' "$HOME/.bashrc") == 1 ]]
(
    cd "$HOME"
    source .profile
    source .bashrc
    [[ $ORIGINAL == kept ]]
    [[ $(validatorwatch --once) == "client --once" ]]
    cd /
    [[ $(validatorwatch) == client ]]
    cd "$HOME/validatorwatch"
    [[ $(offer_terminal </dev/null) == *"already available"* ]]
)
HOME="$PWD/second"
mkdir -p "$HOME/.local/bin"
echo existing > "$HOME/.local/bin/validatorwatch"
offer_terminal <<< ""
[[ $(cat "$HOME/.local/bin/validatorwatch") == existing && ! -e "$HOME/.bashrc" ]]
HOME="$PWD/third"
interactive=no
offer_terminal </dev/null
[[ -e "$HOME/.local/bin/validatorwatch" && ! -e "$HOME/.bashrc" && ! -e "$HOME/.profile" ]]
"""
    fixture = tmp_path / "check.sh"
    fixture.write_bytes((function + test).encode())
    subprocess.run([bash, "--noprofile", "--norc", "check.sh"], cwd=tmp_path, check=True)


def test_install_modes(tmp_path):
    """Simulate mode selection and dispatch without changing any system files."""
    bash = shutil.which("bash") if os.name != "nt" else r"C:\Program Files\Git\bin\bash.exe"
    if not bash or not Path(bash).exists():
        pytest.skip("Bash unavailable")
    script = Path("install.sh").read_text(encoding="utf8")
    for filename in ("install.sh", "ops/remove-controls.sh"):
        subprocess.run([bash, "-n", filename], check=True)
    menu = script[script.index("choose_mode() {"):script.index("\nchoose_mode\n")]
    menu = menu.replace("[[ -t 0 ]]", '[[ $interactive == yes ]]')
    menu = menu[:menu.index("  if [[ -e /etc")] + '  if [[ $existing == yes ]]; then' + menu[menu.index("\n    installed=yes"):]
    actions = script[script.index("offer_controls() {"):script.index("# ~/validatorwatch is")]
    fixture = r"""
set -euo pipefail
port=8090
interactive=yes
existing=no
calls=""
sudo() { calls+="sudo $*|"; }
docker() { calls+="docker $*|"; }
ip() { :; }
openssl() { :; }
python3() { echo 192.168.1.9/24; }
die() { exit 1; }
""" + menu + "\nrun_install() {\nchoose_mode\n" + actions + r"""
}
run_install <<< ""
[[ $mode == 1 && -z $calls ]]
run_install <<< $'3\n1'
[[ $mode == 1 && -z $calls ]]
run_install <<< $'2\nn'
[[ $calls == "sudo bash ops/enable-reboot.sh --always --local|docker compose restart validatorwatch|" ]]
calls=""
existing=yes
run_install <<< ""
run_install <<< $'3\nn'
[[ $mode == 1 && -z $calls ]]
run_install <<< $'2\ny\n\nn'
[[ $calls == "sudo bash ops/enable-reboot.sh --always --lan 192.168.1.9/24 subnet|docker compose restart validatorwatch|" ]]
calls=""
run_install <<< $'3\ny'
[[ $calls == "sudo bash ops/remove-controls.sh|docker compose restart validatorwatch|" ]]
calls=""
interactive=no
run_install <<< "2"
[[ $mode == 1 && -z $calls ]]
"""
    (tmp_path/"modes.sh").write_bytes(fixture.encode())
    subprocess.run([bash, "--noprofile", "--norc", "modes.sh"], cwd=tmp_path, check=True)

    # Redirect all host paths to the fixture and record removal arguments only.
    remove = Path("ops/remove-controls.sh").read_text(encoding="utf8")
    remove = remove.replace("[[ $EUID -eq 0 ]]", "true").replace("/etc/", "./etc/").replace("/run/", "./run/")
    prefix = r"""
mkdir -p etc/systemd/system run
touch etc/systemd/system/validatorwatch-{reboot.socket,updates.service}
flock() { return 0; }
systemctl() {
    echo "$*" >> actions
    if [[ $1 == show ]]; then echo "$state"; fi
}
rm() { echo "remove $*" >> actions; }
"""
    (tmp_path/"remove.sh").write_bytes((prefix + remove).encode())
    for state in ("activating", "inactive"):
        result = subprocess.run([bash, "--noprofile", "--norc", "remove.sh"], cwd=tmp_path,
                                env=dict(os.environ, state=state))
        calls = (tmp_path/"actions").read_text()
        if state == "activating":
            assert result.returncode and "disable" not in calls and "remove" not in calls
        else:
            assert result.returncode == 0 and "disable --now validatorwatch-reboot.socket" in calls
            assert "reboot.code" in calls and "lan.key" in calls and "daemon-reload" in calls


def test_http_install_choices(tmp_path):
    bash = shutil.which("bash") if os.name != "nt" else r"C:\Program Files\Git\bin\bash.exe"
    if not bash or not Path(bash).exists():
        pytest.skip("Bash unavailable")
    script = Path("install.sh").read_text(encoding="utf8")
    step = script[script.index("choose_http() {"):script.index("docker compose up -d --build")]
    step = step.replace("-t 0", "$interactive == yes")
    fixture = """
set -euo pipefail
TARGET=$PWD
mode=1
apply_http() {
""" + step + """
}
interactive=yes
export BIND_ADDRESS=0.0.0.0
apply_http <<< ""
grep -qx BIND_ADDRESS=127.0.0.1 .env
[[ -z ${BIND_ADDRESS+x} ]]
grep -qx PUBLIC_BEACON_HISTORY=off .env
apply_http <<< $'n\\na'
grep -qx PUBLIC_BEACON_HISTORY=off .env
echo PUBLIC_BEACON_HISTORY=fallback >> .env
apply_http <<< ""
grep -qx PUBLIC_BEACON_HISTORY=fallback .env
apply_http <<< $'n\\ny'
grep -qx PUBLIC_BEACON_HISTORY=accelerated .env
apply_http <<< ""
grep -qx PUBLIC_BEACON_HISTORY=accelerated .env
apply_http <<< $'n\\nn'
grep -qx PUBLIC_BEACON_HISTORY=off .env
[[ $(grep -c '^PUBLIC_BEACON_HISTORY=' .env) == 1 ]]
echo CUSTOM=keep >> .env
apply_http <<< y
apply_http <<< ""
grep -qx BIND_ADDRESS=0.0.0.0 .env
grep -qx HTTP_LAN_ONLY=1 .env
grep -qx CUSTOM=keep .env
[[ $(grep -c '^BIND_ADDRESS=' .env) == 1 ]]
apply_http <<< n
grep -qx BIND_ADDRESS=127.0.0.1 .env
mv .env saved
apply_http <<< y
grep -qx BIND_ADDRESS=0.0.0.0 .env
mv .env saved2
interactive=no
apply_http <<< y
grep -qx BIND_ADDRESS=127.0.0.1 .env
"""
    shutil.copyfile(".env.example", tmp_path/".env.example")
    (tmp_path/"http.sh").write_bytes(fixture.encode())
    subprocess.run([bash, "--noprofile", "--norc", "http.sh"], cwd=tmp_path, check=True)
