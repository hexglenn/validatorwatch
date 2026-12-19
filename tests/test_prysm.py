from app.collectors.prysm import parse, fleet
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
    assert data["balance"] == 32003211 and data["daily"] == 3200
    assert data["apr"] == 3.65 and round(data["apy"], 2) == 3.72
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
    assert data["votes"] == {"Inclusion": 76, "Head": 97, "Source": 100, "Target": 100}
    assert data["apy"] < 0 and data["apr"] < 0
    assert "daily" not in data
