"""Background job, tray icon, status line and clean removal on Windows (installed with Scoop).

`claude-api-cost start` sets up, for you only and without administrator rights:

  Task Scheduler task "claude-api-cost refresh"  runs launcher.py (in the data folder) every
                                                  minute with no window; it runs `refresh`
  sign-in entry "claude-api-cost" (HKCU Run)      starts the tray icon when you sign in
  Claude Code settings.json                       statusLine = claude-api-cost statusline
  the tray's sandbox profile                      made by the tray itself on its first start

The tray program is copied into the data folder and runs from there: Scoop refuses to update or
remove a program while it is running from Scoop's own folder, and the sandbox is only ever given
access to the data folder. After `scoop update`, the background job copies in the new tray, and
the running tray restarts itself on it within a minute.

Self-cleaning. launcher.py stays in the data folder when Scoop removes the program. If the program
has been missing for GRACE_SECONDS (it was removed some other way than `claude-api-cost
uninstall`), launcher.py removes all of the above and the data folder (only if it holds nothing
but this tool's files), then the task. `scoop update` is far quicker than the wait.
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from xml.sax.saxutils import escape

from . import background, config

TASK = "claude-api-cost refresh"
RUN_VALUE = "claude-api-cost"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
APPROVED_KEY = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"
TRAY = "claude-api-cost-tray.exe"
LAUNCHER = "launcher.py"
MARKER = "program-missing-since"
SANDBOX = "claude-api-cost.tray"  # AppContainer profile name (the tray's own constant)
GRACE_SECONDS = background.GRACE_SECONDS
NO_WINDOW = 0x08000000  # CREATE_NO_WINDOW: never flash a console window
DETACHED = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
BREAKAWAY = 0x01000000  # CREATE_BREAKAWAY_FROM_JOB


def system32() -> Path:
    return Path(os.environ.get("SystemRoot") or r"C:\Windows") / "System32"


def _run(exe: str, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run([str(system32() / exe), *args], capture_output=True, text=True, timeout=60,
                          creationflags=NO_WINDOW)


# ------------------------------------------------------------------ where things are

def scoop_install(here: Path | None = None) -> dict | None:
    """{"root", "bucket"} if this copy was installed by Scoop, else None.

    Decided from where this file is (<root>\\apps\\claude-api-cost\\<version>\\claude_api_cost),
    not from PATH, which is minimal for scheduled tasks.
    """
    parts = (here or Path(__file__).resolve()).parts
    low = [p.lower() for p in parts]
    for i in range(len(parts) - 3, 0, -1):
        if low[i] == "apps" and low[i + 1] == config.APP:
            return {"root": Path(*parts[:i]), "bucket": install_record(Path(*parts[: i + 3]))["bucket"]}
    return None


def install_record(version_dir: Path) -> dict:
    """Scoop's record of an install (scoop-install.json; install.json in older Scoop), checked:
    {"bucket": a plain bucket name or None, "url": the manifest it came from, as written, or None}."""
    for name in ("scoop-install.json", "install.json"):
        try:
            info = json.loads((version_dir / name).read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            continue
        if not isinstance(info, dict):
            break
        bucket, url = info.get("bucket"), info.get("url")
        return {"bucket": bucket if isinstance(bucket, str) and re.fullmatch(r"[A-Za-z0-9._-]+", bucket)
                and bucket not in (".", "..") else None,
                "url": url if isinstance(url, str) else None}
    return {"bucket": None, "url": None}


def arch() -> str:
    return "arm64" if platform.machine().lower() in ("arm64", "aarch64") else "x64"


def program_paths(install: dict) -> dict[str, Path]:
    """Scoop's `current` links survive `scoop update`."""
    root = Path(install["root"])
    app, py = root / "apps" / config.APP / "current", root / "apps" / "python" / "current"
    return {"python": py / "python.exe", "pythonw": py / "pythonw.exe", "run": app / "run.py",
            "tray": app / "tray" / arch() / TRAY, "scoop": root / "shims" / "scoop.cmd"}


def sandbox_profile_dir() -> Path:
    base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    return base / "Packages" / SANDBOX


# ------------------------------------------------------------------ status line

_PLAIN_PATH = re.compile(r"[A-Za-z]:/[A-Za-z0-9._/-]+")


def statusline_command(python: Path, run: Path) -> str:
    """Works in both shells Claude Code uses on Windows (Git Bash and PowerShell): unquoted
    forward-slash paths. A path needing quotes (a space in the user name) falls back to the
    Scoop shim on PATH."""
    a, b = Path(python).as_posix(), Path(run).as_posix()
    if _PLAIN_PATH.fullmatch(a) and _PLAIN_PATH.fullmatch(b):
        return f"{a} -I {b} statusline"
    return f"{config.APP} statusline"


