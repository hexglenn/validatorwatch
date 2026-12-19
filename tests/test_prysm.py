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
    assert reading["count"] == 1234 and "apr" not in reading
    cards = [dict(role="validator", running=True, title="Validator", prysm=reading)]
    monkeypatch.delenv("EXPECTED_VALIDATORS", raising=False)
    assert fleet(cards)["expected"] is None
    monkeypatch.setenv("EXPECTED_VALIDATORS", "2555")
    summary = build_summary({"maintenance": {"reboot": True}}, {"fleet": fleet(cards)}, {}, {})
    assert len(summary["alerts"]) == 4 and summary["level"] == "warn"
    assert "1234 of 2555" in str(summary["alerts"])
    assert "90%" in str(summary["alerts"]) and "87%" in str(summary["alerts"])


def test_balances_and_missing_data():
    lines = ["Schedule for epoch 50 attesterCount=1",
             "Previous epoch voting summary epoch=49 pubkey=abc startBalance=32000000 oldBalance=32003200 newBalance=32003211",
             "Previous epoch aggregated voting summary epoch=49", SUMMARY]
    data = parse(lines)
    assert data["balance"] == 32003211 and data["daily"] == 2970
    assert round(data["apr"], 2) == 3.39 and round(data["apy"], 2) == 3.45
    assert "balance" not in parse(lines[:1] + lines[2:])
    assert "balance" not in parse(lines[:2] + lines[1:])
    assert "apr" not in parse([lines[0], SUMMARY.replace("270", "0")])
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
    assert data["daily"] == 2970 and data["apr"] > 0 and data["apy"] > 0
    assert epoch(49, 32000000, 32000012)["sample_epochs"] == 2
    loss = epoch(51, 32000012, 32000001)
    assert loss["sample_epochs"] == 1 and loss["apr"] < 0 and loss["daily"] < 0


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
    assert data["daily"] > 0 and data["apr"] > 0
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
