"""Locations and user configuration (a small JSON file in the data directory)."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

APP = "claude-usage-tracker"

DEFAULT_CONFIG = {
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
}


def data_dir() -> Path:
    override = os.environ.get("CLAUDE_USAGE_TRACKER_HOME")
    if override:
        return Path(override).expanduser()
    home = Path.home()
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA") or home / "AppData" / "Roaming")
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
    return cfg


def write_default_config(ddir: Path) -> Path:
    ddir.mkdir(parents=True, exist_ok=True)
    p = config_path(ddir)
    if not p.exists():
        p.write_text(json.dumps(DEFAULT_CONFIG, indent=2) + "\n", encoding="utf-8")
    return p


def default_claude_code_dirs() -> list[Path]:
    """Folders where Claude Code (CLI, IDE extensions, desktop app) writes transcripts."""
    dirs = []
    env = os.environ.get("CLAUDE_CONFIG_DIR")
    if env:
        dirs.append(Path(env).expanduser() / "projects")
    dirs.append(Path.home() / ".claude" / "projects")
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
