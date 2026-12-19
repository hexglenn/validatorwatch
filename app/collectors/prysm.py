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
_STOPPED = {}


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
    vote_times, event_times = {}, {}
    launch = {}
    latest_inclusion = None
    groups = defaultdict(dict)
    completed = set()
    scheduled_counts = {}
    for line in lines:
        match = re.search(r"Schedule for epoch (\d+)", line)
        if match:
            epoch = integer(match[1])
            fields = dict(FIELD.findall(line))
            count = integer(fields.get("attesterCount"))
            scheduled_counts[epoch] = count
            assigned = integer(fields.get("proposerCount"))
            if epoch is not None and assigned:
                schedules[epoch] = assigned
                event_times[("chosen", epoch)] = log_time(line)
        elif "Submitted new block" in line or "Failed to propose block" in line:
            slot = integer(dict(FIELD.findall(line)).get("slot"))
            if slot is not None:
                proposals[slot] = "submitted" if "Submitted new block" in line else "failed"
                event_times[(proposals[slot], slot)] = log_time(line)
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
            vote_times[batch] = log_time(line)

    result = {"count": count, "epoch": epoch, "votes": {}, "epochs": integer(launch.get("numberOfEpochs"))}
    result.update(schedules=schedules, proposals=proposals, misses=misses, _vote_times=vote_times, _event_times=event_times)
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
        if index is None or len(rows) != count or scheduled_counts.get(index, count) != count or not epoch - 14 <= index <= epoch - 1:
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


def status_counts(text, *, key_sink=None):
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
    # Only the local history worker requests keys. Never include them in a snapshot.
    if key_sink is not None:
        key_sink.update(keys)
    # A gauge can remain after a validator exits. Require full active coverage.
    sync = sum(committee[key] for key in active) if active and active <= committee.keys() else None
    slots = sorted({proposal_slots[key] for key in active & proposal_slots.keys()})
    return dict(total=len(statuses), sync=sync,
                proposal_slots=slots, pending=statuses.count(2), deposited=statuses.count(1),
                unknown=statuses.count(0), assigned=statuses.count(3) + statuses.count(4))


def local_statuses(*, key_sink=None):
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
                return status_counts(raw.decode(errors="replace"), key_sink=key_sink)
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


def log_time(line):
    stamp = parse_docker_time(line.partition(" ")[0])
    return stamp.timestamp() if stamp and stamp.tzinfo else None


def retained_events(lines, now):
    """Scan retained lines once, keeping only dated duty evidence, never keys."""
    events = {}
    first = None
    for line in lines:
        if "Submitted new attestation" in line:
            stamp = last_submission([line])
            if stamp and stamp <= now:
                first = min(first or stamp, stamp)
        elif any(tag in line for tag in ("Submitted new block", "Failed to propose block", "Schedule for epoch")):
            row = parse([line])
            for (kind, index), stamp in row["_event_times"].items():
                if stamp and stamp <= now:
                    events.setdefault((kind, index), (row["schedules"].get(index, 1), stamp))
    return first, events


def stopped_history(container, finished):
    """Read a final bounded tail once per exit. Never use it for live status."""
    key = (container.id, finished)
    if key in _STOPPED:
        return _STOPPED[key]
    try:
        raw = container.logs(tail=20000, timestamps=True)
        lines = raw.decode(errors="replace").splitlines()
        now = time.time()
        first, events = retained_events(lines, now)
        parsed = parse(lines)
        times = parsed["_vote_times"]
        misses = {i: pair for i, pair in parsed["misses"].items()
                  if times.get(i) and now - 86400 <= times[i] <= now}
        archive = dict(_first=first, _events=events, misses=misses, _vote_times=times)
    except Exception:
        # A concurrent prune can remove the container during this read.
        return {}
    if len(_STOPPED) >= 16:
        _STOPPED.clear()
    _STOPPED[key] = archive
    return archive


def miss_limits(count):
    """Policy per additional key, rounded to nearest whole miss (ties down)."""
    extra = count - 1
    return tuple(base + (2 * extra * numerator + denominator - 1) // (2 * denominator)
                 for base, numerator, denominator in (
                     (3, 19, 8), (5, 4, 1),  # recovery warning and failure
                     (3, 1, 2), (2, 1, 12), (3, 1, 5)))  # short, lag, chronic


