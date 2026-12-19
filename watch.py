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


def sections(data, private):
    host, chain = data.get("host", {}), data.get("chain", {})
    containers, network = data.get("containers", {}), data.get("network", {})
    cards = containers.get("containers", [])
    summary, fleet = data["summary"], containers.get("fleet", {})
    maintenance = host.get("maintenance", {})
    total = fmt(fleet.get("count"))
    if fleet.get("expected"):
        total += "/" + str(fleet["expected"])
    lines = [("! " + msg, "notice" if msg == summary.get("reboot_notice") else "warn")
             for msg in summary.get("alerts", [])]
    lines += [("Scheduled " + total + "   " + (host.get("os", {}).get("name") or "System") + " updates " + fmt(maintenance.get("updates")), "bold"),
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
        elapsed = f"{age//60}m {age%60}s ago" if age is not None else "-"
        rows = [("Epoch " + fmt(m.get("epoch")) + "  Scheduled " + fmt(m.get("count")) +
                 "  Pending " + fmt(accounts.get("pending")), "bold")]
        for key in ("Inclusion", "Source", "Target", "Head"):
            pct = m.get("votes", {}).get(key)
            rows.append((f"{key:<12} {fmt(pct, '%')} since launch",
                         "" if pct is None else "warn" if pct <= 90 else "ok"))
        rows += [("Balance      " + money(m.get("balance")), ""),
                 ("Voting/day   " + money(m.get("daily")), ""),
                 ("Voting APY   " + fmt(m.get("apy"), "%") + "  Last attestation " + elapsed, "")]
        if activity.get("samples"):
            rows.append((f"Missed 24h   {activity['missed']}/{activity['duties']} observed", "bold"))
        if activity:
            totals = activity["totals"]
            rows += [(f"Blocks       {totals.get('chosen',0)} scheduled  {totals.get('submitted',0)} submitted  "
                      f"{totals.get('failed',0)} failed", ""),
                     ("Sync committee: " + fmt(activity.get("sync")) + " active  Total: " + fmt(activity.get("committee_periods")) + " periods", "")]
            for event in activity["recent"]:
                rows.append((time.strftime("%m-%d %H:%M UTC", time.gmtime(event["at"])) +
                             f"  {event['kind']} #{event['index']}", "warn" if event["kind"] == "failed" else "ok"))
            rows.extend((f"Epoch {r['epoch']}  missed {r['missed']}/{r['duties']}", "warn") for r in activity["history"])
        yield card["title"], rows
    if not private:
        for wallet in containers.get("wallets", []):
            eta = wallet.get("eta", {})
            estimate = {"ready": "Target reached", "learning": "Learning (1h minimum)",
                        "flat": "No net growth", "distant": "Over 100 years"}.get(eta.get("state"), "-")
            if eta.get("state") == "estimate":
                estimate = f"~{eta['days']:.1f} days, " + time.strftime("%Y-%m-%d UTC", time.gmtime(eta["at"]))
            yield "Fees", [(wallet["owners"], "bold"), (wallet["address"], ""),
                           (money(wallet.get("balance")), ""), (fmt(wallet.get("percent"), "%") +
                            " toward 32M PLS  Remaining " + money(wallet.get("remaining")), ""), ("ETA " + estimate, "")]
        for card in cards:
            if card.get("logs"):
                yield card["title"] + " logs", [(row["text"], {"error":"crit", "warn":"warn"}.get(row.get("level")))
                                                for row in reversed(card["logs"])]


def pages(data, private, width, height, *, columns=True):
    # Wrap at the actual terminal boundary and reserve title, clock and controls.
    width, room = max(1, width - 1), max(1, height - 3)
    result = []
    groups = list(sections(data, private))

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
                                            ("warn", 3), ("crit", 1)], 1):
            if color < curses.COLORS and i < curses.COLOR_PAIRS:
                curses.init_pair(i, color, 0)
                colors[level] = curses.color_pair(i) | curses.A_BOLD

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
    layout = None
    while True:
        h, w = screen.getmaxyx()
        source, data, error = state
        if source != private:
            data, error = None, "Refreshing..."
        # Update the elapsed attestation timer between API polls.
        key = (id(data), private, w, h, error, int(time.time()))
        if layout != key:
            views = pages(data, private, w, h) if data else [("Connection", [(error, "warn")])]
            layout = key
        index %= len(views)
        title, rows = views[index]
        summary = data["summary"] if data else {}
        screen.erase()

        def draw(y, text, level="", x=0):
            if 0 <= y < h and w > 1:
                try:
                    screen.addnstr(y, x, clean(text), w - 1 - x, colors.get(level, 0))
                except curses.error:
                    pass  # A resize can occur during drawing.

        if h < 4 or w < 20:
            draw(0, "Resize / q quits")
        else:
            head = "ValidatorWatch | " if w >= 60 else ""
            draw(0, f"{head}{summary.get('title','-')} {index+1}/{len(views)} {title}", summary.get("level"))
            stamp = time.strftime("%H:%M:%S local  ") if w >= 45 else ""
            draw(1, stamp + time.strftime("%H:%M UTC", time.gmtime()) + (" PRIVATE" if private else " VISIBLE"))
            for y, (line, level) in enumerate(rows, 2):
                if isinstance(level, tuple):
                    split, lc, rc = level
                    draw(y, line[:split], lc)
                    draw(y, "|", "", split+1)
                    draw(y, line[split+3:], rc, split+3)
                else:
                    draw(y, line, level)
            draw(h-1, "q quit  <> page  p privacy  Arrows/Space/Tab cycle  r refresh" if w >= 61
                 else "q quit <> page p hide" if not private else "q quit <> page p show", "bold")
        screen.refresh()
        key = screen.getch()
        if key in (ord("q"), ord("Q"), 3, 27):
            return
        if key in (curses.KEY_LEFT, curses.KEY_UP, curses.KEY_PPAGE, curses.KEY_BTAB, ord("<")):
            index -= 1
        elif key in (curses.KEY_RIGHT, curses.KEY_DOWN, curses.KEY_NPAGE, 9, 32, ord(">")):
            index += 1
        elif key == ord("p"):
            private = not private
            index = 0
            state[:] = [private, None, "Refreshing..."]
            wake.set()
        elif key == ord("r"):
            wake.set()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=default_port())
    parser.add_argument("--once", action="store_true", help="Print one snapshot and exit")
    parser.add_argument("--show", action="store_true", help="Include addresses and logs")
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("Invalid port")
    if args.once or not (sys.stdout.isatty() and sys.stdin.isatty()):
        try:
            data = fetch(args.port, not args.show)
        except Exception:
            sys.exit(f"Cannot read ValidatorWatch on 127.0.0.1:{args.port}")
        print("ValidatorWatch |", clean(data["summary"].get("title", "-")), clean(data.get("generated_at", "")))
        for title, rows in pages(data, not args.show, shutil.get_terminal_size().columns, 100000, columns=False):
            print("==", title, "==")
            for line, _ in rows:
                print(line)
        return
    import curses
    try:
        curses.wrapper(interactive, args.port, not args.show)
    except KeyboardInterrupt:
        pass
    except curses.error:
        sys.exit("Use a supported TERM or run validatorwatch --once")


if __name__ == "__main__":
    main()
