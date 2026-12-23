"""Where the live report is: in the app's own window, or an HTML page where there is no app. Never both.

The macOS menu bar app and the Windows tray draw status/report.json. Without them (Linux, `start --no-menubar`, a data folder of
your own choosing, a plain pip install) the report is report.html, opened in a browser. Each is one file,
replaced in place, and writing one removes the other.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from . import config, limits
from .files import write_atomic

FILE = "report.json"


def shown_by_app(ddir: Path) -> bool:
    """Is the app set up here, and is this the data folder it shows?"""
    if sys.platform == "win32":
        from . import windows
        entry = windows.run_entry()  # set by `start`, and cleared by `start --no-menubar` and `stop`
        exe = ddir / windows.TRAY
        return bool(entry) and windows.tray_can_run_in(ddir) and exe.is_file() and os.path.normcase(entry.strip('"')) == os.path.normcase(os.path.abspath(exe))
    if sys.platform != "darwin":
        return False
    from . import background  # here, not above: a refresh runs every minute and most systems don't need it
    if not background.plist_path(background.MENUBAR_LABEL).exists():
        return False
    default = Path.home() / "Library" / "Application Support" / config.APP
    return os.path.realpath(ddir) == os.path.realpath(default)


def path(ddir: Path) -> Path:
    """The report's file: the one a refresh writes, and whose age says when it last did."""
    return limits.status_dir(ddir) / FILE if shown_by_app(ddir) else ddir / config.REPORT_NAME


def write(ddir: Path, doc: dict, refresh_seconds: int) -> Path:
    from . import dashboard
    page, data = ddir / config.REPORT_NAME, limits.status_dir(ddir) / FILE
    if path(ddir) == data:
        data.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        write_atomic(data, dashboard.document_json(doc))
        page.unlink(missing_ok=True)
        return data
    write_atomic(page, dashboard.page(doc, refresh_seconds))
    data.unlink(missing_ok=True)
    return page


def open_in_app(ddir: Path) -> bool:
    """Bring up the app's report window: a running app is asked to, and otherwise it starts with it open."""
    if sys.platform == "win32":
        from . import windows
        return windows.open_report(ddir)
    from . import background, uninstall
    hb = uninstall.homebrew_install()
    try:
        bundle = background.program_paths(hb["prefix"] if hb else None)[1].parent.parent.parent
        background.run_menubar()  # by its own job, so that `stop` and `uninstall` stop it, and there is only ever one
        r = subprocess.run(["/usr/bin/open", "-a", str(bundle), "--args", "--report"], capture_output=True, timeout=30)
    except (OSError, ValueError, subprocess.SubprocessError):
        return False
    return r.returncode == 0
