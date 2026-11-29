"""Your plan's usage limits, as Claude Code reports them to its status line.

Claude Code passes `rate_limits.five_hour` and `rate_limits.seven_day` (percent
used, 0-100, and the reset time in epoch seconds) to the status line command on
stdin. That is the only source used: no login cookie, token or network request.
Only those numbers are kept, in limits.json in the private data folder.

Several Claude Code sessions can run at once, and an idle one may report older
figures. Within one limit window usage only goes up, so the highest figure for
that window is kept; a later window replaces an earlier one.
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
from datetime import datetime
from pathlib import Path

WINDOWS = ("five_hour", "seven_day")
LABELS = {"five_hour": "5h", "seven_day": "7d"}
FILE = "limits.json"
LOCK = ".limits.lock"
SUMMARY = "summary.json"
SAME_WINDOW_SECONDS = 120

# Colour bands: below 50% fine, 50-75% watch, 75-90% close, 90% and over critical.
BANDS = ((50, "good"), (75, "warning"), (90, "serious"), (float("inf"), "critical"))
ANSI = {"good": "38;5;34", "warning": "38;5;178", "serious": "38;5;208", "critical": "38;5;196"}


def band(used: float) -> str:
    return next(name for limit, name in BANDS if used < limit)


def _window(value) -> dict | None:
    if not isinstance(value, dict):
        return None
    try:
        used, resets = float(value["used_percentage"]), float(value["resets_at"])
    except (KeyError, TypeError, ValueError):
        return None
    if not (0 <= used <= 1000) or resets <= 0:
        return None
    return {"used_percentage": round(used, 1), "resets_at": int(resets)}


def merge(old: dict | None, rate_limits, now: float) -> dict | None:
    """Combine stored limits with newly reported ones. Returns None if nothing new was reported."""
    out = {w: v for w, v in (old or {}).items() if w in WINDOWS and _window(v)}
    reported = False
    for w in WINDOWS:
        new = _window((rate_limits or {}).get(w) if isinstance(rate_limits, dict) else None)
        if new is None:
            continue
        reported = True
        cur = out.get(w)
        if cur and abs(cur["resets_at"] - new["resets_at"]) <= SAME_WINDOW_SECONDS:
            new["used_percentage"] = max(new["used_percentage"], cur["used_percentage"])
            new["resets_at"] = max(new["resets_at"], cur["resets_at"])
        elif cur and cur["resets_at"] > new["resets_at"]:
            continue  # an older window, reported late by an idle session
        out[w] = new
    if not reported:
        return None
    out["updated_at"] = int(now)
    return out


def read(ddir: Path) -> dict:
    try:
        data = json.loads((ddir / FILE).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _lock(fd: int) -> None:
    """Exclusive lock on the lock file, released when it is closed."""
    if sys.platform == "win32":
        import msvcrt
        msvcrt.locking(fd, msvcrt.LK_LOCK, 1)  # retries for up to 10 seconds
    else:
        import fcntl
        fcntl.flock(fd, fcntl.LOCK_EX)


def record(ddir: Path, rate_limits, now: float | None = None) -> dict | None:
    """Store newly reported limits (only the numbers). Safe with several sessions at once."""
    from .dashboard import write_atomic

    ddir.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(ddir / LOCK, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        _lock(fd)
        try:
            merged = merge(read(ddir), rate_limits, time.time() if now is None else now)
            if merged is not None:
                write_atomic(ddir / FILE, json.dumps(merged, sort_keys=True) + "\n")
            return merged
        finally:
            if sys.platform == "win32":  # Windows releases a lock on close only "eventually"
                import msvcrt
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    finally:
        os.close(fd)


def _paint(text: str, used: float, colour: bool) -> str:
    return f"\033[{ANSI[band(used)]}m{text}\033[0m" if colour else text


def status_text(session: dict, ddir: Path, now: float | None = None, colour: bool = True) -> str:
    """The line Claude Code shows under the prompt."""
    now = time.time() if now is None else now
    parts = []
    model = (session.get("model") or {}).get("display_name") if isinstance(session.get("model"), dict) else None
    if model:
        parts.append(re.sub(r"[\x00-\x1f\x7f-\x9f]", "", str(model))[:40])  # no terminal escape codes
    ctx = (session.get("context_window") or {}).get("used_percentage") if isinstance(
        session.get("context_window"), dict) else None
    if isinstance(ctx, (int, float)):
        parts.append(f"ctx {ctx:.0f}%")
    stored = read(ddir)
    for w in WINDOWS:
        win = _window(stored.get(w))
        if win and win["resets_at"] > now:
            used = win["used_percentage"]
            reset = datetime.fromtimestamp(win["resets_at"]).strftime("%H:%M" if w == "five_hour" else "%a %H:%M")
            parts.append(f"{LABELS[w]} {_paint(f'{used:.0f}%', used, colour)} (resets {reset})")
    try:
        s = json.loads((ddir / SUMMARY).read_text(encoding="utf-8"))
        cost = f"${s['cost']:,.0f} this cycle at API prices"
        if s.get("ratio"):
            cost += f" ({s['ratio']:,.0f}× {s.get('plan') or 'plan'})"
        parts.append(cost)
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return " · ".join(parts)
