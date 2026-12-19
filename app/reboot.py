"""Loopback and private HTTPS bridge to an explicitly installed Ubuntu helper."""
import asyncio
import re
from pathlib import Path

from fastapi import HTTPException, Request

from app.config import get_settings
from app import lan

SOCKET = Path("/host/run/validatorwatch-reboot.sock")


def installed():
    settings = get_settings()
    names = (settings.container_validator, settings.container_beacon, settings.container_geth)
    try:
        return names == ("validator", "beacon", "geth") and SOCKET.is_socket()
    except OSError:
        return False


async def send_code(code):
    reader, writer = await asyncio.open_unix_connection(str(SOCKET))
    try:
        writer.write(code + b"\n")
        await writer.drain()
        return (await reader.readline()).strip()
    finally:
        writer.close()
        await writer.wait_closed()


def start_targets():
    import json
    if not installed():
        return []
    try:
        pins = json.loads(Path("/host/etc/validatorwatch/containers.json").read_text())
    except (OSError, ValueError):
        return []
    names = {"geth": "geth", "beacon": "beacon", "validator": "validator", "mevboost": "mev-boost"}
    return [c["role"] for c in get_settings().container_specs()
            if c["name"] in pins and c["name"] == names.get(c["role"])]


async def request_start(role: str, request: Request):
    if role not in ("geth", "beacon", "validator", "mevboost") or role not in start_targets():
        raise HTTPException(409, "Register this container with the host helper first.")
    if role == "validator" and request.headers.get("x-validatorwatch-keys") != "exclusive":
        raise HTTPException(403, "Confirm these keys are not signing elsewhere.")
    return await _request(request, role)


async def request_reboot(request: Request):
    return await _request(request, None)


def update_status():
    if not Path("/host/etc/systemd/system/validatorwatch-updates.service").is_file():
        return None
    try:
        status = Path("/host/run/validatorwatch-updates.status").read_text().strip()
        if status in ("running", "completed", "failed"):
            return status
    except OSError:
        pass
    return "idle"


async def request_updates(request: Request):
    return await _request(request, None, updating=True)


async def _request(request, role, updating=False):
    action = "confirm-start-" + role if role else "confirm-reboot"
    if updating:
        action = "confirm-updates"
    host = request.headers.get("host", "")
    scheme = request.scope["scheme"]
    loopback = (scheme == "http" and request.client and request.client.host == "127.0.0.1"
                and re.fullmatch(r"127\.0\.0\.1:[0-9]{1,5}", host))
    if (not (loopback or lan.allowed(request))
            or request.headers.get("origin") != f"{scheme}://{host}"
            or request.headers.get("x-validatorwatch-action") != action
            or request.headers.get("content-length") != "32"):
        raise HTTPException(403, "Use the configured LAN HTTPS address or loopback and the confirmation code.")
    if not installed():
        raise HTTPException(503, "Reboot helper unavailable or nonstandard container names.")
    code = await request.body()
    if not re.fullmatch(b"[0-9a-f]{32}", code):
        raise HTTPException(403, "Invalid confirmation code.")
    if updating:
        code = b"updates:" + code
    elif role:
        name = "mev-boost" if role == "mevboost" else role
        code = b"start:" + name.encode() + b":" + code
    try:
        reply = await asyncio.wait_for(send_code(code), timeout=130)
    except (OSError, asyncio.TimeoutError):
        raise HTTPException(503, "Check the host journal before retrying. Request status unknown.") from None
    if reply == b"denied":
        raise HTTPException(403, "Invalid confirmation code.")
    if reply == b"busy":
        raise HTTPException(409, "Another host action is in progress.")
    if updating:
        if reply == b"queued":
            return {"status": "queued"}
        raise HTTPException(409, "Updates unavailable. Check the installed host helper and APT service.")
    if role:
        if reply == b"started":
            return {"status": "started"}
        messages = {
            b"changed": "Container is no longer exited. Refresh its status.",
            b"dependencies": "Start geth first, then beacon. Wait for healthy dependencies.",
            b"sync": "Check beacon sync, head freshness and local REST port 3500.",
            b"duplicate": "Another validator-like container is running. Verify signing keys.",
            b"unsafe": "Verify registered container IDs and check the host journal.",
        }
        raise HTTPException(409, messages.get(reply, "Check container status and logs before retrying."))
    if reply == b"unsafe":
        raise HTTPException(409, "Reboot blocked. Check Docker startup, container states and policy updates in the host journal.")
    if reply != b"accepted":
        raise HTTPException(503, "Check the host journal before retrying.")
    return {"status": "accepted"}
