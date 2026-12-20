"""Local PulseChain duty probabilities and provisional assignments, never history."""
import asyncio
from collections import Counter
import math
import threading
import time

from app.collectors import prysm, verified

latest = None
DAY = 86400


def chance(share, draws):
    # Accurate for small shares, including a single validator.
    if not draws:
        return 0.0
    return 1.0 if share == 1 else -math.expm1(draws * math.log1p(-share))


def estimate(share, interval, draws, now, genesis):
    """Unconditional odds at actual slot/period boundaries in each window."""
    mean = interval / chance(share, draws)
    def odds(days):
        n = (now + days * DAY - genesis) // interval - (now - genesis) // interval
        value = 100 * chance(share, n * draws)
        if not n:
            return "0%"
        if value < .05:
            return "<0.1%"
        if value >= 99.95 and share < 1:
            return ">99.9%"
        return f"{value:.1f}%"
    average = (f"{mean / DAY:.1f} days" if mean >= DAY else
               f"{mean / 3600:.1f} hours" if mean >= 3600 else f"{mean / 60:.1f} min")
    return dict(average=average, day=odds(1), week=odds(7))


def population(rows, epoch, size):
    # Every active validator has one attestation duty per epoch. Reject partial
    # responses instead of inflating the probability with a small denominator.
    slots, members = {}, {}
    for row in rows:
        slot, group = int(row["slot"]), int(row["index"])
        groups = slots.setdefault(slot, set())
        if group in groups:
            raise ValueError("duplicate committee")
        groups.add(group)
        for value in row["validators"]:
            index = int(value)
            if index in members:
                raise ValueError("duplicate attester")
            members[index] = slot
    if set(slots) != set(range(epoch*size, (epoch+1)*size)):
        raise ValueError("missing slots")
    expected = set(range(len(slots[epoch*size])))
    if not members or any(groups != expected for groups in slots.values()):
        raise ValueError("incomplete committees")
    return members


def roster(api):
    keys = set()
    metrics = prysm.local_statuses(key_sink=keys)
    ids = set()
    ordered = sorted(keys)
    for offset in range(0, len(ordered), 32):
        batch = ordered[offset:offset+32]
        rows = api("v1/beacon/states/head/validators?id=" + "&id=".join(batch))
        for row in rows:
            if row["validator"]["pubkey"].lower() not in batch:
                raise ValueError("unexpected validator")
            if row["status"].startswith("active_"):
                ids.add(int(row["index"]))
    return ids if ids and len(ids) == metrics.get("assigned") else set()


