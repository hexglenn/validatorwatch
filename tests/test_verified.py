import sqlite3
import pytest

from app.collectors import verified as v
from app.main import redacted


def info():
    return dict(scope="chain-a", indices={7}, start=2, end=3, genesis=1000,
                seconds=10, size=2, period=2, fork=0)


def block(slot, proposer=7, parent="before"):
    return dict(canonical=True, header=dict(message=dict(slot=str(slot),
                proposer_index=str(proposer), parent_root=parent)))


def test_resume_finalized_windows_and_deduplicate(tmp_path):
    calls = []
    def api(path, **opts):
        calls.append(path)
        if "proposer" in path:
            e = int(path.split("/")[-1])
            return [dict(slot=2*e, validator_index=7), dict(slot=2*e+1, validator_index=55)]
        if "sync_committees" in path:
            return {"validators":["7","7","8"]}
        if path.endswith("/4"):
            return None
        if path.endswith("/5"):
            return block(5,55)
        if path.endswith("/before"):
            return block(3,55)
        return block(int(path.split("/")[-1]))
    db = sqlite3.connect(tmp_path/"history")
    scan = v.Scan(db,api,info())
    assert scan.advance("blocks") and scan.advance("sync")
    assert not scan.report(1100)["blocks"]["complete"]
    db.close()
    db = sqlite3.connect(tmp_path/"history")
    scan = v.Scan(db,api,info())
    assert scan.advance("blocks")
    assert not scan.advance("blocks") and not scan.advance("sync")
    report = scan.report(1100)
    assert report["blocks"]["block"] == [1,1,1]
    assert report["blocks"]["miss"] == [1,1,1]
    assert report["sync"]["committee"] == [1,1,1]
    assert report["blocks"]["start"] == report["activation"] == 1040
    assert report["blocks"]["complete"]
    assert scan.report(1100+31*v.DAY)["blocks"]["block"] == [0,1,1]
    assert calls.count("v2/validator/duties/proposer/3") == 1
    scan.info["end"] += 1
    assert scan.advance("blocks")
    assert scan.report(1100)["blocks"]["block"] == [2,2,2]
    assert "blocks" not in v.Scan(db,api,dict(info(),scope="other")).report(1100)


def test_inclusion_and_private_dates():
    def api(path, **opts):
        if "committees" in path:
            return [dict(slot=4,index=0,validators=[8,7])]
        return [dict(data=dict(slot="4",index="0"),aggregation_bits="0x06")]
    scan = v.Scan(sqlite3.connect(":memory:"),api,info())
    assert scan.first_vote() and not scan.first_vote()
    result = scan.report(1100)
    assert result["first_inclusion"] == 1050
    data = dict(host={}, chain={}, network={}, containers=dict(containers=[], verified=result))
    assert redacted(data)["containers"]["verified"] == {}
    assert result["first_inclusion"] == 1050


def test_electra_offsets_and_bad_bits():
    committees = {(55,1):[1,2], (55,3):[7]}
    att = dict(data=dict(slot=55), committee_bits="0x0a", aggregation_bits="0x0c")
    assert v.included(att, committees, {7})
    assert not v.included(att, committees, {2})
    with pytest.raises(v.Unavailable):
        v.included(dict(att,aggregation_bits="0x03"), committees, {7})


def test_pruned_headers_are_not_misses():
    scan = v.Scan(sqlite3.connect(":memory:"),lambda *a, **k:None,info())
    with pytest.raises(v.Unavailable):
        scan.advance("blocks")
    assert "blocks" not in scan.report(1100)
    scan.api = lambda path, **opts: None if "duties" in path else block(int(path.split("/")[-1]))
    scan.advance("blocks")
    assert "miss" not in scan.report(1100)["blocks"]


def test_loopback_only():
    with pytest.raises(v.Unavailable):
        v.Local("http://example.com:3500")


