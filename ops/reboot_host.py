"""Allowlisted host actions for systemd socket activation. No shell or caller-supplied arguments."""
import json
import os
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


def preflight(repair=False):
    """Check all names before changes. Enrollment remains read-only here."""
    if run(SYSTEMCTL, "is-enabled", "docker.service") != "enabled":
        raise ValueError("Docker is not enabled on boot")
    clients = []
    for name, wait in ORDER:
        item = inspect(name)
        if (item["Name"] != "/" + name or item["HostConfig"]["AutoRemove"]
                or item["State"]["Status"] not in ("running", "exited")):
            raise ValueError("Unexpected container or state for " + name)
        clients.append((name, wait, item["Id"], item["HostConfig"]["RestartPolicy"]["Name"]))
    # Only a confirmed reboot may repair policies. Use IDs to avoid
    # modifying a replacement container and verify before any shutdown.
    if repair:
        for name, _, ident, policy in reversed(clients):
            if policy != "always":
                run(DOCKER, "update", "--restart", "always", ident)
    ids = []
    for name, wait, ident, _ in clients:
        item = inspect(name)
        state = item["State"]["Status"]
        if (item["Id"] != ident or item["Name"] != "/" + name or item["HostConfig"]["AutoRemove"]
                or item["HostConfig"]["RestartPolicy"]["Name"] != "always"
                or state not in ("running", "exited")):
            raise ValueError("Check identity, state and restart policy for " + name)
        # An already-exited client has no current stop result to validate.
        # Exclude it from rollback too, preserving its previous state.
        if state == "running":
            ids.append((ident, wait))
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


PINS = Path("/etc/validatorwatch/containers.json")
TARGETS = {"geth", "beacon", "validator", "mev-boost"}


def enroll():
    """Called only by the sudo installer. Pin existing IDs, never create clients."""
    pins = {}
    inventory = run(DOCKER, "ps", "-a", "--format", "{{.Names}}").splitlines()
    for name in sorted(TARGETS.intersection(inventory)):
        item = inspect(name)
        if item["Name"] == "/" + name and not item["HostConfig"]["AutoRemove"]:
            pins[name] = item["Id"]
    if not pins:
        raise ValueError("No supported persistent containers found")
    temp = PINS.with_suffix(".tmp")
    temp.write_text(json.dumps(pins))
    temp.replace(PINS)
    print("Registered for Start:", ", ".join(pins))
    try:
        preflight()
    except Exception:
        print("Reboot unavailable until Docker is enabled and clients are running or exited with restart=always.")


def beacon_data(path):
    # No proxies, redirects, arbitrary hosts or caller-supplied ports.
    import http.client
    conn = http.client.HTTPConnection("127.0.0.1", 3500, timeout=3)
    try:
        conn.request("GET", "/eth/v1/" + path)
        response = conn.getresponse()
        if response.status != 200:
            raise ValueError("Beacon API unavailable")
        return json.loads(response.read(65536))["data"]
    finally:
        conn.close()


def synced():
    import time
    try:
        info = beacon_data("node/syncing")
        genesis = int(beacon_data("beacon/genesis")["genesis_time"])
        age = time.time() - genesis - 10 * int(info["head_slot"])
        return (info["is_syncing"] is False and info["is_optimistic"] is False
                and info.get("el_offline", False) is False
                and int(info["sync_distance"]) == 0 and -10 <= age <= 40)
    except Exception:
        return False


def start(name):
    if name not in TARGETS:
        return "unsafe"
    pins = json.loads(PINS.read_text())

    def checked(target):
        item = inspect(target)
        if (item["Name"] != "/" + target or item["Id"] != pins[target]
                or item["HostConfig"]["AutoRemove"]):
            raise ValueError("Container registration changed")
        return item

    target = checked(name)
    if target["State"]["Status"] != "exited":
        return "changed"
    if name in ("beacon", "validator"):
        dependencies = ["geth"] if name == "beacon" else ["geth", "beacon"]
        for dep in dependencies:
            state = checked(dep)["State"]
            if state["Status"] != "running" or state.get("Health", {}).get("Status", "healthy") != "healthy":
                return "dependencies"
    if name == "validator":
        # Local hints only. Another signing host cannot be ruled out by Docker.
        inventory = run(DOCKER, "ps", "--format", "{{.Names}} {{.Image}}")
        for row in inventory.splitlines():
            if row.split()[0] != "validatorwatch" and "validator" in row.lower():
                return "duplicate"
        if not synced():
            return "sync"
    ident = target["Id"]
    if inspect(ident)["State"]["Status"] != "exited":
        return "changed"
    run(DOCKER, "start", ident, timeout=60)
    return "started" if inspect(ident)["State"]["Status"] == "running" else "failed"


UPDATE_UNIT = "validatorwatch-updates.service"


def update_busy():
    # systemd tracks the job even if upgrading Docker disconnects the browser.
    return run(SYSTEMCTL, "show", "-p", "ActiveState", "--value", UPDATE_UNIT) in (
        "activating", "active", "deactivating", "reloading")


def main():
    import fcntl
    signal.alarm(5)
    code = sys.stdin.buffer.readline(64).rstrip(b"\n")
    # Legacy reboot requests contain only the code. A prefixed start request
    # cannot be mistaken for reboot by an old helper.
    target = None
    updating = code.startswith(b"updates:")
    if updating:
        code = code[len(b"updates:"):]
    elif code.startswith(b"start:"):
        _, name, code = code.split(b":", 2)
        target = name.decode("ascii")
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
            available = Path("/etc/systemd/system", UPDATE_UNIT).is_file()
            if available and update_busy():
                print("busy", flush=True)
                return
            if updating:
                if not available or not Path("/usr/bin/apt-get").is_file():
                    print("unsupported", flush=True)
                    return
                run(SYSTEMCTL, "--no-block", "start", UPDATE_UNIT)
                print("queued", flush=True)
                return
            if target is not None:
                print(start(target), flush=True)
                return
            ids = preflight(repair=True)
        except Exception as exc:
            print("Preflight failed:", exc, file=sys.stderr)
            print("unsafe", flush=True)
            return
        print("accepted", flush=True)
        shutdown(ids)


if __name__ == "__main__":
    # Local service hooks only. The socket accepts no arguments or commands.
    if sys.argv[1:] in (["update-begin"], ["update-end"]):
        result = "running" if sys.argv[1] == "update-begin" else (
            "completed" if os.getenv("SERVICE_RESULT") == "success" else "failed")
        Path("/run/validatorwatch-updates.status").write_text(result)
    else:
        main()
