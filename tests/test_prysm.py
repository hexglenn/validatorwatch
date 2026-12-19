from app.collectors.prysm import parse, fleet, status_counts
from app.collectors.host import maintenance
from app.health import build_summary

SUMMARY = ('msg="Vote summary since launch" attestationsInclusionPct="98%" '
           'correctlyVotedSourcePct="90%" correctlyVotedTargetPct="95%" '
           'correctlyVotedHeadPct="87%" numberOfEpochs=270 pctChangeCombinedBalance="0.01000%"')


def test_counts_and_thresholds(monkeypatch):
    reading = parse(['msg="Schedule for epoch 355804" attesterCount=1234 prefix=client proposerCount=0',
                     'msg="Duties" attesterCount=3', SUMMARY,
                     'msg="Previous epoch aggregated voting summary" correctlyVotedHeadPct="100%"'])
    assert reading["count"] == 1234 and "apy" not in reading
    cards = [dict(role="validator", running=True, title="Validator", prysm=reading)]
    monkeypatch.delenv("EXPECTED_VALIDATORS", raising=False)
    assert fleet(cards)["expected"] is None
    monkeypatch.setenv("EXPECTED_VALIDATORS", "2555")
    summary = build_summary({"maintenance": {"reboot": True}}, {"fleet": fleet(cards)}, {}, {})
    assert len(summary["alerts"]) == 5 and summary["level"] == "warn"
    assert "1234 of 2555" in str(summary["alerts"])
    assert "90%" in str(summary["alerts"]) and "87%" in str(summary["alerts"])


def test_balances_and_missing_data():
    lines = ["Schedule for epoch 50 attesterCount=1",
             "Previous epoch voting summary epoch=49 pubkey=abc startBalance=32000000 oldBalance=32003200 newBalance=32003211",
             "Previous epoch aggregated voting summary epoch=49", SUMMARY]
    data = parse(lines)
    assert data["balance"] == 32003211 and data["daily"] == 2970
    assert "apr" not in data and round(data["apy"], 2) == 3.45
    assert "balance" not in parse(lines[:1] + lines[2:])
    assert "balance" not in parse(lines[:2] + lines[1:])
    assert "apy" not in parse([lines[0], SUMMARY.replace("270", "0")])
    assert parse(["attesterCount=7"])["count"] is None


def test_ubuntu_cache(tmp_path):
    assert maintenance(tmp_path)["updates"] is None
    path = tmp_path / "var/lib/update-notifier/updates-available"
    path.parent.mkdir(parents=True)
    path.write_text("12 updates can be applied immediately.\n3 of these updates are security updates.")
    (tmp_path / "run").mkdir()
    (tmp_path / "run/reboot-required").touch()
    assert maintenance(tmp_path) == {"updates": 12, "reboot": True, "age_hours": 0}


def test_launch_summary_takes_priority_over_perfect_last_epoch():
    data = parse([
        'msg="Schedule for epoch 38" attesterCount=1',
        'msg="Previous epoch aggregated voting summary" attestationInclusionPct="100%" epoch=37',
        'msg="Vote summary since launch" attestationsInclusionPct="76%" correctlyVotedHeadPct="97%" '
        'correctlyVotedSourcePct="100%" correctlyVotedTargetPct="100%" numberOfEpochs=16 '
        'pctChangeCombinedBalance="-0.00203%" prefix=client',
    ])
    assert data["last_inclusion"] == 100
    assert data["votes"] == {"Inclusion": 76, "Head": 97, "Source": 100, "Target": 100}
    assert "apr" not in data and "apy" not in data
    assert "daily" not in data


def test_withdrawal_does_not_turn_earnings_into_losses():
    history = {}
    def epoch(n, old, new):
        return parse([f"Schedule for epoch {n+1} attesterCount=1",
                      f"Previous epoch voting summary epoch={n} pubkey=abc startBalance=32002000 oldBalance={old} newBalance={new}",
                      f"Previous epoch aggregated voting summary epoch={n}", SUMMARY], history)
    epoch(48, 32002000, 32002010)
    data = epoch(49, 32000000, 32000012)
    assert data["balance_change"] == -1988 and data["rewards"] == 22
    assert data["daily"] == 2970 and data["apy"] > 0
    assert epoch(49, 32000000, 32000012)["sample_epochs"] == 2
    loss = epoch(51, 32000012, 32000001)
    assert loss["sample_epochs"] == 1 and loss["apy"] < 0 and loss["daily"] < 0


