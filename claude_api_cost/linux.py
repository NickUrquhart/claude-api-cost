"""Linux: installed for one user by packaging/linux/install.py; the background job is a systemd
user timer.

    ~/.local/lib/claude-api-cost/                      the program (and install.json, its record)
    ~/.local/bin/claude-api-cost                       the command
    ~/.config/systemd/user/claude-api-cost-refresh.*   the background job (service + timer)
    ~/.local/share/claude-api-cost/                    settings, usage data, report, launcher.py

There is no tray icon: Linux desktops share no single standard for one, and Claude Code's status
line already shows the usage limits.
"""

from __future__ import annotations

import errno
import json
import os
import re
import shlex
import shutil
import subprocess
import time
from pathlib import Path

from . import background, config

INSTALLER = "claude-api-cost-linux"   # install.json's "installer": how this copy is recognised
SERVICE = "claude-api-cost-refresh.service"
TIMER = "claude-api-cost-refresh.timer"
LAUNCHER = "launcher.py"
MARKER = "program-missing-since"
GRACE_SECONDS = background.GRACE_SECONDS
# The installer and updates hold a lock on this file (next to the program folder) while they swap the
# program; the job's launcher, uninstall and a second installer see that and leave the program alone.
# The same names are used by every version, so an update started by an old one is still recognised.
LOCK = f".{config.APP}.lock"
LEFTOVER = rf"\.{re.escape(config.APP)}\.\d+\.(?:new|old|tmp)"   # what a killed install leaves beside the program / command
# A refresh can end in an update (a clone, then the installer: updates.INSTALL_TIMEOUT each); systemd
# must never cut that short, or the program is left half swapped.
SERVICE_TIMEOUT = "1h"
COMMAND_TAG = "# claude-api-cost command, written by packaging/linux/install.py"
# Where updates may come from: a git address over SSH (user@host:path or ssh://), HTTPS, or a folder
# on this computer. Nothing else: no git transport helpers (ext::), plain git:// or http://, or
# anything that could be read as an option. The installer has the same pattern (a test checks).
SOURCE_PATTERN = r"(?:[A-Za-z0-9._-]+@[A-Za-z0-9.-]+:[A-Za-z0-9._~/-]+|(?:ssh|https)://[A-Za-z0-9._@:-]+/[A-Za-z0-9._~/-]+|/[^\x00-\x1f\x7f]+)"


def valid_source(source) -> bool:
    return isinstance(source, str) and "::" not in source and re.fullmatch(SOURCE_PATTERN, source) is not None


def _plain(text: str) -> bool:
    """No control characters (they could start a new line in a unit file or a script)."""
    return not any(ord(c) < 32 or ord(c) == 127 for c in text)


def program_dir() -> Path:
    return Path.home() / ".local" / "lib" / config.APP


def command_path() -> Path:
    return Path.home() / ".local" / "bin" / config.APP


def units_dir() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME")
    return (Path(base) if base else Path.home() / ".config") / "systemd" / "user"


def unit_paths() -> list[Path]:
    return [units_dir() / SERVICE, units_dir() / TIMER]


