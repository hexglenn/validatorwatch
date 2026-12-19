"""Small local observation history. No public keys, addresses or raw logs are stored."""
import hashlib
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


def wallet_forecast(db, wallet, now):
    """Project net balance growth including transfers, using at most 30 days."""
    if wallet.get("balance") is None:
        return
    # Keep separate histories when a configured address changes. This digest
    # avoids storing raw addresses but does not make public balances anonymous.
    key = hashlib.sha256(wallet["address"].lower().encode()).hexdigest()
    db.execute("INSERT OR IGNORE INTO observations VALUES(?, 'balance', ?, ?, 0, ?)",
               (key, now // 3600, wallet["balance"], now))
    start, first, count = db.execute(
        "SELECT seen,value,count(*) OVER () FROM observations WHERE client=? AND kind='balance' "
        "ORDER BY seen LIMIT 1",
        (key,)).fetchone()
    if wallet["ready"]:
        wallet["eta"] = {"state": "ready"}
        return
    span = (now - start) / DAY
    if now - start < 3600 or count < 2:
        wallet["eta"] = {"state": "learning"}
        return
    rate = (wallet["balance"] - first) / span
    if rate <= 0:
        wallet["eta"] = {"state": "flat"}
        return
    days = wallet["remaining"] / rate
    if days > 36525:
        wallet["eta"] = {"state": "distant"}
        return
    wallet["eta"] = dict(state="estimate", per_day=rate, window_days=span,
                         days=days, at=now + round(days * DAY))


def update(db, host, containers, now):
    db.execute("""CREATE TABLE IF NOT EXISTS observations (
        client TEXT, kind TEXT, idx INTEGER, value REAL, total REAL, seen INTEGER,
        PRIMARY KEY(client,kind,idx))""")
    # Rare duty events survive for the lifetime of this volume.
    db.execute("DELETE FROM observations WHERE kind IN ('votes','disk','balance') AND seen < ?",
               (now - 30 * DAY,))
    for wallet in containers.get("wallets", []):
        wallet_forecast(db, wallet, now)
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
        metrics = card.get("_archive") or card.get("prysm", {})
        client = card["id"]
        def record(kind, idx, value, total=0, stamp=None):
            db.execute("""INSERT INTO observations VALUES(?,?,?,?,?,?)
                          ON CONFLICT(client,kind,idx) DO UPDATE SET value=excluded.value,
                          total=excluded.total, seen=min(seen,excluded.seen)
                          WHERE value!=excluded.value OR total!=excluded.total OR seen>excluded.seen""",
                       (client, kind, idx, value, total, int(stamp or now)))

        first = metrics.get("_first") or metrics.get("last_attestation")
        if first:
            record("first_submission", 0, 1, stamp=first)
        for (kind, idx), (value, stamp) in metrics.get("_events", {}).items():
            record(kind, idx, value, stamp=stamp)
        times = metrics.get("_event_times", {})

        for epoch, (missed, count) in metrics.get("misses", {}).items():
            record("votes", epoch, missed, count, metrics.get("_vote_times", {}).get(epoch))
        for epoch, count in metrics.get("schedules", {}).items():
            record("chosen", epoch, count, stamp=times.get(("chosen",epoch)))
        for slot, outcome in metrics.get("proposals", {}).items():
            record(outcome, slot, 1, stamp=times.get((outcome,slot)))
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
        first_seen = db.execute("SELECT min(seen) FROM observations WHERE client=? AND kind='first_submission'",
                                (client,)).fetchone()[0]
        windows = {"month": {}, "year": {}}
        last = {}
        totals = {}
        recent = []
        periods = 0
        for kind, idx, value, seen in events:
            for key, days in (("month", 30), ("year", 365)):
                if now - days * DAY <= seen <= now:
                    bucket = windows[key]
                    bucket[kind] = bucket.get(kind, 0) + int(value)
            periods += int(kind == "committee")
            event = dict(kind=kind, index=idx, count=int(value), at=seen)
            last.setdefault(kind, event)
            totals[kind] = totals.get(kind, 0) + int(value)
            if len(recent) < 6:
                recent.append(event)
        card["activity"] = dict(
            samples=len(rows), missed=int(sum(x[1] for x in rows)), duties=int(sum(x[2] for x in rows)),
            history=[dict(epoch=i, missed=int(v), duties=int(t)) for i, v, t in rows if v][:12],
            oldest_block=min((e[3] for e in events if e[0] == "submitted"), default=None),
            **windows, first_submission=first_seen, totals=totals, last=last, recent=recent, sync=sync, committee_periods=periods)


def collect(host, containers):
    path = os.getenv("HISTORY_PATH")
    if not path:
        return
    try:
        with closing(sqlite3.connect(path, timeout=1)) as db, db:
            update(db, host, containers, int(time.time()))
    except (OSError, sqlite3.Error):
        containers["history_error"] = True
