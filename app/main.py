"""FastAPI app. One JSON snapshot feeds the whole page."""

from __future__ import annotations

import asyncio
import os
from contextlib import asynccontextmanager, suppress
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from threading import Thread

from fastapi import FastAPI
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles

from app import __version__, reboot, lan
from app.collectors import activity, backfill, outlook, recipients, verified
from app.collectors.chain import collect_chain
from app.collectors.containers import collect_containers, display_logs
from app.collectors.host import collect_host
from app.collectors.network import collect_network
from app.config import get_settings, validate_bind
from app.health import build_summary
from app.text import short_error

STATIC = Path(__file__).resolve().parent.parent / "static"

async def _monitor():
    # Continue recording even while all browsers are closed.
    while True:
        try:
            await status()
        except Exception:
            import logging
            logging.exception("History sampling failed")
        await asyncio.sleep(60)


@asynccontextmanager
async def lifespan(app):
    workers = [asyncio.create_task(outlook.monitor(get_settings()))]
    if os.getenv("HISTORY_PATH"):
        workers.append(asyncio.create_task(_monitor()))
        # A long Docker log read must never delay serving requests or shutdown.
        Thread(target=backfill.startup, daemon=True, name="validator-log-import").start()
        if os.getenv("BEACON_HISTORY", "on").lower() not in ("off", "false", "0"):
            workers.append(asyncio.create_task(verified.monitor(get_settings())))
    try:
        async with lan.listener(app):
            yield
    finally:
        for worker in workers:
            worker.cancel()
        for worker in workers:
            with suppress(asyncio.CancelledError):
                await worker


app = FastAPI(title="ValidatorWatch", version=__version__, lifespan=lifespan)

_status_task: asyncio.Task | None = None
_status_guard = asyncio.Lock()


@app.middleware("http")
async def no_store(request, call_next):
    if (request.scope["scheme"] == "http" and os.getenv("HTTP_LAN_ONLY") == "1"
            and not lan.private_http_peer(request)):
        return Response(status_code=403)
    if request.scope["scheme"] == "https" and not lan.allowed(request):
        return Response(status_code=403)
    response = await call_next(request)
    if not request.url.path.startswith("/static/vendor/"):
        response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


@app.get("/api/health")
def probe() -> dict:
    return {"status": "ok"}


