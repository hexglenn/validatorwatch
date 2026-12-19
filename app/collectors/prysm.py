"""PulseChain mainnet Prysm log summaries. Never return validator identifiers."""

import http.client
import math
import os
import re
import time
from collections import defaultdict
from decimal import Decimal, InvalidOperation

from app.text import parse_docker_time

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


def parse(lines, history=None):
    """Use schedules for counts and cumulative summaries for alerts. Keep recent deltas."""
    count = epoch = batch = None
    schedules, proposals, misses = {}, {}, {}
    duty_times = {}
    launch = {}
    latest_inclusion = None
    groups = defaultdict(dict)
    completed = set()
    for line in lines:
        match = re.search(r"Schedule for epoch (\d+)", line)
        if match:
            epoch = integer(match[1])
            fields = dict(FIELD.findall(line))
            count = integer(fields.get("attesterCount"))
            assigned = integer(fields.get("proposerCount"))
            if epoch is not None and assigned:
                schedules[epoch] = assigned
        elif "Duties schedule" in line and "timeUntilDuty=" in line:
            # Prysm logs a Go duration relative to the Docker timestamp.
            # Retain one time per slot, never the public keys in the same line.
            fields = dict(FIELD.findall(line))
            delay = re.fullmatch(r"(?:(\d+)m)?(\d+)s", fields.get("timeUntilDuty", ""))
            stamp = parse_docker_time(line.partition(" ")[0])
            slot = integer(fields.get("slot"))
            if (delay and stamp and stamp.tzinfo and slot is not None
                    and integer(fields.get("attesterCount"))):
                seconds = int(delay[1] or 0) * 60 + int(delay[2])
                if 0 < seconds <= EPOCH:
                    duty_times[slot] = stamp.timestamp() + seconds
        elif "Submitted new block" in line or "Failed to propose block" in line:
            slot = integer(dict(FIELD.findall(line)).get("slot"))
            if slot is not None:
                proposals[slot] = "submitted" if "Submitted new block" in line else "failed"
        elif "Vote summary since launch" in line:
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
            aggregate = dict(FIELD.findall(line))
            batch = integer(aggregate.get("epoch"))
            latest_inclusion = number(aggregate.get("attestationInclusionPct"))
            completed.add(batch)

    result = {"count": count, "epoch": epoch, "votes": {}, "epochs": integer(launch.get("numberOfEpochs"))}
    result.update(schedules=schedules, proposals=proposals, misses=misses, duty_times=sorted(duty_times.values()))
    if latest_inclusion is not None and 0 <= latest_inclusion <= 100:
        result["last_inclusion"] = latest_inclusion
        result["last_epoch"] = batch
    for label, field in VOTES.items():
        value = number(launch.get(field))
        if value is not None and 0 <= value <= 100:
            result["votes"][label] = value

    # A withdrawal reduces the staked balance between epochs. Only the within-
    # transition delta isolates voting rewards and penalties (Prysm Altair).
    if not count or epoch is None:
        return result
    if history is None:
        history = {}
    for index in completed:
        rows = groups.get(index, {})
        if index is None or len(rows) != count or not epoch - 4 <= index <= epoch - 1:
            continue
        # Match Prysm's included = source OR target. Rounded aggregate
        # percentages cannot give exact miss counts for large sets.
        flags = [(row.get("correctlyVotedSource"), row.get("correctlyVotedTarget"))
                 for row in rows.values() if row]
        if len(flags) == count and all(x in ("true", "false") for pair in flags for x in pair):
            misses[index] = [flags.count(("false", "false")), count]
        try:
            balances = [[Decimal(row[k]) for k in ("startBalance", "oldBalance", "newBalance")]
                        for row in rows.values() if row]
            if len(balances) != count or not all(
                    x.is_finite() and 0 < x < 10**11 for row in balances for x in row):
                continue
            start, old, new = map(sum, zip(*balances))
        except (InvalidOperation, KeyError):
            continue
        # Cache totals only. Retries replace the same epoch instead of double counting.
        history[index] = (count, old, new - old)
        if index == batch and index in (epoch - 1, epoch - 2):
            result.update(balance=float(new), balance_change=float(new - start))
    for index in list(history):
        if index < epoch - 270 or index >= epoch or history[index][0] != count:
            del history[index]
    if "balance" not in result:
        return result
    # Stop at gaps rather than estimating what happened while monitoring was offline.
    sample = []
    while batch - len(sample) in history:
        sample.append(history[batch - len(sample)])
    reward = sum(delta for _, _, delta in sample)
    capital = sum(old for _, old, _ in sample)
    periods = 365 * 86400 / EPOCH
    rate = float(reward / capital)
    result.update(sample_epochs=len(sample), rewards=float(reward),
                  daily=float(reward / len(sample)) * 86400 / EPOCH)
    try:
        apy = math.expm1(math.log1p(rate) * periods) * 100
        if math.isfinite(apy):
            result["apy"] = apy
    except (ValueError, OverflowError):
        pass
    return result


