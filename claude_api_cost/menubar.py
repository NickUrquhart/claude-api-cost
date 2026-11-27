"""Turn the menu bar app and the Claude Code status line on or off (macOS).

The menu bar app is built by the Homebrew formula into
<prefix>/opt/claude-api-cost/libexec/Claude API Cost.app. It runs in Apple's App
Sandbox with no network access and read-only access to the data folder, and only
displays limits.json and summary.json. A per-user launchd agent starts it at login
and restarts it if it crashes (not after you choose Quit).

The usage-limit figures come from Claude Code's status line, so `on` also sets
`statusLine` in Claude Code's settings.json to `claude-api-cost statusline`,
unless you already use a different status line.
"""

from __future__ import annotations

import json
import os
import plistlib
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

from . import config

LABEL = "local.claude-api-cost.menubar"
BUNDLE_ID = "local.claude-api-cost.menubar"
APP_NAME = "Claude API Cost.app"
EXECUTABLE = "claude-api-cost-menubar"


def plist_path() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"


def container_path() -> Path:
    """Where macOS keeps the sandboxed app's private container."""
    return Path.home() / "Library" / "Containers" / BUNDLE_ID


def app_path(prefix: Path) -> Path:
    # The opt link survives `brew upgrade`, unlike the versioned Cellar path.
    return prefix / "opt" / "claude-api-cost" / "libexec" / APP_NAME


def _launchctl(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["launchctl", *args], capture_output=True, text=True, timeout=60)


# ------------------------------------------------------------------ Claude Code status line

def _settings_path() -> Path:
    return config.claude_home() / "settings.json"


def statusline_command() -> str:
    exe = shutil.which("claude-api-cost") or "claude-api-cost"
    return f"{shlex.quote(exe)} statusline"


def is_ours(status_line) -> bool:
    cmd = status_line.get("command", "") if isinstance(status_line, dict) else ""
    return "claude-api-cost" in cmd and cmd.rstrip().endswith("statusline")


def _write_settings(p: Path, data: dict) -> None:
    mode = p.stat().st_mode & 0o777 if p.exists() else 0o600
    tmp = p.with_name(f".{p.name}.{os.getpid()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(json.dumps(data, indent=2) + "\n")
    os.replace(tmp, p)


def connect_statusline(replace: bool = False) -> str:
    p = _settings_path()
    data = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    current = data.get("statusLine")
    if current and not is_ours(current) and not replace:
        raise ValueError("Claude Code already has a different status line "
                         f"({current.get('command') if isinstance(current, dict) else current}). "
                         "Run again with --replace-statusline to use claude-api-cost's instead; "
                         "without it the menu bar can't show your usage limits.")
    data["statusLine"] = {"type": "command", "command": statusline_command()}
    p.parent.mkdir(parents=True, exist_ok=True)
    _write_settings(p, data)
    return f"Claude Code status line set to `{data['statusLine']['command']}` in {p}"


def disconnect_statusline() -> bool:
    """Remove the status line setting if it is ours. Returns True if something was removed."""
    p = _settings_path()
    if not p.exists():
        return False
    data = json.loads(p.read_text(encoding="utf-8"))
    if not is_ours(data.get("statusLine")):
        return False
    del data["statusLine"]
    _write_settings(p, data)
    return True


# ------------------------------------------------------------------ the app

def turn_on(prefix: Path, replace_statusline: bool = False) -> list[str]:
    if sys.platform != "darwin":
        raise ValueError("The menu bar app is for macOS.")
    app = app_path(prefix)
    exe = app / "Contents" / "MacOS" / EXECUTABLE
    if not exe.exists():
        raise ValueError(f"Menu bar app not found at {app}. It is built by the Homebrew formula "
                         "(brew reinstall claude-api-cost).")
    notes = [connect_statusline(replace_statusline)]
    job = {
        "Label": LABEL,
        "ProgramArguments": [str(exe)],
        "RunAtLoad": True,
        "KeepAlive": {"SuccessfulExit": False},  # restart after a crash, not after Quit
        "LimitLoadToSessionType": "Aqua",
        "ProcessType": "Interactive",
        "StandardOutPath": "/dev/null",
        "StandardErrorPath": "/dev/null",
    }
    p = plist_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(plistlib.dumps(job))
    os.chmod(p, 0o644)
    domain = f"gui/{os.getuid()}"
    _launchctl("bootout", f"{domain}/{LABEL}")
    r = _launchctl("bootstrap", domain, str(p))
    if r.returncode != 0:
        raise ValueError(f"launchctl bootstrap failed: {(r.stderr or r.stdout).strip()}")
    notes.append(f"Menu bar app started, and set to open at login ({p}).")
    return notes


def turn_off() -> list[str]:
    notes = []
    if sys.platform == "darwin":
        _launchctl("bootout", f"gui/{os.getuid()}/{LABEL}")
    if plist_path().exists():
        plist_path().unlink()
        notes.append("Menu bar app stopped and removed from login.")
    if disconnect_statusline():
        notes.append("Claude Code status line setting removed.")
    return notes or ["The menu bar app was not on."]


def is_on() -> bool:
    return plist_path().exists()
