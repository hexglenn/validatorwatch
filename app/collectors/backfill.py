"""Optional local import from timestamped Docker logs, streamed via stdin."""

import os
import sqlite3
import sys
import time
from contextlib import closing

from app.collectors import activity, prysm
from app.config import get_settings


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
