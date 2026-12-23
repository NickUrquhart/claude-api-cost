"""Background job, tray icon, status line and clean removal on Windows (installed with Scoop).

`claude-api-cost start` sets up, for you only and without administrator rights:

  Task Scheduler task "claude-api-cost refresh"  runs launcher.vbs (in the data folder) every
                                                  minute with no window; that runs launcher.py
                                                  with Scoop's Python, which runs `refresh`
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
but this tool's files), then the task. `scoop update` is far quicker than the wait, and while
Scoop's folder for the program still holds a version (an update running, or one that was
interrupted and left no `current` link) the program counts as present for a week.

Scoop's Python can go first (`scoop uninstall python`, or Scoop's folder deleted). launcher.vbs, the
task's action, then notices that Python is gone and, after the same wait, runs cleanup.ps1
(PowerShell only) to remove the same things. The Scoop uninstall hook runs the same PowerShell.
"""

from __future__ import annotations

import contextlib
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

from . import background, config, db, scoop_manifest

TASK = "claude-api-cost refresh"
RUN_VALUE = "claude-api-cost"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
APPROVED_KEY = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"
TRAY = "claude-api-cost-tray.exe"
LAUNCHER = "launcher.py"
WRAPPER = "launcher.vbs"  # what the task runs: starts Python if it is there, else cleans up
CLEANUP = "cleanup.ps1"  # the clean-up without Python (also the Scoop uninstall hook's text)
MARKER = "program-missing-since"
PY_MARKER = "python-missing-since"  # empty; its age is how long Python has been missing
TRAY_LOCK = ".tray.lock"
LOCK_WAIT = 30.0  # seconds to wait for another copy of the tray to be put in place
PENDING_SECONDS = 7 * 24 * 3600  # how long a Scoop folder with a version but no `current` counts as an update
# The task may run an automatic update (updates.INSTALL_TIMEOUT, 900 s, plus the download and the
# refresh itself), so Task Scheduler must not kill it before that (a test keeps this above it).
EXECUTION_LIMIT_SECONDS = 1800
OEM = "oem" if sys.platform == "win32" else "cp437"  # the console code page; "oem" exists only on Windows
SANDBOX = "claude-api-cost.tray"  # AppContainer profile name (the tray's own constant)
GRACE_SECONDS = background.GRACE_SECONDS
NO_WINDOW = 0x08000000  # CREATE_NO_WINDOW: never flash a console window
DETACHED = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
BREAKAWAY = 0x01000000  # CREATE_BREAKAWAY_FROM_JOB


def system32() -> Path:
    return Path(os.environ.get("SystemRoot") or r"C:\Windows") / "System32"


def _decode(data: bytes | None, encoding: str) -> str:
    """Text from a program's output. Never fails: a character that doesn't fit becomes U+FFFD."""
    return (data or b"").decode(encoding, errors="replace")


def _run(exe: str, *args: str, encoding: str = OEM) -> subprocess.CompletedProcess:
    """Run a Windows program from System32 and return its output as text. schtasks, tasklist and
    taskkill write in the console (OEM) code page, not the ANSI one `text=True` would assume: on a
    localised Windows a message with an accented letter would raise UnicodeDecodeError."""
    return _as_text(_capture(exe, *args), encoding)