def test_identify_uses_local_roster_and_finalized_boundary(monkeypatch):
    keys = ["0x" + c*96 for c in "ab"]
    def metrics(key_sink):
        return v.prysm.status_counts("".join(
            'validator_statuses{pubkey="' + key + '"} 3\n' for key in keys), key_sink=key_sink)
    monkeypatch.setattr(v.prysm, "local_statuses", metrics)
    responses = {
        "v1/node/syncing": {"is_syncing":False},
        "v1/config/spec": dict(SECONDS_PER_SLOT="10", SLOTS_PER_EPOCH="32",
                               EPOCHS_PER_SYNC_COMMITTEE_PERIOD="256", ALTAIR_FORK_EPOCH="0"),
        "v1/beacon/genesis": dict(genesis_time="1000", genesis_validators_root="network"),
        "v1/beacon/states/head/finality_checkpoints": {"finalized":{"epoch":"25"}},
        "v1/beacon/states/head/validators?id=" + "&id=".join(keys): [
            dict(index=str(i),validator=dict(pubkey=k,activation_epoch=str(i+3)))
            for i,k in enumerate(keys)]}
    config = v.identify(responses.__getitem__)
    assert config["start"] == 3 and config["end"] == 24 and config["indices"] == {0,1}
    assert all(key not in str(config) for key in keys)
    list(responses.values())[-1].pop()
    with pytest.raises(v.Unavailable):
        v.identify(responses.__getitem__)


def test_progress_measures_elapsed_speed_and_resets():
    scan = v.Scan(sqlite3.connect(":memory:"), None, dict(info(), end=101))
    pace = v.Pace()
    scan.state["blocks"] = [92, 101]
    result = pace.progress(scan, {}, 0)
    assert result["blocks"]["percent"] == 10 and "eta" not in result["blocks"]
    assert "eta" not in result["vote"]
    scan.state["blocks"] = [82, 101]
    result = pace.progress(scan, {}, 120, resting=True)
    assert result["blocks"]["eta"] == 960 and "16m" in result["blocks"]["label"]
    assert "Between batches" in result["blocks"]["label"]
    private = redacted(dict(host={},chain={},network={},containers=dict(containers=[],verified=dict(progress=result))))
    hidden = private["containers"]["verified"]["progress"]["blocks"]
    assert hidden["percent"] == 20 and "total" not in hidden and "done" not in hidden
    assert "eta" not in pace.progress(scan, {"blocks":"unavailable"}, 121)["blocks"]
    assert "eta" not in pace.progress(scan, {}, 150)["blocks"]
    scan.state.update(blocks=[2,101], sync=[1,50], included=6)
    assert all(row["state"] == "complete" for row in pace.progress(scan, {}, 180).values())


def test_unfinalized_metadata_never_counts_as_historical_evidence(monkeypatch):
    from types import SimpleNamespace

    body = dict(finalized=False, execution_optimistic=False, data=["metadata"])
    response = SimpleNamespace(status=200, read=lambda limit: v.json.dumps(body).encode())
    conn = SimpleNamespace(request=lambda *a, **kw: None, getresponse=lambda: response, close=lambda: None)
    monkeypatch.setattr(v.http.client, "HTTPConnection", lambda *a, **kw: conn)
    def get(path):
        return v.Local("http://127.0.0.1:3500")(path)
    assert get("v1/beacon/states/head/validators?id=1") == ["metadata"]
    with pytest.raises(v.Unavailable, match="not yet finalized"):
        get("v1/beacon/headers/100")
    with pytest.raises(v.Unavailable, match="not yet finalized"):
        get("v1/beacon/states/100/sync_committees")
    body["execution_optimistic"] = True
    with pytest.raises(v.Unavailable, match="optimistic"):
        get("v1/beacon/states/head/validators?id=1")


def test_resume_across_history_gap_and_merge():
    db = sqlite3.connect(":memory:")
    blocked = {4}
    def api(path, **opts):
        if "proposer" in path:
            raise v.Unavailable("Beacon HTTP 500")
        slot = int(path.split("/")[-1])
        if slot//2 in blocked:
            raise v.Unavailable("Beacon HTTP 503")
        return block(slot)
    scan = v.Scan(db, api, info())
    assert scan.advance("blocks")
    scan.info["end"] = 6
    with pytest.raises(v.Unavailable):
        scan.advance("blocks")
    assert scan.advance("blocks", newest=True)
    scan = v.Scan(db, api, scan.info)
    assert scan.advance("blocks")
    window = scan.report(1200)["blocks"]
    assert window["gaps"] == 1 and not window["complete"]
    assert window["block"][2] == 6 and "miss" not in window
    blocked.clear()
    assert scan.advance("blocks") and scan.advance("blocks")
    window = scan.report(1200)["blocks"]
    assert "gaps" not in window and window["complete"]
    assert window["block"][2] == 10


