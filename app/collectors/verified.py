"""Incremental, local-first finalized Beacon history. No Docker log dependency."""
import asyncio
from collections import deque
import hashlib
from email.utils import parsedate_to_datetime
import http.client
import json
import os
import re
import sqlite3
import time
from contextlib import closing
from urllib.parse import urlsplit
from pathlib import Path
from app.config import host_proc

from app.collectors import prysm

DAY = 86400
latest = {}


class Unavailable(Exception):
    pass


READ_ERRORS = (Unavailable, ValueError, TypeError, KeyError, OSError, http.client.HTTPException)


class Public:
    """Opt-in, fixed destination. Only whole network datasets may leave the host."""
    allowed = re.compile(
        r"v1/(?:validator/duties/proposer/[0-9]+|beacon/(?:blocks/[0-9]+/attestations|"
        r"headers/(?:[0-9]+|0x[a-fA-F0-9]{64})|states/[0-9]+/(?:sync_committees|committees\?epoch=[0-9]+)))"
    )

    def __init__(self, stop, mode):
        self.stop, self.mode = stop, mode
        self.next_read = self.retry = 0
        self.reason = ""
        self.pauses = {}
        self.schedule_times = deque(maxlen=3)
        self.next_probe = 0
        self.network = None
        self.expected = None

    def status(self):
        now = time.monotonic()
        if self.retry > now:
            if not self.reason:
                return "all public requests paused"
            return f"all requests paused ({self.reason}, retry in {int(self.retry-now)+1}s)"
        return " | ".join(f"{lane}: {reason}, retry in {int(until-now)+1}s"
                          for lane, (until, reason) in self.pauses.items() if until > now)

    def prefer_local(self, elapsed):
        # Compare complete epochs only. A public schedule may cost more time
        # than all local headers, particularly on a fast, lightly loaded host.
        if len(self.schedule_times) == 3 and elapsed < sum(self.schedule_times)/3:
            self.pauses["proposals"] = (time.monotonic()+300, "local headers faster")
        self.schedule_times.clear()

    def throttle(self, response):
        # Respect provider-wide rate limits, including HTTP-date Retry-After.
        value = response.getheader("Retry-After")
        if response.status != 429 and not value:
            return
        delay = 300
        if value:
            try:
                delay = int(value) if value.isdigit() else parsedate_to_datetime(value).timestamp()-time.time()
            except (ValueError, TypeError, OverflowError, OSError):
                pass
        self.retry = time.monotonic()+max(1, min(delay, 10**12))
        self.reason = f"HTTP {response.status}"

    def read(self, path, missing=False):
        if self.stop.wait(max(0, self.next_read-time.monotonic())):
            raise Unavailable("History stopped")
        self.next_read = time.monotonic()+2
        timeout = 25 if path.startswith("v1/validator/") else 12
        with closing(http.client.HTTPSConnection("rpc-beacon.pulsechain.com", timeout=timeout)) as conn:
            conn.request("GET", "/eth/"+path, headers={"Accept": "application/json"})
            r = conn.getresponse()
            if missing and r.status == 404:
                return None
            if r.status != 200:
                self.throttle(r)
                raise Unavailable(f"Public Beacon HTTP {r.status}")
            limit = 8*1024*1024
            raw = r.read(limit+1)
            if len(raw) > limit:
                raise Unavailable("Public response too large")
            body = json.loads(raw)
            if not isinstance(body, dict) or body.get("data") is None:
                raise Unavailable("Incomplete public response")
            if path != "v1/beacon/genesis":
                # Proposer schedules omit finality. Only query epochs already
                # finalized locally and confirm matching proposals locally.
                schedule = path.startswith("v1/validator/")
                if (body.get("execution_optimistic") is not False
                        or body.get("finalized", schedule) is not True):
                    raise Unavailable("Unconfirmed public history")
            return body["data"]

    def __call__(self, path, *, missing=False):
        if (not self.expected or not self.allowed.fullmatch(path) or time.monotonic() < self.retry
                or (path.startswith("v1/validator/") and self.mode != "accelerated")):
            raise Unavailable(self.status() or "Public history unavailable")
        lane = ("proposals" if path.startswith("v1/validator/") else
                "committees" if path.endswith("/sync_committees") else "attestations")
        until, reason = self.pauses.get(lane, (0, ""))
        if until > time.monotonic():
            raise Unavailable("Public " + lane + " deferred: " + reason)
        try:
            if self.network != self.expected:
                g = self.read("v1/beacon/genesis")
                if (g["genesis_validators_root"], int(g["genesis_time"])) != self.expected:
                    raise Unavailable("Public Beacon network mismatch")
                self.network = self.expected
            data = self.read(path, missing)
            if data is not None:
                obj = "/headers/" in path or path.endswith("/sync_committees")
                if not isinstance(data, dict if obj else list):
                    raise Unavailable("Invalid public history")
            return data
        except READ_ERRORS as exc:
            # Never expose response bodies or raw exceptions in the UI.
            reason = (str(exc) if isinstance(exc, Unavailable) else
                      "request timed out" if isinstance(exc, TimeoutError) else
                      "connection failed" if isinstance(exc, (OSError, http.client.HTTPException))
                      else "invalid response")
            if self.retry <= time.monotonic():
                if self.network != self.expected:
                    self.retry, self.reason = time.monotonic()+300, reason
                else:
                    self.pauses[lane] = (time.monotonic()+60, reason)
            raise Unavailable(reason) from exc


