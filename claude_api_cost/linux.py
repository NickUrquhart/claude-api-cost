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

import json
import os
import re
import shlex
import shutil
import subprocess
from pathlib import Path

from . import background, config

INSTALLER = "claude-api-cost-linux"   # install.json's "installer": how this copy is recognised
SERVICE = "claude-api-cost-refresh.service"
TIMER = "claude-api-cost-refresh.timer"
LAUNCHER = "launcher.py"
MARKER = "program-missing-since"
GRACE_SECONDS = background.GRACE_SECONDS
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


# ------------------------------------------------------------------ the job's files

def _exec_arg(value: str) -> str:
    """One ExecStart= word, with systemd's specifiers (%) neutralised; quoted only if it needs it.
    Control characters are refused, not quoted: a new line would start another directive."""
    if not _plain(value):
        raise ValueError(f"refusing a path with control characters in a unit file: {value!r}")
    value = value.replace("%", "%%")
    if re.fullmatch(r"[A-Za-z0-9_./+%-]+", value):
        return value
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def service_text(python: str, launcher: Path) -> str:
    return f"""# claude-api-cost: written by `claude-api-cost start`; removed by `claude-api-cost stop`.
[Unit]
Description=claude-api-cost: refresh the live report

[Service]
Type=oneshot
ExecStart={_exec_arg(python)} -I {_exec_arg(str(launcher))}
WorkingDirectory=%h
Nice=10
IOSchedulingClass=idle
NoNewPrivileges=yes
TimeoutStartSec=15min
"""


def timer_text() -> str:
    return """# claude-api-cost: written by `claude-api-cost start`; removed by `claude-api-cost stop`.
[Unit]
Description=claude-api-cost: refresh the live report every minute

[Timer]
OnCalendar=*-*-* *:*:00
AccuracySec=5s

[Install]
WantedBy=timers.target
"""


