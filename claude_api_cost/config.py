"""Locations and user configuration (a small JSON file in the data directory)."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

APP = "claude-api-cost"

SAVED_STATUSLINE = "replaced-statusline.json"

# Everything this tool ever writes in its data folder. Files being written are named
# .<name>.<pid>.tmp until they replace <name>. Deletion (uninstall, delete-data and the
# background jobs' self-cleaning) refuses a folder holding anything else.
DATA_FILES = frozenset({
    "config.json", "price_history.json", "price_history.tmp", "usage.sqlite", "usage.sqlite-journal",
    "usage.sqlite-wal", "usage.sqlite-shm", "report.html", "last_error.txt", "limits.json", ".limits.lock",
    "summary.json", "app",
    # The status line the user had before --replace-statusline put ours in its place (restored on stop).
    SAVED_STATUSLINE,
    # Windows only: the background job's launcher, the tray program, the tray's self-test files,
    # the job definition while it is being registered, and when the program went missing.
    "launcher.py", "claude-api-cost-tray.exe", "selftest-probe.txt", "selftest-write.tmp", "task.xml",
    "program-missing-since",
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


def load_config(ddir: Path) -> dict:
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))  # deep copy
    p = config_path(ddir)
    if p.exists():
        user = json.loads(p.read_text(encoding="utf-8"))
        for k, v in user.items():
            if isinstance(v, dict) and isinstance(cfg.get(k), dict):
                cfg[k].update(v)
            else:
                cfg[k] = v
    day = int(cfg["cycle_start_day"])
    if not 1 <= day <= 31:
        raise ValueError("cycle_start_day must be between 1 and 31")
    if int(cfg["keep_cycles"]) < 1:
        raise ValueError("keep_cycles must be at least 1")
    return cfg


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