class HeaderPace:
    """Allow faster serial header reads only with measured spare capacity."""
    def __init__(self):
        self.previous = None
        self.next_sample = self.slow_until = 0
        self.fast_reads = 0
        self.rate = 1

    def sample(self):
        root = Path(host_proc())
        with (root / "stat").open() as f:
            # Sum through steal. Guest ticks are already included in user time.
            ticks = list(map(int, f.readline().split()[1:9]))
        memory = {}
        with (root / "meminfo").open() as f:
            for line in f:
                key, _, value = line.partition(":")
                if key in ("MemTotal", "MemAvailable"):
                    memory[key] = int(value.split()[0])
        return sum(ticks), ticks[3], ticks[4], memory["MemAvailable"]/memory["MemTotal"]

    def interval(self, now):
        if now < self.slow_until:
            return 1.0
        if now >= self.next_sample:
            self.next_sample = now + 2
            try:
                before = self.previous
                self.previous = self.sample()
                if before:
                    total, idle, wait, free = self.previous
                    elapsed = total - before[0]
                    spare = (elapsed > 0 and (idle-before[1])/elapsed >= .45
                             and 0 <= (wait-before[2])/elapsed < .03 and free >= .20)
                    # Require sustained low latency and extra headroom before
                    # exceeding the normal eight local header reads per second.
                    fast = (spare and (idle-before[1])/elapsed >= .65
                            and (wait-before[2])/elapsed < .01 and free >= .30)
                    if not fast:
                        self.fast_reads = 0
                    cap = 16 if fast and self.fast_reads >= 64 else 8
                    self.rate = min(cap, self.rate * 2) if spare else 1
            except (OSError, IndexError, KeyError, ValueError, ZeroDivisionError):
                self.previous = None
                self.fast_reads = 0
                self.rate = 1
        return 1 / self.rate

    def measured(self, duration, now):
        if duration >= .08:
            self.backoff(now)
        elif duration >= .02:
            self.rate = min(self.rate, 8)
            self.fast_reads = 0
        elif self.rate >= 8:
            self.fast_reads += 1

    def backoff(self, now):
        self.fast_reads = 0
        self.rate = 1
        self.previous = None
        self.slow_until = now + 30


