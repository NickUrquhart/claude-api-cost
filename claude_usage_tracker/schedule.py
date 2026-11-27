"""Run `refresh` in the background on macOS with a per-user launchd agent.

`install` copies this package into the data folder (so editing or switching
branches in a source checkout cannot break the scheduled job) and registers a
LaunchAgent that runs it every `refresh_seconds`. Its output is discarded:
the report shows what happened, and the last failure, if any, is kept in
last_error.txt in the data folder. `remove` undoes all of it.
"""

from __future__ import annotations

import os
import plistlib
import shutil
import subprocess
import sys
from pathlib import Path

LABEL = "local.claude-usage-tracker.refresh"
APP_DIR = "app"
LAUNCHER = '''import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from claude_usage_tracker.cli import main
raise SystemExit(main())
'''


def plist_path() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"


def _python() -> str:
    """A Python 3.10+ that survives upgrades (Homebrew's stable link first), else this one."""
    for cand in ("/opt/homebrew/bin/python3", "/usr/local/bin/python3"):
        if os.path.exists(cand):
            ok = subprocess.run([cand, "-I", "-c", "import sys; raise SystemExit(sys.version_info < (3, 10))"],
                                capture_output=True, timeout=30).returncode == 0
            if ok:
                return cand
    return os.path.realpath(getattr(sys, "_base_executable", sys.executable))


def _launchctl(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["launchctl", *args], capture_output=True, text=True, timeout=60)


def install(ddir: Path, every_seconds: int) -> str:
    if sys.platform != "darwin":
        raise ValueError("`schedule` sets up macOS launchd. On Linux use cron and on Windows Task Scheduler "
                         "to run `claude-usage refresh` every minute (see README).")
    if every_seconds < 15:
        raise ValueError("refresh_seconds must be at least 15")
    app = ddir / APP_DIR
    shutil.rmtree(app, ignore_errors=True)
    shutil.copytree(Path(__file__).resolve().parent, app / "claude_usage_tracker",
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    (app / "run.py").write_text(LAUNCHER, encoding="utf-8")
    job = {
        "Label": LABEL,
        "ProgramArguments": [_python(), "-I", str(app / "run.py"), "--data-dir", str(ddir), "refresh"],
        "StartInterval": int(every_seconds),
        "RunAtLoad": True,
        "ProcessType": "Background",
        "LowPriorityIO": True,
        "Nice": 10,
        "StandardOutPath": "/dev/null",
        "StandardErrorPath": "/dev/null",
    }
    p = plist_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(plistlib.dumps(job))
    os.chmod(p, 0o644)  # launchd refuses agents that others can write to
    domain = f"gui/{os.getuid()}"
    _launchctl("bootout", f"{domain}/{LABEL}")
    r = _launchctl("bootstrap", domain, str(p))
    if r.returncode != 0:
        raise ValueError(f"launchctl bootstrap failed: {r.stderr.strip() or r.stdout.strip()}")
    return (f"Background job {LABEL} installed: refreshes {ddir / 'report.html'} every {every_seconds}s.\n"
            f"Job definition: {p}")


def remove(ddir: Path) -> str:
    if sys.platform == "darwin":
        _launchctl("bootout", f"gui/{os.getuid()}/{LABEL}")
    plist_path().unlink(missing_ok=True)
    shutil.rmtree(ddir / APP_DIR, ignore_errors=True)
    return f"Background job {LABEL} removed."