# ------------------------------------------------------------------ the self-cleaning launcher

_LAUNCHER = r'''# claude-api-cost background job (Windows). Written by `claude-api-cost start`; Task Scheduler
# runs it every minute. It runs claude-api-cost's refresh while the program is installed. If the
# program has been missing for {grace} seconds (it was removed some other way than
# `claude-api-cost uninstall`), it removes everything claude-api-cost set up: the tray icon and
# its sign-in entry, the tray's sandbox profile, Claude Code's status line setting (only if it is
# claude-api-cost's), this data folder (only if it holds nothing but claude-api-cost's files),
# and then this job. `scoop update` takes far less time than that.
import json, os, re, shutil, subprocess, sys, time

RUN = {run!r}
DATA = {data!r}
SETTINGS = {settings!r}
TASK = {task!r}
RUN_VALUE = {run_value!r}
RUN_KEYS = {run_keys!r}
TRAY = {tray!r}
SANDBOX = {sandbox!r}
GRACE = {grace!r}
OWN = {own!r}
SYSTEM32 = os.path.join(os.environ.get('SystemRoot') or 'C:\\Windows', 'System32')
NO_WINDOW = 0x08000000


def own(name):
    m = re.fullmatch(r'\.(.+)\.\d+\.tmp', name)
    return name in OWN or bool(m and m.group(1) in OWN)


def ours(status_line):
    cmd = status_line.get('command', '') if isinstance(status_line, dict) else ''
    return 'claude-api-cost' in cmd and cmd.rstrip().endswith('statusline')


def system(exe, *args):
    try:
        subprocess.run([os.path.join(SYSTEM32, exe)] + list(args), capture_output=True, timeout=60,
                       creationflags=NO_WINDOW)
    except (OSError, subprocess.SubprocessError):
        pass


def clean_up():
    try:
        with open(SETTINGS, encoding='utf-8') as f:
            d = json.load(f)
        if isinstance(d, dict) and ours(d.get('statusLine')):
            del d['statusLine']
            tmp = os.path.join(os.path.dirname(SETTINGS), '.%s.%d.tmp' % (os.path.basename(SETTINGS), os.getpid()))
            with open(tmp, 'w', encoding='utf-8', newline='\n') as f:
                f.write(json.dumps(d, indent=2) + '\n')
            os.replace(tmp, SETTINGS)
    except (OSError, ValueError):
        pass
    import winreg
    for key in RUN_KEYS:
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key, 0, winreg.KEY_SET_VALUE) as k:
                winreg.DeleteValue(k, RUN_VALUE)
        except OSError:
            pass
    system('taskkill.exe', '/F', '/T', '/IM', TRAY)
    time.sleep(2)
    try:
        import ctypes
        ctypes.WinDLL('userenv').DeleteAppContainerProfile(ctypes.c_wchar_p(SANDBOX))
    except (OSError, AttributeError):
        pass
    try:
        names = os.listdir(DATA)
    except OSError:
        names = None
    if names is not None and all(own(n) for n in names):
        for _ in range(10):
            shutil.rmtree(DATA, ignore_errors=True)
            if not os.path.exists(DATA):
                break
            time.sleep(1)
    else:
        try:
            os.remove(os.path.join(DATA, 'program-missing-since'))
        except OSError:
            pass
    system('schtasks.exe', '/Delete', '/TN', TASK, '/F')


def main():
    # Never work from inside the data folder: Windows can't delete a folder a program is in.
    try:
        os.chdir(os.path.expanduser('~'))
    except OSError:
        pass
    marker = os.path.join(DATA, 'program-missing-since')
    if os.path.isfile(RUN):
        try:
            os.remove(marker)
        except OSError:
            pass
        import runpy
        sys.argv = [RUN, '--data-dir', DATA, 'refresh']
        runpy.run_path(RUN, run_name='__main__')
        return
    now = time.time()
    try:
        with open(marker, encoding='ascii') as f:
            since = float(f.read().strip())
    except (OSError, ValueError):
        since = now
        try:
            with open(marker, 'w', encoding='ascii') as f:
                f.write(str(int(now)))
        except OSError:
            pass
    if now - since >= GRACE:
        clean_up()


if __name__ == '__main__':
    main()
'''