class Local:
    """One bounded request at a time. No proxy, redirects or remote key lookup."""
    def __init__(self, url, stop=None):
        self.stop = stop
        parsed = urlsplit(url)
        if parsed.scheme != "http" or parsed.hostname not in ("127.0.0.1", "::1", "localhost"):
            raise Unavailable("Local Beacon HTTP required")
        self.port = parsed.port or 80
        self.host = "::1" if parsed.hostname == "::1" else "127.0.0.1"
        self.last_start = -1
        self.headers = HeaderPace()
        self.last_header = False
        self.header_count = 0

    def __call__(self, path, *, missing=False, live=False):
        # Only consecutive canonical header lookups can accelerate. State
        # regeneration, duties and live forecasts stay at their original rate.
        header_read = path.startswith("v1/beacon/headers/")
        now = time.monotonic()
        interval = self.headers.interval(now) if header_read and self.last_header else 1
        delay = max(0, self.last_start + interval - now)
        if self.stop is not None:
            if self.stop.wait(delay):
                raise Unavailable("Stopped")
        else:
            time.sleep(delay)
        self.last_start = time.monotonic()
        self.last_header = header_read
        try:
            result = self.request(path, missing, live)
        except Exception:
            if header_read:
                self.headers.backoff(time.monotonic())
            raise
        if header_read:
            self.header_count += 1
            finished = time.monotonic()
            self.headers.measured(finished - self.last_start, finished)
        return result

    def request(self, path, missing, live):
        timeout = 12 if not live and path.endswith("/sync_committees") else 5
        with closing(http.client.HTTPConnection(self.host, self.port, timeout=timeout)) as conn:
            conn.request("GET", "/eth/" + path, headers={"Accept": "application/json"})
            r = conn.getresponse()
            if missing and r.status in (400, 404, 405, 410, 501):
                return None
            if missing and r.status == 500 and "/duties/proposer/" in path:
                return None
            if r.status != 200:
                raise Unavailable(f"Beacon HTTP {r.status}")
            limit = 16 * 1024 * 1024
            raw = r.read(limit + 1)
            if len(raw) > limit:
                raise Unavailable("Response too large")
            body = json.loads(raw)
            # Head metadata describes the current node and roster. Only historical
            # evidence must carry no negative finality flag. Never trust optimism.
            if body.get("execution_optimistic"):
                raise Unavailable("Beacon response is optimistic")
            metadata = path.partition("?")[0] in {
                "v1/node/syncing", "v1/config/spec", "v1/beacon/genesis",
                "v1/beacon/states/head/finality_checkpoints", "v1/beacon/states/head/validators",
            }
            # Only the separate upcoming-duty reader requests provisional data.
            if not metadata and not live and body.get("finalized") is False:
                raise Unavailable("Beacon history is not yet finalized")
            return body["data"]


def identify(api):
    sync = api("v1/node/syncing")
    if sync["is_syncing"] or sync.get("is_optimistic") or sync.get("el_offline"):
        raise Unavailable("Waiting for Beacon sync")
    keys = set()
    metrics = prysm.local_statuses(key_sink=keys)
    if not metrics or not keys:
        raise Unavailable("Waiting for validator metrics")
    spec = api("v1/config/spec")
    genesis = api("v1/beacon/genesis")
    finalized = int(api("v1/beacon/states/head/finality_checkpoints")["finalized"]["epoch"])
    if finalized <= 0:
        raise Unavailable("No finalized checkpoint yet")
    # The checkpoint is the boundary, not the end of its epoch.
    active = {}
    ordered = sorted(keys)
    for i in range(0, len(ordered), 32):
        batch = ordered[i:i+32]
        # Use head only to resolve public keys to stable indices. Some clients
        # flag the checkpoint roster as unfinalized. Do not count head duties.
        rows = api("v1/beacon/states/head/validators?id=" + "&id=".join(batch))
        for row in rows:
            validator = row["validator"]
            if validator["pubkey"].lower() not in batch:
                raise Unavailable("Unexpected validator response")
            epoch = int(validator["activation_epoch"])
            if epoch < finalized:
                active[int(row["index"])] = epoch
    if len(active) < metrics["assigned"]:
        raise Unavailable("Waiting for all active keys to reach the finalized checkpoint")
    if not active:
        raise Unavailable("No finalized activation found")
    scope = hashlib.sha256(json.dumps([genesis["genesis_validators_root"], sorted(active)]).encode()).hexdigest()
    return dict(root=genesis["genesis_validators_root"], seats=int(spec.get("SYNC_COMMITTEE_SIZE", 512)),
                scope=scope, indices=set(active), start=min(active.values()), end=finalized-1,
                genesis=int(genesis["genesis_time"]), seconds=int(spec["SECONDS_PER_SLOT"]),
                size=int(spec["SLOTS_PER_EPOCH"]), period=int(spec["EPOCHS_PER_SYNC_COMMITTEE_PERIOD"]),
                fork=int(spec["ALTAIR_FORK_EPOCH"]))