def collect(api, cache):
    sync = api("v1/node/syncing")
    if sync["is_syncing"] or sync.get("is_optimistic") or sync.get("el_offline"):
        return None
    if "config" not in cache:
        spec = api("v1/config/spec")
        genesis = int(api("v1/beacon/genesis")["genesis_time"])
        seconds, size, periods, seats = (int(spec[k]) for k in (
            "SECONDS_PER_SLOT", "SLOTS_PER_EPOCH", "EPOCHS_PER_SYNC_COMMITTEE_PERIOD", "SYNC_COMMITTEE_SIZE"))
        if (seconds, size) != (10, 32) or min(periods, seats, genesis) <= 0:
            return None
        if ("369" not in (str(spec.get("DEPOSIT_CHAIN_ID")), str(spec.get("DEPOSIT_NETWORK_ID")))
                and "pulse" not in str(spec.get("CONFIG_NAME", "")).lower()):
            return None
        cache["config"] = genesis, seconds, size, periods, seats
    genesis, seconds, size, periods, seats = cache["config"]
    head = int(sync["head_slot"])
    epoch = head // size
    if abs((time.time()-genesis)//seconds - head) > 3:
        return None
    result = dict(genesis=genesis, seconds=seconds, size=size, epoch=epoch,
                  period=periods*size*seconds, seats=seats, proposals=[], committee=None)
    # A missing endpoint must not hide independently observed assignments.
    try:
        if cache.get("epoch") != epoch:
            rows = api(f"v1/beacon/states/head/committees?epoch={epoch}", live=True)
            cache["members"] = population(rows, epoch, size)
            cache["epoch"] = epoch
        result["total"] = len(cache["members"])
    except Exception:
        pass
    try:
        ids = roster(api)
    except Exception:
        ids = set()
    if not ids:
        return result
    if result.get("total") and not ids <= cache["members"].keys():
        return None
    result["active"] = len(ids)
    # Reuse the epoch committee map. Only the aggregate count per slot leaves
    # the collector. Keep the next epoch ready across the schedule change.
    if result.get("total"):
        result["votes"] = [cache["members"][i] for i in ids]
        try:
            if cache.get("next_epoch") != epoch + 1:
                rows = api(f"v1/beacon/states/head/committees?epoch={epoch+1}", live=True)
                cache["next_members"] = population(rows, epoch+1, size)
                cache["next_epoch"] = epoch + 1
            result["votes"].extend(cache["next_members"][i] for i in ids if i in cache["next_members"])
        except Exception:
            pass
    # Current and next proposer schedules may change on a reorg.
    def live(path, **kw):
        return api(path, live=True, **kw)

    for target in (epoch, epoch+1):
        try:
            schedule = verified.duties(live, target, size)
            if schedule:
                result["proposals"].extend(slot for slot, index in schedule.items() if index in ids)
        except Exception:
            continue
    next_epoch = (epoch // periods + 1) * periods
    try:
        group = api(f"v1/beacon/states/head/sync_committees?epoch={next_epoch}", live=True)
        if len(group["validators"]) == seats and ids.intersection(map(int, group["validators"])):
            result["committee"] = genesis + next_epoch * size * seconds
    except Exception:
        pass
    return result


def display(data, metrics, now):
    """Recalculate windows at display time and discard stale or past assignments."""
    if not data:
        return None
    genesis, seconds = data["genesis"], data["seconds"]
    slot = (now - genesis) // seconds
    if slot // data["size"] not in (data["epoch"], data["epoch"] + 1) or now - data["checked"] > 150:
        return None
    result = {"blocks": {}, "sync": {}}
    count = data.get("active") or (metrics.get("count") if metrics.get("epoch") == data["epoch"] else None)
    total = data.get("total")
    if slot // data["size"] == data["epoch"] and count and total and 0 < count <= total:
        share = count / total
        result["blocks"] = estimate(share, seconds, 1, now, genesis)
        result["sync"] = estimate(share, data["period"], data["seats"], now, genesis)
        result["network"] = f"{count:,} of {total:,} active validators"
    votes = data.get("votes", [])
    if votes:
        counts = Counter(votes)
        current = [s for s in votes if s // data["size"] == slot // data["size"]]
        result["attest"] = dict(epoch=slot // data["size"], count=len(current) or None,
                                seconds=seconds * data["size"],
                                slots=[dict(slot=s, at=genesis+s*seconds, count=counts[s])
                                       for s in sorted(set(votes)) if s > slot])
    future = [s for s in data["proposals"] + metrics.get("proposal_slots", []) if s > slot]
    if future:
        first = min(future)
        result["blocks"]["next"] = f"Slot {first} at " + time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(genesis + first*seconds))
    start = data["committee"]
    if start and start > now:
        result["sync"]["next"] = time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(start))
    return result


async def monitor(settings):
    global latest
    if not settings.container_validator or "," in settings.container_validator:
        return
    stop = threading.Event()
    cache = {}
    try:
        while True:
            try:
                api = verified.Local(settings.beacon_api, stop)
                data = await asyncio.to_thread(collect, api, cache)
                latest = dict(data, checked=int(time.time())) if data else None
            except Exception:
                latest = None
                cache.clear()
            # Refresh near the epoch transition to minimize gaps in coverage.
            delay = 45
            if latest:
                boundary = latest["genesis"] + (latest["epoch"] + 1)*latest["size"]*latest["seconds"]
                delay = max(3, min(delay, boundary - time.time() + 1))
            await asyncio.sleep(delay)
    finally:
        stop.set()