_LAUNCHER = r'''# claude-api-cost background job (Linux). Written by `claude-api-cost start`; a systemd user
# timer runs it every minute. It runs claude-api-cost's refresh while the program is installed.
# If the program has been missing for {grace} seconds (it was removed some other way than
# `claude-api-cost uninstall`), it removes everything claude-api-cost set up: Claude Code's
# status line setting (only if it is claude-api-cost's), this data folder (only if it holds
# nothing but claude-api-cost's files), the claude-api-cost command (only if it is the
# installer's), and then this job.
import json, os, re, shutil, subprocess, sys, time

RUN = {run!r}
DATA = {data!r}
SETTINGS = {settings!r}
COMMAND = {command!r}
COMMAND_TAG = {command_tag!r}
UNITS = {units!r}
TIMER = {timer!r}
GRACE = {grace!r}
OWN = {own!r}


def own(name):
    m = re.fullmatch(r'\.(.+)\.\d+\.tmp', name)
    return name in OWN or bool(m and m.group(1) in OWN)


def ours(status_line):
    cmd = status_line.get('command', '') if isinstance(status_line, dict) else ''
    return 'claude-api-cost' in cmd and cmd.rstrip().endswith('statusline')


def systemctl(*args):
    try:
        subprocess.run(['systemctl', '--user'] + list(args), capture_output=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        pass


def clean_up():
    try:
        with open(SETTINGS, encoding='utf-8') as f:
            d = json.load(f)
        if isinstance(d, dict) and ours(d.get('statusLine')):
            del d['statusLine']
            tmp = os.path.join(os.path.dirname(SETTINGS), '.%s.%d.tmp' % (os.path.basename(SETTINGS), os.getpid()))
            with open(tmp, 'w', encoding='utf-8') as f:
                f.write(json.dumps(d, indent=2) + '\n')
            os.replace(tmp, SETTINGS)
    except (OSError, ValueError):
        pass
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
    # Last: stop the timer (never this run itself), then remove the job's files.
    systemctl('disable', '--now', TIMER)
    for unit in UNITS:
        try:
            os.remove(unit)
        except OSError:
            pass
    systemctl('daemon-reload')


def main():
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


def launcher_source(install: dict, ddir: Path, grace: int = GRACE_SECONDS) -> str:
    return _LAUNCHER.format(run=str(Path(install["program"]) / "run.py"), data=str(ddir),
                            settings=str(background.settings_path()), command=str(install["command"] or command_path()),
                            command_tag=COMMAND_TAG, units=[str(p) for p in unit_paths()], timer=TIMER,
                            grace=int(grace), own=sorted(config.DATA_FILES))


def _write(path: Path, text: str) -> bool:
    """Write the file if its content differs. Returns whether it changed."""
    from .dashboard import write_atomic
    try:
        if path.read_text(encoding="utf-8") == text:
            return False
    except OSError:
        pass
    path.parent.mkdir(parents=True, exist_ok=True)
    write_atomic(path, text)
    return True


# ------------------------------------------------------------------ start, stop, upkeep

def start(install: dict | None, ddir: Path, replace_statusline: bool = False) -> list[str]:
    if install is None:
        raise ValueError("`start` sets up the background job when claude-api-cost is installed with its Linux "
                         "installer (see README). Otherwise run `claude-api-cost refresh` from cron every minute.")
    command = Path(install["command"] or command_path())
    if not Path(install["python"]).is_file():
        raise ValueError(f"The Python it was installed with ({install['python']}) is gone: run the installer again "
                         "with the Python you have now (see README).")
    ddir.mkdir(parents=True, exist_ok=True)
    notes = [background.connect_statusline(command, replace_statusline)]
    if not systemd_available():
        notes.append("No background job: systemd user services aren't available here (for example WSL without "
                     "systemd, or a container). To keep the report up to date, add this line with `crontab -e`:\n"
                     f"  * * * * * {shlex.quote(str(command))} refresh")
        return notes
    _write(ddir / LAUNCHER, launcher_source(install, ddir))
    _write(units_dir() / SERVICE, service_text(install["python"], ddir / LAUNCHER))
    _write(units_dir() / TIMER, timer_text())
    for args in (("daemon-reload",), ("enable", "--now", TIMER), ("start", "--no-block", SERVICE)):
        r = _systemctl(*args)
        if r.returncode != 0:
            raise RuntimeError(f"systemctl --user {' '.join(args)}: {(r.stderr or r.stdout).strip()}")
    notes.append(f"Report refreshes every minute in the background (systemd user timer {TIMER}), while you are "
                 "logged in. To keep it running when you aren't: loginctl enable-linger")
    return notes


def is_running() -> bool:
    return any(p.exists() for p in unit_paths())


def stop() -> list[str]:
    notes = []
    if is_running():
        try:
            _systemctl("disable", "--now", TIMER)
        except (OSError, subprocess.SubprocessError):
            pass
        for p in unit_paths():
            p.unlink(missing_ok=True)
        try:
            _systemctl("daemon-reload")
            _systemctl("reset-failed", SERVICE)
        except (OSError, subprocess.SubprocessError):
            pass
        notes.append("Background refresh stopped.")
    if background.disconnect_statusline():
        notes.append("Claude Code status line setting removed.")
    return notes or ["Nothing was running."]


def sync(install: dict | None, ddir: Path) -> list[str]:
    """After an update: bring the launcher and the job's files up to date. Never restarts the job
    from inside itself; systemd reads the new files on the next run."""
    if install is None or not (ddir / LAUNCHER).exists() or not Path(install["python"]).is_file():
        return []
    updated = []
    if _write(ddir / LAUNCHER, launcher_source(install, ddir)):
        updated.append(LAUNCHER)
    if (units_dir() / SERVICE).exists() and _write(units_dir() / SERVICE, service_text(install["python"], ddir / LAUNCHER)):
        updated.append(SERVICE)
        try:
            _systemctl("daemon-reload")
        except (OSError, subprocess.SubprocessError):
            pass
    return updated


def is_our_command(path: Path) -> bool:
    try:
        with path.open(encoding="utf-8") as f:
            return COMMAND_TAG in f.read(4096)
    except (OSError, ValueError):
        return False


def remove_program(install: dict) -> None:
    """The program folder (only if it is the installer's) and the command (only if it is ours)."""
    program = Path(install["program"])
    if read_record(program) is None:
        raise ValueError(f"{program} wasn't installed by the Linux installer; not removed")
    command = Path(install["command"] or command_path())
    if is_our_command(command):
        command.unlink()
    shutil.rmtree(program)
