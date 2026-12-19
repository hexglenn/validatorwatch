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
    config.write_text("0.0.0.0/0")
    assert not lan.configured()
    config.unlink()
    assert post() == 403


def test_failed_tls_bind_does_not_stop_monitoring():
    class Failure:
        async def serve(self):
            raise SystemExit(1)
    asyncio.run(lan.serve(Failure()))
