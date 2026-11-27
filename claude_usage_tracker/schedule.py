"""Run `refresh` in the background on macOS with a per-user launchd agent.

`install` copies this package into the data folder (so editing or switching
branches in a source checkout cannot break the scheduled job) and registers a
LaunchAgent that runs it every `refresh_seconds`. Its output is discarded:
the report shows what happened, and the last failure, if any, is kept in
last_error.txt in the data folder. `remove` undoes all of it.
"""

from __future__ import annotations

import grp
import os
import plistlib
import shutil
import stat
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


def _admin_gid() -> int | None:
    try:
        return grp.getgrnam("admin").gr_gid
    except KeyError:
        return None


def only_you_or_admins_can_change(path: str) -> bool:
    """True if nobody but you, root or the admin group can modify `path` or any folder leading to it.

    The scheduled job runs this file as you every minute, so anyone who could replace it
    could run code as you. Checked both where the path points and where it lives (symlinks).
    Group-writable is accepted only for root's group and `admin`, whose members can already
    become root with sudo; anything world-writable or owned by another user is refused.
    """
    trusted_groups = {0, _admin_gid()} - {None}
    uid = os.getuid()
    chain = set()
    for p in (Path(os.path.abspath(path)), Path(os.path.realpath(path))):
        chain.add(p)
        chain.update(p.parents)
    for p in chain:
        try:
            st = os.lstat(p)
        except OSError:
            return False
        if stat.S_ISLNK(st.st_mode):
            if st.st_uid not in (0, uid):
                return False
            continue
        if st.st_uid not in (0, uid) or st.st_mode & stat.S_IWOTH:
            return False
        if st.st_mode & stat.S_IWGRP and st.st_gid not in trusted_groups:
            return False
    return True


def _python() -> str:
    """A Python 3.10+ the job can trust; Homebrew's stable link first so upgrades don't break it."""
    cands = ["/opt/homebrew/bin/python3", "/usr/local/bin/python3",
             os.path.realpath(getattr(sys, "_base_executable", sys.executable))]
    for cand in cands:
        if not os.path.exists(cand) or not only_you_or_admins_can_change(cand):
            continue
        ok = subprocess.run([cand, "-I", "-c", "import sys; raise SystemExit(sys.version_info < (3, 10))"],
                            capture_output=True, timeout=30).returncode == 0
        if ok:
            return cand
    raise ValueError("no Python 3.10+ found that only you or an administrator can modify; "
                     f"checked {', '.join(cands)}")


def _launchctl(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["launchctl", *args], capture_output=True, text=True, timeout=60)


def install(ddir: Path, every_seconds: int) -> str:
    if sys.platform != "darwin":
        raise ValueError("`schedule` sets up macOS launchd. On Linux use cron and on Windows Task Scheduler "
                         "to run `claude-usage refresh` every minute (see README).")
    if every_seconds < 15:
        raise ValueError("refresh_seconds must be at least 15")
    python = _python()
    app = ddir / APP_DIR
    shutil.rmtree(app, ignore_errors=True)
    shutil.copytree(Path(__file__).resolve().parent, app / "claude_usage_tracker",
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    (app / "run.py").write_text(LAUNCHER, encoding="utf-8")
    job = {
        "Label": LABEL,
        "ProgramArguments": [python, "-I", str(app / "run.py"), "--data-dir", str(ddir), "refresh"],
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
