import asyncio

from fastapi.testclient import TestClient

from app import lan, reboot
from app.main import app


def test_lan_requires_exact_https_origin_subnet_and_code(tmp_path, monkeypatch):
    monkeypatch.setattr(lan, "ROOT", tmp_path)
    config = tmp_path / "lan.conf"
    config.write_text("192.168.3.4/24")
    monkeypatch.setattr(reboot, "installed", lambda: True)
    monkeypatch.setattr(reboot, "start_targets", lambda: ["beacon"])
    origin = "https://192.168.3.4:8091"
    code = "f"*32
    sent = []

    async def fake(payload):
        sent.append(payload)
        if not payload.endswith(code.encode()):
            return b"denied"
        return b"accepted" if payload == code.encode() else b"started"

    monkeypatch.setattr(reboot, "send_code", fake)

    def post(addr="192.168.3.9", base=origin, source=origin, body=code, start=False):
        client = TestClient(app, base_url=base, client=(addr, 9999))
        headers = {"Origin":source, "X-Forwarded-For":"127.0.0.1",
                   "X-ValidatorWatch-Action":"confirm-start-beacon" if start else "confirm-reboot"}
        return client.post("/api/start/beacon" if start else "/api/reboot",
                           headers=headers, content=body).status_code

    assert post("192.168.4.3") == 403
    assert post("203.0.113.2") == 403
    assert post(base="http://192.168.3.4:8090", source="http://192.168.3.4:8090") == 403
    assert post(source="https://other.invalid") == 403
    assert post(base="https://other.invalid", source="https://other.invalid") == 403
    assert not sent
    assert post(body="0"*32) == 403
    assert post() == 202
    assert post(start=True) == 200
    assert sent[-1] == b"start:beacon:" + code.encode()
    config.write_text("192.168.3.4/24\nprivate\n")
    for ip in ("10.3.0.1", "172.16.0.1", "172.31.255.2", "192.168.4.3"):
        assert post(ip, start=True) == 200
    assert post("10.0.0.9", body="0"*32) == 403
    for ip in ("172.15.1.1", "172.32.1.1", "203.0.113.2", "169.254.1.1", "100.64.0.1", "::1"):
        assert post(ip) == 403
    assert post("10.0.0.9", source="https://other.invalid") == 403
    config.write_text("192.168.3.4/24\nsubnet\n")
    assert post("192.168.4.3") == 403
    config.write_text("192.168.3.4/24\nany\n")
    assert not lan.configured()
    config.write_text("0.0.0.0/0")
    assert not lan.configured()
    config.unlink()
    assert post() == 403


def test_failed_tls_bind_does_not_stop_monitoring():
    class Failure:
        async def serve(self):
            raise SystemExit(1)
    asyncio.run(lan.serve(Failure()))


def test_port_migration(monkeypatch, tmp_path):
    import watch
    from app.config import get_settings
    from app.healthcheck import http_port
    monkeypatch.setattr(watch, "__file__", str(tmp_path / "watch.py"))
    assert lan.PORT == 8091
    for raw, expected in (("8091", 8090), ("8090", 8090), ("9123", 9123)):
        monkeypatch.setenv("PORT", raw)
        (tmp_path / ".env").write_text("PORT=" + raw)
        assert get_settings().port == http_port() == watch.default_port() == expected


def test_http_monitoring_scope(monkeypatch):
    monkeypatch.setenv("HTTP_LAN_ONLY", "1")
    for addr, expected in (("127.0.0.1", 200), ("192.168.1.22", 200), ("10.5.1.1", 200),
                           ("172.16.2.1", 200), ("172.32.0.1", 403), ("203.0.113.8", 403)):
        c = TestClient(app, client=(addr, 45100))
        assert c.get("/api/health", headers={"X-Forwarded-For":"127.0.0.1"}).status_code == expected