def test_sync_uses_alternate_finalized_state():
    def api(path):
        if "/4/" in path:
            raise v.Unavailable("Beacon HTTP 404")
        assert "/6/" in path
        return dict(validators=["7"])
    scan = v.Scan(sqlite3.connect(":memory:"), api, info())
    assert scan.advance("sync")
    assert scan.report(1100)["sync"]["committee"][2] == 1


def test_header_rate_ramp_and_pressure(monkeypatch):
    throttle = v.HeaderPace()
    samples = iter([(100, 60, 0, .5), (200, 120, 0, .5), (300, 180, 0, .5),
                    (400, 240, 0, .5), (500, 255, 0, .5), (600, 320, 6, .5),
                    (700, 390, 6, .1), (800, 460, 6, .5)])
    monkeypatch.setattr(throttle, "sample", lambda: next(samples))
    assert [throttle.interval(t) for t in range(0, 16, 2)] == [1, .5, .25, .125, 1, 1, 1, .5]
    throttle.backoff(15)
    assert throttle.interval(44) == 1
    monkeypatch.setattr(throttle, "sample", lambda: (_ for _ in ()).throw(OSError()))
    assert throttle.interval(46) == 1


def test_header_checkpoints_resume_and_probe():
    db = sqlite3.connect(":memory:")
    calls = []
    def api(path, **opts):
        calls.append(path)
        if "proposer" in path:
            return None
        slot = int(path.split("/")[-1])
        if slot == 650 and calls.count(path) == 1:
            raise TimeoutError()
        return block(slot)
    config = dict(info(), size=32, end=20)
    scan = v.Scan(db, api, config)
    with pytest.raises(TimeoutError):
        scan.advance("blocks")
    scan = v.Scan(db, api, config)
    assert scan.state["slot_20"] == 650
    for _ in range(19):
        assert scan.advance("blocks")
    assert calls.count("v1/beacon/headers/640") == 1
    assert scan.report(10000)["blocks"]["block"][2] == 19*32
    assert sum("proposer" in path for path in calls) == 8


def test_expensive_retry_survives_restarts_but_allows_new_committee_period():
    db = sqlite3.connect(":memory:")
    scan = v.Scan(db, None, info())
    scan.target = 1
    scan.defer("sync", "Timeout", 100)
    scan = v.Scan(db, None, info())
    assert scan.cooldowns(101)["sync"]["until"] == 1900
    assert not scan.cooldowns(1900)
    scan.target = 1
    scan.defer("sync", "Timeout", 1900)
    assert scan.cooldowns(1901)["sync"]["until"] == 5500
    scan.info["end"] += scan.period
    assert not scan.cooldowns(1901)


def test_public_history_fills_gaps_and_resumes():
    from threading import Event
    db = sqlite3.connect(":memory:")
    chain = dict(info(), root="chain", seats=2)
    def local(path, **kwargs):
        raise v.Unavailable("pruned")
    old = v.Scan(db, local, chain)
    old.defer("sync", "pruned", 1)
    public = v.Public(Event(), "fallback")
    calls = []
    def read(path, missing=False):
        calls.append(path)
        return {
            "v1/beacon/genesis": dict(genesis_validators_root="chain", genesis_time="1000"),
            "v1/beacon/states/4/sync_committees": dict(validators=["7","8"]),
            "v1/beacon/blocks/5/attestations": [dict(data=dict(slot="4", index="0"), aggregation_bits="0x05")],
            "v1/beacon/states/4/committees?epoch=2": [dict(slot="4", index="0", validators=["7","8"])],
        }[path]
    public.read = read
    scan = v.Scan(db, local, chain, public)
    assert not scan.cooldowns(2)
    assert scan.advance("sync") and scan.first_vote()
    assert scan.report(1100)["sync"]["committee"][-1] == 1
    assert scan.report(1100)["first_inclusion"] == 1050
    again = v.Scan(db, local, chain)
    assert not again.advance("sync") and not again.first_vote()
    assert "off | Used for" in again.report(1100)["public_history"]
    assert len(calls) == 4