def status_counts(text):
    """Read only aggregate counts. Reject duplicate or malformed account samples."""
    keys = set()
    statuses = []
    committee = {}
    active = set()
    proposal_slots = {}
    for line in text.splitlines():
        if line.startswith(("validator_in_sync_committee{", "validator_next_proposal_slot{")):
            sample = re.fullmatch(r'validator_(\w+)\{pubkey="(0x[0-9a-fA-F]{96})"\}\s+(\S+)', line)
            if sample:
                value = number(sample[3])
                if sample[1] == "in_sync_committee" and value in (0, 1):
                    committee[sample[2].lower()] = int(value)
                elif sample[1] == "next_proposal_slot" and value and value.is_integer() and 0 < value < 10**12:
                    proposal_slots[sample[2].lower()] = int(value)
        if not line.startswith("validator_statuses{"):
            continue
        match = re.fullmatch(r'validator_statuses\{pubkey="(0x[0-9a-fA-F]{96})"\}\s+([0-9])(?:\.0+)?', line)
        if not match or match[1].lower() in keys:
            return {}
        keys.add(match[1].lower())
        statuses.append(int(match[2]))
        if match[2] in ("3", "4"):
            active.add(match[1].lower())
    if not statuses:
        return {}
    # A gauge can remain after a validator exits. Require full active coverage.
    sync = sum(committee[key] for key in active) if active and active <= committee.keys() else None
    slots = sorted({proposal_slots[key] for key in active & proposal_slots.keys()})
    return dict(total=len(statuses), sync=sync,
                proposal_slots=slots, pending=statuses.count(2), deposited=statuses.count(1),
                unknown=statuses.count(0), assigned=statuses.count(3) + statuses.count(4))


def local_statuses():
    """Loopback only, no redirects, proxies or external validator lookups."""
    port = integer(os.getenv("VALIDATOR_METRICS_PORT", "8081"))
    if not port or port > 65535:
        return {}
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=1.5)
    try:
        conn.request("GET", "/metrics")
        response = conn.getresponse()
        if response.status == 200:
            limit = 16 * 1024 * 1024
            raw = response.read(limit + 1)
            if len(raw) <= limit:
                return status_counts(raw.decode(errors="replace"))
    except (OSError, http.client.HTTPException):
        pass
    finally:
        conn.close()
    return {}


def last_submission(lines):
    """Only successful individual/batched submissions, never aggregates or schedules."""
    for line in reversed(lines):
        if "Submitted new attestation" not in line:
            continue
        prefix, _, message = line.partition(" ")
        if not re.search(r'(?:^|(?:^|\s)msg=")Submitted new attestations?(?:"|\s|$)', message):
            continue
        # Docker prefixes are UTC, independent of Prysm's display timezone.
        stamp = parse_docker_time(prefix)
        if stamp and stamp.tzinfo:
            return stamp.timestamp()
    return None


def attestation_health(metrics, now, since, count):
    """Detect an unusually quiet client, not a missed vote by a particular key."""
    last = metrics.get("last_attestation")
    baseline = last or since
    if count == 0 or baseline is None:
        return {"level": "unknown"}
    due = next((t for t in metrics.get("duty_times", []) if t > baseline + 1), None)
    if due is not None:
        basis = "schedule"
    elif count:
        # Approximate a conservative quiet gap across two adjacent 32-slot
        # epochs. Condition on one duty at the start of the interval. The
        # other 2n-1 duties are modeled as uniform over 64 slots. Use a 1e-4
        # tail and cap at the longest possible normal gap (slot 0 to slot 63).
        slots = max(1, min(63, math.ceil(64 * (1 - 0.0001 ** (1 / (2 * count - 1))))))
        due = baseline + slots * 10
        basis = "count"
    else:
        return {"level": "unknown"}
    # Allow slot processing, batched log emission and the normal poll delay.
    yellow, red = due + 30, due + 90
    level = "crit" if now >= red else "warn" if now >= yellow else "ok" if last else "unknown"
    return dict(level=level, basis=basis, yellow_at=yellow, red_at=red, count=count)


