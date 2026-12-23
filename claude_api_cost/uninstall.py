"""Remove everything this tool put on the computer, in one go.

`brew uninstall` / `scoop uninstall` on their own remove only the program (the
background job then cleans up after itself, see background.py / windows.py).
`claude-api-cost uninstall` removes everything at once: the background job, the
menu bar app or tray icon, the data folder, the package manager's cached
download, and the tap or bucket, in an order that keeps the background job from
recreating anything.

Claude Code's own files are only ever read by this tool and are never touched.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from . import background, config

FORMULA = "claude-api-cost"
TAP = "nickurquhart/claude-api-cost"
# Homebrew keys a formula's trust entry by its tap's git address (lower case). A tap switched from
# SSH to HTTPS (or back) keeps an entry under the old address that `untrust` by name no longer
# finds, so this tap's two addresses are untrusted as well.
TRUST_KEYS = tuple(f"{address}/{FORMULA}" for address in (
    "git@github.com:nickurquhart/claude-api-cost.git", "https://github.com/nickurquhart/claude-api-cost.git"))
REPORT_NAME, ERROR_NAME = config.REPORT_NAME, config.ERROR_NAME
# Everything this tool ever writes in its data folder. Deletion refuses a folder that
# holds anything else, so a mistyped --data-dir can't wipe unrelated files.
OWN_FILES = config.DATA_FILES


def _own(name: str) -> bool:
    # Files being written are named .<file>.<pid>.tmp until they replace the real one.
    m = re.fullmatch(r"\.(.+)\.\d+\.tmp", name)
    return name in OWN_FILES or bool(m and m.group(1) in OWN_FILES)


def check_data_folder(ddir: Path) -> None:
    foreign = sorted(p.name for p in ddir.iterdir() if not _own(p.name))
    if foreign:
        raise ValueError(f"{ddir} holds files this tool did not create ({', '.join(foreign)}); nothing deleted")


def remove_data_folder(ddir: Path) -> None:
    check_data_folder(ddir)
    for attempt in range(10):  # on Windows a program that has just been stopped can hold its file briefly
        try:
            shutil.rmtree(ddir)
            return
        except PermissionError:
            if sys.platform != "win32" or attempt == 9:
                raise
            import time
            time.sleep(0.5)


def brew_executable() -> str:
    """`brew`, found even when PATH is minimal (as it is for launchd jobs)."""
    found = shutil.which("brew")
    if found:
        return found
    here = homebrew_install()
    for cand in ([str(here["prefix"] / "bin" / "brew")] if here else []) + ["/opt/homebrew/bin/brew",
                                                                          "/usr/local/bin/brew"]:
        if os.access(cand, os.X_OK):
            return cand
    raise RuntimeError("Homebrew's `brew` command was not found")


def _brew(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run([brew_executable(), *args], capture_output=True, text=True, timeout=900,
                          env={**os.environ, "HOMEBREW_NO_AUTO_UPDATE": "1"})


def homebrew_install(here: Path | None = None) -> dict | None:
    """{"prefix", "tap"} if this copy was installed by Homebrew, else None.

    Decided from where this file is installed (<prefix>/Cellar/claude-api-cost/<version>), not
    from PATH: launchd jobs run with a minimal PATH that doesn't include Homebrew.
    """
    parts = (here or Path(__file__).resolve()).parts
    if "Cellar" not in parts:
        return None
    i = parts.index("Cellar")
    if len(parts) < i + 3 or parts[i + 1] != FORMULA:
        return None
    keg = Path(*parts[: i + 3])  # <prefix>/Cellar/claude-api-cost/<version>
    try:
        tap = json.loads((keg / "INSTALL_RECEIPT.json").read_text(encoding="utf-8"))["source"]["tap"]
    except (OSError, ValueError, KeyError, TypeError):
        tap = None
    return {"prefix": Path(*parts[:i]), "tap": tap if isinstance(tap, str) and "/" in tap else None}


def _homebrew_leftovers() -> list[Path]:
    """Homebrew's cached download of this formula and its install logs."""
    found = []
    cache = _brew("--cache").stdout.strip()
    if cache:
        found += Path(cache).glob(f"{FORMULA}--*")
    logs = os.environ.get("HOMEBREW_LOGS") or (
        Path.home() / "Library" / "Logs" / "Homebrew" if sys.platform == "darwin"
        else Path.home() / ".cache" / "Homebrew" / "Logs")
    found += [p for p in [Path(logs) / FORMULA] if p.exists()]
    return found


def _remove_leftovers() -> None:
    for p in _homebrew_leftovers():
        shutil.rmtree(p) if p.is_dir() and not p.is_symlink() else p.unlink()


def _brew_step(*args: str, ok_if: tuple[str, ...] = ()):
    def run():
        r = _brew(*args)
        text = (r.stdout + r.stderr).strip()
        if r.returncode != 0 and not any(s in text for s in ok_if):
            raise RuntimeError(f"brew {' '.join(args)}: {text.splitlines()[-1] if text else r.returncode}")
    return run


