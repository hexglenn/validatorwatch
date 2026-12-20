"""Optional HTTPS on the local subnet or all routed private IPv4 subnets."""
import asyncio
import ipaddress
import logging
from contextlib import asynccontextmanager, nullcontext
from pathlib import Path

import uvicorn

ROOT = Path("/host/etc/validatorwatch")
PORT = 8091
PRIVATE = tuple(map(ipaddress.ip_network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")))


def configured():
    try:
        # Legacy one-line configurations retain the local-subnet restriction.
        fields = (ROOT / "lan.conf").read_text().split()
        if len(fields) == 1:
            fields.append("subnet")
        if len(fields) != 2 or fields[1] not in ("subnet", "private"):
            return None
        interface = ipaddress.IPv4Interface(fields[0])
        if any(interface.network.subnet_of(block) for block in PRIVATE):
            return interface, fields[1]
    except (OSError, ValueError):
        pass
    return None


def private_http_peer(request):
    """Use the actual socket peer, never proxy headers, for HTTP LAN mode."""
    try:
        peer = ipaddress.IPv4Address(request.client.host)
    except (AttributeError, ValueError):
        return False
    return peer.is_loopback or any(peer in block for block in PRIVATE)


def allowed(request):
    # Uvicorn proxy header handling is disabled for both listeners. Never
    # trust forwarded addresses, Host aliases or a TLS-terminating proxy.
    if request.scope["scheme"] != "https" or not request.client:
        return False
    config = configured()
    if not config:
        return False
    interface, scope = config
    if request.headers.get("host") != f"{interface.ip}:{PORT}":
        return False
    try:
        peer = ipaddress.IPv4Address(request.client.host)
        if scope == "private":
            return any(peer in block for block in PRIVATE)
        return peer in interface.network
    except ValueError:
        return False


class LanServer(uvicorn.Server):
    # The primary HTTP server owns process signals and the app lifespan.
    def capture_signals(self):
        return nullcontext()


async def serve(server):
    try:
        await server.serve()
    except (Exception, SystemExit):
        logging.exception("LAN HTTPS unavailable. Check LAN address, certificate and port 8091.")


@asynccontextmanager
async def listener(app):
    config = configured()
    if not config:
        yield
        return
    interface, _ = config
    # Share the event loop, collection task and history worker with HTTP.
    server = LanServer(uvicorn.Config(
        app, host=str(interface.ip), port=PORT, lifespan="off", proxy_headers=False,
        access_log=False, ws="none", ssl_certfile=str(ROOT / "lan.crt"),
        ssl_keyfile=str(ROOT / "lan.key"), timeout_graceful_shutdown=5))
    task = asyncio.create_task(serve(server))
    try:
        yield
    finally:
        server.should_exit = True
        await task
