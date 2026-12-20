"""Import retained Docker history at startup or manually via stdin."""

import logging
import os
import sqlite3
import sys
import time
from contextlib import closing

from app.collectors import activity, prysm
from app.config import get_settings


# The background reader replaces whole snapshots. No raw lines go to the API.
latest = {}


def report(client, state, count, size, stamp, first=None):
    label = {"scanning": "Scanning logs...", "saving": "Saving log history...",
             "complete": "Log scan complete"}[state]
    detail = f"{count:,} lines | {size / 1048576:,.2f} MiB"
    if first and stamp and first < stamp:
        detail += time.strftime(" | %Y-%m-%d %H:%M:%S", time.gmtime(first))
        detail += time.strftime(" to %Y-%m-%d %H:%M:%S UTC", time.gmtime(stamp))
    elif first or stamp:
        detail += time.strftime(" | %Y-%m-%d %H:%M:%S UTC", time.gmtime(first or stamp))
    latest[client] = dict(state=state, label=label, detail=detail)


def paced_lines(stream, client=None):
    """Pace only the historical reader. Live monitoring uses a separate client."""
    # Short batches keep bursts small. Count all input, even irrelevant lines.
    # Thread CPU includes parsing by the caller but excludes other dashboard work.
    wall, cpu = time.monotonic(), time.thread_time()
    count = total = size = 0
    first = last = None
    for index, chunk in enumerate(stream, 1):
        size += len(chunk)
        total += len(chunk)
        lines = chunk.decode(errors="replace").splitlines()
        count += len(lines)
        if lines:
            if client and first is None:
                first = next((stamp for line in lines if (stamp := prysm.log_time(line))), None)
            last = lines[-1]
        yield from lines
        if size < 65536 and index % 256:
            continue
        # Sample one timestamp per batch, without reparsing every log entry.
        if client:
            report(client, "scanning", count, total, prysm.log_time(last) if last else None, first)
        elapsed = time.monotonic() - wall
        budget = max(size / (2 * 1024 * 1024), (time.thread_time() - cpu) / 0.10)
        if budget > elapsed:
            time.sleep(budget - elapsed)
        # Never catch up with a burst after Docker stalls.
        wall, cpu = time.monotonic(), time.thread_time()
        size = 0
    if client:
        report(client, "saving", count, total, prysm.log_time(last) if last else None, first)


def import_container(container, client, path):
    # Read from the previous scan's START so events arriving mid-scan are
    # included on the next pass. Observation keys deduplicate the overlap.
    report(client, "scanning", 0, 0, None)
    started = int(time.time())
    with closing(sqlite3.connect(path, timeout=10)) as db:
        db.execute("""CREATE TABLE IF NOT EXISTS log_imports (
            client TEXT, container_id TEXT, since INTEGER,
            PRIMARY KEY(client, container_id))""")
        key = (client, container.id)
        row = db.execute("SELECT since FROM log_imports WHERE client=? AND container_id=?", key).fetchone()
        options = {"since": row[0]} if row and 0 < row[0] <= started else {}
        with closing(container.logs(stream=True, follow=False, timestamps=True, **options)) as stream:
            first, events = prysm.retained_events(paced_lines(stream, client), started)
        # Commit data and cursor together only after reaching the end of the stream.
        with db:
            if first or events:
                card = dict(id=client, role="validator", prysm=dict(_first=first, _events=events))
                activity.update(db, {}, {"containers": [card]}, int(time.time()))
            db.execute("INSERT OR REPLACE INTO log_imports VALUES(?,?,?)", (*key, started))
    # Only announce success once SQLite has committed the observations and cursor.
    latest[client] = dict(latest[client], state="complete", label="Log scan complete")


def startup():
    log = logging.getLogger(__name__)
    clients = [s for s in get_settings().container_specs() if s["role"] == "validator" and s["name"]]
    latest.clear()
    for spec in clients:
        latest[spec["id"]] = dict(state="queued", label="Log scan queued")
    failure = dict(state="error", label="Log scan failed. Will retry at next dashboard startup.")
    try:
        import docker
        with closing(docker.from_env(timeout=60)) as docker_client:
            for spec in clients:
                client = spec["id"]
                try:
                    container = docker_client.containers.get(spec["name"])
                    import_container(container, client, os.environ["HISTORY_PATH"])
                except Exception as exc:
                    latest[client] = failure
                    log.warning("History import skipped for %s (%s). Will retry next startup.",
                                client, type(exc).__name__)
    except Exception as exc:
        for client, row in latest.items():
            if row["state"] == "queued":
                latest[client] = failure
        log.warning("Docker history import unavailable (%s)", type(exc).__name__)


def main():
    clients = [s["id"] for s in get_settings().container_specs() if s["role"] == "validator"]
    if len(clients) != 1:
        raise SystemExit("Import requires one configured validator client.")
    # Never take a write lock while waiting for the Docker log stream.
    first, events = prysm.retained_events(sys.stdin, time.time())
    if not first and not events:
        raise SystemExit("No timestamped submissions or proposal records found.")
    card = dict(id=clients[0], role="validator", prysm=dict(_first=first, _events=events))
    with closing(sqlite3.connect(os.environ["HISTORY_PATH"], timeout=10)) as db, db:
        activity.update(db, {}, {"containers": [card]}, int(time.time()))
    print(f"Checked {len(events)} distinct proposal records. First submission found: {bool(first)}.")


if __name__ == "__main__":
    main()