def test_public_schedule_filters_candidates_but_checks_local_headers():
    from threading import Event
    calls = []
    def local(path, **kwargs):
        if "proposer" in path:
            return None
        calls.append(path)
        return block(int(path.split("/")[-1]))
    public = v.Public(Event(), "accelerated")
    public.network = ("chain", 1000)
    public.read = lambda path, missing: [dict(slot=6, validator_index=7), dict(slot=7, validator_index=9)]
    scan = v.Scan(sqlite3.connect(":memory:"), local, dict(info(), root="chain"), public)
    assert scan.proposals(3) == [("block", 6, 1)]
    assert calls == ["v1/beacon/headers/6"]
    for rows in ([], [dict(slot=6,validator_index=9)]*2):
        public.read = lambda path, missing: rows
        assert len(scan.proposals(3)) == 2
    public.retry = float("inf")
    assert len(scan.proposals(3)) == 2


def test_public_path_allowlist_and_wrong_chain():
    from threading import Event
    public = v.Public(Event(), "fallback")
    public.expected = ("chain", 1000)
    calls = []
    def read(path):
        calls.append(path)
        return dict(genesis_validators_root="wrong", genesis_time=1000)
    public.read = read
    for path in ("v1/beacon/states/head/validators?id=7", "v1/beacon/headers/1?id=7",
                 "v1/beacon/states/4/sync_committees"):
        with pytest.raises(v.Unavailable):
            public(path)
    assert calls == ["v1/beacon/genesis"]
    assert public.retry > 0


def test_public_proposal_timeout_isolated_and_retried(monkeypatch):
    from threading import Event
    clock = [100]
    monkeypatch.setattr(v.time, "monotonic", lambda: clock[0])
    public = v.Public(Event(), "accelerated")
    public.network = public.expected = ("chain", 1000)
    def read(path, missing=False):
        if "proposer" in path:
            raise TimeoutError("private details")
        return {"validators": ["7", "8"]}
    public.read = read
    with pytest.raises(v.Unavailable, match="timed out"):
        public("v1/validator/duties/proposer/3")
    assert "proposals" in public.status() and "private" not in public.status()
    assert public("v1/beacon/states/4/sync_committees")["validators"] == ["7", "8"]
    clock[0] += 61
    assert not public.status()


def test_public_throttle_is_shared(monkeypatch):
    from threading import Event
    from types import SimpleNamespace
    monkeypatch.setattr(v.time, "monotonic", lambda: 100)
    monkeypatch.setattr(v.time, "time", lambda: 0)
    public = v.Public(Event(), "accelerated")
    public.expected = ("chain", 1000)
    for value, delay in [("720", 720), ("Thu, 01 Jan 1970 00:02:00 GMT", 120), (None, 300)]:
        public.throttle(SimpleNamespace(status=429, getheader=lambda name: value))
        assert public.retry == 100+delay
        with pytest.raises(v.Unavailable, match="HTTP 429"):
            public("v1/beacon/states/4/sync_committees")


def test_slow_schedules_use_faster_headers_without_pausing_committees():
    from threading import Event
    public = v.Public(Event(), "accelerated")
    public.schedule_times.extend([12, 11, 10])
    def local(path, **opts):
        return None if "proposer" in path else block(int(path.split("/")[-1]))
    scan = v.Scan(sqlite3.connect(":memory:"), local, dict(info(), root="chain"), public)
    scan.state["headers_only"] = True
    assert len(scan.proposals(3)) == 2
    assert "local headers faster" in public.status()
    assert set(public.pauses) == {"proposals"} and public.retry == 0
    public.pauses["committees"] = (v.time.monotonic()+60, "request timed out")
    scan.defer("sync", "request timed out", 100)
    assert 160 <= scan.cooldowns(101)["sync"]["until"] <= 161


