import asyncio
import sqlite3

from app.collectors import activity, prysm, recipients


def test_complete_votes_and_unique_duties():
    lines = ["Schedule for epoch 501 attesterCount=2 proposerCount=1",
             "Previous epoch voting summary epoch=500 pubkey=a correctlyVotedSource=false correctlyVotedTarget=false",
             "Previous epoch voting summary epoch=500 pubkey=b correctlyVotedSource=false correctlyVotedTarget=true",
             "Previous epoch aggregated voting summary epoch=500 attestationInclusionPct=50%",
             "Submitted new block slot=16033", "Failed to propose block slot=16012"]
    assert not prysm.parse(lines[0:2] + lines[3:])["misses"]
    assert not prysm.parse(lines + [lines[1]])["misses"]
    metrics = prysm.parse(lines)
    key = 'pubkey="0x' + 'a'*96 + '"'
    metrics["accounts"] = prysm.status_counts(
        f"validator_statuses{{{key}}} 3\nvalidator_in_sync_committee{{{key}}} 1\n"
        f"validator_next_proposal_slot{{{key}}} 16033")
    assert metrics["accounts"]["proposal_slots"] == [16033]
    card = dict(id="validator", role="validator", prysm=metrics)
    db = sqlite3.connect(":memory:")
    for t in [100, 160]:
        activity.update(db, {}, {"containers": [card]}, t)
    result = card["activity"]
    assert (result["missed"], result["duties"]) == (1, 2)
    assert result["totals"] == dict(chosen=1, submitted=1, failed=1, committee=1)
    assert result["last"]["chosen"]["at"] == 100
    card["prysm"] = {}
    activity.update(db, {}, {"containers": [card]}, 31*activity.DAY)
    assert card["activity"]["totals"] == result["totals"]
    assert card["activity"]["committee_periods"] == 1
    assert not card["activity"]["samples"]


def test_disk_forecast():
    samples = [(h*3600, 48-h) for h in range(25)]
    assert activity.forecast(samples[:-1])["state"] == "learning"
    assert abs(activity.forecast(samples)["days"] - 1) < 0.001
    assert activity.forecast([(h, 100) for h, _ in samples])["state"] == "stable"


def test_shared_wallet_and_local_chain(monkeypatch):
    addr = "0x" + "AB"*20
    flag = "--suggested-fee-recipient"
    cards = [dict(title=role, role=role, _options=recipients.options(dict(Args=args), role))
             for role, args in [("validator", [flag, addr]),
                                ("beacon", [flag+"="+addr.lower(), "--p2p-host-ip=192.0.2.2"])]]
    async def ipc(path, payload, timeout):
        assert len(payload) == 2
        assert payload[1]["params"] == [addr.lower(), "latest"]
        return [dict(id=1, result=hex(16_000_000 * 10**18)), dict(id=0, result=hex(chain_id))]
    monkeypatch.setattr(recipients, "ipc_call", ipc)
    chain_id = 369
    data = {"containers": cards}
    geth = dict(via="ipc", url="/geth.ipc", reachable=True, syncing=False)
    network = dict(wan=dict(ip="192.0.2.2"))
    asyncio.run(recipients.enrich(data, network, dict(geth=geth)))
    assert network["advertisement"]["state"] == "match"
    wallet, = data["wallets"]
    assert wallet["percent"] == 50 and wallet["remaining"] == 16_000_000
    assert all("_options" not in card for card in cards)
    chain_id = 1
    assert not asyncio.run(recipients.balances(geth, [addr.lower()]))
    assert recipients.compare("192.0.2.2", dict(ip="192.0.2.3", stale=True))["state"] == "unknown"


def test_advertised_dns(monkeypatch):
    opts = recipients.options(dict(Args=["--p2p-host-dns=validator.example"]), "beacon")
    monkeypatch.setattr(recipients, "_dns", {})
    monkeypatch.setattr(recipients, "resolve_ipv4", lambda name: ["192.0.2.1", "192.0.2.3"])
    assert asyncio.run(recipients.advertisement(opts, dict(ip="192.0.2.3")))["state"] == "match"
    assert asyncio.run(recipients.advertisement(opts, dict(ip="192.0.2.4")))["state"] == "mismatch"
    monkeypatch.setattr(recipients, "resolve_ipv4", lambda name: [])
    assert asyncio.run(recipients.advertisement(dict(dns="other.example"), {}))["state"] == "unresolved"


