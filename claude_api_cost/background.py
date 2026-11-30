"""Background jobs (macOS launchd) and the Claude Code status line connection.

`claude-api-cost start` installs two per-user launchd agents and connects the
status line:

  local.claude-api-cost.refresh  runs `claude-api-cost refresh` every 60 seconds
  local.claude-api-cost.menubar  runs the menu bar app at login (unless --no-menubar)
  Claude Code settings.json      statusLine = `claude-api-cost statusline`

The menu bar app runs in Apple's App Sandbox with no network access and read-only
access to the data folder; it only displays limits.json and summary.json.

Self-cleaning. Homebrew gives formulae no way to run anything on `brew uninstall`,
so each agent runs through a short shell wrapper kept in its own job file. If the
program has been missing for GRACE_SECONDS (it was removed some other way than
`claude-api-cost uninstall`), the wrapper removes the status line setting (only if
it is ours), both agents, the menu bar's sandbox folder and the data folder (only if
it holds nothing but this tool's files), then itself. The wait means `brew upgrade`
and `brew reinstall`, which remove the program for a moment, never trigger it.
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

REFRESH_LABEL = "local.claude-api-cost.refresh"
MENUBAR_LABEL = "local.claude-api-cost.menubar"
BUNDLE_ID = "local.claude-api-cost.menubar"
LEGACY_BREW_LABEL = "sh.brew.claude-api-cost"  # versions up to 0.4.0 used `brew services`
APP_NAME = "Claude API Cost.app"
EXECUTABLE = "claude-api-cost-menubar"
GRACE_SECONDS = 600
INTERVAL_SECONDS = 60


def agents_dir() -> Path:
    return Path.home() / "Library" / "LaunchAgents"


def plist_path(label: str) -> Path:
    return agents_dir() / f"{label}.plist"


def container_path() -> Path:
    """Where macOS keeps the sandboxed menu bar app's private container."""
    return Path.home() / "Library" / "Containers" / BUNDLE_ID


def marker_path() -> Path:
    """Exists only while the program is missing: when that was first noticed."""
    return Path.home() / "Library" / "Caches" / "local.claude-api-cost.program-missing-since"


def program_paths(prefix: Path | None) -> tuple[Path, Path]:
    """(command, menu bar app executable). Homebrew's opt link survives `brew upgrade`."""
    if prefix is not None:
        opt = prefix / "opt" / "claude-api-cost"
        return opt / "bin" / "claude-api-cost", opt / "libexec" / APP_NAME / "Contents" / "MacOS" / EXECUTABLE
    exe = shutil.which("claude-api-cost")
    if not exe:
        raise ValueError("claude-api-cost is not on your PATH")
    return Path(exe), Path("/nonexistent")


def _launchctl(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["/bin/launchctl", *args], capture_output=True, text=True, timeout=60)


def _domain() -> str:
    return f"gui/{os.getuid()}"


# ------------------------------------------------------------------ Claude Code status line

def settings_path() -> Path:
    return config.claude_home() / "settings.json"


def statusline_command(command: Path) -> str:
    return f"{shlex.quote(str(command))} statusline"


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


def statusline_is_ours() -> bool:
    try:
        return is_ours(json.loads(settings_path().read_text(encoding="utf-8")).get("statusLine"))
    except (OSError, ValueError, AttributeError):
        return False


def connect_statusline(command: Path | str, replace: bool = False) -> str:
    """Point Claude Code's status line at claude-api-cost (a program path, or a full command)."""
    cmd = command if isinstance(command, str) else statusline_command(command)
    p = settings_path()
    data = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    current = data.get("statusLine")
    if current and not is_ours(current) and not replace:
        raise ValueError("Claude Code already has a different status line "
                         f"({current.get('command') if isinstance(current, dict) else current}). "
                         "Run again with --replace-statusline to use claude-api-cost's instead; "
                         "without it the menu bar can't show your usage limits.")
    data["statusLine"] = {"type": "command", "command": cmd}
    p.parent.mkdir(parents=True, exist_ok=True)
    _write_settings(p, data)
    return f"Claude Code status line set to `{data['statusLine']['command']}`."


def disconnect_statusline() -> bool:
    p = settings_path()
    if not p.exists():
        return False
    data = json.loads(p.read_text(encoding="utf-8"))
    if not is_ours(data.get("statusLine")):
        return False
    del data["statusLine"]
    _write_settings(p, data)
    return True


# ------------------------------------------------------------------ self-cleaning wrapper

