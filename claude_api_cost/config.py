"""Locations and user configuration (a small JSON file in the data directory)."""

from __future__ import annotations

import json
import math
import os
import sys
from pathlib import Path

APP = "claude-api-cost"

SAVED_STATUSLINE = "replaced-statusline.json"
REPORT_NAME = "report.html"
ERROR_NAME = "last_error.txt"
GROUPINGS = ("model", "project")  # what `report --by` offers

# Everything this tool ever writes in its data folder. Files being written are named
# .<name>.<pid>.tmp until they replace <name>. Deletion (uninstall, delete-data and the
# background jobs' self-cleaning) refuses a folder holding anything else.
DATA_FILES = frozenset({
    "config.json", "price_history.json", "price_history.tmp", "usage.sqlite", "usage.sqlite-journal",
    "usage.sqlite-wal", "usage.sqlite-shm", "report.html", "last_error.txt", "limits.json", ".limits.lock", ".refresh.lock",
    "summary.json", "app",
    # The one folder the sandboxed menu bar app and tray may read: limits.json, summary.json and (where an
    # app shows the report) report.json live in it (the first two names above are where older versions kept them, and are removed when the new ones are written).
    "status",
    # The status line the user had before --replace-statusline put ours in its place (restored on stop).
    SAVED_STATUSLINE,
    # Windows only: the background job's launcher, the program the task runs to start it (launcher.vbs
    # in versions up to 0.9.0) and the clean-up script that needs no Python, the tray program and the
    # lock that serialises copying the two programs, the tray's self-test files, the job definition while it is being
    # registered, and when the program (or Scoop's Python) went missing.
    "launcher.py", "claude-api-cost-job.exe", "launcher.vbs", "cleanup.ps1", "claude-api-cost-tray.exe", ".tray.lock",
    "selftest-probe.txt", "selftest-write.tmp", "task.xml", "program-missing-since", "python-missing-since",
})

DEFAULT_CONFIG = {
    # How many billing cycles to keep (the current one included). Older usage is
    # deleted from the database each time it is updated.
    "keep_cycles": 2,
    # How often an open report reloads itself (seconds). The background job updates
    # the report every 60 seconds.
    "refresh_seconds": 60,
    # Day of the month your billing cycle starts (1-31). If a month is shorter,
    # the cycle starts on that month's last day.
    "cycle_start_day": 1,
    # "local" uses this computer's time zone; otherwise an IANA name such as
    # "Europe/London" or "UTC".
    "timezone": "local",
    # Claude Code transcript folders to scan. Empty = auto-detect on this machine.
    # Each entry: {"path": "...", "account": "work"}
    "claude_code_sources": [],
    # Account label used for auto-detected Claude Code folders.
    "default_account": "default",
    # Model assumed for Claude.ai chat conversations when the export does not say
    # which model was used. Used both for token counting and for pricing.
    "chat_default_model": "claude-sonnet-5-5",
    # Enterprise estimate inputs. Seat price and minimum come from the price
    # history (claude.com/pricing); here you set how many seats you expect and
    # how many people's usage the measured usage represents.
    "enterprise": {
        "seats": 20,
        "usage_multiplier": 1.0,
    },
    # What you actually pay, to compare with the API-price value of your usage.
    # `init` fills in the plan name from Claude Code's login; you set the price
    # (e.g. 20 for Pro billed monthly, 17 for Pro billed annually).
    "subscription": {
        "plan": None,
        "usd_per_month": None,
    },
    # New releases, checked once a day against this tool's own repository: "notify" (the menu
    # bar / tray says so; you run `claude-api-cost update`), "auto" (the background job installs
    # them: this tool only), or "off" (never check).
    "updates": "notify",
}

PLAN_NAMES = {
    "claude_pro": "Claude Pro",
    "claude_max": "Claude Max",
    "claude_team": "Claude Team",
    "claude_enterprise": "Claude Enterprise",
}


def data_dir() -> Path:
    override = os.environ.get("CLAUDE_API_COST_HOME")
    if override:
        return Path(override).expanduser()
    home = Path.home()
    if sys.platform == "win32":
        # Local, not Roaming: usage data must not be copied to other computers by profile sync.
        base = Path(os.environ.get("LOCALAPPDATA") or home / "AppData" / "Local")
    elif sys.platform == "darwin":
        base = home / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_DATA_HOME") or home / ".local" / "share")
    return base / APP


def config_path(ddir: Path) -> Path:
    return ddir / "config.json"


class ConfigError(ValueError):
    """config.json is unreadable or a setting is wrong. The message says which file, key and value."""


def _number(value, integer: bool):
    """value as an int or float, or None. Numbers and numeric text ("20") are accepted; booleans are not."""
    if isinstance(value, bool):
        return None
    if isinstance(value, str):
        try:
            value = float(value.strip().lstrip("$"))
        except ValueError:
            return None
    if not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    if integer:
        return int(value) if value == int(value) else None
    return value


def _check(cfg: dict, path: Path, key: str, expected: str, ok, integer: bool = False, nullable: bool = False):
    """Coerce cfg[key] (a dotted name for nested settings) to a number that passes `ok`, or explain why not."""
    parent, _, leaf = key.rpartition(".")
    section = cfg[parent] if parent else cfg
    value = section.get(leaf)
    if value is None and nullable:
        return
    number = _number(value, integer)
    if number is None or not ok(number):
        raise ConfigError(f'{path}: "{key}" must be {expected}, not {json.dumps(value)}')
    section[leaf] = number