def attestation_health(rows, now, started, count):
    """Rows are (epoch, actual misses, scheduled keys, Docker summary time)."""
    def status(level, reason):
        return dict(level=level, reason=reason)
    if not started or started > now:
        return status("unknown", "Waiting for client uptime")
    age = now - started
    if age < 900:
        return status("ok", "Startup grace period · first 15 minutes")
    if not count:
        return status("unknown", "Waiting for schedule")
    rows = sorted((r for r in rows if max(started, now-3600) <= r[3] <= now), reverse=True)
    if not rows or rows[0][2] != count:
        return status("unknown", "Waiting for complete vote records")
    def missed(seconds):
        return sum(int(v) for _, v, n, stamp in rows if n == count and stamp >= now-seconds)
    recovery = age <= 1800
    warn, fail, short, lag, chronic = miss_limits(count)
    # Use contiguous complete epochs only. No data never counts as a miss.
    streak = 0
    for epoch, value, n, _ in rows:
        if n != count or value != n or epoch != rows[0][0] - streak:
            break
        streak += 1
    if recovery:
        n = missed(1500)
        if streak >= 5 or n >= fail:
            return status("crit", f"{streak} consecutive missed epochs" if streak >= 5 else f"{n} misses in 25 min")
        if streak >= 3 or n >= warn:
            return status("warn", f"{streak} consecutive missed epochs" if streak >= 3 else f"{n} misses in 25 min")
    else:
        if streak >= 3:
            return status("crit", f"{streak} consecutive missed epochs")
        if missed(318) >= short:
            return status("crit", f"{missed(318)} misses in 5.3 min")
        if streak >= 2:
            return status("warn", f"{streak} consecutive missed epochs")
        if missed(900) >= lag:
            return status("warn", f"{missed(900)} misses in 15 min")
        if missed(3600) >= chronic:
            return status("warn", f"{missed(3600)} misses in 60 min")
    if now - rows[0][3] > 2 * EPOCH:
        return status("unknown", "Waiting for fresh vote records")
    return status("ok", "Within limits for recorded votes")


def collect(container, started, recent=None, tail=()):
    """Bound Docker I/O, expire old schedules and invalidate cache on restart."""
    now = time.time()
    key = (getattr(container, "id", None), started)
    checked, result, history = _CACHE.get(key, (0, {}, {}))
    # Merge the normal dashboard log tail every poll, even between larger scans.
    # The cache key includes the launch time, so restarts clear the timer.
    minimum = started.timestamp() if started else 0
    previous = result.get("last_attestation")
    records = dict(result.get("_records", {}))

    def with_submission(metrics, *candidates):
        valid = [t for t in (previous, recent, *candidates)
                 if t is not None and minimum <= t <= time.time()]
        updated = dict(metrics)
        if valid:
            updated["last_attestation"] = max(valid)
        for epoch, (miss, total) in metrics.get("misses", {}).items():
            stamp = metrics.get("_vote_times", {}).get(epoch)
            if stamp and minimum <= stamp <= now:
                records[epoch] = (epoch, miss, total, stamp)
        updated["_records"] = {k:v for k,v in records.items() if v[3] >= now-3600}
        epochs = updated.get("epochs")
        if epochs is None and started:
            epochs = int((now - minimum) // EPOCH)
        updated["vote_levels"] = {k: vote_level(k, v, epochs) for k, v in updated.get("votes", {}).items()}
        updated["attestation"] = attestation_health(updated["_records"].values(), now, minimum, updated.get("count"))
        return updated

    # During a pending proposal, recheck outcomes on each dashboard poll.
    pending = result.get("schedules", {}).get(result.get("epoch"), 0)
    if pending:
        pending -= sum(slot // 32 == result.get("epoch") for slot in result.get("proposals", {}))
    # The short tail is available at each refresh. A new schedule or
    # outcome invalidates the longer scan immediately, once per event.
    changed = False
    for row in tail:
        line = row["text"]
        if "Schedule for epoch" in line or "Submitted new block" in line or "Failed to propose block" in line:
            observation = parse([line])
            if ((observation["epoch"] or 0) > (result.get("epoch") or 0)
                    or any(slot not in result.get("proposals", {}) for slot in observation["proposals"])):
                changed = True
                break
    # Do not cache an empty schedule for a minute. A new schedule may
    # already have scrolled past the short tail by the next dashboard poll.
    if (result.get("count") is not None and 0 <= now - checked < 60
            and pending <= 0 and not changed):
        result = with_submission(result)
        _CACHE[key] = checked, result, history
        return result
    scanned = None
    try:
        # Re-scan retained history after a monitoring gap or failed Docker read.
        recover = not checked or now - checked > 3 * EPOCH or result.get("_retry")
        # Docker SDK rejects a zero Unix timestamp. Omit since entirely
        # on startup and recovery so the bounded retained tail is readable.
        options = {} if recover else {"since": max(1, int(now - 3 * EPOCH), int(minimum))}
        raw = container.logs(tail=20000, timestamps=True, **options)
        lines = raw.decode(errors="replace").splitlines()
        first, events = retained_events(lines, now) if recover else (None, {})
        scanned = last_submission(lines)
        if recover:
            # Older launches can supply history but never live health or timers.
            lines = [line for line in lines if max(minimum, now - 3600) <= (log_time(line) or 0) <= now]
        result = parse(lines, history)
        result["_first"] = first or scanned
        result["_events"] = events
    except Exception:
        result = {"_retry": True}
    if result.get("count") is not None and "," not in os.getenv("CONTAINER_VALIDATOR", ""):
        # An unavailable optional metrics endpoint must not erase log evidence.
        try:
            statuses = local_statuses()
            if statuses.get("assigned") == result["count"]:
                epoch = result["epoch"]
                slots = statuses.pop("proposal_slots", [])
                result["proposal_slots"] = [s for s in slots if s // 32 == epoch]
                result["accounts"] = statuses
        except Exception:
            pass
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