def test_projection_waits_for_data_and_separates_recipients():
    db = sqlite3.connect(":memory:")
    wallet = dict(address="0x" + "aa"*20, ready=False)
    for hour in range(25):
        wallet.update(balance=100+hour, remaining=148-hour)
        activity.update(db, {}, dict(wallets=[wallet]), hour*3600)
        if hour == 0:
            activity.update(db, {}, dict(wallets=[wallet]), 3599)
            assert wallet["eta"]["state"] == "learning"
        if hour == 1:
            assert wallet["eta"]["state"] == "estimate"
            assert wallet["eta"]["per_day"] == 24
    assert wallet["eta"]["per_day"] == 24
    assert wallet["eta"]["at"] == 86400 + 124*3600
    wallet.update(balance=80, remaining=192)
    activity.update(db, {}, dict(wallets=[wallet]), 90000)
    assert wallet["eta"]["state"] == "flat"
    wallet.update(address="0x"+"bb"*20)
    activity.update(db, {}, dict(wallets=[wallet]), 90000)
    assert wallet["eta"]["state"] == "learning"
    assert wallet["address"] not in str(db.execute("SELECT * FROM observations").fetchall())


def test_dated_backfill_and_rolling_windows():
    stamp = 1735689600
    lines = ['2025-01-01T00:00:00Z msg="Submitted new attestations" slot=1',
             '2025-01-01T00:00:00Z msg="Submitted new block" slot=2',
             '2025-01-01T00:00:00Z msg="Schedule for epoch 123" proposerCount=1']
    first, events = prysm.retained_events(lines, stamp+100)
    assert first == stamp
    card = dict(id="v", role="validator", prysm=dict(_events=events, _first=first))
    db = sqlite3.connect(":memory:")
    for days in (1, 31, 366):
        activity.update(db, {}, dict(containers=[card]), stamp+days*86400)
        a = card["activity"]
        assert a["month"].get("submitted",0) == int(days <= 30)
        assert a["year"].get("chosen",0) == int(days <= 365)
        assert a["first_submission"] == stamp


def test_proposal_schedule_refreshes_cached_metrics(monkeypatch):
    from datetime import datetime, timezone
    stamp = 1735689600
    monkeypatch.setattr(prysm, "_CACHE", {})
    monkeypatch.setattr(prysm.time, "time", lambda: stamp+1)
    monkeypatch.setattr(prysm, "local_statuses", lambda: {})
    lines = ["2025-01-01T00:00:00Z Schedule for epoch 100 attesterCount=12 proposerCount=0"]
    class Client:
        id = "test"
        def logs(self, **kwargs):
            return "\n".join(lines).encode()
    started = datetime.fromtimestamp(stamp-500, timezone.utc)
    assert not prysm.collect(Client(), started)["schedules"]
    lines.append("2025-01-01T00:00:01Z Schedule for epoch 101 attesterCount=12 proposerCount=1")
    result = prysm.collect(Client(), started, tail=[{"text":lines[-1]}])
    assert result["schedules"] == {101:1}


def test_exit_history_survives_container_replacement(monkeypatch):
    from app.collectors import containers
    monkeypatch.setattr(prysm, "_STOPPED", {})
    class Exited:
        id = "old-id"
        attrs = {"State": {"Status": "exited", "FinishedAt": "2025-01-01T00:00:05Z"}}
        def logs(self, **options):
            return (b"2025-01-01T00:00:00Z Submitted new attestation slot=1\n"
                    b"2025-01-01T00:00:01Z Submitted new block slot=2\n")
    spec = dict(id="validator", role="validator", name="validator")
    card = containers._describe(Exited(), spec, 10)
    assert "prysm" not in card
    db = sqlite3.connect(":memory:")
    for current in (card, card, dict(spec, running=True, prysm={})):
        activity.update(db, {}, dict(containers=[current]), 1735689610)
        assert current["activity"]["month"]["submitted"] == 1
        assert current["activity"]["first_submission"] == 1735689600