def header(api, slot, cache=None):
    """404 alone is not a missed proposal. Prove a gap from a later block's parent."""
    if cache is not None and slot in cache:
        return cache[slot]
    # PulseChain epoch 322811 had five consecutive empty slots. Look
    # ahead up to 32 slots. A missing response alone proves nothing.
    for offset in range(33):
        row = api(f"v1/beacon/headers/{slot+offset}", missing=True)
        if row is None:
            continue
        msg = row["header"]["message"]
        if not row["canonical"] or int(msg["slot"]) != slot+offset:
            break
        if not offset:
            return int(msg["proposer_index"])
        parent = api("v1/beacon/headers/" + msg["parent_root"])
        if (parent["canonical"] and parent.get("root", msg["parent_root"]) == msg["parent_root"]
                and int(parent["header"]["message"]["slot"]) < slot):
            if cache is not None:
                # Only reuse proven absences and the canonical successor.
                cache.clear()
                cache.update(dict.fromkeys(range(slot, slot+offset)))
                cache[slot+offset] = int(msg["proposer_index"])
            return None
        break
    raise Unavailable("Historical headers unavailable")


def duties(api, epoch, size):
    versions = ("v1", "v2") if getattr(api, "legacy", False) else ("v2", "v1")
    for version in versions:
        rows = api(f"{version}/validator/duties/proposer/{epoch}", missing=True)
        if rows:
            assignments = {int(row["slot"]): int(row["validator_index"]) for row in rows}
            if set(assignments) == set(range(max(1, epoch*size), (epoch+1)*size)):
                if isinstance(api, Local):
                    api.legacy = version == "v1"
                return assignments
    return None


def included(att, committees, indices):
    """Check actual aggregate participants, including multi-committee Electra votes."""
    data = att["data"]
    slot = int(data["slot"])
    if "committee_bits" in att:
        mask = int.from_bytes(bytes.fromhex(att["committee_bits"][2:]), "little")
        groups = [i for i in range(mask.bit_length()) if mask & (1 << i)]
    else:
        groups = [int(data["index"])]
    members = [v for group in groups for v in committees[slot, group]]
    bits = int.from_bytes(bytes.fromhex(att["aggregation_bits"][2:]), "little")
    # SSZ bitlists end in a delimiter bit. Reject incomplete committee mappings.
    if not members or bits.bit_length() != len(members)+1:
        raise Unavailable("Incomplete attestation data")
    return any(v in indices and bits & (1 << i) for i, v in enumerate(members))


