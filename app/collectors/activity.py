"""Small local observation history. No public keys, addresses or raw logs are stored."""
import os
import sqlite3
import time
from contextlib import closing
from statistics import linear_regression

DAY = 86400


def forecast(samples):
    """Fit free GiB against time over at most seven days of hourly samples."""
    if len(samples) < 18 or samples[-1][0] - samples[0][0] < DAY:
        return {"state": "learning"}
    days = [(t - samples[0][0]) / DAY for t, _ in samples]
    rate = -linear_regression(days, [gb for _, gb in samples]).slope
    if rate <= 0:
        return {"state": "stable"}
    return {"state": "growing", "per_day": rate, "days": samples[-1][1] / rate}


def update(db, host, containers, now):
    db.execute("""CREATE TABLE IF NOT EXISTS observations (
        client TEXT, kind TEXT, idx INTEGER, value REAL, total REAL, seen INTEGER,
        PRIMARY KEY(client,kind,idx))""")
    db.execute("DELETE FROM observations WHERE seen < ?", (now - 30 * DAY,))
    for disk in host.get("disks", []):
        if disk.get("scope") != "host" or disk.get("free_gb") is None:
            continue
        key = f"{disk.get('label')}-{disk.get('total_gb')}"
        db.execute("INSERT OR IGNORE INTO observations VALUES(?, 'disk', ?, ?, 0, ?)",
                   (key, now // 3600, disk["free_gb"], now))
        samples = db.execute("SELECT seen,value FROM observations WHERE client=? AND kind='disk' "
                             "AND seen>=? ORDER BY seen", (key, now - 7 * DAY)).fetchall()
        disk["forecast"] = forecast(samples)

    for card in containers.get("containers", []):
        if card.get("role") != "validator":
            continue
        metrics = card.get("prysm", {})
        client = card["id"]
        def record(kind, idx, value, total=0):
            db.execute("""INSERT INTO observations VALUES(?,?,?,?,?,?)
                          ON CONFLICT(client,kind,idx) DO UPDATE SET value=excluded.value,
                          total=excluded.total WHERE value!=excluded.value OR total!=excluded.total""",
                       (client, kind, idx, value, total, now))

        for epoch, (missed, count) in metrics.get("misses", {}).items():
            record("votes", epoch, missed, count)
        for epoch, count in metrics.get("schedules", {}).items():
            record("chosen", epoch, count)
        for slot, outcome in metrics.get("proposals", {}).items():
            record(outcome, slot, 1)
        sync = metrics.get("accounts", {}).get("sync")
        if sync and metrics.get("epoch") is not None:
            # One membership spans many epochs. Do not celebrate every refresh.
            record("committee", metrics["epoch"] // 256, sync)

        rows = db.execute("""SELECT idx,value,total FROM observations
                             WHERE client=? AND kind='votes' AND seen>=? ORDER BY idx DESC""",
                          (client, now - DAY)).fetchall()
        events = db.execute("""SELECT kind,idx,value,seen FROM observations WHERE client=?
                               AND kind IN ('chosen','submitted','failed','committee')
                               ORDER BY seen DESC,idx DESC""", (client,)).fetchall()
        last = {}
        totals = {}
        recent = []
        for kind, idx, value, seen in events:
            event = dict(kind=kind, index=idx, count=int(value), at=seen)
            last.setdefault(kind, event)
            totals[kind] = totals.get(kind, 0) + int(value)
            if len(recent) < 6:
                recent.append(event)
        card["activity"] = dict(
            samples=len(rows), missed=int(sum(x[1] for x in rows)), duties=int(sum(x[2] for x in rows)),
            history=[dict(epoch=i, missed=int(v), duties=int(t)) for i, v, t in rows if v][:12],
            totals=totals, last=last, recent=recent, sync=sync)


def collect(host, containers):
    path = os.getenv("HISTORY_PATH")
    if not path:
        return
    try:
        with closing(sqlite3.connect(path, timeout=1)) as db, db:
            update(db, host, containers, int(time.time()))
    except (OSError, sqlite3.Error):
        containers["history_error"] = True
