#!/usr/bin/env python3
"""Read-only, standard-library terminal client for the local ValidatorWatch API."""
import argparse
import http.client
import json
import re
import shutil
import sys
import textwrap
import threading
import time
from pathlib import Path


def default_port():
    # Read only PORT. Never source shell commands from .env.
    try:
        for line in Path(__file__).resolve().with_name(".env").read_text().splitlines():
            match = re.fullmatch(r"""PORT=["']?(\d{1,5})["']?\s*""", line)
            if match:
                port = int(match[1])
                return 8090 if port == 8091 else port
    except OSError:
        pass
    return 8090


def fetch(port, private):
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=12)
    try:
        connection.request("GET", "/api/status" + ("?private=true" if private else ""))
        response = connection.getresponse()
        if response.status != 200:
            raise ValueError("HTTP error")
        data = json.loads(response.read())
        if not isinstance(data, dict) or not isinstance(data.get("summary"), dict):
            raise ValueError("Invalid dashboard reply")
        return data
    finally:
        connection.close()


def clean(value):
    # Docker logs can include terminal escape sequences. Allow printable ASCII only.
    return re.sub(r"[^ -~]", " ", str(value)).strip()


def fmt(n, suffix=""):
    if n is None:
        return "-"
    if isinstance(n, float):
        n = f"{n:,.4f}".rstrip("0").rstrip(".")
    return str(n) + suffix


def chain_count(window, metric, index):
    """Keep incomplete history distinct from a confirmed zero on small screens."""
    if not window or metric not in window:
        return "-"
    count = window[metric][index]
    if window.get("covered", [False]*3)[index]:
        return str(count)
    return f"{count} so far" if count else "Updating"


def duty_countdown(duty, now):
    """Count down a published start only, dropping it at the slot boundary."""
    at = duty.get("at")
    if not isinstance(at, int) or at <= now:
        return ""
    hours, rest = divmod(at - int(now), 3600)
    minutes, seconds = divmod(rest, 60)
    prefix = f"{hours}h {minutes:02d}" if hours else str(minutes)
    return f"{prefix}m {seconds:02d}s"


