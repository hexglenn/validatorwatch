import json
import time

import pytest
from fastapi.testclient import TestClient

import watch
from app import reboot
from app.main import app
from app.health import build_summary, banner_level
from ops import reboot_host as host


def test_notice_priority():
    result = build_summary({"maintenance": {"reboot": True}}, {}, {}, {})
    assert result["title"] == "Notice"
    assert banner_level(["ok", "notice"]) == "notice"
    assert banner_level(["notice", "warn"]) == "warn"
    assert banner_level(["notice", "crit"]) == "crit"


def test_start_bridge(monkeypatch):
    origin = "http://127.0.0.1:18090"
    headers = {"Origin": origin, "X-ValidatorWatch-Action": "confirm-start-validator"}
    monkeypatch.setattr(reboot, "installed", lambda: True)
    monkeypatch.setattr(reboot, "start_targets", lambda: ["validator", "mevboost"])
    code = "b"*32
    sent = []

    async def send(payload):
        sent.append(payload)
        return b"started"

    monkeypatch.setattr(reboot, "send_code", send)

    def post(role="validator", ip="127.0.0.1", body=code):
        client = TestClient(app, base_url=origin, client=(ip, 4000))
        return client.post("/api/start/" + role, content=body, headers=headers).status_code

    assert post() == 403
    headers["X-ValidatorWatch-Keys"] = "exclusive"
    assert post(ip="192.0.2.2") == 403
    assert post(body="bad") == 403
    assert post("other") == 409
    assert post("geth") == 409
    assert post("mevboost") == 403
    assert not sent
    assert post() == 200
    headers["X-ValidatorWatch-Action"] = "confirm-start-mevboost"
    assert post("mevboost") == 200
    assert sent == [b"start:validator:" + code.encode(), b"start:mev-boost:" + code.encode()]


@pytest.mark.parametrize("name", sorted(host.TARGETS))
def test_start_guard(monkeypatch, tmp_path, name):
    path = tmp_path / "pins"
    monkeypatch.setattr(host, "PINS", path)
    pins = {n: "id-" + n for n in host.TARGETS}
    path.write_text(json.dumps(pins))
    status = {n:"running" for n in pins}
    calls = []
    inventory = ["validatorwatch validatorwatch:local"]

    def inspect(target):
        n = target.removeprefix("id-")
        return dict(Id=pins[n], Name="/"+n, State=dict(Status=status[n]), HostConfig=dict(AutoRemove=False))

    def run(*args, **kwargs):
        if args[1] == "ps":
            return inventory[0]
        calls.append(args)
        status[name] = "running"

    monkeypatch.setattr(host, "inspect", inspect)
    monkeypatch.setattr(host, "run", run)
    assert host.start("arbitrary") == "unsafe"
    assert host.start(name) == "changed"
    status[name] = "exited"
    if name in ("beacon", "validator"):
        status["geth"] = "exited"
        assert host.start(name) == "dependencies"
        status["geth"] = "running"
    if name == "validator":
        inventory.append(inventory[0])
        inventory[0] = "backup prysm/validator"
        assert host.start(name) == "duplicate"
        inventory[0] = inventory.pop()
        monkeypatch.setattr(host, "synced", lambda: False)
        assert host.start(name) == "sync"
        monkeypatch.setattr(host, "synced", lambda: True)
    path.write_text(json.dumps(dict(pins, **{name:"replacement"})))
    with pytest.raises(ValueError):
        host.start(name)
    assert not calls
    path.write_text(json.dumps(pins))
    assert host.start(name) == "started"
    assert calls == [(host.DOCKER, "start", pins[name])]


def test_fresh_nonoptimistic_head(monkeypatch):
    info = dict(head_slot=2, is_syncing=False, is_optimistic=False, sync_distance="0")
    genesis = dict(genesis_time=int(time.time())-20)
    monkeypatch.setattr(host, "beacon_data", lambda path: info if path == "node/syncing" else genesis)
    assert host.synced()
    for field in ("is_syncing", "is_optimistic", "el_offline"):
        info[field] = True
        assert not host.synced()
        info[field] = False
    genesis["genesis_time"] -= 120
    assert not host.synced()