def test_rolling_coverage_uses_only_contiguous_finalized_history():
    import watch
    # One day per synthetic epoch. The gap separates the last month from
    # older history. Summing the lengths of the ranges would hide that gap.
    chain = dict(info(), start=0, end=399, size=1, seconds=v.DAY)
    scan = v.Scan(sqlite3.connect(":memory:"), None, chain)
    now = chain["genesis"] + 400*v.DAY
    scan.state.update(blocks=[370,399], blocks_older=[[0,365]], sync=[0,199])
    report = scan.report(now)
    assert report["blocks"]["covered"] == [True, False, False]
    assert report["sync"]["covered"] == [True, True, True]
    assert watch.chain_count(report["blocks"], "block", 0) == "0"
    assert watch.chain_count(report["blocks"], "block", 1) == "Updating"
    assert watch.chain_count(None, "committee", 0) == "-"
    scan.state["blocks"] = [371,399]
    scan.save([("block", 399, 1)])
    assert watch.chain_count(scan.report(now)["blocks"], "block", 0) == "1 so far"
    scan.state["blocks"] = [366,398]
    assert not any(scan.report(now)["blocks"]["covered"])
    scan.state = {"blocks": [35,399]}
    assert scan.report(now)["blocks"]["covered"] == [True, True, False]
    scan.info["start"] = 395
    scan.state = {"blocks": [395,399]}
    assert all(scan.report(now)["blocks"]["covered"])


def test_resume_pulsechain_epoch_322811_after_five_skipped_slots():
    calls = []
    def api(path, **opts):
        calls.append(path)
        value = path.split("/")[-1]
        if value == "before":
            return dict(block(10329961), root="before")
        slot = int(value)
        if 10329962 <= slot <= 10329966:
            return None
        return block(slot)
    db = sqlite3.connect(":memory:")
    config = dict(info(), size=32, end=322811)
    scan = v.Scan(db, api, config)
    scan.state["slot_322811"] = 10329962
    scan.save([("block", 10329961, 1)])
    scan = v.Scan(db, api, config)
    assert scan.advance("blocks")
    assert "slot_322811" not in scan.state
    assert len(calls) == 23  # 22 remaining slots and one parent proof
    assert scan.report(0)["blocks"]["block"][2] == 18
    assert "miss" not in scan.report(0)["blocks"]


def test_cannot_bridge_missing_headers_with_wrong_parent():
    def api(path, **opts):
        if path.endswith("/before"):
            return dict(block(5), root="wrong")
        return block(11) if path.endswith("/11") else None
    cache = {}
    with pytest.raises(v.Unavailable):
        v.header(api, 6, cache)
    assert not cache


def test_public_schedule_can_finish_partial_epoch():
    from threading import Event
    public = v.Public(Event(), "accelerated")
    public.network = ("chain", 1000)
    public.read = lambda path, missing: [dict(slot=n, validator_index=7) for n in (6, 7)]
    def local(path, **opts):
        assert path == "v1/beacon/headers/7"
        return block(7)
    scan = v.Scan(sqlite3.connect(":memory:"), local, dict(info(), root="chain"), public)
    scan.state["slot_3"] = 7
    scan.save([("block", 6, 1)])
    assert scan.advance("blocks")
    assert "slot_3" not in scan.state
    assert scan.report(1100)["blocks"]["block"] == [2, 2, 2]


def test_fast_headers_require_sustained_capacity_and_stop_under_load(monkeypatch):
    pace = v.HeaderPace()
    samples = iter([(i*100, i*70, 0, .5) for i in range(1,7)] + [(700, 425, 5, .5)])
    monkeypatch.setattr(pace, "sample", lambda: next(samples))
    for t in (0, 2, 4, 6):
        pace.interval(t)
    for _ in range(63):
        pace.measured(.005, 7)
    assert pace.interval(8) == 1/8
    pace.measured(.005, 9)
    assert pace.interval(10) == 1/16
    pace.measured(.025, 11)
    assert pace.rate == 8
    assert pace.interval(12) == 1
    pace.measured(.085, 13)
    assert pace.interval(42) == 1