def test_metrics_count_pending_and_ignore_duplicates(monkeypatch):
    monkeypatch.delenv("EXPECTED_VALIDATORS", raising=False)
    text = "\n".join('validator_statuses{pubkey="0x' + f'{i:096x}' + '"} ' + str(status)
                     for i, status in enumerate([3] * 25 + [2, 2, 1]))
    accounts = status_counts(text)
    assert accounts["assigned"] == 25 and accounts["pending"] == 2 and accounts["deposited"] == 1
    assert not status_counts(text + "\n" + text)
    card = dict(role="validator", running=True, title="Validator", prysm=dict(count=25, accounts=accounts))
    result = fleet([card])
    assert result["expected"] == 28 and result["alerts"]
    assert "pubkey" not in str(result)
    monkeypatch.setenv("EXPECTED_VALIDATORS", "30")
    assert fleet([card])["expected"] == 30


def test_live_shape_after_payout():
    # Two consecutive transitions with negative launch changes and positive votes.
    readings = ["Schedule for epoch 102 attesterCount=1"]
    for i, old, new in [(99, "32000500", "32000526"), (100, "32000526", "32000553")]:
        readings += [f"Previous epoch voting summary epoch={i} pubkey=v startBalance=32001000 oldBalance={old} newBalance={new}",
                     f"Previous epoch aggregated voting summary epoch={i} attestationInclusionPct=100%",
                     'Vote summary since launch attestationsInclusionPct="90%" numberOfEpochs=39 pctChangeCombinedBalance="-0.00168%"']
    data = parse(readings)
    assert data["rewards"] == 53 and data["balance_change"] == -447
    assert data["daily"] > 0 and data["apy"] > 0
    assert data["votes"]["Inclusion"] == 90 and data["last_inclusion"] == 100


def test_detect_host_distribution_and_notice(tmp_path):
    from app.collectors.host import distribution
    assert distribution(tmp_path) == {}
    host = {"maintenance": {"reboot": True}}
    assert build_summary(host, {}, {}, {})["reboot_notice"] == "Host recommends a reboot"
    fallback = tmp_path / "usr/lib/os-release"
    fallback.parent.mkdir(parents=True)
    fallback.write_text('NAME="Debian GNU/Linux"\nPRETTY_NAME="Debian GNU/Linux 12 (bookworm)"\n')
    host["os"] = distribution(tmp_path)
    assert host["os"]["pretty"] == "Debian GNU/Linux 12 (bookworm)"
    assert build_summary(host, {}, {}, {})["reboot_notice"] == "Debian GNU/Linux recommends a reboot"
    primary = tmp_path / "etc/os-release"
    primary.parent.mkdir()
    primary.write_text('NAME=Ubuntu\nPRETTY_NAME="Ubuntu 24.04 LTS"\n')
    assert distribution(tmp_path)["name"] == "Ubuntu"


def test_submission_uses_docker_utc_and_new_logs_during_cache(monkeypatch):
    from datetime import datetime, timezone
    from app.collectors import containers, prysm
    monkeypatch.setattr(prysm, "_CACHE", {})
    lines = [
        '2025-01-01T00:00:00.000000000Z time="other" msg="Submitted new attestations" slot=123',
        '2025-01-01T00:00:02.000000000Z msg="Submitted new aggregate attestations"',
        '2025-01-01T00:00:03Z msg="Failed to submit attestation"',
    ]
    epoch = 1735689600
    assert prysm.last_submission(lines) == epoch
    assert prysm.last_submission(lines[1:]) is None

    class Validator:
        id = "mock-validator"
        def logs(self, **options):
            assert options["timestamps"]
            return "\n".join(lines).encode()

    client = Validator()
    first = prysm.collect(client, None)
    assert first["last_attestation"] == epoch
    lines.append('2025-01-01T00:00:10Z msg="Submitted new attestation"')
    output, _, _, _, recent = containers._logs(client, 25, True)
    assert recent == epoch + 10 and "2025-01" not in str(output)
    assert prysm.collect(client, None, recent)["last_attestation"] == recent
    assert prysm.collect(client, None)["last_attestation"] == recent
    assert first["last_attestation"] == epoch
    restart = datetime.fromtimestamp(epoch + 12, timezone.utc)
    assert "last_attestation" not in prysm.collect(client, restart, recent)


