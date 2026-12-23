"""Your plan's usage limits, as Claude Code reports them to its status line.

Claude Code passes `rate_limits.five_hour` and `rate_limits.seven_day` (percent
used, 0-100, and the reset time in epoch seconds) to the status line command on
stdin. That is the only source used: no login cookie, token or network request.
Only those numbers are kept, in limits.json in the private data folder's status folder, the
one folder the sandboxed menu bar app and tray are allowed to read (with summary.json beside it, and
report.json where the app shows the report).

Several Claude Code sessions can run at once, and an idle one may report older
figures. Within one limit window usage only goes up, so the highest figure for
that window is kept; a later window replaces an earlier one.
"""

from __future__ import annotations

import json
import math
import os
import re
import sys
import time
from datetime import datetime
from pathlib import Path

from .cycles import fmt_times
from .files import write_atomic

WINDOWS = ("five_hour", "seven_day")
LABELS = {"five_hour": "5h", "seven_day": "7d"}
FILE = "limits.json"
# The lock stays in the data folder itself: only writers use it, and the sandboxed readers need not see it.
LOCK = ".limits.lock"
SUMMARY = "summary.json"
STATUS = "status"
SAME_WINDOW_SECONDS = 120

# Colour bands: below 50% fine, 50-75% watch, 75-90% close, 90% and over critical.
BANDS = ((50, "good"), (75, "warning"), (90, "serious"), (float("inf"), "critical"))
ANSI = {"good": "38;5;34", "warning": "38;5;178", "serious": "38;5;208", "critical": "38;5;196"}


def band(used: float) -> str:
    return next(name for limit, name in BANDS if used < limit)


MAX_EPOCH = 32_503_680_000       # year 3000: later than any real reset, and still formattable on every OS
MS_FROM = 100_000_000_000        # seconds up to here are year 5138; a bigger number is milliseconds
# How far ahead a window's reset can really be (a little more than the window itself).
HORIZON = {"five_hour": 6 * 3600, "seven_day": 8 * 86400}


def _epoch_seconds(value: float) -> int | None:
    """A reset time in epoch seconds. Milliseconds are converted; anything not a sane date is refused."""
    if not math.isfinite(value) or value <= 0:
        return None
    if value >= MS_FROM:
        value /= 1000
    return int(value) if value <= MAX_EPOCH else None


def _window(value) -> dict | None:
    if not isinstance(value, dict):
        return None
    try:
        used, resets = float(value["used_percentage"]), float(value["resets_at"])
    except (KeyError, TypeError, ValueError, OverflowError):
        return None
    resets = _epoch_seconds(resets)
    if not (math.isfinite(used) and 0 <= used <= 1000) or resets is None:
        return None
    return {"used_percentage": round(used, 1), "resets_at": resets}


def merge(old: dict | None, rate_limits, now: float) -> dict | None:
    """Combine stored limits with newly reported ones. Returns None if nothing new was reported."""
    out = {}
    for w, v in (old or {}).items():
        stored = _window(v) if w in WINDOWS else None  # re-read, so an old millisecond value is repaired
        # A stored reset impossibly far ahead would make every correct report look "older": forget it.
        if stored and stored["resets_at"] <= now + HORIZON[w]:
            out[w] = stored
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


def status_dir(ddir: Path) -> Path:
    """Where the two display files are kept: a folder of their own, so a sandbox can be given that and nothing else."""
    return ddir / STATUS


def write_status(ddir: Path, name: str, text: str) -> None:
    """Write limits.json or summary.json in the status folder (made private if it is new).

    Older versions kept these two files in the data folder itself, where the sandboxed readers
    could also reach everything else. The old copy is removed once the new one is in place, so no
    stale figures are left behind and nothing reads them (only these two exact names are touched)."""
    folder = status_dir(ddir)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    write_atomic(folder / name, text)
    (ddir / name).unlink(missing_ok=True)


def read(ddir: Path) -> dict:
    try:
        data = json.loads((status_dir(ddir) / FILE).read_text(encoding="utf-8"))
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
    ddir.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(ddir / LOCK, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        _lock(fd)
        try:
            merged = merge(read(ddir), rate_limits, time.time() if now is None else now)
            if merged is not None:
                write_status(ddir, FILE, json.dumps(merged, sort_keys=True) + "\n")
            return merged
        finally:
            if sys.platform == "win32":  # Windows releases a lock on close only "eventually"
                import msvcrt
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    finally:
        os.close(fd)


def _paint(text: str, used: float, colour: bool) -> str:
    return f"\033[{ANSI[band(used)]}m{text}\033[0m" if colour else text


def _plain(text, limit: int = 40) -> str:
    """Text from a file or Claude Code, safe to print in a terminal: no control characters
    (escape sequences could restyle or rewrite the user's terminal), and not too long."""
    return re.sub(r"[\x00-\x1f\x7f-\x9f]", "", str(text))[:limit]


def status_text(session: dict, ddir: Path, now: float | None = None, colour: bool = True) -> str:
    """The line Claude Code shows under the prompt."""
    now = time.time() if now is None else now
    parts = []
    model = (session.get("model") or {}).get("display_name") if isinstance(session.get("model"), dict) else None
    if model:
        parts.append(_plain(model))  # no terminal escape codes
    ctx = (session.get("context_window") or {}).get("used_percentage") if isinstance(
        session.get("context_window"), dict) else None
    if isinstance(ctx, (int, float)) and not isinstance(ctx, bool) and math.isfinite(ctx):
        parts.append(f"ctx {ctx:.0f}%")
    stored = read(ddir)
    for w in WINDOWS:
        win = _window(stored.get(w))
        if win and win["resets_at"] > now:
            used = win["used_percentage"]
            try:
                reset = datetime.fromtimestamp(win["resets_at"]).strftime("%H:%M" if w == "five_hour" else "%a %H:%M")
            except (OSError, OverflowError, ValueError):  # a time this computer cannot show: leave it out
                reset = None
            parts.append(f"{LABELS[w]} {_paint(f'{used:.0f}%', used, colour)}" + (f" (resets {reset})" if reset else ""))
    try:
        s = json.loads((status_dir(ddir) / SUMMARY).read_text(encoding="utf-8"))
        cost = f"${s['cost']:,.0f} this cycle at API prices"
        # The cost so far against the plan's price: a projection is not used, so it stays true early in a cycle.
        price = s.get("plan_usd")
        so_far = s["ratio_so_far"] if "ratio_so_far" in s else (s["cost"] / price if price else None)
        if so_far:
            cost += f" ({fmt_times(so_far)} {_plain(s.get('plan') or 'plan')})"
        parts.append(cost)
    except (OSError, ValueError, KeyError, TypeError, ZeroDivisionError):
        pass
    return " · ".join(parts)
