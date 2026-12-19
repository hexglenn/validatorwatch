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
