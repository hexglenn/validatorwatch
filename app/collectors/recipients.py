"""Read only relevant Docker flags. Never export full launch arguments."""
import asyncio
import ipaddress
import re
import secrets
import time
from decimal import Decimal
from urllib.parse import urlsplit

import httpx

from app.collectors.chain import ipc_call
from app.collectors.network import resolve_ipv4

_dns = {}

TARGET = 32_000_000
_pair = None
_token = ""


def options(attrs, role):
    if role not in ("validator", "beacon"):
        return {}
    cfg = attrs.get("Config") or {}
    args = attrs.get("Args") or ((cfg.get("Entrypoint") or []) + (cfg.get("Cmd") or []))
    if not isinstance(args, list):
        return {}
    result = {}
    for i, arg in enumerate(args):
        key, sep, value = str(arg).partition("=")
        if not sep and i + 1 < len(args):
            value = str(args[i+1])
        if key == "--suggested-fee-recipient" and re.fullmatch(r"0x[0-9a-fA-F]{40}", value):
            result["recipient"] = value.lower()
        if role == "beacon" and key == "--p2p-host-dns" and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]{0,252}", value):
            result["dns"] = value.lower()
        if role == "beacon" and key == "--p2p-host-ip":
            try:
                result["advertised"] = str(ipaddress.IPv4Address(value))
            except ValueError:
                pass
    return result


async def advertisement(opts, wan):
    """Check an explicit IPv4 first. Cache beacon DNS answers for a minute."""
    name = opts.get("dns")
    if opts.get("advertised") or not name:
        return compare(opts.get("advertised"), wan)
    now = time.monotonic()
    if _dns.get("name") != name or now >= _dns.get("expires", 0):
        try:
            answers = await asyncio.wait_for(asyncio.to_thread(resolve_ipv4, name), 1.5)
        except (OSError, TimeoutError, UnicodeError):
            answers = []
        _dns.update(name=name, expires=now + 60, answers=sorted(set(answers)))
    if not _dns["answers"]:
        return {"state": "unresolved"}
    return compare(", ".join(_dns["answers"]), wan)


def compare(advertised, wan):
    """Acknowledge only this IP pair. The browser stores a random opaque ID."""
    global _pair, _token
    if not advertised:
        return {"state": "unset"}
    if not wan.get("ip") or wan.get("stale"):
        return {"state": "unknown", "ip": advertised}
    pair = (advertised, wan["ip"])
    if pair != _pair:
        _pair, _token = pair, secrets.token_hex(16)
    if wan["ip"] in advertised.split(", "):
        return {"state": "match", "ip": advertised}
    return {"state": "mismatch", "ip": advertised, "id": _token}


async def balances(geth, addresses):
    """Query only the configured local PulseChain execution client, in one batch."""
    url = geth.get("url")
    if not url or not addresses or not geth.get("reachable") or geth.get("syncing") is not False:
        return {}
    calls = [("eth_chainId", [])] + [("eth_getBalance", [a, "latest"]) for a in addresses]
    payload = [dict(jsonrpc="2.0", id=i, method=m, params=p) for i, (m, p) in enumerate(calls)]
    if geth.get("via") == "ipc":
        rows = await ipc_call(url, payload, 2)
    else:
        if urlsplit(url).hostname not in ("127.0.0.1", "::1", "localhost"):
            return {}
        async with httpx.AsyncClient(timeout=2, trust_env=False, follow_redirects=False) as client:
            response = await client.post(url, json=payload)
            response.raise_for_status()
            rows = response.json()
    values = {row["id"]: int(row["result"], 16) for row in rows
              if isinstance(row, dict) and re.fullmatch(r"0x[0-9a-fA-F]{1,64}", str(row.get("result")))}
    if values.get(0) != 369:
        return {}
    return {address: values[i] for i, address in enumerate(addresses, 1) if i in values}


async def enrich(containers, network, chain):
    owners = {}
    for card in containers.get("containers", []):
        opts = card.pop("_options", {})
        if opts.get("recipient"):
            owners.setdefault(opts["recipient"], []).append(card["title"])
        if card["role"] == "beacon":
            network["advertisement"] = await advertisement(opts, network.get("wan", {}))
    try:
        amounts = await asyncio.wait_for(balances(chain.get("geth", {}), list(owners)), 2.5)
    except Exception:
        amounts = {}
    wallets = []
    for address, titles in owners.items():
        wallet = {"address": address, "owners": " + ".join(titles), "target": TARGET}
        if address in amounts:
            pls = Decimal(amounts[address]) / 10**18
            wallet.update(balance=float(pls), remaining=float(max(0, TARGET - pls)),
                          percent=min(100, float(pls / TARGET * 100)), ready=pls >= TARGET)
        wallets.append(wallet)
    containers["wallets"] = wallets