async def _snapshot() -> dict:
    settings = get_settings()
    try:
        host, containers, network, chain = await asyncio.gather(
            asyncio.to_thread(collect_host, settings),
            asyncio.to_thread(collect_containers, settings),
            collect_network(settings),
            collect_chain(settings),
        )
    except Exception as exc:  # noqa: BLE001
        message = short_error(exc)
        host = {"error": message, "cpu": {"level": "unknown"}, "memory": {"level": "unknown"}, "load": {"level": "unknown"}, "disks": [], "lan": [], "network": {}}
        containers = {"available": False, "error": message, "containers": []}
        network = {
            "wan": {
                "ip": None,
                "error": message,
                "previous": None,
                "changed_at": None,
                "stable_since": None,
                "change_count": 0,
            },
            "internet": {"level": "unknown", "online": False, "checks": []},
            "ddns": {"configured": False, "level": "unknown"},
        }
        chain = {}
    await recipients.enrich(containers, network, chain)
    await asyncio.to_thread(activity.collect, host, containers)
    if verified.latest:
        containers["verified"] = verified.latest
    for card in containers["containers"]:
        if card.get("role") == "validator":
            card["outlook"] = outlook.display(outlook.latest, card.get("prysm") or {},
                                               int(datetime.now(timezone.utc).timestamp()), outlook.last_population)
        scan = backfill.latest.get(card.get("id"))
        if scan:
            card["log_scan"] = scan.copy()
        card.pop("_archive", None)
        metrics = card.get("prysm", {})
        if metrics:
            # Never mutate the collector cache or serialize internal tuple keys.
            card["prysm"] = {k:v for k,v in metrics.items() if not k.startswith("_")}
            epoch = metrics.get("epoch")
            slots = metrics.get("proposal_slots", [])
            beacon = chain.get("beacon") or {}
            head = beacon.get("head_slot") if beacon.get("synced") else None
            outcomes = metrics.get("proposals", {})
            if slots:
                selected = any(slot not in outcomes and (head is None or head <= slot) for slot in slots)
            else:
                assigned = metrics.get("schedules", {}).get(epoch, 0)
                finished = sum(slot // 32 == epoch for slot in outcomes)
                selected = assigned > finished and (head is None or head // 32 <= epoch)
            card["prysm"]["selected"] = selected
        card["logs"] = display_logs(card.get("logs", []))
        card["filtered_logs"] = True
        card.pop("log_note", None)
    return {
        "reboot_enabled": reboot.installed(),
        "update_status": reboot.update_status(),
        "start_targets": reboot.start_targets(),
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "version": __version__,
        "refresh_seconds": settings.refresh_seconds,
        "summary": build_summary(host, containers, network, chain),
        "host": host,
        "containers": containers,
        "network": network,
        "chain": chain,
    }


app.post("/api/updates", status_code=202)(reboot.request_updates)
app.post("/api/start/{role}")(reboot.request_start)
app.post("/api/reboot", status_code=202)(reboot.request_reboot)


@app.get("/api/status")
async def status(private: bool = False, ignore: str = "") -> dict:
    # Overlapping browsers share one collection. The next poll starts fresh.
    global _status_task
    async with _status_guard:
        if _status_task is None or _status_task.done():
            _status_task = asyncio.create_task(_snapshot())
        task = _status_task
    snapshot = await asyncio.shield(task)
    ad = snapshot["network"].get("advertisement", {})
    if ignore and ad.get("id") == ignore:
        snapshot = deepcopy(snapshot)
        snapshot["network"]["advertisement"]["ignored"] = True
        snapshot["summary"] = build_summary(*(snapshot[k] for k in ("host", "containers", "network", "chain")))
    return redacted(snapshot) if private else snapshot


def redacted(snapshot: dict) -> dict:
    """Build a separate response so simultaneous ordinary viewers stay unaffected."""
    safe = deepcopy(snapshot)
    host, containers, network, chain = (safe[k] for k in ("host", "containers", "network", "chain"))
    host.update(hostname=None, lan=[], error=None)
    for i, disk in enumerate(host.get("disks", [])):
        disk.update(path=f"Disk {i+1}", label="Disk", note=None)
    network["wan"] = {}
    network.get("advertisement", {}).pop("ip", None)
    # Preserve the cards, never the private account data or progress.
    containers["wallets"] = [dict(owners=w["owners"], target=w["target"])
                             for w in containers.get("wallets", [])]
    price = network.pop("price", {}) or {}
    if containers["wallets"] and price.get("usd"):
        network["price"] = {"usd": price["usd"]}
    fleet = containers.get("fleet", {})
    # Preserve the warning without embedding counts in the banner.
    containers["fleet"] = {
        "alerts": ["Validator schedule needs attention" if msg.startswith("Validators scheduled:") else msg
                   for msg in fleet.get("alerts", [])],
        "vote_notices": fleet.get("vote_notices", []),
        "vote_warnings": fleet.get("vote_warnings", []),
    }
    network["ddns"] = {"configured": False}
    containers["error"] = None
    # The activation and first inclusion dates are personal history.
    for window in ("blocks", "sync"):
        # Exact eligible epoch counts can reveal an activation date.
        progress = containers.get("verified", {}).get("progress", {}).get(window, {})
        progress.pop("total", None)
        progress.pop("done", None)
        section = containers.get("verified", {}).get(window, {})
        for field in ("start", "end", "complete"):
            section.pop(field, None)
    # The first-inclusion scan starts at activation. Its failing slot is private.
    errors = containers.get("verified", {}).get("errors", {})
    if "vote" in errors:
        errors["vote"] = errors["vote"].partition(" at slot ")[0]
    for field in ("activation", "first_inclusion", "vote_through"):
        containers.get("verified", {}).pop(field, None)
    for card in containers["containers"]:
        card.update(name=None, image=None, detail=None)
        card.get("log_scan", {}).pop("detail", None)
        card.pop("outlook", None)
        card.pop("logs", None)
        card.pop("log_note", None)
        # Allowlist metrics so new reward or account fields stay private.
        if "prysm" in card:
            metrics = card["prysm"]
            card["prysm"] = {k: metrics[k] for k in (
                "epoch", "epochs", "votes", "vote_levels", "last_inclusion",
                "last_attestation", "apy", "sample_epochs", "selected") if k in metrics}
            card["prysm"]["attestation"] = {k:v for k,v in metrics.get("attestation", {}).items()
                                               if k in ("level", "reason")}
        activity = card.get("activity", {})
        activity.pop("first_submission", None)
        activity.pop("oldest_block", None)
        activity.pop("duties", None)
        for row in activity.get("history", []):
            row.pop("duties", None)
    for part in chain.values():
        if isinstance(part, dict):
            if part.get("error") or part.get("reachable") is False:
                part["summary"] = "Disabled" if part.get("configured") is False else "Details hidden"
            for key in ("url", "endpoint", "error", "detail"):
                part.pop(key, None)
    # Original notes/headlines can contain both the previous and current WAN IP.
    safe["summary"] = build_summary(host, containers, network, chain)
    return safe


@app.get("/")
def index() -> FileResponse:
    return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-store"})


app.mount("/static", StaticFiles(directory=str(STATIC)), name="static")


def main() -> None:
    settings = get_settings()
    try:
        validate_bind(settings.bind_address)
    except ValueError:
        raise SystemExit(
            f"BIND_ADDRESS must be an IP address, got {settings.bind_address!r}. "
            "Use 0.0.0.0 to listen on every interface, or 127.0.0.1 to stay on this machine."
        ) from None
    import uvicorn

    if settings.bind_address == "0.0.0.0":
        print(
            f"ValidatorWatch listening on 0.0.0.0:{settings.port} (all interfaces)",
            flush=True,
        )
    else:
        print(f"ValidatorWatch http://{settings.bind_address}:{settings.port}", flush=True)
    uvicorn.run(
        "app.main:app",
        host=settings.bind_address,
        port=settings.port,
        log_level="info",
        access_log=False,
        proxy_headers=False,
    )