class Scan:
    """Persist checked ranges and local events atomically. Gaps stay unknown."""
    def __init__(self, db, api, info, public=None):
        self.db, self.api, self.info = db, api, info
        self.scope = info["scope"]
        self.size, self.period = info["size"], info["period"]
        self.ids = info["indices"]
        self.unavailable_duties = 0
        self.header_cache = {}
        self.target = None
        self.committees = {}
        db.execute("CREATE TABLE IF NOT EXISTS cursors (scope TEXT PRIMARY KEY, state TEXT)")
        db.execute("CREATE TABLE IF NOT EXISTS events (scope TEXT, kind TEXT, slot INTEGER, n INTEGER,"
                   " PRIMARY KEY(scope,kind,slot))")
        row = db.execute("SELECT state FROM cursors WHERE scope=?", (self.scope,)).fetchone()
        self.state = json.loads(row[0]) if row else {}

        self.public = public
        self.local_gaps = set()
        if public:
            public.expected = (info["root"], info["genesis"])
            # Release waits inherited from the old shared timeout only.
            for lane in ("sync", "vote"):
                key = "retry_" + lane
                if self.state.get(key, {}).get("reason", "").startswith("Public history unavailable at "):
                    self.state.pop(key)
                    self.save()
        if bool(public) != self.state.get("public_enabled", False):
            self.state["public_enabled"] = bool(public)
            for lane in ("sync", "vote"):
                self.state.pop("retry_"+lane, None)
            self.save()

    def fallback(self, label, lookup):
        # Avoid repeatedly forcing state reconstruction on a pruned node.
        # Retry local access on the next batch or when public reads pause.
        if label not in self.local_gaps or self.public.retry > time.monotonic():
            try:
                return lookup(self.api)
            except READ_ERRORS:
                if not self.public:
                    raise
                self.local_gaps.add(label)
        result = lookup(self.public)
        self.state.setdefault("sources", {})[label] = True
        return result

    def membership(self, api, epoch, index):
        try:
            row = api(f"v1/beacon/states/{epoch*self.size}/sync_committees")
        except Unavailable:
            later = min(self.info["end"], (index+1)*self.period-1)
            if later <= epoch or api is self.public:
                raise
            row = api(f"v1/beacon/states/{later*self.size}/sync_committees")
        seats = row["validators"]
        if api is self.public and (not isinstance(seats, list) or len(seats) != self.info["seats"]):
            raise Unavailable("Incomplete public committee")
        members = set(map(int, seats))
        if not members or min(members) < 0:
            raise Unavailable("Committee unavailable")
        return len(self.ids & members)

    def stamp(self, slot):
        return self.info["genesis"] + slot*self.info["seconds"]

    def save(self, events=()):
        with self.db:
            self.db.executemany("INSERT OR REPLACE INTO events VALUES(?,?,?,?)",
                                [(self.scope, *e) for e in events])
            self.db.execute("INSERT OR REPLACE INTO cursors VALUES(?,?)",
                            (self.scope, json.dumps(self.state)))

    def cooldowns(self, now):
        """Back off costly old-state retries, without delaying a new period."""
        result = {}
        for lane in ("sync", "vote"):
            retry = self.state.get("retry_" + lane)
            if not retry or retry["until"] <= now:
                continue
            if lane == "sync" and retry["period"] != self.info["end"] // self.period:
                continue
            result[lane] = retry
        return result

    def defer(self, lane, reason, now):
        # Failed state reconstruction may continue inside Beacon even after
        # our HTTP timeout. Persist the delay across batches and app restarts.
        key = "retry_" + lane
        previous = self.state.get(key, {})
        delay = min(6 * 3600, previous.get("delay", 900) * 2) if previous.get("target") == self.target else 1800
        if self.public:
            # Use shorter retries when the public service can fill a local gap.
            group = "committees" if lane == "sync" else "attestations"
            until = max(self.public.retry, self.public.pauses.get(group, (0,))[0])
            if until > time.monotonic():
                previous_delay = previous.get("delay", 30) if previous.get("target") == self.target else 30
                delay = max(int(until-time.monotonic())+1, min(1800, previous_delay*2))
        self.state[key] = dict(until=now+delay, delay=delay, reason=reason,
                               target=self.target, period=self.info["end"] // self.period)
        self.save()

    def advance(self, kind, *, newest=False):
        """Catch up forward first, then work backwards. Track gaps explicitly."""
        first, last = self.info["start"], self.info["end"]
        if kind == "sync":
            first, last = max(first, self.info["fork"])//self.period, last//self.period
        if first > last:
            return False
        lo, hi = self.state.get(kind, [last+1, last])
        index = hi+1 if hi < last else lo-1
        if newest:
            # A gap must not permanently block newly finalized history.
            if hi + 1 >= last:
                return False
            index = last
        if index < first:
            return False
        self.target = index
        if kind == "sync":
            epoch = max(index*self.period, self.info["fork"], self.info["start"])
            # The membership is fixed throughout a period. If the boundary
            # state is unavailable, try a later finalized state in that period.
            count = self.fallback("sync committees", lambda api: self.membership(api, epoch, index))
            events = [("committee", epoch*self.size, count)] if count else []
        else:
            events = self.proposals(index)
        # Keep earlier ranges until the backwards scan closes each gap.
        older = self.state.setdefault(kind+"_older", [])
        if newest:
            older.append([lo, hi])
            lo = hi = index
        lo, hi = min(lo,index), max(hi,index)
        while older and older[-1][1] + 1 >= lo:
            lo = older.pop()[0]
        self.state[kind] = [lo, hi]
        self.save(events)
        return True

    def proposals(self, epoch):
        assigned = None
        # Avoid two unsupported historical duty queries per epoch. Probe
        # periodically in case the client can serve a different date range.
        if self.unavailable_duties >= 3 and self.unavailable_duties < 18:
            self.unavailable_duties += 1
        elif "slot_" + str(epoch) not in self.state:
            try:
                assigned = duties(self.api, epoch, self.size)
            except (Unavailable, TimeoutError):
                # An unavailable duties endpoint does not rule out canonical headers.
                # Header verification retains all normal finality checks.
                pass
            if assigned is not None:
                self.unavailable_duties = 0
            else:
                self.unavailable_duties = min(self.unavailable_duties + 1, 3)
        full_epoch = "slot_" + str(epoch) not in self.state
        # After three slow schedules, measure a single local epoch before
        # choosing the faster method. Never increase the local safety caps.
        probe = (self.public and self.state.get("headers_only") and full_epoch
                 and time.monotonic() >= self.public.next_probe and len(self.public.schedule_times) == 3
                 and sum(self.public.schedule_times)/3 > self.size/16)
        if (assigned is None and self.public and self.public.mode == "accelerated"
                and not probe):
            try:
                started = time.monotonic()
                rows = self.public(f"v1/validator/duties/proposer/{epoch}")
                schedule = {int(r["slot"]): int(r["validator_index"]) for r in rows}
                expected = set(range(max(1, epoch*self.size), (epoch+1)*self.size))
                if len(rows) == len(expected) and schedule.keys() == expected and all(
                        v >= 0 for v in schedule.values()):
                    assigned = schedule
                    self.public.schedule_times.append(time.monotonic()-started)
                    self.state.setdefault("sources", {})["proposal schedules"] = True
            except READ_ERRORS:
                pass  # Keep the incremental local header reader available.
        events = []
        if assigned is None:
            # Older clients may retain finalized blocks but not past assignments.
            # Resume even within a partially scanned epoch after a shutdown.
            key = "slot_" + str(epoch)
            slot = self.state.get(key, max(1, epoch*self.size))
            started = time.monotonic()
            if probe:
                self.public.next_probe = started + 300
            # Commit the cursor with its events every eight headers. A crash
            # repeats at most eight reads and can never skip an unsaved block.
            try:
                for slot in range(slot, (epoch+1)*self.size):
                    proposer = header(self.api, slot, self.header_cache)
                    self.state[key] = slot+1
                    if proposer in self.ids:
                        events.append(("block",slot,1))
                    if (slot+1) % 8 == 0 and slot+1 < (epoch+1)*self.size:
                        self.save(events)
                        events = []
            except Exception:
                if key in self.state:
                    self.save(events)
                raise
            self.state.pop(key, None)
            if probe:
                self.public.prefer_local(time.monotonic()-started)
            self.state["headers_only"] = True
            return events
        # A resumed epoch may now have a schedule. Already checkpointed
        # slots retain their events and do not require a second header read.
        key = "slot_" + str(epoch)
        resume = self.state.get(key, 0)
        for slot, validator in assigned.items():
            if slot < resume or validator not in self.ids:
                continue
            proposer = header(self.api, slot, self.header_cache)
            if proposer is not None and proposer != validator:
                raise Unavailable("Inconsistent proposer data")
            events.append(("miss" if proposer is None else "block", slot, 1))
        if self.state.pop(key, None) is not None:
            self.state["headers_only"] = True
        return events

    def first_vote(self):
        """Walk finalized inclusion blocks forward from activation until a match."""
        if "included" in self.state:
            return False
        start = self.info["start"]*self.size
        slot = self.state.get("next_vote", start+1)
        if slot >= (self.info["end"]+1)*self.size:
            return False
        self.target = slot
        if self.fallback("attestations", lambda api: self.vote_at(api, slot, start)):
            self.state["included"] = slot
        self.state["next_vote"] = slot+1
        self.save()
        return True

    def vote_at(self, api, slot, start):
        try:
            rows = None if api is self.public else api(f"v2/beacon/blocks/{slot}/attestations", missing=True)
        except (Unavailable, TimeoutError):
            rows = None
        if rows is None:
            rows = api(f"v1/beacon/blocks/{slot}/attestations", missing=True)
        if rows is None:
            if header(api, slot) is not None:
                raise Unavailable("Historical attestations unavailable")
            rows = []
        for att in rows:
            duty = int(att["data"]["slot"])
            if duty >= slot:
                raise Unavailable("Invalid attestation slot")
            if duty < start:
                continue
            epoch = duty//self.size
            key = (api is self.public, epoch)
            if key not in self.committees:
                groups = api(f"v1/beacon/states/{epoch*self.size}/committees?epoch={epoch}")
                self.committees[key] = {(int(g["slot"]), int(g["index"])): list(map(int,g["validators"]))
                                          for g in groups}
                if len(self.committees) > 3:
                    self.committees.pop(next(iter(self.committees)))
            if included(att, self.committees[key], self.ids):
                return True
        return False

    def report(self, now):
        result = dict(activation=self.stamp(self.info["start"]*self.size))
        if self.public or self.state.get("sources"):
            mode = self.public.mode if self.public else "off"
            status = self.public.status() if self.public else ""
            if status:
                mode += " | " + status
            result["public_history"] = "Public Beacon " + mode
            if self.state.get("sources"):
                result["public_history"] += " | Used for " + ", ".join(self.state["sources"])
        if "next_vote" in self.state:
            result["vote_through"] = self.stamp(self.state["next_vote"]-1)
        if "included" in self.state:
            result["first_inclusion"] = self.stamp(self.state["included"])
        for kind, unit, labels in (("blocks", self.size, ("block","miss")),
                                  ("sync", self.size*self.period, ("committee",))):
            if kind not in self.state:
                continue
            lo, hi = self.state[kind]
            begin = max(lo*unit, self.info["start"]*self.size)
            if kind == "sync":
                begin = max(begin, self.info["fork"]*self.size)
            end = min((hi+1)*unit, (self.info["end"]+1)*self.size)
            older = self.state.get(kind+"_older", [])
            ranges = [(a*unit, (b+1)*unit) for a,b in older] + [(begin,end)]
            last_epoch = self.info["end"] if kind == "blocks" else self.info["end"] // self.period
            window = dict(start=self.stamp(begin), end=self.stamp(end)-1,
                          complete=hi >= last_epoch and begin == max(self.info["start"], self.info["fork"] if kind == "sync" else 0)*self.size,
                          days=(end-begin)*self.info["seconds"]/DAY)
            # Only the contiguous range ending at the latest finalized epoch
            # can prove a rolling total. Older islands do not bridge a gap.
            # A newer key set can be fully covered before 30 days have elapsed.
            window["covered"] = [
                hi >= last_epoch and (window["complete"] or self.stamp(begin) <= now-days*DAY)
                for days in (30, 365)
            ] + [window["complete"]]
            if older:
                window["gaps"] = len(older)
                window["days"] += sum((b-a)*self.info["seconds"]/DAY for a,b in ranges[:-1])
            for label in labels:
                if label == "miss" and self.state.get("headers_only"):
                    continue
                times = [(self.stamp(slot),n) for slot,n in self.db.execute(
                    "SELECT slot,n FROM events WHERE scope=? AND kind=? AND slot>=? AND slot<?",
                    (self.scope,label,ranges[0][0],end)) if any(a <= slot < b for a,b in ranges)]
                window[label] = [sum(n for t,n in times if t >= now-days*DAY) for days in (30,365)]
                window[label].append(sum(n for t,n in times))
            result[kind] = window
        return result


def progress_label(row):
    """Use the same approximate durations in the terminal and browser."""
    state = row["state"]
    if state == "complete":
        return "Up to date"
    if state == "retry":
        return "Retry scheduled"
    label = "Scanning..." if state == "scanning" else "Between batches"
    if "percent" not in row:
        return label
    label += "  <0.1%" if 0 < row["percent"] < .1 else f"  {min(99.9, row['percent']):.1f}%"
    seconds = row.get("eta")
    if seconds is None:
        return label + "  |  Measuring speed"
    minutes = max(1, round(seconds / 60))
    if minutes >= 1440:
        duration = f"{minutes//1440}d {minutes%1440//60}h"
    elif minutes >= 60:
        duration = f"{minutes//60}h {minutes%60}m"
    else:
        duration = f"{minutes}m"
    return label + "  |  ~" + duration + " left"


class Pace:
    """Time actual completed work across batches, including the polling pauses."""
    def __init__(self):
        self.scope = None
        self.samples = {}

    def progress(self, scan, errors, now, resting=False):
        if scan.scope != self.scope:
            self.scope = scan.scope
            self.samples.clear()
        result = {}
        for kind in ("blocks", "sync"):
            first, last = scan.info["start"], scan.info["end"]
            if kind == "sync":
                first = max(first, scan.info["fork"]) // scan.period
                last //= scan.period
            total = max(0, last - first + 1)
            lo, hi = scan.state.get(kind, (last+1, last))
            done = max(0, min(last, hi) - max(first, lo) + 1)
            done += sum(b-a+1 for a,b in scan.state.get(kind+"_older", []))
            state = ("retry" if kind in errors else "complete" if done == total
                     else "waiting" if resting else "scanning")
            row = result[kind] = dict(state=state, done=done, total=total)
            history = self.samples.setdefault(kind, deque())
            if state in ("retry", "complete"):
                history.clear()
                continue
            # Keep a fifteen-minute rolling rate. A restart, change of keys,
            # or inaccessible history needs fresh measurements before an ETA.
            while history and now - history[0][0] > 900:
                history.popleft()
            history.append((now, done))
            elapsed = now - history[0][0]
            gained = done - history[0][1]
            if elapsed >= 60 and gained >= 3:
                row["eta"] = round((total-done) * elapsed / gained)
        # The first matching inclusion may occur in any future checked block.
        # There is no known amount of work remaining for this search.
        result["vote"] = dict(state="retry" if "vote" in errors else
                              "complete" if "included" in scan.state else
                              "waiting" if resting else "scanning")
        for row in result.values():
            if row.get("total"):
                row["percent"] = 100 * row["done"] / row["total"]
            row["label"] = progress_label(row)
        return result


def batch(path, url, stop, pace, public=None):
    """All network work is off the request path. Pause each unavailable lane independently."""
    global latest
    api = Local(url, stop)
    info = identify(api)
    if latest.get("status"):
        latest = {"status": f"Opening history through finalized epoch {info['end']}…"}
    with closing(sqlite3.connect(path, timeout=3)) as db:
        scan = Scan(db, api, info, public)
        deferred = scan.cooldowns(int(time.time()))
        errors = {lane: retry["reason"] for lane, retry in deferred.items()}
        def publish(resting=False, pause=60):
            global latest
            latest = dict(scan.report(time.time()), errors=errors.copy(),
                          deferred={lane: retry["until"] for lane, retry in scan.cooldowns(int(time.time())).items()},
                          checked=int(time.time()), retry_at=int(time.time())+pause if resting else None,
                          reader=(f"{api.header_count:,} header reads this batch · "
                                  f"limit {api.headers.rate}/s" if api.header_count else None),
                          progress=pace.progress(scan, errors, time.monotonic(), resting))

        publish()
        deadline = time.monotonic() + 240
        for iteration in range(240):
            progress = False
            for lane in ("blocks", "sync", "vote"):
                if stop.is_set():
                    return
                if lane in errors:
                    continue
                try:
                    progress |= scan.first_vote() if lane == "vote" else scan.advance(lane)
                    if scan.state.pop("retry_" + lane, None):
                        scan.save()
                except (Unavailable, ValueError, TypeError, KeyError, OSError, http.client.HTTPException) as exc:
                    # Only controlled error messages may reach the UI. Never
                    # include request URLs, validator keys or raw API payloads.
                    unit = {"blocks": "epoch", "sync": "period", "vote": "slot"}[lane]
                    reason = (str(exc) if isinstance(exc, Unavailable) else
                              "Beacon request timed out" if isinstance(exc, TimeoutError) else
                              "Beacon connection failed" if isinstance(exc, OSError) else
                              "Incomplete Beacon response")
                    errors[lane] = f"{reason} at {unit} {scan.target}"
                    if lane in ("sync", "vote"):
                        scan.defer(lane, errors[lane], int(time.time()))
                    if lane != "vote" and not isinstance(exc, TimeoutError):
                        try:
                            if scan.advance(lane, newest=True):
                                del errors[lane]
                                if scan.state.pop("retry_" + lane, None):
                                    scan.save()
                                progress = True
                        except (Unavailable, ValueError, TypeError, KeyError, OSError, http.client.HTTPException):
                            pass
            done = not progress or time.monotonic() >= deadline or iteration == 239
            # Short breaks for productive scans, normal polling for idle or
            # blocked scans. Heavy historical state calls remain serial.
            pause = 10 if progress and api.headers.rate > 1 else 60
            publish(resting=done, pause=pause)
            if done:
                return pause


async def monitor(settings):
    import threading
    global latest
    if not settings.container_validator or "," in settings.container_validator:
        latest = {"status": "Requires one validator metrics endpoint"}
        return
    path = os.environ["HISTORY_PATH"] + ".beacon"
    stop = threading.Event()
    pace = Pace()
    mode = os.getenv("PUBLIC_BEACON_HISTORY")
    public = Public(stop, mode) if mode in ("fallback", "accelerated") else None
    latest = {"status": "Connecting to local Beacon node…"}
    try:
        while True:
            delay = 60
            try:
                delay = await asyncio.to_thread(batch, path, settings.beacon_api, stop, pace, public)
            except Unavailable as exc:
                latest = {"status": f"{exc} · retry in 60 seconds"}
            except Exception:
                # Keep endpoint URLs and validator identifiers out of errors.
                latest = {"status": "Local Beacon history unavailable · will retry"}
            await asyncio.sleep(delay or 60)
    finally:
        stop.set()