def collect(container, started, recent=None):
    """Bound Docker I/O, expire old schedules and invalidate cache on restart."""
    now = time.time()
    key = (getattr(container, "id", None), started)
    checked, result, history = _CACHE.get(key, (0, {}, {}))
    # Merge the normal dashboard log tail every poll, even between larger scans.
    # The cache key includes the launch time, so restarts clear the timer.
    minimum = started.timestamp() if started else 0
    previous = result.get("last_attestation")
    tracking = result.get("tracking_since")
    known_count = result.get("attestation", {}).get("count")

    def with_submission(metrics, *candidates):
        valid = [t for t in (previous, recent, *candidates)
                 if t is not None and minimum <= t <= time.time()]
        updated = dict(metrics)
        if valid:
            updated["last_attestation"] = max(valid)
        # Keep timing a stalled client when its last schedule ages out of the
        # bounded log scan. Never reuse this count as a fresh fleet reading.
        count = metrics.get("count")
        if count is None:
            count = known_count
        if count:
            updated["tracking_since"] = tracking or now
        else:
            updated.pop("tracking_since", None)
        epochs = updated.get("epochs")
        if epochs is None and started:
            epochs = int((now - minimum) // EPOCH)
        updated["vote_levels"] = {k: vote_level(k, v, epochs) for k, v in updated.get("votes", {}).items()}
        updated["attestation"] = attestation_health(updated, now, updated.get("tracking_since"), count)
        return updated

    if 0 <= now - checked < 60:
        result = with_submission(result)
        _CACHE[key] = checked, result, history
        return result
    scanned = None
    try:
        since = max(int(now - 3 * EPOCH), int(started.timestamp()) if started else 0)
        raw = container.logs(since=since, tail=20000, timestamps=True)
        lines = raw.decode(errors="replace").splitlines()
        scanned = last_submission(lines)
        result = parse(lines, history)
        if result.get("count") is not None and "," not in os.getenv("CONTAINER_VALIDATOR", ""):
            statuses = local_statuses()
            if statuses.get("assigned") == result["count"]:
                epoch = result["epoch"]
                slots = statuses.pop("proposal_slots", [])
                result["proposal_slots"] = [s for s in slots if s // 32 == epoch]
                result["accounts"] = statuses
    except Exception:
        # Metrics failures must not suppress container status or the ordinary log tail.
        result = {}
    if len(_CACHE) > 64:
        _CACHE.clear()
    result = with_submission(result, scanned)
    _CACHE[key] = now, result, history
    return result


def vote_level(label, pct, epochs):
    """Use completed epochs since launch, never the chain epoch number."""
    if label != "Inclusion":
        return "notice" if pct <= 90 else "ok"
    if epochs is None or epochs < 6:
        return "unknown"
    for start, warning, target in ((270, 98, 99), (67, 96, 98), (22, 90, 95), (6, 75, 85)):
        if epochs >= start:
            if pct < warning:
                return "warn"
            healthy = pct >= target if start == 270 else pct > target
            return "ok" if healthy else "notice"


def fleet(cards):
    """A schedule proves assigned duties only. Never infer a denominator from it."""
    clients = [c for c in cards if c["role"] == "validator"]
    counts = [c.get("prysm", {}).get("count") if c["running"] else
              0 if c["status"] in ("exited", "dead", "paused") else None for c in clients]
    count = sum(counts) if counts and None not in counts else None
    expected = integer(os.getenv("EXPECTED_VALIDATORS")) or None
    accounts = clients[0].get("prysm", {}).get("accounts", {}) if len(clients) == 1 else {}
    basis = "expected" if expected else "reported keys"
    expected = expected or accounts.get("total")
    alerts = []
    if count is not None and (count == 0 or expected and count < expected):
        alerts.append(f"Validators scheduled: {count}" + (f" of {expected}" if expected else ""))
    notices, warnings = [], []
    for client in clients:
        metrics = client.get("prysm", {})
        for label, pct in metrics.get("votes", {}).items():
            level = metrics.get("vote_levels", {}).get(label, vote_level(label, pct, metrics.get("epochs")))
            message = f"{client['title']} · {label} {pct:g}%"
            if level == "warn":
                warnings.append(message)
            elif level == "notice":
                notices.append(message)
    return {"count": count, "expected": expected, "basis": basis,
            "accounts": accounts, "alerts": alerts + warnings,
            "vote_warnings": warnings, "vote_notices": notices}