def test_background_log_import(tmp_path):
    from app.collectors.backfill import import_container, latest

    class Validator:
        id = "original"
        fail = False

        def logs(self, **options):
            calls.append(options)
            yield b"2025-01-01T00:00:00Z Submitted new block slot=2\n"
            if self.fail:
                raise OSError("interrupted")
            yield b"2025-01-01T00:00:01Z Submitted new attestations slot=1\n"

    container, calls = Validator(), []
    path = tmp_path / "history.db"
    container.fail = True
    try:
        import_container(container, "validator", path)
    except OSError:
        pass
    else:
        raise AssertionError("Expected interrupted stream")
    assert latest["validator"]["state"] != "complete"
    container.fail = False
    import_container(container, "validator", path)
    import_container(container, "validator", path)
    container.id = "replacement"
    import_container(container, "validator", path)
    assert latest["validator"]["state"] == "complete"
    assert "2 lines" in latest["validator"]["detail"]
    assert "2025-01-01 00:00:00 to 2025-01-01 00:00:01 UTC" in latest["validator"]["detail"]
    assert ["since" in call for call in calls] == [False, False, True, False]
    assert all(call["stream"] and not call["follow"] and call["timestamps"] for call in calls)
    db = sqlite3.connect(path)
    try:
        assert db.execute("SELECT count(*) FROM observations WHERE kind='submitted'").fetchone() == (1,)
        assert db.execute("SELECT seen FROM observations WHERE kind='first_submission'").fetchone() == (1735689601,)
    finally:
        db.close()


def test_history_pacing_keeps_all_lines(monkeypatch):
    from types import SimpleNamespace
    from app.collectors import backfill

    delays = []
    # First batch is bandwidth-bound, second is CPU-bound, third waited on Docker.
    wall = iter([0, 0, 1, 1.01, 2, 3, 3])
    cpu = iter([0, 0, 0, .02, .02, .02, .02])
    monkeypatch.setattr(backfill, "time", SimpleNamespace(
        monotonic=wall.__next__, thread_time=cpu.__next__, sleep=delays.append))
    chunk = b"x" * 65535 + b"\n"
    lines = list(backfill.paced_lines([chunk] * 3 + [b"end\n"]))
    assert lines == ["x" * 65535] * 3 + ["end"]
    assert len(delays) == 2
    assert delays[0] == 1 / 32
    assert abs(delays[1] - .19) < .00001


def test_live_scan_and_private_status(monkeypatch):
    from app.collectors import backfill
    from app.main import redacted

    monkeypatch.setattr(backfill, "latest", {})
    line = b"2025-01-01T00:00:00Z private data\n"
    stream = backfill.paced_lines([line] * 257, "validator")
    for _ in range(257):
        next(stream)
    scan = backfill.latest["validator"]
    assert scan["state"] == "scanning" and "256 lines" in scan["detail"]
    assert "2025-01-01 00:00:00 UTC" in scan["detail"]
    assert "private data" not in str(scan)
    data = dict(host={}, chain={}, network={}, containers=dict(containers=[dict(log_scan=scan)]))
    safe = redacted(data)["containers"]["containers"][0]["log_scan"]
    assert "detail" not in safe and safe["state"] == "scanning"
    assert "detail" in scan
    list(stream)
    assert backfill.latest["validator"]["state"] == "saving"


def test_scan_error(monkeypatch):
    import sys
    from types import SimpleNamespace
    from app.collectors import backfill

    monkeypatch.setattr(backfill, "latest", {})
    settings = SimpleNamespace(container_specs=lambda: [dict(role="validator", id="v", name="validator")])
    monkeypatch.setattr(backfill, "get_settings", lambda: settings)
    def unavailable(timeout):
        raise OSError("Docker unavailable")
    monkeypatch.setitem(sys.modules, "docker", SimpleNamespace(from_env=unavailable))
    backfill.startup()
    assert backfill.latest["v"]["state"] == "error"
