"""`claude-api-cost doctor`: is everything set up and working? Only looks; changes nothing."""

from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

from . import __version__, background, config, limits, settings_edit
from .timeutil import parse_ts, utcnow

STALE_MINUTES = 20  # the job rewrites the report at least every 10 minutes


def _ago(seconds: float) -> str:
    minutes = max(int(seconds // 60), 0)
    if minutes < 2:
        return "just now" if minutes == 0 else "a minute ago"
    if minutes < 120:
        return f"{minutes} minutes ago"
    return f"{minutes // 60} hours ago" if minutes < 48 * 60 else f"{minutes // 1440} days ago"


def job_loaded() -> bool:
    """Whether this system's scheduler has the refresh job."""
    if sys.platform == "win32":
        from . import windows
        return windows.task_exists()
    if sys.platform.startswith("linux"):
        from . import linux
        return linux._try("is-active", linux.TIMER) is None
    return background._loaded(background.REFRESH_LABEL)


def _job(_ddir: Path):
    try:
        loaded = job_loaded()
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f"could not ask whether it is loaded ({exc})"
    return loaded, "loaded" if loaded else ("not loaded. Run: claude-api-cost start (without it, run "
                                            "`claude-api-cost refresh` every minute yourself, e.g. from cron)")


def _settings(ddir: Path):
    if not config.config_path(ddir).exists():
        return False, "no config.json yet. Run: claude-api-cost init"
    cfg = config.load_config(ddir)  # a wrong value raises ValueError, which names it
    if cfg["subscription"].get("usd_per_month") is None:
        return True, "fine (set subscription.usd_per_month in config.json to compare with what you pay)"
    return True, "fine"


def _transcripts(ddir: Path):
    try:
        cfg = config.load_config(ddir)
    except ValueError:
        return None  # already reported
    folders = [p for p, _account in config.claude_code_sources(cfg)]
    missing = [str(p) for p in folders if not p.is_dir()]
    if missing:
        return False, f"folder not found: {', '.join(missing)}"
    if not folders:
        return False, "none found. Use Claude Code once on this computer, or set claude_code_sources in config.json"
    return True, ", ".join(str(p) for p in folders)


def _report(ddir: Path):
    try:
        age = time.time() - (ddir / config.REPORT_NAME).stat().st_mtime
    except OSError:
        return False, "not written yet. Run: claude-api-cost refresh --verbose"
    return age < STALE_MINUTES * 60, f"written {_ago(age)}"


def _last_error(ddir: Path):
    try:
        text = (ddir / config.ERROR_NAME).read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return True, "worked"
    return False, f"failed: {limits._plain(text.splitlines()[-1] if text else 'no details', 300)}"


def _status_line(_ddir: Path):
    try:
        line = settings_edit.load(background.settings_path())[1].get("statusLine")
    except (settings_edit.SettingsError, AttributeError) as exc:
        return False, f"could not read Claude Code's settings: {exc}"
    if background.is_ours(line):
        return True, "set"
    return False, ("Claude Code uses a different one, so there are no limit figures. To use this tool's: "
                   "claude-api-cost start --replace-statusline" if line else "not set. Run: claude-api-cost start")


def _limits(ddir: Path):
    at = limits.read(ddir).get("updated_at")
    if not isinstance(at, (int, float)):
        return None if not background.statusline_is_ours() else (True, "none yet; they come with your next Claude Code reply")
    return True, f"last reported {_ago(time.time() - at)}"


def _prices(ddir: Path):
    try:
        last = json.loads((ddir / "price_history.json").read_text(encoding="utf-8")).get("last_successful_check")
    except FileNotFoundError:
        last = None
    except (OSError, ValueError, AttributeError):
        return False, "price_history.json can't be read. Delete it and run: claude-api-cost update-prices"
    if not last:
        return False, "never confirmed (the built-in ones are used). Run: claude-api-cost update-prices"
    age = (utcnow() - parse_ts(last)).total_seconds()
    return age < 7 * 86400, f"confirmed {_ago(age)}" + ("" if age < 7 * 86400 else ". Run: claude-api-cost update-prices")


CHECKS = (("Settings", _settings), ("Transcripts", _transcripts), ("Background job", _job), ("Last refresh", _last_error),
          ("Report", _report), ("Prices", _prices), ("Status line", _status_line), ("Limits", _limits))


def run(ddir: Path) -> int:
    """Print one line per check. Returns 0 if all is well, 1 if something needs attention."""
    print(f"claude-api-cost {__version__}, data folder {ddir}")
    bad = 0
    for name, check in CHECKS:
        try:
            result = check(ddir)
        except Exception as exc:  # one odd file must not hide the other answers
            result = False, str(exc)
        if result is None:
            continue
        ok, text = result
        bad += not ok
        print(f"  {'ok ' if ok else 'BAD'}  {name + ':':<16}{text}")
    print("Everything is working." if not bad else f"{bad} thing{'s' if bad > 1 else ''} to look at.")
    return 1 if bad else 0