# Removes Claude Code's statusLine only if it runs claude-api-cost, keeping the
# file's permissions. JavaScript for Automation ships with every Mac.
_JXA = r"""ObjC.import('Foundation');
function run(argv) {
  var p = argv[0], fm = $.NSFileManager.defaultManager;
  var s = $.NSString.stringWithContentsOfFileEncodingError(p, $.NSUTF8StringEncoding, null);
  if (s.isNil()) return;
  var d = JSON.parse(ObjC.unwrap(s));
  var c = (d.statusLine && d.statusLine.command) || '';
  if (c.indexOf('claude-api-cost') < 0 || !/statusline\s*$/.test(c)) return;
  delete d.statusLine;
  var attrs = fm.attributesOfItemAtPathError(p, null);
  $(JSON.stringify(d, null, 2) + '\n').writeToFileAtomicallyEncodingError(p, true, $.NSUTF8StringEncoding, null);
  if (!attrs.isNil()) fm.setAttributesOfItemAtPathError(
    $.NSDictionary.dictionaryWithObjectForKey(attrs.objectForKey('NSFilePosixPermissions'), 'NSFilePosixPermissions'), p, null);
}"""


def ours_name_function() -> str:
    """Shell function `ours_name NAME`: the same rule as uninstall._own(), from the same list.

    True for an exact entry of config.DATA_FILES, or for .<entry>.<digits>.tmp.
    """
    names = " ".join(shlex.quote(n) for n in sorted(config.DATA_FILES))
    return f"""ours_name() {{
  for o in {names}; do [ "$1" = "$o" ] && return 0; done
  case "$1" in .*.tmp) ;; *) return 1 ;; esac
  for o in {names}; do
    mid=${{1#".$o."}}
    [ "$mid" = "$1" ] && continue
    mid=${{mid%.tmp}}
    case "$mid" in ''|*[!0-9]*) continue ;; esac
    return 0
  done
  return 1
}}"""


def wrapper(run: list[str], check: Path, self_label: str, ddir: Path, *, keep_alive: bool,
            grace: int = GRACE_SECONDS, launchctl: str = "/bin/launchctl",
            osascript: str = "/usr/bin/osascript") -> str:
    """Shell script for a job: run the program, or clean up once it has been gone long enough."""
    q = shlex.quote
    other = MENUBAR_LABEL if self_label == REFRESH_LABEL else REFRESH_LABEL
    wait = "/bin/sleep 60; exit 1" if keep_alive else "exit 0"
    return f"""# claude-api-cost background job. Runs the program if it is installed. If it has been
# removed for {grace} seconds (e.g. by `brew uninstall`), removes everything claude-api-cost
# set up, then this job. `brew upgrade`/`reinstall` are far quicker than that.
if [ -x {q(str(check))} ]; then /bin/rm -f {q(str(marker_path()))}; exec {" ".join(q(a) for a in run)}; fi
now=$(/bin/date +%s)
/bin/mkdir -p {q(str(marker_path().parent))}
[ -f {q(str(marker_path()))} ] || echo "$now" > {q(str(marker_path()))}
since=$(/bin/cat {q(str(marker_path()))} 2>/dev/null); since=${{since:-$now}}
[ $((now - since)) -ge {int(grace)} ] || {{ {wait}; }}
{q(osascript)} -l JavaScript - {q(str(settings_path()))} >/dev/null 2>&1 <<'JXA'
{_JXA}
JXA
/bin/rm -f {q(str(plist_path(REFRESH_LABEL)))} {q(str(plist_path(MENUBAR_LABEL)))}
{q(launchctl)} bootout gui/$(/usr/bin/id -u)/{other} >/dev/null 2>&1
/bin/sleep 1
/bin/rm -rf {q(str(container_path()))}
{ours_name_function()}
d={q(str(ddir))}
if [ -d "$d" ]; then
  ours=1
  for f in "$d"/* "$d"/.[!.]* "$d"/..?*; do
    [ -e "$f" ] || [ -L "$f" ] || continue
    ours_name "${{f##*/}}" || ours=0
  done
  [ "$ours" = 1 ] && /bin/rm -rf "$d"
fi
/bin/rm -f {q(str(marker_path()))}
{q(launchctl)} bootout gui/$(/usr/bin/id -u)/{self_label} >/dev/null 2>&1
exit 0
"""


def _job(label: str, script: str, **extra) -> dict:
    return {"Label": label, "ProgramArguments": ["/bin/sh", "-c", script],
            "StandardOutPath": "/dev/null", "StandardErrorPath": "/dev/null", **extra}


# ------------------------------------------------------------------ start / stop

def jobs(prefix: Path | None, ddir: Path) -> dict[str, dict]:
    """The launchd job definitions this version installs."""
    command, app = program_paths(prefix)
    return {
        REFRESH_LABEL: _job(
            REFRESH_LABEL,
            wrapper([str(command), "--data-dir", str(ddir), "refresh"], command, REFRESH_LABEL, ddir,
                    keep_alive=False),
            StartInterval=INTERVAL_SECONDS, RunAtLoad=True, ProcessType="Background", LowPriorityIO=True, Nice=10),
        MENUBAR_LABEL: _job(
            MENUBAR_LABEL, wrapper([str(app)], app, MENUBAR_LABEL, ddir, keep_alive=True),
            RunAtLoad=True, KeepAlive={"SuccessfulExit": False}, LimitLoadToSessionType="Aqua",
            ProcessType="Interactive"),
    }


