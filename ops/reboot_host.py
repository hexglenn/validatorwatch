"""Fixed host action for systemd socket activation. No shell or caller-supplied arguments."""
import json
import secrets
import signal
import subprocess
import sys
from pathlib import Path

ORDER = (("validator", 180), ("beacon", 180), ("geth", 300))
DOCKER = "/usr/bin/docker"
SYSTEMCTL = "/usr/bin/systemctl"


def run(*args, timeout=10):
    return subprocess.run(args, check=True, text=True, stdout=subprocess.PIPE,
                          stdin=subprocess.DEVNULL, timeout=timeout).stdout.strip()


def inspect(name):
    return json.loads(run(DOCKER, "inspect", "--type", "container", name))[0]


def preflight():
    if run(SYSTEMCTL, "is-enabled", "docker.service") != "enabled":
        raise ValueError("Docker is not enabled on boot")
    ids = []
    for name, wait in ORDER:
        item = inspect(name)
        host = item["HostConfig"]
        if (item["Name"] != "/" + name or item["State"]["Status"] != "running"
                or host["RestartPolicy"]["Name"] != "always" or host["AutoRemove"]):
            raise ValueError("Unexpected container or restart policy for " + name)
        ids.append((item["Id"], wait))
    return ids


def shutdown(ids):
    # Pin IDs to avoid touching replacement containers during maintenance.
    attempted = []
    try:
        for ident, wait in ids:
            attempted.append(ident)
            run(DOCKER, "stop", "-t", str(wait), ident, timeout=wait + 30)
            state = inspect(ident)["State"]
            if state["Status"] != "exited" or state["ExitCode"] not in (0, 143) or state["OOMKilled"]:
                raise RuntimeError("Unclean stop or container still running")
        run(SYSTEMCTL, "--no-block", "reboot")
    except Exception:
        # Abort on failure and try to restore service, execution client first.
        for ident in reversed(attempted):
            try:
                if inspect(ident)["State"]["Status"] == "exited":
                    run(DOCKER, "start", ident, timeout=60)
            except Exception as exc:
                print("Manual recovery may be needed:", exc, file=sys.stderr)
        raise


def main():
    import fcntl
    signal.alarm(5)
    code = sys.stdin.buffer.readline(64).rstrip(b"\n")
    expected = Path("/etc/validatorwatch/reboot.code").read_bytes().strip()
    if len(expected) != 32 or not secrets.compare_digest(code, expected):
        print("denied", flush=True)
        return
    signal.alarm(0)
    with open("/run/validatorwatch-reboot.lock", "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("busy", flush=True)
            return
        try:
            ids = preflight()
        except Exception as exc:
            print("Preflight failed:", exc, file=sys.stderr)
            print("unsafe", flush=True)
            return
        print("accepted", flush=True)
        shutdown(ids)


if __name__ == "__main__":
    main()