def launcher_source(run: Path, ddir: Path, grace: int = GRACE_SECONDS) -> str:
    return _LAUNCHER.format(run=str(run), data=str(ddir), settings=str(background.settings_path()), task=TASK,
                            run_value=RUN_VALUE, run_keys=(RUN_KEY, APPROVED_KEY), tray=TRAY, sandbox=SANDBOX,
                            grace=int(grace), own=sorted(config.DATA_FILES))


def task_xml(pythonw: Path, launcher: Path, workdir: Path) -> str:
    """The task's definition. `workdir` must not be the data folder (it couldn't be deleted)."""
    q = lambda p: escape(str(p))  # noqa: E731
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>Keeps claude-api-cost's live report up to date. `claude-api-cost uninstall` removes it, and it removes itself if claude-api-cost is removed.</Description>
  </RegistrationInfo>
  <Triggers>
    <TimeTrigger>
      <Repetition>
        <Interval>PT1M</Interval>
        <StopAtDurationEnd>false</StopAtDurationEnd>
      </Repetition>
      <StartBoundary>2020-01-01T00:00:00</StartBoundary>
      <Enabled>true</Enabled>
    </TimeTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>LeastPrivilege</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <AllowHardTerminate>true</AllowHardTerminate>
    <StartWhenAvailable>true</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>
    <IdleSettings>
      <StopOnIdleEnd>false</StopOnIdleEnd>
      <RestartOnIdle>false</RestartOnIdle>
    </IdleSettings>
    <AllowStartOnDemand>true</AllowStartOnDemand>
    <Enabled>true</Enabled>
    <Hidden>false</Hidden>
    <RunOnlyIfIdle>false</RunOnlyIfIdle>
    <WakeToRun>false</WakeToRun>
    <ExecutionTimeLimit>PT10M</ExecutionTimeLimit>
    <Priority>7</Priority>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{q(pythonw)}</Command>
      <Arguments>-I "{q(launcher)}"</Arguments>
      <WorkingDirectory>{q(workdir)}</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