def sections(data, private, *, banner=False):
    host, chain = data.get("host", {}), data.get("chain", {})
    containers, network = data.get("containers", {}), data.get("network", {})
    cards = containers.get("containers", [])
    summary, fleet = data["summary"], containers.get("fleet", {})
    maintenance = host.get("maintenance", {})
    total = fmt(fleet.get("count"))
    if fleet.get("expected") and fleet.get("count") != fleet["expected"]:
        total += "/" + str(fleet["expected"])
    alerts = dict.fromkeys(summary.get("vote_notices", []), "notice")
    alerts.update(summary.get("attestation_alerts", {}))
    lines = [("! " + msg, alerts.get(msg, "notice" if msg == summary.get("reboot_notice") else "warn"))
             for msg in summary.get("alerts", [])]
    if not banner:  # Plain text and --once have no animated header.
        proposal, committee = active_duties(data)
        if proposal:
            lines.append(("*** Selected to propose a block! ***", "ok"))
        if committee:
            lines.append(("*** Sync committee duty active! ***", "ok"))
    lines += [(("" if private else "Scheduled " + total + "   ") + (host.get("os", {}).get("name") or "System") + " updates " + fmt(maintenance.get("updates")), "bold"),
              ("CPU " + fmt(host.get("cpu", {}).get("percent"), "%") +
               "   RAM " + fmt(host.get("memory", {}).get("percent"), "%") +
               "   Up " + str(host.get("uptime_label") or "-"), "")]
    for c in cards:
        lines.append((f"{c['title']:<12} {c.get('status_label') or c.get('status') or '-':<14} "
                      f"CPU {fmt(c.get('cpu_percent'), '%')}  RAM {c.get('memory_label') or '-'}", c.get("level")))
    for key in ("geth", "beacon", "mev"):
        item = chain.get(key, {})
        if item:
            lines.append((key.upper() + "  " + str(item.get("summary") or "-") +
                          ("  peers " + fmt(item.get("peers")) if key != "mev" else ""), item.get("level")))
    for disk in host.get("disks", []):
        forecast = disk.get("forecast", {})
        days = forecast.get("days")
        eta = f"~{days:.1f} days to full" if days is not None else forecast.get("state", "-")
        lines.append((f"{disk.get('label')}  {disk.get('free_label') or '-'} free  {eta}", disk.get("level")))
    io = host.get("disk_io", {})
    if io.get("state") == "ready":
        lines.append((f"Disk read {fmt(io['read_mbps'])} MB/s  Write {fmt(io['write_mbps'])} MB/s", ""))
        lines.append((f"Busiest disk {fmt(io['busy'], '%')}  CPU I/O wait {fmt(io.get('iowait'), '%')}", ""))
    elif io:
        lines.append(("Measuring disk activity" if io.get("state") == "sampling" else "Disk activity unavailable", ""))
    lines.append(("Beacon IP check: " + network.get("advertisement", {}).get("state", "-"), ""))
    if not private:
        lines.append((str(host.get("hostname") or "-") + "  WAN " + str(network.get("wan", {}).get("ip") or "-"), ""))
    lines.extend((note, "") for note in summary.get("notes", []))
    yield "Overview", lines

    price = network.get("price", {}).get("usd")

    def money(n):
        return fmt(n, " PLS") + (f" (~${n*price:,.4f})" if price and n is not None else "")

    for card in cards:
        if card["role"] != "validator":
            continue
        m, activity = card.get("prysm", {}), card.get("activity", {})
        accounts = m.get("accounts", {})
        last = m.get("last_attestation")
        age = max(0, int(time.time() - last)) if last else None
        elapsed = f"{age//60}m {age%60}s ago" if age is not None else "None observed"
        label = "Epoch " + fmt(m.get("epoch"))
        if not private:
            label += "  Scheduled " + fmt(m.get("count")) + "  Pending " + fmt(accounts.get("pending"))
        rows = [(label, "bold")]
        scan = card.get("log_scan")
        if scan:
            tone = {"complete": "", "error": "warn"}.get(scan["state"], "accent")
            rows.append((scan["label"], tone))
            if not private and scan.get("detail"):
                rows.append((scan["detail"], ""))
        for key in ("Inclusion", "Source", "Target", "Head"):
            pct = m.get("votes", {}).get(key)
            rows.append((f"{key:<12} {fmt(pct, '%')} since launch",
                         m.get("vote_levels", {}).get(key, "unknown")))
        if not private:
            rows += [("Balance      " + money(m.get("balance")), ""),
                 ("Voting/day   " + money(m.get("daily")), "")]
        rows += [("Voting APY   " + fmt(m.get("apy"), "%") + "  Last attestation " + elapsed, m.get("attestation", {}).get("level"))]
        if activity.get("samples"):
            rows.append((f"Missed 24h   {activity['missed']}" + ("" if private else f"/{activity['duties']} observed"), "bold"))
        if activity:
            if not private and activity.get("first_submission"):
                rows.append(("First attestation observed " + time.strftime("%Y-%m-%d %H:%M UTC",
                             time.gmtime(activity["first_submission"])), ""))
            for window, days in (("month", 30), ("year", 365)):
                if window in activity:
                    totals = activity[window]
                    rows.extend([(f"Local {days}d blocks   {totals.get('chosen',0)} scheduled  "
                                  f"{totals.get('submitted',0)} submitted  {totals.get('failed',0)} failed", ""),
                                 (f"Local {days}d committee memberships  {totals.get('committee',0)}", "")])
            rows.append(("Sync committee: " + fmt(activity.get("sync")) + " active", ""))
            for event in activity["recent"]:
                rows.append((time.strftime("%m-%d %H:%M UTC", time.gmtime(event["at"])) +
                             f"  {event['kind']} #{event['index']}", "warn" if event["kind"] == "failed" else "ok"))
            rows.extend((f"Epoch {r['epoch']}  missed {r['missed']}" + ("" if private else f"/{r['duties']}"), "warn") for r in activity["history"])
        yield card["title"], rows
        outlook = card.get("outlook")
        if not private and outlook:
            rows = [(outlook.get("network", "Odds unavailable"), ""), ("Equal-stake estimates before the draw", "")]
            now = time.time()
            vote = outlook.get("attest", {})
            future = next((s for s in vote.get("slots", []) if s["at"] > now), None)
            if future:
                when = time.strftime("%H:%M:%S UTC", time.gmtime(future["at"]))
                rows.append((f"Attestations in {duty_countdown(future, now)}  Slot {future['slot']} at {when}  ({future['count']} due)", "ok"))
            for kind, name, key in (("blocks", "Block proposal", "chosen"), ("sync", "Sync committee", "committee")):
                duty = outlook[kind]
                countdown = duty_countdown(duty, now)
                average = duty.get("average", "-")
                if countdown:
                    rows.append((name + " in " + countdown, "ok"))
                    rows.append(("Average interval " + average, ""))
                else:
                    rows.append((name + "  Avg interval " + average, "bold"))
                rows.append(("24h " + duty.get("day", "-") + "   7d " + duty.get("week", "-"), ""))
                last = activity.get("last", {}).get(key)
                ago = max(0, int(time.time() - last["at"])) if last else None
                rows.append(("Last observed " + (f"{ago//3600}h {ago%3600//60}m ago" if last else "-"), ""))
                rows.append(("Assigned " + duty["next"], "ok") if countdown and duty.get("next") else
                            ("No upcoming assignment reported", ""))
            yield "Upcoming PulseChain duties", rows
    verified = containers.get("verified")
    if verified:
        def date(stamp):
            return time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(stamp)) if stamp else "-"
        rows = []
        if verified.get("public_history"):
            rows.append((verified["public_history"], ""))
        if verified.get("status"):
            rows.append((verified["status"], ""))
        else:
            for kind, metric, label in (("blocks","block","Blocks"), ("sync","committee","Memberships")):
                window = verified.get(kind)
                progress = verified.get("progress", {}).get(kind)
                if window:
                    month, year, total = [chain_count(window, metric, i) for i in range(3)]
                    rows.append((f"{label}  30d {month}  365d {year}  Total {total}", "bold"))
                    rows.append((f"{window['days']:.1f} days checked" if private else
                                 date(window["start"]) + " to " + date(window["end"]), ""))
                    if window.get("gaps"):
                        rows.append(("Includes older results with gaps", "warn"))
                    if kind == "blocks":
                        rows.append(("Missed proposals: " + str(window.get("miss", [None,None,"Unavailable"])[2]), ""))
                else:
                    rows.append((label + " pending", ""))
                if progress:
                    rows.append((progress["label"], "ok" if progress["state"] == "complete" else "accent"))
            vote = verified.get("progress", {}).get("vote")
            if vote and vote["state"] != "complete":
                rows.append(("First inclusion: " + vote["label"], "accent"))
            if not private:
                for key, name in (("activation", "Earliest activation"), ("first_inclusion", "First inclusion")):
                    if verified.get(key):
                        rows.append((name + " " + date(verified[key]), ""))
            rows.extend((kind + " " + note, "warn") for kind,note in verified.get("errors", {}).items())
        yield "Blockchain history", rows
    if not private:
        for card in cards:
            if card.get("filtered_logs") and card.get("logs"):
                yield card["title"] + " logs", [(row["text"], {"error":"crit", "warn":"warn"}.get(row.get("level")))
                                                for row in reversed(card["logs"])]
        for wallet in containers.get("wallets", []):
            eta = wallet.get("eta", {})
            estimate = {"ready": "Target reached", "learning": "Learning (1h minimum)",
                        "flat": "No net growth", "distant": "Over 100 years"}.get(eta.get("state"), "-")
            if eta.get("state") == "estimate":
                estimate = f"~{eta['days']:.1f} days, " + time.strftime("%Y-%m-%d UTC", time.gmtime(eta["at"]))
            yield "Fees", [(wallet["owners"], "bold"), (wallet["address"], ""),
                           (money(wallet.get("balance")), ""), (fmt(wallet.get("percent"), "%") +
                            " toward 32M PLS  Remaining " + money(wallet.get("remaining")), ""), ("ETA " + estimate, "")]



