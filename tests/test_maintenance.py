import asyncio
import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app import reboot
from app.collectors import price
from app.main import app
from ops import reboot_host as host


def test_host_preflight(monkeypatch):
    monkeypatch.setattr(host, "run", lambda *a: "enabled")
    policy = {"Name": "always"}
    monkeypatch.setattr(host, "inspect", lambda name: {
        "Id": name, "Name": "/" + name, "State": {"Status": "running"},
        "HostConfig": {"AutoRemove": False, "RestartPolicy": policy}})
    assert host.preflight() == list(host.ORDER)
    policy["Name"] = "unless-stopped"
    with pytest.raises(ValueError):
        host.preflight()
    monkeypatch.setattr(host, "run", lambda *a: "disabled")
    with pytest.raises(ValueError):
        host.preflight()


def test_ordered_reboot_and_rollback(monkeypatch):
    calls = []
    state = {"Status": "exited", "ExitCode": 0, "OOMKilled": False}
    monkeypatch.setattr(host, "inspect", lambda name: {"State": state})
    monkeypatch.setattr(host, "run", lambda *args, **kwargs: calls.append(args))
    host.shutdown(host.ORDER)
    assert calls == [(host.DOCKER, "stop", "-t", str(t), name) for name, t in host.ORDER] + [
        (host.SYSTEMCTL, "--no-block", "reboot")]
    calls.clear()
    state["ExitCode"] = 137
    with pytest.raises(RuntimeError):
        host.shutdown(host.ORDER)
    assert calls == [(host.DOCKER, "stop", "-t", "180", "validator"),
                     (host.DOCKER, "start", "validator")]


def test_reboot_rejects_lan_and_cross_origin(monkeypatch):
    headers = {"Origin": "http://127.0.0.1:18090", "X-ValidatorWatch-Action": "confirm-reboot"}
    code = "a" * 32
    def post(ip, h=headers):
        c = TestClient(app, base_url=headers["Origin"], client=(ip, 45000))
        return c.post("/api/reboot", headers=h, content=code).status_code
    monkeypatch.setattr(reboot, "installed", lambda: False)
    assert post("127.0.0.1") == 503
    monkeypatch.setattr(reboot, "installed", lambda: True)
    assert post("192.0.2.1") == 403
    assert post("127.0.0.1", dict(headers, Origin="http://example.com")) == 403
    assert post("127.0.0.1", {}) == 403
    for reply, status in [(b"denied", 403), (b"busy", 409), (b"unsafe", 409), (b"accepted", 202)]:
        async def fake(value):
            assert value == code.encode()
            return reply
        monkeypatch.setattr(reboot, "send_code", fake)
        assert post("127.0.0.1") == status


def test_quote_cache_and_invalid_prices(monkeypatch):
    now = int(time.time())
    for amount in (0, -1, float("nan"), float("inf")):
        assert not price.valid(dict(usd=amount, at=now), now)
    assert not price.valid(dict(usd=1, at=now-1801), now)
    monkeypatch.setattr(price, "_checked", 0)
    monkeypatch.setattr(price, "_cache", {})
    monkeypatch.setenv("PLS_USD", "on")
    calls = []
    async def get(url, **kwargs):
        calls.append(url)
        return SimpleNamespace(raise_for_status=lambda: None,
                               json=lambda: {"pulsechain": {"usd": 0.000005, "last_updated_at": now}})
    for _ in range(2):
        assert asyncio.run(price.quote(SimpleNamespace(get=get)))["usd"] == 0.000005
    assert calls == [price.COIN]
    monkeypatch.setenv("PLS_USD", "off")
    assert asyncio.run(price.quote(None)) == {}


def test_confirmed_reboot_repairs_policy_skips_exited(monkeypatch):
    policies = dict(geth="always", beacon="no", validator="unless-stopped")
    calls = []
    def run(*args):
        if args[0] == host.SYSTEMCTL:
            return "enabled"
        assert args[:4] == (host.DOCKER, "update", "--restart", "always")
        calls.append(args[-1])
        policies[args[-1]] = "always"
    monkeypatch.setattr(host, "run", run)
    monkeypatch.setattr(host, "inspect", lambda name: {
        "Id":name, "Name":"/"+name, "State":{"Status":"exited" if name == "beacon" else "running"},
        "HostConfig":{"AutoRemove":False, "RestartPolicy":{"Name":policies[name]}}})
    assert host.preflight(repair=True) == [("validator",180), ("geth",300)]
    assert calls == ["beacon", "validator"]
    assert all(value == "always" for value in policies.values())


def test_update_request_is_distinct_from_reboot(monkeypatch):
    monkeypatch.setattr(reboot, "installed", lambda: True)
    async def send(code):
        assert code == b"updates:" + b"a"*32
        return b"queued"
    monkeypatch.setattr(reboot, "send_code", send)
    url = "http://127.0.0.1:8090"
    c = TestClient(app, base_url=url, client=("127.0.0.1", 45000))
    headers = {"Origin": url, "X-ValidatorWatch-Action": "confirm-reboot"}
    assert c.post("/api/updates", headers=headers, content="a"*32).status_code == 403
    headers["X-ValidatorWatch-Action"] = "confirm-updates"
    assert c.post("/api/updates", headers=headers, content="a"*32).json() == {"status":"queued"}
    assert c.post("/api/reboot", headers=headers, content="a"*32).status_code == 403