"""


def _write(path: Path, text: str) -> bool:
    """Write the file if its content differs. Returns whether it changed."""
    from .dashboard import write_atomic
    try:
        if path.read_text(encoding="utf-8") == text:
            return False
    except OSError:
        pass
    write_atomic(path, text)
    return True


def _register_task(xml: str, ddir: Path) -> None:
    tmp = ddir / f".task.xml.{os.getpid()}.tmp"
    tmp.write_text(xml, encoding="utf-16")
    try:
        r = _run("schtasks.exe", "/Create", "/TN", TASK, "/XML", str(tmp), "/F")
    finally:
        tmp.unlink(missing_ok=True)
    if r.returncode != 0:
        raise ValueError(f"Task Scheduler refused the background job: {(r.stderr or r.stdout).strip()}")


def task_exists() -> bool:
    return _run("schtasks.exe", "/Query", "/TN", TASK).returncode == 0


# ------------------------------------------------------------------ sign-in entry and the tray

def _registry():
    import winreg
    return winreg


def run_entry() -> str | None:
    w = _registry()
    try:
        with w.OpenKey(w.HKEY_CURRENT_USER, RUN_KEY) as k:
            return w.QueryValueEx(k, RUN_VALUE)[0]
    except OSError:
        return None


def _set_run_entry(exe: Path) -> None:
    w = _registry()
    with w.CreateKeyEx(w.HKEY_CURRENT_USER, RUN_KEY, 0, w.KEY_SET_VALUE) as k:
        w.SetValueEx(k, RUN_VALUE, 0, w.REG_SZ, f'"{exe}"')


def _remove_run_entry() -> bool:
    w = _registry()
    found = False
    for key in (RUN_KEY, APPROVED_KEY):
        try:
            with w.OpenKey(w.HKEY_CURRENT_USER, key, 0, w.KEY_SET_VALUE) as k:
                w.DeleteValue(k, RUN_VALUE)
                found = found or key == RUN_KEY
        except OSError:
            pass
    return found


def tray_running() -> bool:
    r = _run("tasklist.exe", "/FI", f"IMAGENAME eq {TRAY}", "/FO", "CSV", "/NH")
    return TRAY.lower() in r.stdout.lower()


def _stop_tray() -> bool:
    running = tray_running()
    if running:
        _run("taskkill.exe", "/F", "/T", "/IM", TRAY)
        for _ in range(20):
            if not tray_running():
                break
            time.sleep(0.25)
    return running


def _start_tray(exe: Path, ddir: Path) -> None:
    """Start it detached from this terminal (and, if allowed, from any job this runs in)."""
    for flags in (DETACHED | BREAKAWAY, DETACHED):
        try:
            subprocess.Popen([str(exe)], cwd=str(ddir), creationflags=flags, close_fds=True,
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return
        except OSError:
            continue


def _sha256(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def sync_tray(src: Path, ddir: Path) -> bool:
    """Copy the tray program into the data folder if it isn't the same build. A running tray is
    moved aside (Windows allows renaming a running program) and restarts itself on the new one."""
    dst = ddir / TRAY
    changed = False
    if src.is_file() and not (dst.is_file() and _sha256(src) == _sha256(dst)):
        tmp = ddir / f".{TRAY}.{os.getpid()}.tmp"
        shutil.copyfile(src, tmp)
        if dst.exists():
            os.replace(dst, ddir / f".{TRAY}.{time.time_ns()}.tmp")
        os.replace(tmp, dst)
        changed = True
    for old in ddir.glob(f".{TRAY}.*.tmp"):  # earlier builds, once nothing runs them
        try:
            old.unlink()
        except OSError:
            pass
    return changed


# ------------------------------------------------------------------ start / stop / upkeep

def start(install: dict | None, ddir: Path, menubar: bool = True, replace_statusline: bool = False) -> list[str]:
    if install is None:
        raise ValueError("`start` sets up the background job when claude-api-cost is installed with Scoop "
                         "(see README). Otherwise run `claude-api-cost refresh` from Task Scheduler.")
    paths = program_paths(install)
    if not paths["pythonw"].is_file():
        raise ValueError(f"Scoop's Python was not found at {paths['pythonw'].parent}. Run: scoop install main/python")
    if menubar and not paths["tray"].is_file():
        raise ValueError(f"The tray program was not found at {paths['tray']}; use --no-menubar to skip it.")
    ddir.mkdir(parents=True, exist_ok=True)
    notes = []
    if menubar:
        notes.append(background.connect_statusline(statusline_command(paths["python"], paths["run"]),
                                                   replace_statusline))
    _write(ddir / LAUNCHER, launcher_source(paths["run"], ddir))
    _register_task(task_xml(paths["pythonw"], ddir / LAUNCHER, Path.home()), ddir)
    _run("schtasks.exe", "/Run", "/TN", TASK)
    notes.append("Report refreshes every minute in the background (Task Scheduler: \"claude-api-cost refresh\").")
    if menubar:
        sync_tray(paths["tray"], ddir)
        _set_run_entry(ddir / TRAY)
        if not tray_running():
            _start_tray(ddir / TRAY, ddir)
        notes.append("Tray icon started, and starts when you sign in. Windows may hide new icons: drag it from "
                     "the ^ overflow onto the taskbar to keep it in view.")
    else:
        _remove_run_entry()
        if _stop_tray():
            notes.append("Tray icon turned off.")
    return notes


def stop() -> list[str]:
    notes = []
    if _remove_run_entry() | _stop_tray():
        notes.append("Tray icon stopped and removed from sign-in.")
    if task_exists():
        _run("schtasks.exe", "/Delete", "/TN", TASK, "/F")
        notes.append("Background refresh stopped.")
    if background.disconnect_statusline():
        notes.append("Claude Code status line setting removed.")
    return notes or ["Nothing was running."]


def is_running() -> bool:
    return task_exists() or run_entry() is not None or tray_running()


def remove_sandbox_profile() -> None:
    import ctypes
    hr = ctypes.WinDLL("userenv").DeleteAppContainerProfile(ctypes.c_wchar_p(SANDBOX))
    if hr not in (0, 1) and hr & 0xFFFFFFFF != 0x80070490:  # S_OK, S_FALSE, not found
        raise OSError(f"DeleteAppContainerProfile failed (0x{hr & 0xFFFFFFFF:08x})")


def sync(install: dict | None, ddir: Path) -> list[str]:
    """After `scoop update`: bring the launcher, the task and the tray up to date."""
    if install is None:
        return []
    paths = program_paths(install)
    updated = []
    if (ddir / LAUNCHER).exists() and _write(ddir / LAUNCHER, launcher_source(paths["run"], ddir)):
        updated.append(LAUNCHER)
    if run_entry() is not None and sync_tray(paths["tray"], ddir):
        updated.append(TRAY)
    return updated


def check_sandbox(ddir: Path) -> tuple[int, str]:
    exe = ddir / TRAY
    if not exe.is_file():
        return 1, f"The tray program isn't in {ddir} yet; run `claude-api-cost start` first."
    r = subprocess.run([str(exe), "--selftest"], capture_output=True, text=True, timeout=120, creationflags=NO_WINDOW)
    return r.returncode, r.stdout.strip()
