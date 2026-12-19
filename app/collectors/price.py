"""Public PLS quotes. Requests omit wallet addresses and validator keys."""
import asyncio
import math
import os
import time
from email.utils import parsedate_to_datetime

COIN = "https://api.coingecko.com/api/v3/simple/price?ids=pulsechain&vs_currencies=usd&include_last_updated_at=true"
WPLS = "0xa1077a294dde1b09bb078844df40758a5d0f9a27"
USDC = "0x15d38573d2feeb82e7ad5187ab8c1d52810b1f07"
DEX = "https://api.dexscreener.com/token-pairs/v1/pulsechain/" + WPLS
_cache = {}
_checked = 0


def valid(quote, now):
    return (quote and math.isfinite(quote["usd"]) and quote["usd"] > 0
            and -60 <= now - quote["at"] <= 1800)


async def fetch(client, url):
    response = await client.get(url, headers={"Accept": "application/json"})
    response.raise_for_status()
    if url == COIN:
        row = response.json()["pulsechain"]
        return dict(usd=float(row["usd"]), at=int(row["last_updated_at"]), source="CoinGecko")
    # Wrapped PLS is a proxy. Restrict the fallback to the bridged USDC pool.
    pairs = [p for p in response.json() if p["chainId"] == "pulsechain"
             and p["baseToken"]["address"].lower() == WPLS
             and p["quoteToken"]["address"].lower() == USDC
             and float((p.get("liquidity") or {}).get("usd", 0)) > 0]
    row = max(pairs, key=lambda p: float(p["liquidity"]["usd"]))
    return dict(usd=float(row["priceUsd"]), at=int(parsedate_to_datetime(response.headers["date"]).timestamp()),
                source="DEX Screener · WPLS/USDC")


async def quote(client):
    global _cache, _checked
    if os.getenv("PLS_USD", "on").lower() == "off":
        return {}
    now = time.time()
    if now - _checked >= 300:
        _checked = now
        for url in (COIN, DEX):
            try:
                value = await asyncio.wait_for(fetch(client, url), timeout=2)
                if valid(value, now):
                    _cache = value
                    break
            except Exception:
                # A missing or rate-limited price must never disable host monitoring.
                continue
    return _cache if valid(_cache, now) else {}