def _write_plist(label: str, job: dict) -> Path:
    p = plist_path(label)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f".{p.name}.{os.getpid()}.tmp")
    tmp.write_bytes(plistlib.dumps(job))
    os.chmod(tmp, 0o644)  # launchd refuses agents that others can write to
    os.replace(tmp, p)
    return p


def _loaded(label: str) -> bool:
    return _launchctl("print", f"{_domain()}/{label}").returncode == 0


def _reload(label: str, p: Path) -> None:
    """Replace the loaded job with the definition in its file.

    bootout returns before the old job has finished stopping, and bootstrapping while it is
    still there fails ("Input/output error"), so wait for it to go, and retry briefly.
    """
    import time
    _launchctl("bootout", f"{_domain()}/{label}")
    for _ in range(40):
        if not _loaded(label):
            break
        time.sleep(0.25)
    r = None
    for attempt in range(5):
        r = _launchctl("bootstrap", _domain(), str(p))
        if r.returncode == 0 or _loaded(label):
            return
        time.sleep(1)
    raise ValueError(f"launchctl bootstrap {label} failed: {(r.stderr or r.stdout).strip()}")


def _install(label: str, job: dict) -> None:
    _reload(label, _write_plist(label, job))


def _remove(label: str) -> bool:
    found = plist_path(label).exists()
    _launchctl("bootout", f"{_domain()}/{label}")
    plist_path(label).unlink(missing_ok=True)
    return found


def start(prefix: Path | None, ddir: Path, menubar: bool = True, replace_statusline: bool = False) -> list[str]:
    if sys.platform != "darwin":
        raise ValueError("`start` sets up macOS launchd jobs. On Linux run `claude-api-cost refresh` from cron "
                         "every minute.")
    command, app = program_paths(prefix)
    if menubar and not app.exists():
        raise ValueError(f"Menu bar app not found at {app.parent.parent.parent}. It is built by the Homebrew "
                         "formula; use --no-menubar otherwise.")
    notes = []
    if _remove(LEGACY_BREW_LABEL):
        notes.append("Replaced the old `brew services` job.")
    if menubar:
        notes.append(connect_statusline(command, replace_statusline))
    defs = jobs(prefix, ddir)
    _install(REFRESH_LABEL, defs[REFRESH_LABEL])
    notes.append(f"Report refreshes every {INTERVAL_SECONDS} seconds in the background.")
    if menubar:
        _install(MENUBAR_LABEL, defs[MENUBAR_LABEL])
        notes.append("Menu bar app started, and opens at login.")
    elif _remove(MENUBAR_LABEL):
        notes.append("Menu bar app turned off.")
    return notes


def stop() -> list[str]:
    notes = []
    if _remove(LEGACY_BREW_LABEL):
        notes.append("Old `brew services` job removed.")
    if _remove(MENUBAR_LABEL):
        notes.append("Menu bar app stopped and removed from login.")
    if _remove(REFRESH_LABEL):
        notes.append("Background refresh stopped.")
    if disconnect_statusline():
        notes.append("Claude Code status line setting removed.")
    marker_path().unlink(missing_ok=True)
    return notes or ["Nothing was running."]


def is_running() -> bool:
    return any(plist_path(l).exists() for l in (REFRESH_LABEL, MENUBAR_LABEL, LEGACY_BREW_LABEL))


def sync_jobs(prefix: Path | None, ddir: Path) -> list[str]:
    """After an upgrade, bring job files written by an older version up to date.

    Called by the refresh job itself. The menu bar job is reloaded straight away. The refresh
    job is not: a job that unloads itself is gone before it can load again (that left the
    report stuck after the 0.6.0 upgrade). Its new file takes effect at the next login or
    `claude-api-cost start`; until then the old definition runs the new program anyway.
    """
    updated = []
    for label, job in jobs(prefix, ddir).items():
        p = plist_path(label)
        if not p.exists():
            continue
        try:
            if plistlib.loads(p.read_bytes()) == job:
                continue
        except Exception:  # unreadable: rewrite it
            pass
        _write_plist(label, job)
        if label == MENUBAR_LABEL:
            _reload(label, p)
        updated.append(label)
    return updated


def restart_menubar_if_updated(seen: str | None, prefix: Path | None) -> str | None:
    """After `brew upgrade` the running app is the old build: restart it. Returns the new signature."""
    if not plist_path(MENUBAR_LABEL).exists():
        return seen
    try:
        st = program_paths(prefix)[1].stat()
    except (OSError, ValueError):
        return seen
    sig = f"{st.st_ino}:{st.st_mtime_ns}"
    if seen and sig != seen:
        _launchctl("kickstart", "-k", f"{_domain()}/{MENUBAR_LABEL}")
    return sig