def _capture(exe: str, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run([str(system32() / exe), *args], capture_output=True, timeout=60, creationflags=NO_WINDOW)


def _as_text(r: subprocess.CompletedProcess, encoding: str) -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(r.args, r.returncode, _decode(r.stdout, encoding), _decode(r.stderr, encoding))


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
# claude-api-cost's; the one it replaced comes back), this data folder (only if it holds nothing but claude-api-cost's files),
# and then this job. `scoop update` takes far less time than that. While Scoop's folder for the
# program still holds a version (an update is running, or was interrupted before Scoop made its
# `current` link again) the program is not "removed": the wait is {pending} seconds instead.
import json, os, re, shutil, subprocess, sys, time

ENV = {env!r}
RUN = {run!r}
DATA = {data!r}
SETTINGS = {settings!r}
TASK = {task!r}
RUN_VALUE = {run_value!r}
RUN_KEYS = {run_keys!r}
TRAY = {tray!r}
SANDBOX = {sandbox!r}
GRACE = {grace!r}
PENDING = {pending!r}
OWN = {own!r}
SAVED = {saved!r}
SYSTEM32 = os.path.join(os.environ.get('SystemRoot') or 'C:\\Windows', 'System32')
NO_WINDOW = 0x08000000

{settings_code}

def own(name):
    m = re.fullmatch(r'\.(.+)\.\d+\.tmp', name)
    return name in OWN or bool(m and m.group(1) in OWN)


def system(exe, *args):
    try:
        subprocess.run([os.path.join(SYSTEM32, exe)] + list(args), capture_output=True, timeout=60,
                       creationflags=NO_WINDOW)
    except (OSError, subprocess.SubprocessError):
        pass


def remove_profile():
    """The tray's sandbox profile (its own function, like system(): tests replace both)."""
    try:
        import ctypes
        ctypes.WinDLL('userenv').DeleteAppContainerProfile(ctypes.c_wchar_p(SANDBOX))
    except (OSError, AttributeError):
        pass


def update_pending():
    """Scoop's folder for the program (RUN is in its `current` folder) holds a version that has the
    program in it, but `current` leads nowhere: Scoop is in the middle of an update, or one was
    interrupted. (After a real uninstall Scoop removes the whole folder.)"""
    apps = os.path.dirname(os.path.dirname(RUN))
    try:
        return any(n.lower() != 'current' and os.path.isfile(os.path.join(apps, n, 'run.py'))
                   for n in os.listdir(apps))
    except OSError:
        return False


def clean_up():
    try:
        disconnect(SETTINGS, os.path.join(DATA, SAVED))
    except Exception:
        pass  # a settings file that can't be edited safely is left alone; the rest still goes
    import winreg
    for key in RUN_KEYS:
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key, 0, winreg.KEY_SET_VALUE) as k:
                winreg.DeleteValue(k, RUN_VALUE)
        except OSError:
            pass
    system('taskkill.exe', '/F', '/T', '/IM', TRAY)
    time.sleep(2)
    remove_profile()
    try:
        names = os.listdir(DATA)
    except OSError:
        names = None
    if names is not None and all(own(n) for n in names):
        for _ in range(20):  # a program that was just stopped can hold its file for a moment
            shutil.rmtree(DATA, ignore_errors=True)
            if not os.path.exists(DATA):
                break
            system('taskkill.exe', '/F', '/T', '/IM', TRAY)
            time.sleep(1)
    else:
        try:
            os.remove(os.path.join(DATA, 'program-missing-since'))
        except OSError:
            pass
    system('schtasks.exe', '/Delete', '/TN', TASK, '/F')


def main():
    os.environ.update(ENV)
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
    if now - since >= (max(GRACE, PENDING) if update_pending() else GRACE):
        clean_up()


if __name__ == '__main__':
    main()