def _check_text(cfg: dict, path: Path, key: str, nullable: bool = False) -> None:
    parent, _, leaf = key.rpartition(".")
    value = (cfg[parent] if parent else cfg).get(leaf)
    if not (value is None and nullable) and not (isinstance(value, str) and value.strip()):
        raise ConfigError(f'{path}: "{key}" must be some text, not {json.dumps(value)}')
    if isinstance(value, str) and any(ord(ch) < 32 or 127 <= ord(ch) < 160 for ch in value):
        raise ConfigError(f'{path}: "{key}" must not contain control characters')


def validate(cfg: dict, path: Path) -> dict:
    """Check every setting and convert it to its proper type, so nothing later fails on a bad value."""
    for section in ("enterprise", "subscription"):
        if not isinstance(cfg.get(section), dict):
            raise ConfigError(f'{path}: "{section}" must be an object like {json.dumps(DEFAULT_CONFIG[section])}')
    _check(cfg, path, "keep_cycles", "a whole number, 1 or more", lambda n: n >= 1, integer=True)
    _check(cfg, path, "refresh_seconds", "a whole number of seconds, 1 or more", lambda n: n >= 1, integer=True)
    _check(cfg, path, "cycle_start_day", "a day of the month from 1 to 31", lambda n: 1 <= n <= 31, integer=True)
    _check(cfg, path, "enterprise.seats", "a whole number of seats, 0 or more", lambda n: n >= 0, integer=True)
    _check(cfg, path, "enterprise.usage_multiplier", "a number, 0 or more", lambda n: n >= 0)
    _check(cfg, path, "subscription.usd_per_month", "a price of 0 or more (for example 20), or null",
           lambda n: n >= 0, nullable=True)
    for key in ("timezone", "default_account", "chat_default_model"):
        _check_text(cfg, path, key)
    _check_text(cfg, path, "subscription.plan", nullable=True)
    sources = cfg.get("claude_code_sources")
    if not isinstance(sources, list) or not all(
            isinstance(s, dict) and isinstance(s.get("path"), str) and s["path"].strip()
            and isinstance(s.get("account") or "", str) for s in sources):
        raise ConfigError(f'{path}: "claude_code_sources" must be a list like '
                          '[{"path": "/folder/projects", "account": "work"}]')
    return cfg


def load_config(ddir: Path) -> dict:
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))  # deep copy
    p = config_path(ddir)
    if p.exists():
        try:
            user = json.loads(p.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise ConfigError(f"{p} is not valid JSON: {exc.msg} at line {exc.lineno}, column {exc.colno}") from None
        except UnicodeDecodeError:
            raise ConfigError(f"{p} is not a text file (UTF-8)") from None
        if not isinstance(user, dict):
            raise ConfigError(f"{p} must hold a JSON object like {{\"cycle_start_day\": 1}}")
        for k, v in user.items():
            if isinstance(v, dict) and isinstance(cfg.get(k), dict):
                cfg[k].update(v)
            else:
                cfg[k] = v
    return validate(cfg, p)


def write_default_config(ddir: Path) -> Path:
    ddir.mkdir(parents=True, exist_ok=True)
    p = config_path(ddir)
    if not p.exists():
        cfg = json.loads(json.dumps(DEFAULT_CONFIG))
        cfg["subscription"]["plan"] = detect_claude_plan()
        p.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
    return p


def claude_home() -> Path:
    """Claude Code's configuration folder (~/.claude unless CLAUDE_CONFIG_DIR is set)."""
    env = os.environ.get("CLAUDE_CONFIG_DIR")
    return Path(env).expanduser() if env else Path.home() / ".claude"


def detect_claude_plan() -> str | None:
    """The plan Claude Code is logged in with (e.g. "Claude Pro"), read from its local state file."""
    env = os.environ.get("CLAUDE_CONFIG_DIR")
    p = Path(env).expanduser() / ".claude.json" if env else Path.home() / ".claude.json"
    try:
        account = json.loads(p.read_text(encoding="utf-8")).get("oauthAccount") or {}
    except (OSError, ValueError, AttributeError):
        return None
    kind = account.get("organizationType")
    return PLAN_NAMES.get(kind, kind) if isinstance(kind, str) else None


def default_claude_code_dirs() -> list[Path]:
    """Folders where Claude Code (CLI, IDE extensions, desktop app) writes transcripts."""
    dirs = [claude_home() / "projects", Path.home() / ".claude" / "projects"]
    dirs.append(Path.home() / ".config" / "claude" / "projects")
    seen, out = set(), []
    for d in dirs:
        r = d.resolve() if d.exists() else d
        if r not in seen and d.is_dir():
            seen.add(r)
            out.append(d)
    return out


def claude_code_sources(cfg: dict) -> list[tuple[Path, str]]:
    if cfg.get("claude_code_sources"):
        return [
            (Path(s["path"]).expanduser(), s.get("account") or cfg["default_account"])
            for s in cfg["claude_code_sources"]
        ]
    return [(d, cfg["default_account"]) for d in default_claude_code_dirs()]