def pages(data, private, width, height, *, columns=True, banner=False):
    # Wrap at the actual terminal boundary and reserve title, clock and controls.
    width, room = max(1, width - 1), max(1, height - 3)
    result = []
    groups = list(sections(data, private, banner=banner))

    def wrap(rows, limit):
        return [(part, level) for line, level in rows
                for part in textwrap.wrap(clean(line), limit, replace_whitespace=False)]

    # Pack an overview and validator together when possible. Preserve each
    # column's colors and measure after wrapping, including long alerts.
    if len(groups) > 1 and groups[1][0] != "Fees" and not groups[1][0].endswith(" logs") and width >= 77 and columns:
        a, b = groups[:2]
        left = max(38, min(width - 41, max(len(clean(t)) for t, _ in a[1])))
        best = None
        for split in dict.fromkeys(((width-3)//2, left, (width-3)*45//100, (width-3)*55//100)):
            first, second = wrap(a[1], split), wrap(b[1], width - split - 3)
            size = max(len(first), len(second))
            if size + 1 <= room and (best is None or size < best[0]):
                best = size, split, first, second
        if best:
            size, split, first, second = best
            lines = []
            for i in range(-1, size):
                l, lc = (clean(a[0])[:split], "bold") if i < 0 else first[i] if i < len(first) else ("", "")
                r, rc = (clean(b[0])[:width-split-3], "bold") if i < 0 else second[i] if i < len(second) else ("", "")
                lines.append((l.ljust(split) + " | " + r, (split, lc, rc)))
            result.append(("Monitor", lines))
            groups = groups[2:]

    for title, rows in groups:
        title = clean(title)
        lines = wrap(rows, width)
        if result and len(result[-1][1]) + len(lines) + 1 <= room:
            result[-1][1].extend([(title[:width], "bold"), *lines])
            continue
        for offset in range(0, len(lines), room):
            result.append((title, lines[offset:offset+room]))
    return result


# Three-column glyphs drawn in terminal cells. No terminal-specific font
# escape sequences, so zoom and font preferences stay under user control.
DIGITS = {
    "0": (7,5,5,5,7), "1": (2,6,2,2,7), "2": (7,1,7,4,7),
    "3": (7,1,7,1,7), "4": (5,5,7,1,1), "5": (7,4,7,1,7),
    "6": (7,4,7,5,7), "7": (7,1,2,2,2), "8": (7,5,7,5,7),
    "9": (7,5,7,1,7), ":": (0,2,0,2,0), ".": (0,0,0,0,2),
    "-": (0,0,7,0,0),
}


# Thin, square strokes with a gap between vertical segments. Each bit
# is one column. Short displays pack two scanlines into one UTF-8 cell.
SEGMENTS = {
    "0": (31,17,17,17,0,17,17,17,31,0),
    "1": (4,12,4,4,0,4,4,4,14,0),
    "2": (31,1,1,1,31,16,16,16,31,0),
    "3": (31,1,1,1,15,1,1,1,31,0),
    "4": (17,17,17,17,31,1,1,1,1,0),
    "5": (31,16,16,16,31,1,1,1,31,0),
    "6": (31,16,16,16,31,17,17,17,31,0),
    "7": (31,1,1,1,0,1,1,1,1,0),
    "8": (31,17,17,17,31,17,17,17,31,0),
    "9": (31,17,17,17,31,1,1,1,31,0),
    ":": (0,0,1,0,0,0,1,0,0,0),
    ".": (0,0,0,0,0,0,0,0,1,0),
    "-": (0,0,0,0,31,0,0,0,0,0),
}


def big_digits(value, width, height, half_blocks=True):
    if value and all(c in SEGMENTS for c in value):
        widths = [1 if c in ":." else 5 for c in value]
        span = sum(widths) + 2 * (len(value) - 1)
        if span <= width and (height >= 10 or half_blocks):
            step = 1 if height >= 10 else 2
            scale = 2 if step == 1 and span * 2 <= width else 1
            rows = []
            for y in range(0, 10, step):
                parts = []
                for c, size in zip(value, widths):
                    top, bottom = SEGMENTS[c][y], SEGMENTS[c][y+step-1]
                    # Keep internal markers ASCII through the log sanitizer.
                    parts.append("".join(" _^#"[(2 if top & (1 << i) else 0) |
                                                 (1 if bottom & (1 << i) else 0)] * scale
                                         for i in reversed(range(size))))
                rows.append(("  " * scale).join(parts))
            return rows
    # Compact fallback for long values and ASCII-only terminals.
    if any(ch not in DIGITS for ch in value) or len(value)*4-1 > width:
        return [value[:width]]
    scale_y = 2 if height >= 10 and width >= (4*len(value)-1)*3 else 1
    scale_x = min(2*scale_y, width // (4*len(value)-1))
    result = []
    for y in range(5):
        line = " ".join("".join("#" if DIGITS[ch][y] & bit else " " for bit in (4,2,1))
                        for ch in value)
        result.extend(["".join(c*scale_x for c in line)] * scale_y)
    return result


def board_fits(data, width, height):
    # Avoid collapsing several clients into a misleading single timer.
    cards = data.get("containers", {}).get("containers", [])
    return width >= 114 and height >= 34 and sum(c.get("role") == "validator" for c in cards) == 1


def active_duties(data):
    """Use observed duties only. Odds and upcoming committee times are not activity."""
    cards = data.get("containers", {}).get("containers", []) if data else []
    return (any(c.get("prysm", {}).get("selected") for c in cards),
            any(c.get("activity", {}).get("sync") for c in cards))


def duty_banner(duties, width, frame):
    """A stationary label flanked by two outward-moving ASCII star trails.

    Leave the last terminal column unused to prevent SSH line wrapping.
    A None frame keeps the announcement readable with motion disabled.
    """
    proposal, committee = duties
    if not (proposal or committee) or width < 20:
        return []
    if proposal and committee:
        labels = ("BLOCK PROPOSER SELECTED  +  SYNC COMMITTEE ACTIVE", "PROPOSER + SYNC", "BP + SC")
    elif proposal:
        labels = ("BLOCK PROPOSER SELECTED", "PROPOSER", "BP")
    else:
        labels = ("SYNC COMMITTEE ACTIVE", "SYNC ACTIVE", "SC")
    label = next(s for s in labels if len(s) <= width-11)
    x = (width-1-len(label))//2
    color = "gold" if proposal else "aqua"
    line = [(x, label, color)]
    if frame is None:
        return line
    # Mirror sparks around the text. A long committee duty moves more slowly.
    tick = frame if proposal else frame//2
    trail = {0: ("*", color), 1: ("+", "ok"), 2: ("-", "accent"),
             3: (".", "accent"), 8: (".", color)}
    for distance in range(2, x+1):
        phase = (tick-distance) % 14
        if phase not in trail:
            continue
        glyph, shade = trail[phase]
        line.append((x-distance, glyph, shade))
        line.append((x+len(label)-1+distance, glyph, shade))
    return line


def duty_lights(cells, frame, proposal):
    """Trace the duty card border only. Never draw on a metric or warning."""
    # The bottom-right box is the last pair of horizontal borders.
    edges = [(y, x, len(text)) for y, x, text, level in cells
             if level == "border" and text.startswith("+")]
    if len(edges) < 2:
        return []
    (top, left, width), (bottom, _, _) = edges[-2:]
    right = left+width-1
    perimeter = ([(top, x) for x in range(left, right)] +
                 [(y, right) for y in range(top, bottom)] +
                 [(bottom, x) for x in range(right, left, -1)] +
                 [(y, left) for y in range(bottom, top, -1)])
    lights = []
    for start in (0, len(perimeter)//2):
        for offset, glyph in enumerate("*+.."):
            y, x = perimeter[(start + frame - offset) % len(perimeter)]
            lights.append((y, x, glyph, ("gold" if proposal else "aqua") if offset == 0 else "accent"))
    return lights


def dashboard_lines(data, width, height, now, half_blocks=True, private=True):
    """Return bounded, colored cells. Details remain available on the normal pages."""
    output = []
    def put(y, x, label, level=""):
        text = str(label)
        offset = len(text) - len(text.lstrip())
        if text.strip():
            output.append((y, x + offset, clean(text), level))

    summary, host = data["summary"], data.get("host", {})
    containers, chain = data["containers"], data.get("chain", {})
    cards = containers["containers"]
    client = next(c for c in cards if c["role"] == "validator")
    metrics, activity = client.get("prysm", {}), client.get("activity", {})
    fleet = containers.get("fleet", {})
    timing = metrics.get("attestation", {})
    votes = metrics.get("votes", {})
    updates = host.get("maintenance", {})
    price = data.get("network", {}).get("price", {}).get("usd")
    last = metrics.get("last_attestation")
    age = max(0, int(now-last)) if last else None
    elapsed = f"{age//60}:{age%60:02}" if age is not None else "-"
    count, expected = fleet.get("count"), fleet.get("expected")
    count_level = "unknown" if count is None else "warn" if not count or count < (expected or 0) else "ok"

    def vote_level(value):
        return "unknown" if value is None else "warn" if value <= 90 else "ok"

    def money(value):
        return fmt(value, " PLS")

    def usd(value):
        return f"~${price*value:,.3f}" if price and value is not None else "-"

    def clip(text, limit):
        text = clean(text)
        return text if len(text) <= limit else text[:limit-3] + "..."

    put(0, 1, "PULSECHAIN  /  ValidatorWatch", "accent")
    put(0, 33, summary.get("title", "Unknown").upper(), summary.get("level"))
    clock = time.strftime("%H:%M:%S local", time.localtime(now)) + time.strftime("   %H:%M UTC", time.gmtime(now))
    put(0, width-len(clock)-2, clock, "bold")
    alerts = summary.get("alerts", [])
    priority = summary.get("attestation_alerts", {})
    message = alerts[0] if alerts else summary.get("headline", "")
    if summary.get("level") != "crit":
        message = next(iter(priority), message)
    extra = f"   (+{len(alerts)-1} more, press D)" if len(alerts) > 1 else ""
    put(1, 1, clip(message, width-len(extra)-4) + extra, priority.get(message, summary.get("level")))

    # Three equal-width cards per row. Expand numerals and line spacing only
    # when the terminal has spare cells, keeping a safe final column.
    size = (width-5)//3
    top = 3
    hero = 15 if height >= 46 else 10
    middle = top + hero + 1
    lower = middle + (height - middle - 2)//2
    footprint = [(top,hero), (middle,lower-middle-1), (lower,height-lower-2)]

    def box(row, col, name):
        y, h = footprint[row]
        x = 1 + col*(size+1)
        border = "+" + "-"*(size-2) + "+"
        put(y,x,border,"border")
        put(y+h-1,x,border,"border")
        for dy in range(1,h-1):
            put(y+dy,x,"|","border")
            put(y+dy,x+size-1,"|","border")
        put(y+1,x+2,name.upper(),"accent")
        return y,x,h

    def hero_card(col, title, value, level, caption):
        y,x,h = box(0,col,title)
        digits = big_digits(value, size-4, h-5, half_blocks)
        for i, line in enumerate(digits):
            put(y+2+(h-5-len(digits))//2+i, x+(size-len(line))//2, line, level)
        caption = clip(caption,size-4)
        put(y+h-2,x+(size-len(caption))//2,caption,"bold")

    def table(row,col,title,entries):
        y,x,h = box(row,col,title)
        step = (h-4)/max(1, len(entries)-1)
        for i,(label,value,level) in enumerate(entries[:h-3]):
            offset = 2 + round(i*step)
            value = clip(value, size-len(label)-5)
            put(y+offset,x+2,label)
            put(y+offset,x+size-2-len(value),value,level)

    if private:
        hero_card(0, "Scheduled validators", "Hidden", "bold", "Privacy mode")
    else:
        hero_card(0, "Scheduled validators", fmt(count), count_level,
                  ("Expected " + fmt(expected) + "  /  " if expected and expected != count else "") +
                  "Pending " + fmt(fleet.get("accounts",{}).get("pending")))
    caption = timing.get("reason") or ("Since submission" if last else "Waiting for data")
    hero_card(1, "Last attestation  m:ss", elapsed, timing.get("level"), caption)
    inclusion = votes.get("Inclusion")
    hero_card(2, "Inclusion  %", f"{inclusion:g}" if inclusion is not None else "-",
              metrics.get("vote_levels", {}).get("Inclusion", "unknown"), "Since launch")
    disk = min((d for d in host.get("disks",[]) if d.get("scope") == "host"),
               key=lambda d:d.get("free_pct") if d.get("free_pct") is not None else 101, default={})
    host_rows = [
        ("CPU", fmt(host.get("cpu",{}).get("percent"),"%"),host.get("cpu",{}).get("level")),
        ("Memory",fmt(host.get("memory",{}).get("percent"),"%"),host.get("memory",{}).get("level")),
        ("Disk free",disk.get("free_label") or "-",disk.get("level")),
        ("Updates",fmt(updates.get("updates")),"notice" if updates.get("reboot") else ""),
        ("Uptime",host.get("uptime_label") or "-","bold")]
    io = host.get("disk_io", {})
    if io.get("state") == "ready" and footprint[1][1] >= 9:
        rates = f"{fmt(io['read_mbps'])}/{fmt(io['write_mbps'])}"
        if len(rates) <= size - 17:
            host_rows.insert(3, ("R/W MB/s", rates, ""))
    table(1,0,"Host",host_rows)
    rows = [(k,fmt(votes.get(k),"%"),metrics.get("vote_levels", {}).get(k, "unknown")) for k in ("Source","Target","Head")]
    rows += [("Latest epoch",fmt(metrics.get("last_inclusion"),"%"),vote_level(metrics.get("last_inclusion"))),
             ("Missed 24h",(str(activity["missed"]) if private else f"{activity['missed']}/{activity['duties']}") if activity.get("samples") else "-",
              "warn" if activity.get("missed") else "")]
    table(1,1,"Voting",rows)
    if private:
        table(1,2,"Consensus balance",[
            ("Balance", "Hidden", ""), ("USD", "Hidden", ""),
            ("Voting/day", "Hidden", ""), ("USD/day", "Hidden", ""),
            ("Est. APY",fmt(metrics.get("apy"),"%"),"bold")])
    else:
        balance, daily = metrics.get("balance"), metrics.get("daily")
        table(1,2,"Consensus balance",[
            ("Balance",money(balance),"bold"),("USD",usd(balance),""),
            ("Voting/day",money(daily),"bold"),("USD/day",usd(daily),""),
            ("Est. APY",fmt(metrics.get("apy"),"%"),"bold")])
    table(2,0,"Containers",[(clip(c["title"],14), c.get("status_label") or c.get("status") or "-", c.get("level")) for c in cards[:5]])
    rows = []
    for key, title in (("geth","Geth"),("beacon","Beacon"),("mev","MEV-Boost")):
        item = chain.get(key,{})
        rows.append((title,item.get("summary") or "-",item.get("level")))
        if key != "mev":
            rows.append((title+" peers",fmt(item.get("peers")),"bold"))
    table(2,1,"Chain",rows)
    totals = activity.get("month",{})
    verified = containers.get("verified") or {}
    duty_rows = [
        ("Blocks 30d",chain_count(verified.get("blocks"),"block",0),"bold"),
        ("Memberships 30d",chain_count(verified.get("sync"),"committee",0),"bold"),
        ("Active now",fmt(activity.get("sync")),"ok" if activity.get("sync") else "")]
    # Keep live assignments on the main panel too. Local observations are
    # always available in Details when this panel needs the room.
    outlook = {} if private else (client.get("outlook") or {})
    for kind, label in (("blocks", "Block proposal"), ("sync", "Sync committee")):
        duty = outlook.get(kind, {})
        left = duty_countdown(duty, now)
        if left:
            duty_rows.extend([(label + " in", left, "ok"),
                              ("Avg interval", duty.get("average", "-"), "")])
    room = footprint[2][1] - 3
    title = "Validator duties"
    if len(duty_rows) > room:
        # Group sync activity with the title on the shortest dashboards.
        duty_rows.pop(2)
        title = "Duties  |  Sync active " + fmt(activity.get("sync"))
    if len(duty_rows) + 2 <= room:
        duty_rows.extend([
            ("Local submitted",fmt(totals.get("submitted",0)) if activity else "-",""),
            ("Local failed",fmt(totals.get("failed",0)) if activity else "-","warn" if totals.get("failed") else "")])
    table(2,2,title,duty_rows)
    put(height-1,1,"D details   Space / Tab pages   P " + ("show" if private else "hide") + " private data   A motion   R refresh   Q quit","bold")
    return output


def display_level(level, overall):
    """Tint neutral text and outlines on Down, preserving individual health colors."""
    if overall == "crit" and level in (None, "", "bold", "unknown", "border"):
        return "crit"
    return level


def interactive(screen, port, private):
    import curses
    try:
        curses.curs_set(0)
    except curses.error:
        pass
    screen.keypad(True)
    screen.timeout(250)
    colors = {"bold": curses.A_BOLD}
    if curses.has_colors():
        curses.start_color()
        for i, (level, color) in enumerate([("ok", 2), ("notice", 154 if curses.COLORS >= 256 else 6),
                                            ("warn", 3), ("crit", 1), ("accent", 45 if curses.COLORS >= 256 else 6),
                                            ("border", 67 if curses.COLORS >= 256 else 4)], 1):
            if color < curses.COLORS and i < curses.COLOR_PAIRS:
                curses.init_pair(i, color, 0)
                colors[level] = curses.color_pair(i) | (0 if level == "border" else curses.A_BOLD)

    # Bright gold for proposals and turquoise for live committee service.
    # Low-color SSH terminals reuse basic colors and monochrome keeps bold.
    for i, (name, color) in enumerate((("gold", 220), ("aqua", 51)), 7):
        colors[name] = colors.get("warn" if name == "gold" else "accent", curses.A_BOLD)
        if curses.has_colors() and curses.COLORS >= 256 and i < curses.COLOR_PAIRS:
            curses.init_pair(i, color, 0)
            colors[name] = curses.color_pair(i) | curses.A_BOLD

    # Keep keyboard navigation and quit responsive even during an API timeout.
    wake = threading.Event()
    state = [private, None, "Connecting..."]

    def poll():
        while True:
            wake.clear()
            mode = private
            try:
                data = fetch(port, mode)
                result = [data, ""]
            except Exception:
                result = [None, f"Cannot read 127.0.0.1:{port}. Check ValidatorWatch. Retrying..."]
            if mode == private:
                state[:] = [mode, *result]
            wake.wait(10)

    threading.Thread(target=poll, daemon=True).start()
    index = 0
    details = False
    motion = True
    layout = None
    while True:
        h, w = screen.getmaxyx()
        source, data, error = state
        if source != private:
            data, error = None, "Refreshing..."
        fits = data and board_fits(data, w, h)
        board = fits and not details
        duties = active_duties(data)
        banner = any(duties) and w >= 20 and h >= 5
        # Reuse the input loop clock. Animation never triggers an API request.
        frame = int(time.monotonic()*4) if motion and banner else None
        extra = int(banner and not board)
        # Update the elapsed attestation timer between API polls.
        key = (id(data), private, w, h, error, int(time.time()), board)
        if layout != key:
            if board:
                encoding = getattr(screen, "encoding", sys.stdout.encoding) or ""
                cells = dashboard_lines(data, w, h, time.time(), encoding.lower().replace("-", "") == "utf8", private=private)
                views = [("Dashboard", [])]
            else:
                views = pages(data, private, w, h-extra, banner=banner) if data else [("Connection", [(error, "warn")])]
            layout = key
        index %= len(views)
        title, rows = views[index]
        summary = data["summary"] if data else {}
        screen.erase()

        def draw(y, text, level="", x=0):
            if 0 <= y < h and w > 1:
                try:
                    attr = colors.get(display_level(level, summary.get("level")), colors.get(level, 0))
                    if board and re.fullmatch(r"[#^_ ]+", text) and hasattr(curses, "A_REVERSE"):
                        for run in re.finditer(r"#+|\^+|_+", text):
                            marker, n = run[0][0], len(run[0])
                            glyph = {"#": " ", "^": "▀", "_": "▄"}[marker]
                            style = attr | curses.A_REVERSE if marker == "#" else attr
                            screen.addnstr(y, x+run.start(), glyph*n, n, style)
                    else:
                        screen.addnstr(y, x, clean(text), w - 1 - x, attr)
                except curses.error:
                    pass  # A resize can occur during drawing.

        if board:
            for y, x, text, level in cells:
                draw(y, text, level, x)
        elif h < 4 or w < 20:
            draw(0, "Resize / q quits")
        else:
            head = "ValidatorWatch | " if w >= 60 else ""
            draw(0, f"{head}{summary.get('title','-')} {index+1}/{len(views)} {title}", summary.get("level"))
            stamp = time.strftime("%H:%M:%S local  ") if w >= 45 else ""
            draw(1, stamp + time.strftime("%H:%M UTC", time.gmtime()) + (" PRIVATE" if private else " VISIBLE"))
            for y, (line, level) in enumerate(rows, 2+extra):
                if isinstance(level, tuple):
                    split, lc, rc = level
                    draw(y, line[:split], lc)
                    draw(y, "|", "", split+1)
                    draw(y, line[split+3:], rc, split+3)
                else:
                    draw(y, line, level)
            draw(h-1, "q quit  <> page  p privacy  Arrows/Space/Tab cycle  r refresh" if w >= 61
                 else "q quit <> page p hide" if not private else "q quit <> page p show", "bold")
            if banner and w >= 88:
                draw(h-1, "A motion", "bold", 62)
            if fits:
                draw(h-1, "D dashboard", "accent", w-15)
        if banner:
            for x, glyph, shade in duty_banner(duties, w, frame):
                draw(2, glyph, shade, x)
            if board and frame is not None and summary.get("level") != "crit":
                for y, x, glyph, shade in duty_lights(cells, frame if duties[0] else frame//2, duties[0]):
                    draw(y, glyph, shade, x)
        screen.refresh()
        key = screen.getch()
        if key in (ord("q"), ord("Q"), 3, 27):
            return
        if key in (curses.KEY_LEFT, curses.KEY_UP, curses.KEY_PPAGE, curses.KEY_BTAB, ord("<")):
            if board:
                details = True
            index -= 1
        elif key in (curses.KEY_RIGHT, curses.KEY_DOWN, curses.KEY_NPAGE, 9, 32, ord(">")):
            if board:
                details, index = True, 0
            else:
                index += 1
        elif key in (ord("d"), ord("D")) and fits:
            details = not details
            index = 0
        elif key in (ord("a"), ord("A")):
            motion = not motion
        elif key in (ord("p"), ord("P")):
            private = not private
            index = 0
            state[:] = [private, None, "Refreshing..."]
            wake.set()
        elif key in (ord("r"), ord("R")):
            wake.set()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=default_port())
    parser.add_argument("--once", action="store_true", help="Print one snapshot and exit")
    visibility = parser.add_mutually_exclusive_group()
    visibility.add_argument("--private", action="store_true", help="Hide addresses, counts, balances and logs")
    visibility.add_argument("--show", dest="private", action="store_false", help="Show details (default)")
    parser.set_defaults(private=False)
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("Invalid port")
    if args.once or not (sys.stdout.isatty() and sys.stdin.isatty()):
        try:
            data = fetch(args.port, args.private)
        except Exception:
            sys.exit(f"Cannot read ValidatorWatch on 127.0.0.1:{args.port}")
        print("ValidatorWatch |", clean(data["summary"].get("title", "-")), clean(data.get("generated_at", "")))
        for title, rows in pages(data, args.private, shutil.get_terminal_size().columns, 100000, columns=False):
            print("==", title, "==")
            for line, _ in rows:
                print(line)
        return
    import curses
    try:
        curses.wrapper(interactive, args.port, args.private)
    except KeyboardInterrupt:
        pass
    except curses.error:
        sys.exit("Use a supported TERM or run validatorwatch --once")


if __name__ == "__main__":
    main()
