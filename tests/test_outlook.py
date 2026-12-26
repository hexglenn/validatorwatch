import pytest

from app.collectors import outlook as o
from app.main import redacted


def test_windows():
    # A 24-hour window can contain either one or two committee boundaries.
    period = 256 * 32 * 10
    assert o.estimate(.01, period, 2, 0, 0)["day"] == "2.0%"
    assert o.estimate(.01, period, 2, period-1, 0)["day"] == "3.9%"
    assert o.estimate(.001, 10, 1, 0, 0)["average"] == "2.8 hours"
    assert o.chance(.001, 7*8640) == pytest.approx(1 - .999**60480)


def test_live_pulse_duties(monkeypatch):
    genesis = 1700000000
    now = genesis + 321*10
    monkeypatch.setattr(o.time, "time", lambda: now)
    def metrics(key_sink):
        key_sink.add("local")
        return {"assigned": 1}
    monkeypatch.setattr(o.prysm, "local_statuses", metrics)
    groups = [dict(slot=i+320, index=0, validators=[i, i+32]) for i in range(32)]
    spec = dict(SECONDS_PER_SLOT="10", SLOTS_PER_EPOCH="32", DEPOSIT_CHAIN_ID="369",
                EPOCHS_PER_SYNC_COMMITTEE_PERIOD="256", SYNC_COMMITTEE_SIZE="4")
    calls = []
    def api(path, **kw):
        calls.append(path)
        if path.endswith("syncing"):
            return dict(is_syncing=False, head_slot=321)
        if path.endswith("spec"):
            return spec
        if path.endswith("genesis"):
            return dict(genesis_time=genesis)
        if path.endswith("validators?id=local"):
            return [dict(index=7, validator=dict(pubkey="local"), status="active_ongoing")]
        if path.endswith("sync_committees?epoch=256"):
            return dict(validators=[5, 7, 2, 1])
        if path.endswith("committees?epoch=11"):
            return [dict(row, slot=row["slot"]+32) for row in groups]
        if path.endswith("committees?epoch=10"):
            return groups
        if "proposer" in path and kw["live"]:
            start = 32*int(path.split("/")[-1])
            return [dict(slot=i, validator_index=7 if i in (320, 322, 355) else 2)
                    for i in range(start, start+32)]
        raise AssertionError(path)
    cache = {}
    data = dict(o.collect(api, cache), checked=now)
    value = o.display(data, {}, now)
    assert value["attest"]["slots"][0] == dict(slot=327, at=genesis+3270, count=1)
    assert o.display(data, {}, genesis+3270)["attest"]["slots"] == [dict(slot=359, at=genesis+3590, count=1)]
    assert value["network"] == "1 of 64 active validators"
    assert value["blocks"]["next"].startswith("Slot 322 ")
    assert value["sync"]["next"].endswith("UTC")
    assert value["sync"]["at"] == genesis + 256*320
    assert value["blocks"]["at"] == genesis + 3220
    assert o.display(data, {}, now+10)["blocks"]["at"] == genesis + 3550
    assert value["sync"]["day"] == "6.1%"
    assert o.display(data, {}, now+10)["blocks"]["next"].startswith("Slot 355 ")
    assert o.display(data, {}, now+151) is None
    o.collect(api, cache)
    assert sum("/committees?" in path for path in calls) == 2
    snapshot = dict(host={}, network={}, chain={}, containers=dict(containers=[dict(outlook=value)]))
    assert "outlook" not in redacted(snapshot)["containers"]["containers"][0]
    groups.pop()
    data = dict(o.collect(api, {}), checked=now)
    assert "day" not in o.display(data, {}, now)["blocks"]
    assert "next" in o.display(data, {}, now)["blocks"]
    spec["DEPOSIT_CHAIN_ID"] = "1"
    assert o.collect(api, {}) is None


def test_duplicate_member():
    with pytest.raises(ValueError):
        o.population([dict(slot=0, index=0, validators=[1,1])], 0, 1)


def test_rollover_and_short_outage_keep_estimates_only():
    now = 11*320 + 1000
    data = dict(epoch=10, size=32, genesis=1000, seconds=10, period=81920, seats=512,
                total=46907, active=25, checked=now-12, proposals=[360], committee=now+99)
    old = o.population_snapshot(data)
    for sample in (data, None, dict(data, epoch=11, total=None)):
        result = o.display(sample, {}, now, old)
        assert result["blocks"]["average"] == "5.2 hours"
        assert result["sync"]["average"] == "4.0 days"
        assert "refreshing" in result["network"]
    assert "next" not in o.display(None, {}, now, old)["blocks"]
    assert "at" not in o.display(None, {}, now, old)["sync"]
    assert "at" not in o.display(data, {}, now+99, old)["sync"]
    assert o.display(None, {}, now+150, old) is None
    assert o.display(None, {"epoch":11,"count":24}, now, old) is None


def test_average_intervals_are_not_countdowns():
    share = 25/47144
    period = 256*32*10
    for now in (0, 70000, 5*period):
        assert o.estimate(share, 10, 1, now, 0)["average"] == "5.2 hours"
        assert o.estimate(share, period, 512, now, 0)["average"] == "4.0 days"
    assert o.estimate(share, period, 512, 0, 0)["day"] == "23.8%"
