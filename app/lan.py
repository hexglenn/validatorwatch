"""Optional HTTPS on one directly connected private IPv4 subnet."""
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
        interface = ipaddress.IPv4Interface((ROOT / "lan.conf").read_text().strip())
        if any(interface.network.subnet_of(block) for block in PRIVATE):
            return interface
    except (OSError, ValueError):
        pass
    return None


def allowed(request):
    # Uvicorn proxy header handling is disabled for both listeners. Never
    # trust forwarded addresses, Host aliases or a TLS-terminating proxy.
    if request.scope["scheme"] != "https" or not request.client:
        return False
    interface = configured()
    if not interface or request.headers.get("host") != f"{interface.ip}:{PORT}":
        return False
    try:
        return ipaddress.IPv4Address(request.client.host) in interface.network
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
    interface = configured()
    if not interface:
        yield
        return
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