def test_miss_rules_and_startup():
    from app.collectors.prysm import attestation_health, miss_limits
    assert miss_limits(1) == (3,5,3,2,3)
    assert miss_limits(10) == (24,41,7,3,5)
    assert miss_limits(25) == (60,101,15,4,8)
    assert miss_limits(100) == (238,401,52,10,23)
    def health(n, misses, age=4000, step=320):
        rows = [(100-i, m, n, 5000-i*step) for i,m in enumerate(misses)]
        return attestation_health(rows, 5000, 5000-age, n)
    assert health(1, [1,1,1], 899)["level"] == "ok"
    assert health(1, [1,1,1], 900)["level"] == "warn"
    assert health(1, [1]*5, 1800)["level"] == "crit"
    assert health(1, [1,1], 1801)["level"] == "warn"
    assert health(1, [1,1,1])["level"] == "crit"
    assert health(10, [7])["level"] == "crit"
    assert health(25, [4])["level"] == "warn"
    assert health(25, [2,2,2,2], step=1000)["level"] == "warn"
    assert health(25, [2,2,2,2], step=1300)["level"] == "ok"
    assert health(100, [52])["level"] == "crit"
    assert health(25, [])["level"] == "unknown"
    assert health(1, [0])["level"] == "ok"
    card = dict(title="Validator", running=True, prysm=dict(attestation=health(25, [15])))
    summary = build_summary({}, {"containers":[card]}, {}, {})
    assert summary["level"] == "crit" and "15 misses" in summary["headline"]


def test_launch_bands_and_vote_notices():
    from app.collectors.prysm import vote_level
    for n in (None, 0, 5):
        assert vote_level("Inclusion", 40, n) == "unknown"
    for n, floor, healthy in [(6,75,86),(21,75,86),(22,90,96),(67,96,99),(270,98,99)]:
        assert vote_level("Inclusion", floor - .1, n) == "warn"
        assert vote_level("Inclusion", floor, n) == "notice"
        assert vote_level("Inclusion", healthy, n) == "ok"
    cards = [dict(role="validator", running=True, title="Validator",
                  prysm=dict(epochs=16, count=1, votes={"Inclusion":76, "Source":90}))]
    result = build_summary({}, {"fleet":fleet(cards)}, {}, {})
    assert result["level"] == "notice" and len(result["vote_notices"]) == 2


def test_docker_startup_and_recovery_read_schedules_immediately(monkeypatch):
    from app.collectors import prysm
    monkeypatch.setattr(prysm, "_CACHE", {})
    monkeypatch.setattr(prysm.time, "time", lambda: 1735689605)
    def unavailable():
        raise OSError("metrics unavailable")
    monkeypatch.setattr(prysm, "local_statuses", unavailable)
    class Validator:
        id = "startup"
        response = b"2025-01-01T00:00:00Z Schedule for epoch 10 attesterCount=25"
        def logs(self, **opts):
            if "since" in opts and opts["since"] <= 0:
                raise ValueError("invalid Docker since")
            if self.response is None:
                raise OSError("temporary Docker error")
            return self.response
    client = Validator()
    assert prysm.collect(client, None)["count"] == 25
    client.id = "retry"
    client.response = None
    assert prysm.collect(client, None).get("count") is None
    client.response = b""
    assert prysm.collect(client, None)["count"] is None
    client.response = Validator.response
    assert prysm.collect(client, None)["count"] == 25