'''


def launcher_source(run: Path, ddir: Path, grace: int = GRACE_SECONDS) -> str:
    return _LAUNCHER.format(run=str(run), data=str(ddir), settings=str(background.settings_path()), task=TASK,
                            run_value=RUN_VALUE, run_keys=(RUN_KEY, APPROVED_KEY), tray=TRAY, sandbox=SANDBOX,
                            grace=int(grace), pending=max(int(grace), PENDING_SECONDS), own=sorted(config.DATA_FILES), saved=config.SAVED_STATUSLINE,
                            settings_code=background.settings_code(), env=background.job_env())


def task_xml(pythonw: Path, launcher: Path, workdir: Path, wrapper: Path | None = None) -> str:
    """The task's definition. `workdir` must not be the data folder (it couldn't be deleted).
    With `wrapper` (launcher.vbs) the task runs that with the Windows Script Host, with no window;
    without it, Scoop's pythonw runs `launcher` directly."""
    q = lambda p: escape(str(p))  # noqa: E731
    command, arguments = (system32() / "wscript.exe", f'//B //Nologo "{q(wrapper)}"') if wrapper \
        else (pythonw, f'-I "{q(launcher)}"')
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
    <ExecutionTimeLimit>PT{EXECUTION_LIMIT_SECONDS // 60}M</ExecutionTimeLimit>
    <Priority>7</Priority>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{q(command)}</Command>
      <Arguments>{arguments}</Arguments>
      <WorkingDirectory>{q(workdir)}</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
"""


# What the task runs. Task Scheduler would otherwise start Scoop's pythonw directly, and with
# Scoop's Python gone (`scoop uninstall python`, Scoop's folder deleted) that fails every minute
# forever. A .vbs run by wscript.exe (//B: no prompts, and no window, unlike cmd or PowerShell,
# which flash one) can look first. While Python is there it just runs launcher.py and passes on
# its exit code.
_WRAPPER = r"""' claude-api-cost background job (Windows). Written by `claude-api-cost start`; Task Scheduler runs
' it every minute. While Scoop's Python is there it runs launcher.py. If Python has been missing for
' {grace} seconds (`scoop uninstall python`, Scoop's folder deleted) it runs cleanup.ps1, which removes
' everything claude-api-cost set up (and this job) with PowerShell alone. While Scoop's folder for Python
' still holds a version (`scoop update python` is running, or was interrupted) Python was not
' removed: the wait is {pending} seconds instead.
Option Explicit
Const GRACE = {grace}
Const PENDING = {pending}
Dim PYTHONW, LAUNCHER, MARKER, CLEANUP, sh, fso, Q, wait, apps, d, found
PYTHONW = {pythonw}
LAUNCHER = {launcher}
MARKER = {marker}
CLEANUP = {cleanup}
Q = Chr(34)
Set sh = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")
If fso.FileExists(PYTHONW) Then
    On Error Resume Next
    If fso.FileExists(MARKER) Then fso.DeleteFile MARKER, True
    On Error GoTo 0
    WScript.Quit sh.Run(Q & PYTHONW & Q & " -I " & Q & LAUNCHER & Q, 0, True)
End If
On Error Resume Next
' Anything unexpected here leaves the long wait.
wait = PENDING
found = False
apps = fso.GetParentFolderName(fso.GetParentFolderName(PYTHONW))
If fso.FolderExists(apps) Then
    For Each d In fso.GetFolder(apps).SubFolders
        If LCase(d.Name) <> "current" Then
            If fso.FileExists(fso.BuildPath(d.Path, "pythonw.exe")) Then found = True
        End If
    Next
End If
If Err.Number = 0 And Not found Then wait = GRACE
Err.Clear
If Not fso.FileExists(MARKER) Then
    fso.CreateTextFile(MARKER, True).Close
ElseIf DateDiff("s", fso.GetFile(MARKER).DateLastModified, Now) >= wait Then
    sh.Run Q & sh.ExpandEnvironmentStrings("%SystemRoot%") & "\System32\WindowsPowerShell\v1.0\powershell.exe" & Q & _
        " -NoProfile -NonInteractive -ExecutionPolicy Bypass -File " & Q & CLEANUP & Q, 0, False
End If
"""


def _vbs(text: str) -> str:
    """A VBScript expression whose value is `text`. A path can't be written into a string literal
    safely: VBScript ends one at U+201C and U+201D as well as at ", and there may be other quirks
    like it. So only plain printable ASCII (but never ") goes into a literal; every other character
    is built with ChrW, one UTF-16 unit at a time, which doesn't depend on the file's encoding either."""
    parts: list[str] = []
    literal = ""
    data = text.encode("utf-16-le", errors="surrogatepass")
    for i in range(0, len(data), 2):
        unit = int.from_bytes(data[i:i + 2], "little")
        if 0x20 <= unit < 0x7F and unit != 0x22:
            literal += chr(unit)
            continue
        if literal:
            parts.append(f'"{literal}"')
            literal = ""
        parts.append(f"ChrW({unit})")
    if literal or not parts:
        parts.append(f'"{literal}"')
    return " & ".join(parts)


def wrapper_source(pythonw: Path, launcher: Path, ddir: Path, grace: int = GRACE_SECONDS) -> str:
    return _WRAPPER.format(pythonw=_vbs(str(pythonw)), launcher=_vbs(str(launcher)), marker=_vbs(str(ddir / PY_MARKER)),
                           cleanup=_vbs(str(ddir / CLEANUP)), grace=int(grace),
                           pending=max(int(grace), PENDING_SECONDS))


# PowerShell ends a single-quoted string at any of these, not just at ': U+2018, U+2019, U+201A and
# U+201B are single quotes to its tokenizer too (Word and chat apps turn ' into them, and a Windows
# user name may contain one: O’Brien). Inside a string, two single-quote characters in a row make one
# literal character (the second of the two), so doubling each one gives back the same character.
_PS_QUOTES = "'\u2018\u2019\u201a\u201b"


def _ps(text: str) -> str:
    """A PowerShell single-quoted string whose value is `text`: nothing in it is special except the
    quote characters, which are doubled ($, the backtick, % and \\ are plain in this kind of string)."""
    return "'" + "".join(c * 2 if c in _PS_QUOTES else c for c in text) + "'"


def cleanup_lines() -> list[str]:
    """PowerShell that removes everything claude-api-cost set up, with no Python: the job, the
    sign-in entries, the tray, its sandbox profile and the data folder (only if it holds nothing but
    this tool's files, by the rules of config.DATA_FILES). Expects $data to be set. Used by
    cleanup.ps1 and by the Scoop uninstall hook. The status line setting in Claude Code's
    settings.json is not edited here (that takes the Python code); a dangling one is harmless."""
    keys = ", ".join(_ps(k) for k in (RUN_KEY, APPROVED_KEY))
    return [
        "$ErrorActionPreference = 'SilentlyContinue'",
        "$sys32 = Join-Path $env:SystemRoot 'System32'",
        f"& (Join-Path $sys32 'schtasks.exe') /Delete /TN {_ps(TASK)} /F *> $null",
        f"foreach ($key in @({keys})) {{",
        f"    Remove-ItemProperty -Path ('HKCU:\\' + $key) -Name {_ps(RUN_VALUE)}",
        "}",
        f"& (Join-Path $sys32 'taskkill.exe') /F /T /IM {_ps(TRAY)} *> $null",
        "Start-Sleep -Seconds 2",
        "try {",
        "    Add-Type -Namespace ClaudeApiCost -Name Userenv -MemberDefinition "
        "'[DllImport(\"userenv.dll\", CharSet = CharSet.Unicode)] public static extern int "
        "DeleteAppContainerProfile(string name);'",
        f"    [void][ClaudeApiCost.Userenv]::DeleteAppContainerProfile({_ps(SANDBOX)})",
        "} catch { }",
        f"$own = @({', '.join(_ps(n) for n in sorted(config.DATA_FILES))})",
        "if (Test-Path -LiteralPath $data -PathType Container) {",
        "    $foreign = @(Get-ChildItem -LiteralPath $data -Force | Where-Object {",
        "        $n = $_.Name",
        "        -not (($own -ccontains $n) -or (($n -cmatch '^\\.(.+)\\.[0-9]+\\.tmp$') -and ($own -ccontains $Matches[1])))",
        "    })",
        "    if ($foreign.Count -eq 0) {",
        "        for ($i = 0; ($i -lt 10) -and (Test-Path -LiteralPath $data); $i++) {",
        "            Remove-Item -LiteralPath $data -Recurse -Force",
        "            if (Test-Path -LiteralPath $data) { Start-Sleep -Seconds 1 }",
        "        }",
        "    } else {",
        f"        foreach ($m in @({_ps(MARKER)}, {_ps(PY_MARKER)})) {{ Remove-Item -LiteralPath (Join-Path $data $m) -Force }}",
        "    }",
        "}",
    ]


def cleanup_script() -> str:
    """cleanup.ps1. It lives in the data folder, so the folder is its own ($PSScriptRoot) and no
    path is written into it: there is then nothing in it to quote wrongly."""
    return "\n".join(["# claude-api-cost: remove everything it set up, with PowerShell alone (no Python needed).",
                      "# Written by `claude-api-cost start`; launcher.vbs runs it if Scoop's Python has gone.",
                      "# It cleans up the folder it is in (the data folder).",
                      "$data = $PSScriptRoot",
                      "if (-not $data) { exit 1 }",
                      *cleanup_lines()]) + "\n"


def uninstaller_script() -> list[str]:
    """The Scoop uninstall hook's PowerShell, for the manifest (scoop_manifest.manifest)."""
    return [
        "$scoopScripts = @(Get-PSCallStack | ForEach-Object ScriptName | Where-Object {",
        "    $_ -and $scoopdir -and $_.StartsWith(\"$scoopdir\\\", [StringComparison]::OrdinalIgnoreCase) })",
        f"if (-not $env:{scoop_manifest.OWN_UNINSTALL_ENV} -and",
        "    $scoopScripts -match '\\\\(libexec\\\\scoop-uninstall|bin\\\\uninstall)\\.ps1$') {",
        "    $py = Join-Path (appdir 'python' $global) 'current\\python.exe'",
        "    if (Test-Path $py) {",
        "        & $py -I \"$dir\\run.py\" uninstall --yes --keep-program",
        "    } else {",
        "        # Scoop's Python went first: do the clean-up in PowerShell (a child scope keeps",
        "        # these names out of Scoop's own).",
        "        & {",
        "            $data = if ($env:CLAUDE_API_COST_HOME) { $env:CLAUDE_API_COST_HOME } "
        "else { Join-Path $env:LOCALAPPDATA 'claude-api-cost' }",
        *["            " + line for line in cleanup_lines()],
        "        }",
        "    }",
        "}",
    ]


def _write(path: Path, text: str, encoding: str = "utf-8") -> bool:
    """Write the file if its content differs. Returns whether it changed. `encoding` other than
    UTF-8 is for the two scripts Windows' own interpreters read (a BOM tells them which)."""
    from .files import replace, write_atomic
    if encoding == "utf-8":
        try:
            if path.read_text(encoding="utf-8") == text:
                return False
        except OSError:
            pass
        write_atomic(path, text)
        return True
    data = text.replace("\n", "\r\n").encode(encoding)
    try:
        if path.read_bytes() == data:
            return False
    except OSError:
        pass
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_bytes(data)
    replace(tmp, path)
    return True


def wsh_enabled() -> bool:
    """False if the Windows Script Host has been switched off (a policy some workplaces set): the
    task then runs Python directly and has no Python-free clean-up of its own."""
    w = _registry()
    for root in ("HKEY_CURRENT_USER", "HKEY_LOCAL_MACHINE"):
        try:
            with w.OpenKey(getattr(w, root), r"Software\Microsoft\Windows Script Host\Settings") as k:
                if int(w.QueryValueEx(k, "Enabled")[0]) == 0:
                    return False
        except (OSError, AttributeError, ValueError, TypeError):
            pass
    return True


def vbscript_present() -> bool:
    """False if Windows has no VBScript, which launcher.vbs needs: Microsoft makes it an optional
    feature, off by default, in 2027. The task then runs Python directly, as in wsh_enabled."""
    return sys.platform != "win32" or (system32() / "vbscript.dll").is_file()


def write_job_files(paths: dict[str, Path], ddir: Path) -> tuple[bool, list[str]]:
    """The launcher and, if the Script Host is on, its wrapper and the Python-free clean-up.
    Returns whether the task should run the wrapper, and the names of the files that changed."""
    files = [(LAUNCHER, launcher_source(paths["run"], ddir), "utf-8")]
    wrapped = wsh_enabled() and vbscript_present()
    if wrapped:
        files += [(WRAPPER, wrapper_source(paths["pythonw"], ddir / LAUNCHER, ddir), "utf-16"),
                  (CLEANUP, cleanup_script(), "utf-8-sig")]
    return wrapped, [name for name, text, enc in files if _write(ddir / name, text, enc)]


def register_job(paths: dict[str, Path], ddir: Path) -> None:
    wrapped, _changed = write_job_files(paths, ddir)
    _register_task(task_xml(paths["pythonw"], ddir / LAUNCHER, Path.home(), ddir / WRAPPER if wrapped else None), ddir)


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


@contextlib.contextmanager
def _tray_lock(ddir: Path):
    """One tray copy at a time: `start` by hand can overlap the minute job. Waits up to LOCK_WAIT
    seconds, then raises OSError (the other one is doing the same work)."""
    fd = os.open(ddir / TRAY_LOCK, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        deadline = time.monotonic() + LOCK_WAIT
        while True:
            try:
                if sys.platform == "win32":
                    import msvcrt
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise OSError("another copy of the tray program is being put in place") from None
                time.sleep(0.1)
        try:
            yield
        finally:
            if sys.platform == "win32":  # released on close only "eventually"
                import msvcrt
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    finally:
        os.close(fd)


STALE_TEMP_SECONDS = 300  # a half-written copy this old was left by a run that died


def _remove_old_tray_files(ddir: Path) -> None:
    """Earlier builds (moved aside; Windows refuses while one still runs) and copies left half
    written by a run that died. Never a fresh one: with the lock held there is none of ours, but
    a copy made by an older version of this program, which had no lock, may be in progress."""
    for old in ddir.glob(f".{TRAY}.*.tmp"):
        try:
            if old.stat().st_mtime > time.time() - STALE_TEMP_SECONDS and not _is_aside(old):
                continue
            old.unlink()
        except OSError:
            pass


def _is_aside(path: Path) -> bool:
    """A moved-aside earlier build is named with a time in nanoseconds; a copy in progress, with a process number."""
    return len(path.name.split(".")[-2]) > 10


def sync_tray(src: Path, ddir: Path) -> bool:
    """Copy the tray program into the data folder if it isn't the same build. A running tray is
    moved aside (Windows allows renaming a running program) and restarts itself on the new one."""
    dst = ddir / TRAY
    changed = False
    with _tray_lock(ddir):
        if src.is_file() and not (dst.is_file() and _sha256(src) == _sha256(dst)):
            tmp = ddir / f".{TRAY}.{os.getpid()}.tmp"
            shutil.copyfile(src, tmp)
            if dst.exists():
                os.replace(dst, ddir / f".{TRAY}.{time.time_ns()}.tmp")
            os.replace(tmp, dst)
            changed = True
        _remove_old_tray_files(ddir)
    return changed


# ------------------------------------------------------------------ start / stop / upkeep

def tray_can_run_in(ddir: Path) -> bool:
    """The tray program only runs from a folder named claude-api-cost (tray/src/win/util.rs: that is
    the one folder its sandbox is given), so with --data-dir elsewhere it would exit at once, unseen."""
    return ddir.name.lower() == config.APP


def start(install: dict | None, ddir: Path, menubar: bool = True, replace_statusline: bool = False) -> list[str]:
    if install is None:
        raise ValueError("`start` sets up the background job when claude-api-cost is installed with Scoop "
                         "(see README). Otherwise run `claude-api-cost refresh` from Task Scheduler.")
    paths = program_paths(install)
    if not paths["pythonw"].is_file():
        raise ValueError(f"Scoop's Python was not found at {paths['pythonw'].parent}. Run: scoop install main/python")
    ddir = Path(os.path.abspath(ddir))  # the task runs from another folder: no relative paths
    notes = []
    leave_tray = False  # a custom data folder must not switch off the default folder's tray
    if menubar and not tray_can_run_in(ddir):
        notes.append(f"The tray icon was not set up: it only runs from a data folder named {config.APP}, and this "
                     f"one is {ddir}. The background job and the report work as usual.")
        menubar, leave_tray = False, True
    if menubar and not paths["tray"].is_file():
        raise ValueError(f"The tray program was not found at {paths['tray']}; use --no-menubar to skip it.")
    ddir.mkdir(parents=True, exist_ok=True)
    if menubar:
        notes.append(background.connect_statusline(statusline_command(paths["python"], paths["run"]),
                                                   replace_statusline, ddir))
    register_job(paths, ddir)
    _run("schtasks.exe", "/Run", "/TN", TASK)
    notes.append("Report refreshes every minute in the background (Task Scheduler: \"claude-api-cost refresh\").")
    if menubar:
        sync_tray(paths["tray"], ddir)
        _set_run_entry(ddir / TRAY)
        if not tray_running():
            _start_tray(ddir / TRAY, ddir)
        notes.append("Tray icon started, and starts when you sign in. Windows may hide new icons: drag it from "
                     "the ^ overflow onto the taskbar to keep it in view.")
    elif not leave_tray:
        _remove_run_entry()
        if _stop_tray():
            notes.append("Tray icon turned off.")
    return notes


REFRESH_WAIT = 30.0  # seconds a refresh that was running is given to let go of the data folder


def end_refresh(ddir: Path | None) -> None:
    """Stop the job from starting again, end a run in progress and wait (a bounded time) for it to
    let go of the data folder, so that files are not removed from under it."""
    _run("schtasks.exe", "/Change", "/TN", TASK, "/DISABLE")
    _run("schtasks.exe", "/End", "/TN", TASK)
    if ddir is None or not ddir.is_dir():
        return
    deadline = time.monotonic() + REFRESH_WAIT
    while True:
        with db.refresh_lock(ddir) as free:  # held for as long as a refresh runs, by whoever started it
            if free or time.monotonic() >= deadline:
                return
        time.sleep(0.5)


def stop(ddir: Path | None = None) -> list[str]:
    notes = []
    if task_exists():
        end_refresh(ddir)
        _run("schtasks.exe", "/Delete", "/TN", TASK, "/F")
        notes.append("Background refresh stopped.")
    if _remove_run_entry() | _stop_tray():
        notes.append("Tray icon stopped and removed from sign-in.")
    if note := background.disconnect_statusline(ddir):
        notes.append(note)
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
    if (ddir / LAUNCHER).exists():
        had_wrapper = (ddir / WRAPPER).exists()
        with background.with_job_env(background.launcher_env(ddir / LAUNCHER)):
            wrapped, changed = write_job_files(paths, ddir)
        if wrapped != had_wrapper or WRAPPER in changed:  # a job from before the wrapper, or its text changed
            _register_task(task_xml(paths["pythonw"], ddir / LAUNCHER, Path.home(), ddir / WRAPPER if wrapped else None), ddir)
            if not wrapped:  # the Script Host was switched off: the task no longer uses these
                for name in (WRAPPER, CLEANUP):
                    (ddir / name).unlink(missing_ok=True)
        updated += changed
    if run_entry() is not None and tray_can_run_in(ddir) and sync_tray(paths["tray"], ddir):
        updated.append(TRAY)
    return updated


def check_sandbox(ddir: Path) -> tuple[int, str]:
    exe = ddir / TRAY
    if not exe.is_file():
        return 1, f"The tray program isn't in {ddir} yet; run `claude-api-cost start` first."
    r = subprocess.run([str(exe), "--selftest"], capture_output=True, timeout=120, creationflags=NO_WINDOW)
    return r.returncode, _decode(r.stdout, "utf-8").strip()  # the tray writes UTF-8, not the console's code page