def read_record(program: Path) -> dict | None:
    """The install record written by the installer, checked; None if this isn't such an install."""
    try:
        rec = json.loads((program / "install.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(rec, dict) or rec.get("installer") != INSTALLER:
        return None
    text = {k: rec.get(k) if isinstance(rec.get(k), str) and _plain(rec.get(k)) else None
            for k in ("version", "source", "python", "command")}
    if not text["python"] or not Path(text["python"]).is_absolute():
        return None
    if not valid_source(text["source"]):
        text["source"] = None  # updates then say so, rather than fetching from somewhere odd
    return {"program": program, **text}


def linux_install(here: Path | None = None) -> dict | None:
    """{"program", "version", "source", "python", "command"} if this copy was installed by
    packaging/linux/install.py (decided from where this file is), else None."""
    return read_record((here or Path(__file__).resolve()).parent.parent)


def _systemctl(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["systemctl", "--user", *args], capture_output=True, text=True, timeout=60,
                          stdin=subprocess.DEVNULL)


def systemd_available() -> bool:
    try:
        return _systemctl("show-environment").returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _try(*args: str) -> str | None:
    """Run systemctl --user; None if it worked, else why not (one line)."""
    try:
        r = _systemctl(*args)
    except (OSError, subprocess.SubprocessError) as exc:
        return str(exc) or type(exc).__name__
    if r.returncode == 0:
        return None
    lines = (r.stderr or r.stdout).strip().splitlines()
    return lines[-1] if lines else f"exit status {r.returncode}"


def wants_link() -> Path:
    """Where `enable` links the timer. It stays behind, dangling, if the unit files go without `disable`."""
    return units_dir() / "timers.target.wants" / TIMER


# ------------------------------------------------------------------ install lock and leftovers

class InstallBusy(Exception):
    """Another install, update or removal holds the lock."""


def lock_path(program: Path | None = None) -> Path:
    return (program or program_dir()).parent / LOCK


def acquire_lock(path: Path, wait: float = 0) -> int:
    """Hold the install lock (released by release_lock, or when the process ends, however it ends).
    Raises InstallBusy if someone else holds it for longer than `wait` seconds."""
    import fcntl
    path.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + wait
    while True:
        fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            os.close(fd)
            if exc.errno not in (errno.EAGAIN, errno.EACCES):
                raise
            if time.monotonic() >= deadline:
                raise InstallBusy("another install, update or removal of claude-api-cost is running; "
                                  "try again when it has finished") from None
            time.sleep(0.5)
            continue
        try:  # whoever held it before us may have deleted the file (uninstall): then this is a different lock
            if os.fstat(fd).st_ino == os.stat(path).st_ino:
                return fd
        except OSError:
            pass
        os.close(fd)


def release_lock(fd: int) -> None:
    os.close(fd)


def clean_leftovers(program: Path, command: Path) -> None:
    """Remove what a killed install left: staging and old copies beside the program, temporary
    command files beside the command. Only while holding the lock: nothing is then in use. While
    no program is in place, an old copy that could be put back is kept: it may be the only one
    (restore_old couldn't move it), and the next install or job run tries again."""
    keep = set(kept_olds(program)) if not os.path.lexists(program) else set()
    for folder in {program.parent, command.parent}:
        try:
            names = os.listdir(folder)
        except OSError:
            continue
        for name in names:
            if re.fullmatch(LEFTOVER, name):
                path = folder / name
                if path in keep:
                    continue
                if path.is_dir() and not path.is_symlink():
                    shutil.rmtree(path, ignore_errors=True)
                else:
                    path.unlink(missing_ok=True)


def kept_olds(program: Path) -> list[Path]:
    """Old copies of the program set aside by an update (complete ones only), newest first."""
    olds = []
    for p in program.parent.glob(f".{config.APP}.*.old"):
        try:
            if (re.fullmatch(LEFTOVER, p.name) and not p.is_symlink() and (p / "run.py").is_file()
                    and (p / "install.json").is_file()):
                olds.append((p.stat().st_mtime, p))
        except OSError:
            continue
    return [p for _t, p in sorted(olds, reverse=True)]


def restore_old(program: Path) -> bool:
    """An update killed between its two renames leaves the old program aside and none in place:
    put the newest such copy back. Only while holding the lock. Returns whether it did."""
    if os.path.lexists(program):
        return False
    for path in kept_olds(program):
        try:
            path.rename(program)
            return True
        except OSError:
            continue
    return False


def python_problem(install: dict) -> str | None:
    """Why the recorded Python can't be used (None if it can). The command and the job then
    fall back to another python3 of 3.10 or later, but the installer should run again."""
    python = install["python"]
    if os.access(python, os.X_OK):
        return None
    return (f"The Python it was installed with ({python}) is gone, so another python3 is used for now. "
            "Run the installer again with the Python you have now (see README).")


# ------------------------------------------------------------------ the job's files

def _exec_arg(value: str) -> str:
    """One ExecStart= word, with systemd's specifiers (%) neutralised; quoted only if it needs it.
    Control characters are refused, not quoted: a new line would start another directive."""
    if not _plain(value):
        raise ValueError(f"refusing a path with control characters in a unit file: {value!r}")
    value = value.replace("%", "%%").replace("$", "$$")   # systemd expands both
    if re.fullmatch(r"[A-Za-z0-9_./+%-]+", value):
        return value
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


# One line of sh for ExecStart (`sh -c SCRIPT sh PYTHON LAUNCHER`): the recorded Python if it still
# exists, else any python3 of 3.10 or later. Without it a Python upgrade (uv, pyenv, Linuxbrew paths
# change) makes the job fail every minute with 203/EXEC, and it could never clean up after itself.
_PICK_PYTHON = ('[ -x "$1" ] && exec "$1" -I "$2"; '
                'for c in python3 python3.15 python3.14 python3.13 python3.12 python3.11 python3.10; do '
                '"$c" -c "import sys; sys.exit(sys.version_info < (3, 10))" 2>/dev/null && exec "$c" -I "$2"; done; '
                'echo "claude-api-cost: no Python 3.10 or newer found; run its installer again" >&2; exit 127')


def service_text(python: str, launcher: Path) -> str:
    return f"""# claude-api-cost: written by `claude-api-cost start`; removed by `claude-api-cost stop`.
[Unit]
Description=claude-api-cost: refresh the live report

[Service]
Type=oneshot
ExecStart=/bin/sh -c {_exec_arg(_PICK_PYTHON)} sh {_exec_arg(python)} {_exec_arg(str(launcher))}
WorkingDirectory=%h
Nice=10
IOSchedulingClass=idle
NoNewPrivileges=yes
LogLevelMax=notice
SyslogLevel=warning
TimeoutStartSec={SERVICE_TIMEOUT}
"""


def timer_text() -> str:
    return """# claude-api-cost: written by `claude-api-cost start`; removed by `claude-api-cost stop`.
[Unit]
Description=claude-api-cost: refresh the live report every minute

[Timer]
OnCalendar=*-*-* *:*:00
AccuracySec=30s

[Install]
WantedBy=timers.target
"""


_LAUNCHER = r'''# claude-api-cost background job (Linux). Written by `claude-api-cost start`; a systemd user
# timer runs it every minute. It runs claude-api-cost's refresh while the program is installed.
# If the program has been missing for {grace} seconds (it was removed some other way than
# `claude-api-cost uninstall`), it removes everything claude-api-cost set up: Claude Code's
# status line setting (only if it is claude-api-cost's; the one it replaced comes back), this data folder (only if it holds
# nothing but claude-api-cost's files), the claude-api-cost command (only if it is the
# installer's), and then this job. An install or update in progress (it holds a lock) never counts
# as "missing", and an update killed half way is undone (the old program is put back).
import errno, json, os, re, shutil, subprocess, sys, time

ENV = {env!r}

RUN = {run!r}
DATA = {data!r}
SETTINGS = {settings!r}
COMMAND = {command!r}
COMMAND_TAG = {command_tag!r}
UNITS = {units!r}
TIMER = {timer!r}
GRACE = {grace!r}
OWN = {own!r}
SAVED = {saved!r}
WANTS = {wants!r}
LOCK = {lock!r}
LEFTOVER = {leftover!r}
PROGRAM_DIR = os.path.dirname(RUN)

{settings_code}

def own(name):
    m = re.fullmatch(r'\.(.+)\.\d+\.tmp', name)
    return name in OWN or bool(m and m.group(1) in OWN)


def systemctl(*args):
    try:
        subprocess.run(['systemctl', '--user'] + list(args), capture_output=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        pass


def leftovers():
    found = []
    for folder in set([os.path.dirname(PROGRAM_DIR), os.path.dirname(COMMAND)]):
        try:
            names = os.listdir(folder)
        except OSError:
            continue
        found += [os.path.join(folder, n) for n in names if re.fullmatch(LEFTOVER, n)]
    return found


def take_lock():
    """The install lock: a file descriptor, -1 if there is no lock to take, None if an install holds it."""
    try:
        fd = os.open(LOCK, os.O_RDWR | os.O_CREAT, 0o600)
    except OSError:
        return -1
    try:
        import fcntl  # here, not at the top: the shared settings code is also exercised on other systems
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except ImportError:
        os.close(fd)
        return -1
    except OSError as exc:
        os.close(fd)
        return None if exc.errno in (errno.EAGAIN, errno.EACCES) else -1
    return fd


def kept_olds():
    """Old copies of the program set aside by an update (complete ones only), newest first."""
    olds = [p for p in leftovers() if p.endswith('.old') and os.path.dirname(p) == os.path.dirname(PROGRAM_DIR)
            and not os.path.islink(p) and os.path.isfile(os.path.join(p, 'run.py'))
            and os.path.isfile(os.path.join(p, 'install.json'))]
    return sorted(olds, key=os.path.getmtime, reverse=True)


def restore_old():
    """An update killed between its two renames leaves the old program aside: put it back."""
    if os.path.lexists(PROGRAM_DIR):
        return False
    for path in kept_olds():
        try:
            os.rename(path, PROGRAM_DIR)
            return True
        except OSError:
            continue
    return False


def clean_up():
    try:
        disconnect(SETTINGS, os.path.join(DATA, SAVED))
    except Exception:
        pass  # a settings file that can't be edited safely is left alone; the rest still goes
    try:
        with open(COMMAND, encoding='utf-8') as f:
            if COMMAND_TAG in f.read(4096):
                os.remove(COMMAND)
    except (OSError, ValueError):
        pass
    try:
        names = os.listdir(DATA)
    except OSError:
        names = None
    if names is not None and all(own(n) for n in names):
        shutil.rmtree(DATA, ignore_errors=True)
    else:
        try:
            os.remove(os.path.join(DATA, 'program-missing-since'))
        except OSError:
            pass
    for path in leftovers():
        if os.path.isdir(path) and not os.path.islink(path):
            shutil.rmtree(path, ignore_errors=True)
        else:
            try:
                os.remove(path)
            except OSError:
                pass
    try:
        os.remove(LOCK)
    except OSError:
        pass
    # Last: stop the timer (never this run itself), then remove the job's files. Without a session
    # bus `disable` can't run, and the timer's link would stay behind dangling: remove it directly.
    systemctl('disable', '--now', TIMER)
    for unit in UNITS + [WANTS]:
        try:
            os.remove(unit)
        except OSError:
            pass
    systemctl('daemon-reload')


def release(fd):
    if fd is not None and fd >= 0:
        os.close(fd)


def main():
    os.environ.update(ENV)
    try:
        os.chdir(os.path.expanduser('~'))
    except OSError:
        pass
    marker = os.path.join(DATA, 'program-missing-since')
    if not os.path.isfile(RUN):
        lock = take_lock()
        if lock is None:
            return  # being installed or updated right now: not missing
        if restore_old():
            release(lock)  # the refresh below may start an update, which needs the lock
        elif kept_olds():
            # An update failed and its old copy couldn't be put back yet: the program wasn't
            # removed, so no clock towards the self-clean (which would delete that copy and the
            # data). The next run, or installing again, puts it back.
            release(lock)
            return
        else:
            missing(marker)
            release(lock)
            return
    try:
        os.remove(marker)
    except OSError:
        pass
    import runpy
    sys.argv = [RUN, '--data-dir', DATA, 'refresh']
    runpy.run_path(RUN, run_name='__main__')


def missing(marker):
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


def launcher_source(install: dict, ddir: Path, grace: int = GRACE_SECONDS) -> str:
    return _LAUNCHER.format(run=str(Path(install["program"]) / "run.py"), data=str(ddir),
                            settings=str(background.settings_path()), command=str(install["command"] or command_path()),
                            command_tag=COMMAND_TAG, units=[str(p) for p in unit_paths()], timer=TIMER,
                            grace=int(grace), own=sorted(config.DATA_FILES), saved=config.SAVED_STATUSLINE,
                            wants=str(wants_link()), lock=str(lock_path(Path(install["program"]))), leftover=LEFTOVER,
                            settings_code=background.settings_code(), env=background.job_env())


def _write(path: Path, text: str) -> bool:
    """Write the file if its content differs. Returns whether it changed."""
    from .files import write_atomic
    try:
        if path.read_text(encoding="utf-8") == text:
            return False
    except OSError:
        pass
    path.parent.mkdir(parents=True, exist_ok=True)
    write_atomic(path, text)
    return True


# ------------------------------------------------------------------ start, stop, upkeep

def cron_line(command: Path, ddir: Path | None = None) -> str:
    """The crontab line for systems without systemd. Guarded, so that once claude-api-cost is
    removed it does nothing (an unguarded line would make cron mail "not found" every minute).
    Cron doesn't read shell profiles: it is told the data folder if that isn't where cron would look,
    and Claude Code's folder if that was moved."""
    def quote(value) -> str:
        return shlex.quote(str(value)).replace("%", r"\%")   # % is a new line in a crontab
    usual = Path.home() / ".local" / "share" / config.APP
    data = f" --data-dir {quote(ddir)}" if ddir and ddir != usual else ""
    env = "".join(f"{k}={quote(v)} " for k, v in background.job_env().items())
    return f"* * * * * [ -x {quote(command)} ] && {env}{quote(command)}{data} refresh"


def _crontab_list() -> str:
    try:
        r = subprocess.run(["crontab", "-l"], capture_output=True, text=True, timeout=10, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return ""
    return r.stdout if r.returncode == 0 else ""


def cron_advice(command: Path | None = None) -> list[str]:
    """If the crontab has a line that runs claude-api-cost, say to remove it. The crontab is never
    edited from here: it is one file shared with the user's other jobs, and rewriting it can't be
    done atomically or undone, so the user does it (`crontab -e`)."""
    command = command or command_path()
    lines = [l.strip() for l in _crontab_list().splitlines()
             if not l.lstrip().startswith("#") and str(command) in l.replace("'", "") and "refresh" in l]
    if not lines:
        return []
    return ["Your crontab still has a line that runs claude-api-cost every minute. Remove it with `crontab -e`:\n"
            + "\n".join(f"  {l}" for l in lines)]


def _remove_job_files(ddir: Path | None) -> None:
    for p in [*unit_paths(), wants_link()] + ([ddir / LAUNCHER] if ddir else []):
        p.unlink(missing_ok=True)
    if ddir:
        try:
            ddir.rmdir()   # only if it is empty: the folder start made, not the user's data
        except OSError:
            pass


def start(install: dict | None, ddir: Path, replace_statusline: bool = False) -> list[str]:
    if install is None:
        raise ValueError("`start` sets up the background job when claude-api-cost is installed with its Linux "
                         "installer (see README). Otherwise run `claude-api-cost refresh` from cron every minute.")
    command = Path(install["command"] or command_path())
    problem = python_problem(install)
    if problem and not shutil.which("python3"):
        raise ValueError(f"The Python it was installed with ({install['python']}) is gone and there is no python3 "
                         "on PATH: run the installer again with the Python you have now (see README).")
    ddir = Path(os.path.abspath(ddir))  # the job runs from another folder: no relative paths
    ddir.mkdir(parents=True, exist_ok=True)
    notes = [background.connect_statusline(command, replace_statusline, ddir)]
    if problem:
        notes.append(problem)
    if not systemd_available():
        notes.append("No background job: systemd user services aren't available here (for example WSL without "
                     "systemd, or a container). To keep the report up to date, add this line with `crontab -e` "
                     "(it does nothing once claude-api-cost is removed; remove it then):\n"
                     f"  {cron_line(command, ddir)}")
        return notes
    _write(ddir / LAUNCHER, launcher_source(install, ddir))
    _write(units_dir() / SERVICE, service_text(install["python"], ddir / LAUNCHER))
    _write(units_dir() / TIMER, timer_text())
    for args in (("daemon-reload",), ("enable", "--now", TIMER), ("start", "--no-block", SERVICE)):
        if err := _try(*args):
            _remove_job_files(ddir)   # a failed start leaves no half-installed job behind
            raise ValueError(f"systemctl --user {' '.join(args)} failed: {err}. The background job was not set up "
                             "(the status line setting stays; `claude-api-cost stop` removes it).")
    notes.append(f"Report refreshes every minute in the background (systemd user timer {TIMER}), while you are "
                 "logged in. To keep it running when you aren't: loginctl enable-linger")
    return notes


def is_running() -> bool:
    return any(os.path.lexists(p) for p in [*unit_paths(), wants_link()])


def stop(ddir: Path | None = None, command: Path | None = None) -> list[str]:
    notes = []
    if is_running():
        # The timer first (no new run), then the service: `disable --now` leaves a refresh that is
        # running, and it could write into the data folder after that is removed. `stop` waits for it.
        failed = [f"systemctl --user {' '.join(a)}: {err}" for a in (("disable", "--now", TIMER), ("stop", SERVICE))
                  if (err := _try(*a))]
        for p in [*unit_paths(), wants_link()]:  # the link too: without a session bus `disable` can't remove it
            p.unlink(missing_ok=True)
        _try("daemon-reload")
        _try("reset-failed", SERVICE)
        notes.append("Background refresh stopped.")
        if failed:
            notes.append("systemd could not be asked to stop it (" + "; ".join(failed) + "). Its files were removed "
                         "by hand; if the timer still seems to run, log out and in again.")
    if note := background.disconnect_statusline(ddir):
        notes.append(note)
    notes += cron_advice(command)
    return notes or ["Nothing was running."]


def sync(install: dict | None, ddir: Path) -> list[str]:
    """After an update: bring the launcher and the job's files up to date. Never restarts the job
    from inside itself; systemd reads the new files on the next run."""
    if install is None or not (ddir / LAUNCHER).exists():
        return []
    updated = []
    with background.with_job_env(background.launcher_env(ddir / LAUNCHER)):
        source = launcher_source(install, ddir)
    if _write(ddir / LAUNCHER, source):
        updated.append(LAUNCHER)
    units = [name for name, text in ((SERVICE, service_text(install["python"], ddir / LAUNCHER)), (TIMER, timer_text()))
             if (units_dir() / name).exists() and _write(units_dir() / name, text)]
    if units:
        _try("daemon-reload")
        updated += units
    return updated


def is_our_command(path: Path) -> bool:
    try:
        with path.open(encoding="utf-8") as f:
            return COMMAND_TAG in f.read(4096)
    except (OSError, ValueError):
        return False


def remove_program(install: dict) -> None:
    """The program folder (only if it is the installer's), the command (only if it is ours), what a
    killed install left beside them, and the install lock."""
    program = Path(install["program"])
    if read_record(program) is None:
        raise ValueError(f"{program} wasn't installed by the Linux installer; not removed")
    command = Path(install["command"] or command_path())
    try:
        fd = acquire_lock(lock_path(program))
    except InstallBusy as exc:
        raise ValueError(str(exc)) from None
    try:
        if is_our_command(command):
            command.unlink()
        shutil.rmtree(program)
        clean_leftovers(program, command)
        lock_path(program).unlink(missing_ok=True)
    finally:
        release_lock(fd)