def plan(ddir: Path, keep_data: bool = False, hb: dict | None = None) -> list[tuple[str, object]]:
    """The removal steps, in order, as (description, action). Checks everything before returning."""
    hb = homebrew_install() if hb is None else hb
    steps: list[tuple[str, object]] = []
    if background.is_running() or background.statusline_is_ours():
        steps.append(("the background jobs, the menu bar app and its login item, and the Claude Code status line "
                      "setting", lambda: background.stop(ddir)))
    if background.container_path().exists():
        steps.append(("the menu bar app's sandbox folder", lambda: shutil.rmtree(background.container_path())))
    if not keep_data and ddir.exists():
        check_data_folder(ddir)  # refuse up front, before anything is removed
        steps.append((f"the data folder {ddir} (settings, usage data, price history, report)",
                      lambda: remove_data_folder(ddir)))
    if hb:
        full = f"{hb['tap']}/{FORMULA}" if hb["tap"] else FORMULA
        steps.append(("the program", _brew_step("uninstall", "--formula", full)))
        steps.append(("Homebrew's cached download and install logs for it", _remove_leftovers))
        if hb["tap"]:
            names = [full, *(TRUST_KEYS if hb["tap"].lower() == TAP else ())]
            untrust = [_brew_step("untrust", "--formula", n, ok_if=("Not trusted", "Unknown command")) for n in names]
            steps.append((f"Homebrew's trust entry for it and the tap {hb['tap']}",
                          lambda: ([step() for step in untrust], _brew_step("untap", hb["tap"])())))
    return steps


def run(steps) -> list[str]:
    """Carry out the steps; returns the problems (empty if everything was removed)."""
    problems = []
    for desc, action in steps:
        try:
            action()
        except Exception as exc:  # keep going: remove as much as possible, then report
            problems.append(f"{desc}: {exc}")
    return problems


# ------------------------------------------------------------------ Windows (Scoop)

# Set while this tool's own uninstall runs Scoop. The manifest's uninstaller hook then does
# nothing: the uninstall has already removed what it was asked to (and kept the data folder
# with --keep-data), so the hook must not clean up again.
OWN_UNINSTALL_ENV = "CLAUDE_API_COST_OWN_UNINSTALL"


def _scoop_step(install: dict, *args: str, ok_if: tuple[str, ...] = ()):
    from . import windows

    def run():
        scoop = windows.program_paths(install)["scoop"]
        # Bytes, decoded here: `text=True` would use the ANSI code page strictly, and Scoop's
        # messages (on a localised Windows, or with a path holding an accented letter) can fail it.
        r = subprocess.run([str(scoop), *args], capture_output=True, timeout=900,
                           creationflags=windows.NO_WINDOW, env={**os.environ, OWN_UNINSTALL_ENV: "1"})
        text = (windows._decode(r.stdout, windows.OEM) + windows._decode(r.stderr, windows.OEM)).strip()
        if r.returncode != 0 and not any(s in text for s in ok_if):
            raise RuntimeError(f"scoop {' '.join(args)}: {text.splitlines()[-1] if text else r.returncode}")
    return run


def scoop_cache_files(install: dict) -> list[Path]:
    return sorted((Path(install["root"]) / "cache").glob(f"{FORMULA}#*"))


def scoop_bucket_is_ours(install: dict) -> bool:
    """True if the bucket holds nothing but this tool (so removing it removes nothing else)."""
    name = install.get("bucket")
    if not name or name in ("main", "extras", "versions"):
        return False
    manifests = sorted(p.name for p in (Path(install["root"]) / "buckets" / name / "bucket").glob("*.json"))
    return manifests == [f"{FORMULA}.json"]


def windows_plan(ddir: Path, keep_data: bool = False, install: dict | None = None,
                 keep_program: bool = False) -> list[tuple[str, object]]:
    """The removal steps on Windows, in order. Checks everything before returning."""
    from . import windows
    steps: list[tuple[str, object]] = []
    if windows.is_running() or background.statusline_is_ours():
        steps.append(("the background job, the tray icon and its sign-in entry, and the Claude Code status line "
                      "setting", lambda: windows.stop(ddir)))
    if windows.sandbox_profile_dir().exists():
        steps.append(("the tray's sandbox profile", windows.remove_sandbox_profile))
    if not keep_data and ddir.exists():
        check_data_folder(ddir)  # refuse up front, before anything is removed
        steps.append((f"the data folder {ddir} (settings, usage data, price history, report, tray program)",
                      lambda: remove_data_folder(ddir)))
    if install and not keep_program:
        steps.append(("the program (scoop uninstall)", _scoop_step(install, "uninstall", FORMULA)))
        steps.append(("Scoop's cached download of it", lambda: [p.unlink() for p in scoop_cache_files(install)]))
        if scoop_bucket_is_ours(install):
            steps.append((f"the Scoop bucket {install['bucket']}", _scoop_step(install, "bucket", "rm", install["bucket"])))
    return steps


# ------------------------------------------------------------------ Linux (its own installer)

def linux_plan(ddir: Path, keep_data: bool = False, install: dict | None = None) -> list[tuple[str, object]]:
    """The removal steps on Linux, in order. Checks everything before returning. The program goes
    last, because this command runs from it."""
    from . import linux
    steps: list[tuple[str, object]] = []
    if linux.is_running() or background.statusline_is_ours():
        steps.append(("the background job (systemd user timer) and the Claude Code status line setting",
                      lambda: linux.stop(ddir)))
    if not keep_data and ddir.exists():
        check_data_folder(ddir)  # refuse up front, before anything is removed
        steps.append((f"the data folder {ddir} (settings, usage data, price history, report)",
                      lambda: remove_data_folder(ddir)))
    if install:
        steps.append((f"the program {install['program']} and the command {install['command'] or linux.command_path()}",
                      lambda: linux.remove_program(install)))
    return steps
