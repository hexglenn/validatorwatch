"""Local-only bridge to an explicitly installed Ubuntu helper."""
import asyncio
import re
from pathlib import Path

from fastapi import HTTPException, Request

from app.config import get_settings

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


async def request_reboot(request: Request):
    # SSH local forwarding terminates at loopback. Reject direct LAN requests,
    # cross-origin forms and DNS rebinding even when the helper is installed.
    host = request.headers.get("host", "")
    if (not request.client or request.client.host != "127.0.0.1"
            or not re.fullmatch(r"127\.0\.0\.1:[0-9]{1,5}", host)
            or request.headers.get("origin") != "http://" + host
            or request.headers.get("x-validatorwatch-action") != "confirm-reboot"
            or request.headers.get("content-length") != "32"):
        raise HTTPException(403, "Use a loopback connection or SSH tunnel and the confirmation code.")
    if not installed():
        raise HTTPException(503, "Reboot helper unavailable or nonstandard container names.")
    code = await request.body()
    if not re.fullmatch(b"[0-9a-f]{32}", code):
        raise HTTPException(403, "Invalid confirmation code.")
    try:
        reply = await asyncio.wait_for(send_code(code), timeout=50)
    except (OSError, asyncio.TimeoutError):
        raise HTTPException(503, "Check the host journal before retrying. Request status unknown.") from None
    if reply == b"denied":
        raise HTTPException(403, "Invalid confirmation code.")
    if reply == b"busy":
        raise HTTPException(409, "Shutdown already in progress.")
    if reply == b"unsafe":
        raise HTTPException(409, "Check Docker startup, running clients and always restart policies.")
    if reply != b"accepted":
        raise HTTPException(503, "Check the host journal before retrying.")
    return {"status": "accepted"}