@pytest.mark.parametrize("width,height", [(22, 5), (80, 24), (150, 40)])
def test_ascii_pages(width, height):
    data = dict(summary={"title":"Healthy"}, host={"hostname":"somehost"},
                containers={"containers":[dict(role="validator", title="Validator", status="running",
                                               logs=[dict(text="secret\x1b[2J" + "x"*200)])]})
    for private in (True, False):
        output = watch.pages(data, private, width, height)
        assert "secret" not in str(output)
        assert ("somehost" in str(output)) == (not private)
        for _, lines in output:
            assert len(lines) <= height-3
            assert all(len(line) < width and line.isascii() and line.isprintable() for line, _ in lines)


def test_combined_terminal_layout():
    data = dict(summary={}, containers=dict(containers=[
        dict(role="validator", title="Validator", status="running")]))
    wide = watch.pages(data, True, 130, 22)
    assert len(wide) == 1 and " | " in wide[0][1][0][0]
    tall = watch.pages(data, True, 64, 40)
    assert len(tall) == 1 and ("Validator", "bold") in tall[0][1]
    assert len(watch.pages(data, True, 40, 8)) > 1


def test_large_dashboard_bounds_and_small_screen_fallback():
    data = dict(summary={"level":"warn", "alerts":["Prolonged gap"], "attestation_alerts":{"Prolonged gap":"crit"}},
                containers=dict(fleet=dict(count=1234, expected=1234), containers=[
                    dict(role="validator", title="Validator", status="running",
                         prysm=dict(last_attestation=100, attestation=dict(level="crit"), votes={"Inclusion":99.1}))]))
    assert not watch.board_fits(data, 80, 24)
    assert not watch.board_fits(data, 132, 18)
    for width, height in [(114,34), (132,41), (190,54), (240,70)]:
        assert watch.board_fits(data, width, height)
        cells = watch.dashboard_lines(data, width, height, 244)
        assert all(0 <= y < height and 0 <= x and x+len(text) < width for y,x,text,_ in cells)
        assert any(level == "crit" and y == 1 for y,x,text,level in cells)
        assert any(level == "crit" and "#" in text for y,x,text,level in cells)
        assert any(text == "LAST ATTESTATION  M:SS" for y,x,text,level in cells)
    data["containers"]["containers"] *= 2
    assert not watch.board_fits(data, 190, 54)


def test_down_highlights_only_neutral_terminal_cells():
    for level in (None, "", "bold", "unknown", "border"):
        assert watch.display_level(level, "crit") == "crit"
        for recovered in ("ok", "notice", "warn", "unknown"):
            assert watch.display_level(level, recovered) == level
    for level in ("ok", "notice", "warn", "crit", "accent"):
        assert watch.display_level(level, "crit") == level


def test_segment_digits_and_ascii_fallback():
    for value in ("0:23", "100", "99.1", "4567", "89", "1234567"):
        for width, height in ((32, 5), (60, 10)):
            rows = watch.big_digits(value, width, height)
            assert len(rows) <= height and max(map(len, rows)) <= width
            assert set("".join(watch.big_digits(value, width, height, False))) <= set(" #")
    assert set("^_") <= set("".join(watch.big_digits("0", 32, 5)))


def test_terminal_private_amounts_and_matching_totals():
    data = dict(summary={}, containers=dict(fleet=dict(count=25, expected=25), containers=[
        dict(role="validator", title="Validator", status="running", prysm=dict(count=25, balance=1234567, apy=3.5))]))
    hidden = str(list(watch.sections(data, True)))
    shown = str(list(watch.sections(data, False)))
    assert "PLS" not in hidden and "Scheduled 25" not in hidden and "3.5%" in hidden
    assert "Scheduled 25" in shown and "25/25" not in shown and "PLS" in shown
    assert "PLS" not in str(watch.dashboard_lines(data, 132, 41, 100))
    data["containers"]["fleet"]["expected"] = 26
    assert "25/26" in str(list(watch.sections(data, False)))


