"""Claude statusLine and read-only Codex usage sampling."""
from datetime import datetime
import json
import os
from pathlib import Path
import sys
import time

import mgr_hc as hc
from mgr_portfolio import STATE, load, stamp, write

CLAUDE = STATE / "claude-usage.json"
CONTEXT = STATE / "context.json"


def record_context(data):
    address = os.getenv("HC_TERMINAL_ID")
    ref = load(STATE / "current.json", {}).get("ref")
    if ref and address == ref.split("@")[0]:
        used = (data.get("context_window") or {}).get("used_percentage")
        write(CONTEXT, dict(ref=ref, at=stamp(), used_percentage=used))


def context_percent(ref):
    try:
        sample = load(CONTEXT, {})
        if not ref or not hc.REF.fullmatch(ref) or sample.get("ref") != ref:
            return None
        if datetime.fromisoformat(sample["at"]).timestamp() * 1000 < int(ref.split("@")[1]):
            return None
        used = sample.get("used_percentage")
        if type(used) in (float, int) and 0 <= used < float("inf"):
            return used
    except hc.ERRORS:
        pass
    return None


def windows(limits, observed):
    rows = []
    for name, minutes in (("five_hour", 300), ("seven_day", 10080), ("primary", None), ("secondary", None)):
        entry = limits.get(name)
        if not isinstance(entry, dict):
            continue
        reset = entry.get("resets_at")
        used = entry.get("used_percentage", entry.get("used_percent"))
        period = minutes or entry.get("window_minutes")
        if not isinstance(reset, (float, int)) or not isinstance(used, (float, int)) or not period:
            continue
        rows.append(dict(minutes=period, used_percent=used if reset > time.time() else None,
                         resets_at=stamp(reset), observed_at=observed))
    return dict(state="ok" if any(r["used_percent"] is not None for r in rows) else "unknown",
                observed_at=observed, windows=rows)


def codex():
    folder = Path(os.getenv("CODEX_HOME") or Path.home() / ".codex") / "sessions"
    paths = sorted(folder.glob("*/*/*/rollout-*.jsonl"), key=lambda p: p.stat().st_mtime)
    for path in reversed(paths[-5:]):
        with path.open("rb") as f:
            f.seek(max(0, path.stat().st_size - 2**20))
            for line in reversed(f.readlines()):
                if b'"token_count"' not in line:
                    continue
                try:
                    row = json.loads(line)
                    payload = row["payload"]
                    if payload.get("type") == "token_count" and payload.get("rate_limits"):
                        at = datetime.fromisoformat(row["timestamp"].replace("Z", "+00:00"))
                        return windows(payload["rate_limits"], stamp(at.timestamp()))
                except hc.ERRORS:
                    continue
    return windows({}, None)


def usage():
    result = {}
    for key in ("claude", "codex"):
        try:
            result[key] = codex() if key == "codex" else windows(**load(CLAUDE, {}))
        except hc.ERRORS:
            result[key] = windows({}, None)
    return result


if __name__ == "__main__":
    os.umask(0o077)
    data = json.load(sys.stdin)
    rates = data.get("rate_limits") or {}
    with hc.file_lock(STATE / "usage.lock"):
        write(CLAUDE, dict(limits=rates, observed=stamp()))
        try:
            record_context(data)
        except hc.ERRORS:
            pass
    print(" ".join(f"{w['minutes']}m {w['used_percent']}%" for w in windows(rates, stamp())["windows"]))
