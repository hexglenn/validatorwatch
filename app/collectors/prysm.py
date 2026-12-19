"""PulseChain mainnet Prysm log summaries. Never return validator identifiers."""

import math
import os
import re
import time
from collections import defaultdict
from decimal import Decimal, InvalidOperation

# PulseChain mainnet inherits 32 slots per epoch and sets SecondsPerSlot to 10.
EPOCH = 32 * 10
VOTES = {
    "Inclusion": "attestationsInclusionPct",
    "Source": "correctlyVotedSourcePct",
    "Target": "correctlyVotedTargetPct",
    "Head": "correctlyVotedHeadPct",
}
FIELD = re.compile(r'\b(\w+)="?([^"\s%]+)')
_CACHE = {}


def number(value):
    try:
        result = float(value)
        return result if math.isfinite(result) else None
    except (ValueError, TypeError):
        return None


def integer(value):
    return int(value) if value and re.fullmatch(r"[0-9]{1,12}", value) else None


def parse(lines):
    """Ignore per-slot counts and per-epoch vote rates. Keep one complete balance batch."""
    count = epoch = batch = launch_batch = None
    launch = {}
    groups = defaultdict(dict)
    for line in lines:
        match = re.search(r"Schedule for epoch (\d+)", line)
        if match:
            epoch = integer(match[1])
            count = integer(dict(FIELD.findall(line)).get("attesterCount"))
        elif "Vote summary since launch" in line:
            launch_batch = batch
            launch = dict(FIELD.findall(line))
        elif "Previous epoch voting summary" in line:
            fields = dict(FIELD.findall(line))
            key = fields.get("pubkey") or fields.get("pubKey")
            index = integer(fields.get("epoch"))
            if key and index is not None:
                # Duplicate truncated keys make the sum ambiguous.
                group = groups[index]
                group[key] = fields if key not in group else None
        elif "Previous epoch aggregated voting summary" in line:
            batch = integer(dict(FIELD.findall(line)).get("epoch"))

    result = {"count": count, "epoch": epoch, "votes": {}, "epochs": integer(launch.get("numberOfEpochs"))}
    for label, field in VOTES.items():
        value = number(launch.get(field))
        if value is not None and 0 <= value <= 100:
            result["votes"][label] = value

    # The PulseChain client accumulates balances in uint64. At 32M PLS/key
    # the sum can wrap from 577 keys on. Prefer per-key Decimal sums.
    rows = groups.get(launch_batch if launch else batch, {})
    change = number(launch.get("pctChangeCombinedBalance"))
    if count and len(rows) == count and epoch is not None and batch in (epoch-1, epoch-2) and (not launch or launch_batch == batch):
        try:
            balances = [[Decimal(row[k]) for k in ("startBalance", "oldBalance", "newBalance")]
                        for row in rows.values() if row]
            if len(balances) == count and all(x.is_finite() and 0 < x < 10**11 for row in balances for x in row):
                start, old, new = map(sum, zip(*balances))
                result["balance"] = float(new)
                # oldBalance matches the client's pre-transition cumulative numerator.
                change = float((old / start - 1) * 100)
                if result["epochs"]:
                    result["daily"] = float(old - start) * (86400 / EPOCH) / result["epochs"]
        except (InvalidOperation, KeyError):
            pass
    if "balance" not in result and (not count or count >= 577):
        change = None
    if result["epochs"] and change is not None and change > -100:
        days = result["epochs"] * EPOCH / 86400
        apr = change * 365 / days
        try:
            apy = math.expm1(math.log1p(change / 100) * 365 / days) * 100
            if math.isfinite(apr) and math.isfinite(apy):
                result.update(apr=apr, apy=apy)
        except OverflowError:
            pass
    return result


def collect(container, started):
    """Bound Docker I/O, expire old schedules and invalidate cache on restart."""
    now = time.time()
    key = (getattr(container, "id", None), started)
    checked, result = _CACHE.get(key, (0, {}))
    if 0 <= now - checked < 60:
        return result
    try:
        since = max(int(now - 3 * EPOCH), int(started.timestamp()) if started else 0)
        raw = container.logs(since=since, tail=20000, timestamps=False)
        result = parse(raw.decode(errors="replace").splitlines())
    except Exception:
        # Metrics failures must not suppress container status or the ordinary log tail.
        result = {}
    if len(_CACHE) > 64:
        _CACHE.clear()
    _CACHE[key] = now, result
    return result


def fleet(cards):
    """A schedule proves assigned duties only. Never infer a denominator from it."""
    clients = [c for c in cards if c["role"] == "validator"]
    counts = [c.get("prysm", {}).get("count") if c["running"] else
              0 if c["status"] in ("exited", "dead", "paused") else None for c in clients]
    count = sum(counts) if counts and None not in counts else None
    expected = integer(os.getenv("EXPECTED_VALIDATORS")) or None
    alerts = []
    if count is not None and (count == 0 or expected and count < expected):
        alerts.append(f"Validators scheduled: {count}" + (f" of {expected}" if expected else ""))
    for client in clients:
        for label, pct in client.get("prysm", {}).get("votes", {}).items():
            if pct <= 90:
                alerts.append(f"{client['title']} · {label} {pct:g}% (goal >90%)")
    return {"count": count, "expected": expected, "alerts": alerts}