@pytest.mark.parametrize("flags,hidden", [([],False), (["--private"],True), (["--show"],False)])
def test_terminal_visibility(monkeypatch, flags, hidden):
    import sys
    calls = []
    monkeypatch.setattr(sys, "argv", ["validatorwatch", "--once", *flags])
    def fetch(port, private):
        calls.append(private)
        return dict(summary={}, containers={})
    monkeypatch.setattr(watch, "fetch", fetch)
    watch.main()
    assert calls == [hidden]


@pytest.mark.parametrize("width", [20, 32, 64, 80, 114, 190])
def test_terminal_duty_banners(width):
    assert not watch.duty_banner((False, False), width, 0)
    for duties in [(True, False), (False, True), (True, True)]:
        still = watch.duty_banner(duties, width, None)
        assert len(still) == 1
        frames = []
        for tick in range(28):
            frame = watch.duty_banner(duties, width, tick)
            assert frame[0] == still[0]
            occupied = set()
            for x, text, color in frame:
                assert text.isascii() and 0 <= x and x + len(text) < width
                assert not occupied.intersection(range(x, x+len(text)))
                occupied.update(range(x, x+len(text)))
            frames.append(frame)
        assert len(set(map(str, frames))) >= 3


def test_terminal_duties_follow_live_signals_and_stay_on_borders():
    card = dict(role="validator", title="Validator", prysm={}, activity={})
    data = dict(summary={}, containers=dict(containers=[card]))
    assert watch.active_duties(data) == (False, False)
    card["prysm"]["selected"] = True
    card["activity"]["sync"] = 1
    assert watch.active_duties(data) == (True, True)
    for width, height in [(114,34), (132,41), (190,54)]:
        cells = watch.dashboard_lines(data, width, height, 0)
        borders = {(y,x+i) for y,x,text,level in cells if level == "border" for i in range(len(text))}
        for frame in range(180):
            lights = watch.duty_lights(cells, frame, True)
            assert len(lights) == 8
            assert all((y,x) in borders for y,x,_,_ in lights)
    card["prysm"]["selected"] = False
    card["activity"]["sync"] = 0
    card["outlook"] = {"sync": {"next": "future"}}
    assert watch.active_duties(data) == (False, False)


def test_published_countdowns_expire_and_respect_privacy(monkeypatch):
    monkeypatch.setattr(watch.time, "time", lambda: 100)
    outlook = dict(blocks=dict(at=112, next="Slot 11", average="5.2 hours"),
                   sync=dict(at=100+16*3600+62, next="Upcoming UTC", average="4.0 days"))
    card = dict(role="validator", title="Validator", outlook=outlook)
    data = dict(summary={}, containers=dict(containers=[card]))
    assert watch.duty_countdown(outlook["blocks"], 111.9) == "0m 01s"
    assert not watch.duty_countdown(outlook["blocks"], 112)
    assert not watch.duty_countdown(dict(average="5.2 hours"), 100)
    for width, height in ((114,34), (132,41), (190,54)):
        cells = watch.dashboard_lines(data, width, height, 100, private=False)
        text = [s for _,_,s,_ in cells]
        for timer, avg in (("0m 12s","5.2 hours"), ("16h 01m 02s","4.0 days")):
            i = text.index(timer)
            assert text[i+2] == avg and cells[i][0] < cells[i+2][0]
            assert timer not in str(watch.dashboard_lines(data,width,height,100,private=True))
        assert all(0 <= y < height and x+len(s) < width for y,x,s,_ in cells)
    detail = dict(watch.sections(data, False))["Upcoming PulseChain duties"]
    assert ("Block proposal in 0m 12s", "ok") in detail
    assert ("Average interval 4.0 days", "") in detail
    monkeypatch.setattr(watch.time, "time", lambda: 112)
    detail = dict(watch.sections(data, False))["Upcoming PulseChain duties"]
    assert ("Block proposal  Avg interval 5.2 hours", "bold") in detail
    assert "Slot 11" not in str(detail)
    assert "Upcoming PulseChain duties" not in dict(watch.sections(data, True))
