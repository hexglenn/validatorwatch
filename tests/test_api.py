from fastapi.testclient import TestClient

from app.health import OK
from app.main import app


def _host():
    return {
        "error": None,
        "hostname": "validator-test",
        "lan": [{"iface": "eth0", "address": "192.168.1.10"}],
        "uptime_seconds": 90,
        "uptime_label": "1m 30s",
        "cpu": {"percent": 4.0, "level": OK},
        "memory": {"percent": 30.0, "used_label": "4.0 GB", "total_label": "16.0 GB", "level": OK},
        "load": {"m1": 0.4, "m5": 0.3, "m15": 0.2, "cpu_count": 8, "level": OK},
        "disks": [{
            "label": "blockchain",
            "path": "/host/home/validator/blockchain",
            "scope": "host",
            "free_gb": 400.0,
            "total_gb": 900.0,
            "free_label": "400.0 GB",
            "used_pct": 55.0,
            "free_pct": 45.0,
            "level": OK,
        }],
        "network": {"rx_bps": 1000, "tx_bps": 2000},
    }


def _install(monkeypatch):
    monkeypatch.setattr("app.main.collect_host", lambda settings=None: _host())
    monkeypatch.setattr("app.main.collect_containers", lambda settings=None: {
        "available": True,
        "error": None,
        "containers": [{
            "id": "geth",
            "role": "geth",
            "title": "Geth",
            "name": "geth",
            "status": "running",
            "status_label": "running",
            "level": OK,
            "logs": [],
        }],
    })

    async def network(settings=None):
        return {
            "wan": {"ip": "203.0.113.10", "source": "ipify", "stale": False, "error": None},
            "internet": {"level": OK, "online": True, "checks": [
                {"name": "Cloudflare", "host": "1.1.1.1", "port": 443, "ok": True, "latency_ms": 11.0, "error": None},
            ]},
        }

    async def chain(settings=None):
        return {
            "geth": {"configured": True, "reachable": True, "level": OK, "syncing": False, "block": 10, "peers": 3, "summary": "Synced"},
            "beacon": {"configured": True, "reachable": True, "level": OK, "synced": True, "head_slot": 5, "summary": "Synced"},
            "mev": {"configured": True, "reachable": True, "level": OK, "status_code": 200, "summary": "Builder status OK"},
        }

    monkeypatch.setattr("app.main.collect_network", network)
    monkeypatch.setattr("app.main.collect_chain", chain)


def test_health_index_and_status(monkeypatch):
    _install(monkeypatch)
    client = TestClient(app)
    health = client.get("/api/health")
    assert health.status_code == 200
    assert health.json()["status"] == "ok"
    page = client.get("/")
    assert page.status_code == 200
    assert "ValidatorWatch" in page.text
    assert "/static/app.js" in page.text
    assert "Pause" not in page.text
    assert "Enable alerts" not in page.text
    assert "Alerts blocked" not in page.text
    assert "PulseChain" in page.text
    assert 'class="mark"' not in page.text
    css = client.get("/static/style.css")
    assert css.status_code == 200
    assert ".mark" not in css.text
    script = client.get("/static/app.js")
    assert script.status_code == 200
    assert "paused" not in script.text
    assert "enableNotifications" not in script.text
    assert "Notification" not in script.text
    body = client.get("/api/status").json()
    assert body["summary"]["level"] == "ok"
    assert body["summary"]["title"] == "Healthy"
    assert body["network"]["wan"]["ip"] == "203.0.113.10"
    assert body["host"]["hostname"] == "validator-test"
    assert body["refresh_seconds"] == 10
    assert "Cache-Control" in client.get("/api/status").headers


def test_live_host_reading_does_not_raise():
    from app.collectors.host import collect_host

    host = collect_host()
    assert host["cpu"]["percent"] is not None
    assert 0 <= host["cpu"]["percent"] <= 100
    assert host["memory"]["total"] > 0
    assert host["disks"]
    assert host["uptime_seconds"] >= 0


def test_private_snapshot(monkeypatch):
    _install(monkeypatch)
    client = TestClient(app)
    hidden = client.get("/api/status?private=true")
    assert hidden.status_code == 200
    for sensitive in ("203.0.113.10", "validator-test", "192.168.1.10", "/host/home"):
        assert sensitive not in hidden.text
    assert "203.0.113.10" in client.get("/api/status").text


def test_acknowledge_exact_mismatch_and_hide_wallet(monkeypatch):
    _install(monkeypatch)
    ip = "192.0.2.1"
    addr = "0x" + "12" * 20
    monkeypatch.setattr("app.main.collect_containers", lambda s: dict(available=True, containers=[
        dict(id="beacon", role="beacon", title="Beacon", level=OK, status="running",
             _options=dict(recipient=addr, advertised=ip))]))
    client = TestClient(app)
    first = client.get("/api/status").json()
    assert first["summary"]["title"] == "Warning"
    token = first["network"]["advertisement"]["id"]
    private = client.get("/api/status", params={"ignore": token, "private": True})
    assert ip not in private.text and addr not in private.text
    assert private.json()["containers"]["wallets"] == [{"owners":"Beacon","target":32000000}]
    assert private.json()["summary"]["title"] == "Healthy"
    ip = "192.0.2.3"
    assert client.get("/api/status", params={"ignore": token}).json()["summary"]["title"] == "Warning"


def test_private_metrics_and_no_raw_logs(monkeypatch):
    _install(monkeypatch)
    monkeypatch.setattr("app.main.activity.collect", lambda *args: None)
    monkeypatch.setattr("app.main.collect_containers", lambda settings: dict(
        available=True, fleet=dict(count=2345, expected=2346, alerts=["Validators scheduled: 2345 of 2346"]),
        containers=[dict(id="validator", role="validator", title="Validator", status="running", level=OK,
                         logs=[dict(text="private-key-marker")], prysm=dict(
                             count=2345, balance=123456789, rewards=45678, apy=3.25,
                             attestation=dict(count=2345, level="ok"), accounts=dict(total=2346)),
                         activity=dict(duties=2345, history=[dict(duties=2345, missed=1)]))]))
    client = TestClient(app)
    private = client.get("/api/status?private=true")
    visible = client.get("/api/status")
    for response in (private, visible):
        assert response.status_code == 200 and "private-key-marker" not in response.text
        assert response.json()["containers"]["containers"][0]["prysm"]["apy"] == 3.25
    assert "Validator schedule needs attention" in private.text
    for value in ("2345", "2346", "123456789", "45678"):
        assert value not in str(private.json()["containers"]) and value in visible.text


def test_filtered_logs_and_private_first_submission(monkeypatch):
    _install(monkeypatch)
    monkeypatch.setattr("app.main.activity.collect", lambda *args: None)
    monkeypatch.setattr("app.main.collect_containers", lambda settings: dict(available=True, containers=[
        dict(id="validator",role="validator",title="Validator",level=OK,
             activity=dict(first_submission=12345), logs=[dict(text="Submitted new attestation slot=777 pubkey=secretkey",level="info")]),
        dict(id="geth",role="geth",title="Geth",level=OK,
             logs=[dict(text="Imported new chain segment number=852 address=private123",level="info")])]))
    client = TestClient(app)
    public = client.get("/api/status").text
    private = client.get("/api/status?private=true").text
    assert "number=852" in public and "number=852" not in private
    assert "private123" not in public and "slot=777" in public and "secretkey" not in public
    assert "slot=777" not in private
    assert "first_submission" in public and "first_submission" not in private
