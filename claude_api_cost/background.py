"""Background jobs (macOS launchd) and the Claude Code status line connection.

`claude-api-cost start` installs two per-user launchd agents and connects the
status line:

  local.claude-api-cost.refresh  runs `claude-api-cost refresh` every 60 seconds
  local.claude-api-cost.menubar  runs the menu bar app at login (unless --no-menubar)
  Claude Code settings.json      statusLine = `claude-api-cost statusline`

The menu bar app runs in Apple's App Sandbox with no network access and read-only
access to the data folder's status folder only (limits.json, summary.json and report.json, nothing
else of yours); it only displays those three files.

Self-cleaning. Homebrew gives formulae no way to run anything on `brew uninstall`,
so each agent runs through a short shell wrapper kept in its own job file. If the
program has been missing for GRACE_SECONDS (it was removed some other way than
`claude-api-cost uninstall`), the wrapper removes the status line setting (only if
it is ours), both agents, the menu bar's sandbox folder and the data folder (only if
it holds nothing but this tool's files), then itself. The wait means `brew upgrade`
and `brew reinstall`, which remove the program for a moment, never trigger it.
"""

from __future__ import annotations

import contextlib
import json
import os
import plistlib
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

from . import config, settings_edit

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
    return settings_edit.is_ours(status_line)


def settings_code() -> str:
    """The editing code of settings_edit.py as text, for the launchers that run without this package."""
    text = Path(settings_edit.__file__).read_text(encoding="utf-8")
    return text.split("\n# === code below", 1)[1].split("\n", 1)[1]


def saved_statusline_path(ddir: Path | None = None) -> Path:
    """Where the user's own status line waits while ours replaces it (--replace-statusline)."""
    return (ddir or config.data_dir()) / config.SAVED_STATUSLINE


def statusline_is_ours() -> bool:
    try:
        return is_ours(settings_edit.load(settings_path())[1].get("statusLine"))
    except (settings_edit.SettingsError, AttributeError):
        return False


def connect_statusline(command: Path | str, replace: bool = False, ddir: Path | None = None) -> str:
    """Point Claude Code's status line at claude-api-cost (a program path, or a full command).

    A settings file that can't be edited safely raises ValueError (nothing is changed). A different
    status line is left alone unless `replace`: then it is saved, and `stop` puts it back."""
    cmd = command if isinstance(command, str) else statusline_command(command)
    try:
        result = settings_edit.connect(settings_path(), cmd, replace, saved_statusline_path(ddir))
    except settings_edit.SettingsError as exc:
        raise ValueError(str(exc)) from None
    if result == "kept":
        return ("Claude Code already has a different status line, so it was left as it is. The menu bar app and "
                "tray icon need claude-api-cost's to show your usage limits: run `claude-api-cost start "
                "--replace-statusline` to use it (yours is saved and comes back on `stop`).")
    saved = " Your previous status line is saved and comes back when you run `stop`." if result == "replaced" else ""
    return f"Claude Code status line set to `{cmd}`.{saved}"


def disconnect_statusline(ddir: Path | None = None) -> str:
    """Remove our status line, restoring the user's own if one was replaced. Returns what to tell
    the user, or "" if there was nothing of ours. Never raises: an unsafe file is skipped with a note."""
    try:
        result = settings_edit.disconnect(settings_path(), saved_statusline_path(ddir))
    except settings_edit.SettingsError as exc:
        return (f"Claude Code status line setting not removed: {exc}. If its \"statusLine\" still runs "
                "claude-api-cost, remove that entry yourself.")
    if result == "restored":
        return "Claude Code status line setting removed; your previous status line is back."
    return "Claude Code status line setting removed." if result == "removed" else ""


# ------------------------------------------------------------------ self-cleaning wrapper

# Removes Claude Code's statusLine only if it is the one claude-api-cost wrote, putting back the
# one it replaced (argv[1], if any), and keeping the file's permissions and any symlink. The same
# rules as settings_edit.py, which a test compares this with. JavaScript for Automation ships with
# every Mac. `--ours COMMAND` just answers yes or no (for that test).
_JXA = r"""ObjC.import('Foundation');
var SAFE = /^[A-Za-z0-9@%+=:,.\/_-]$/, ABSOLUTE = /^(\/|[A-Za-z]:\/)/;
function split(c) {
  var words = [], word = '', started = false, quote = '', i, ch;
  for (i = 0; i < c.length; i++) {
    ch = c.charAt(i);
    if (quote === "'") { if (ch === "'") quote = ''; else word += ch; }
    else if (quote === '"') {
      if (ch === '"') quote = '';
      else if (ch === '\\' || ch === '$' || ch === '`') return null;
      else word += ch;
    }
    else if (ch === "'" || ch === '"') { quote = ch; started = true; }
    else if (' \t\n\r'.indexOf(ch) >= 0) { if (started) { words.push(word); word = ''; started = false; } }
    else if (SAFE.test(ch)) { word += ch; started = true; }
    else return null;
  }
  if (quote) return null;
  if (started) words.push(word);
  return words;
}
function base(p) { return p.substring(p.lastIndexOf('/') + 1); }
function ours(sl) {
  if (!sl || typeof sl !== 'object' || Array.isArray(sl) || typeof sl.command !== 'string') return false;
  var w = split(sl.command);
  if (!w || w.length < 2 || w[w.length - 1] !== 'statusline') return false;
  if (w.length === 2) return w[0] === 'claude-api-cost' || (ABSOLUTE.test(w[0]) && base(w[0]) === 'claude-api-cost');
  return w.length === 4 && w[1] === '-I' && ABSOLUTE.test(w[0]) && base(w[0]).toLowerCase() === 'python.exe'
    && ABSOLUTE.test(w[2]) && base(w[2]) === 'run.py' && w[2].split('/').slice(0, -1).indexOf('claude-api-cost') >= 0;
}
function read(p) {
  var s = $.NSString.stringWithContentsOfFileEncodingError(p, $.NSUTF8StringEncoding, null);
  return s.isNil() ? null : ObjC.unwrap(s).replace(/^﻿/, '');
}
function run(argv) {
  if (argv[0] === '--ours') return ours({command: argv[1]}) ? 'yes' : 'no';
  var fm = $.NSFileManager.defaultManager, saved = argv[1], d, x = null, t;
  var p = ObjC.unwrap($(argv[0]).stringByResolvingSymlinksInPath);
  var s = read(p);
  if (s === null) return;
  try { d = JSON.parse(s); } catch (e) { return; }
  if (d === null || typeof d !== 'object' || Array.isArray(d)) return;
  if (ours(d.statusLine)) {
    t = saved ? read(saved) : null;
    try { x = t === null ? null : JSON.parse(t).statusLine; } catch (e) { x = null; }
    if (x && !ours(x)) d.statusLine = x; else delete d.statusLine;
    var attrs = fm.attributesOfItemAtPathError(p, null);
    if (!$(JSON.stringify(d, null, 2) + '\n').writeToFileAtomicallyEncodingError(p, true, $.NSUTF8StringEncoding, null)) return;
    if (!attrs.isNil()) fm.setAttributesOfItemAtPathError(
      $.NSDictionary.dictionaryWithObjectForKey(attrs.objectForKey('NSFilePosixPermissions'), 'NSFilePosixPermissions'), p, null);
  }
  if (saved) fm.removeItemAtPathError(saved, null);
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
umask 077
{q(osascript)} -l JavaScript - {q(str(settings_path()))} {q(str(saved_statusline_path(ddir)))} >/dev/null 2>&1 <<'JXA'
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


def job_env() -> dict[str, str]:
    """Settings from the terminal that a background job must have too. Jobs don't read shell profiles, so
    without this one the job would look for transcripts and settings.json in the wrong folder."""
    return {"CLAUDE_CONFIG_DIR": os.path.abspath(config.claude_home())} if os.environ.get("CLAUDE_CONFIG_DIR") else {}


@contextlib.contextmanager
def with_job_env(env: dict | None):
    """Upkeep writes a job's files for the Claude Code folder that `start` gave it, whatever the terminal
    of a `refresh` run by hand says. None (the job's files can't be read): this process's own."""
    name = "CLAUDE_CONFIG_DIR"
    before = os.environ.get(name)
    if env is not None:
        os.environ.pop(name, None)
        if isinstance(env.get(name), str):
            os.environ[name] = env[name]
    try:
        yield
    finally:
        os.environ.pop(name, None)
        if before is not None:
            os.environ[name] = before


def launcher_env(launcher: Path) -> dict | None:
    """What with_job_env needs, from a launcher.py (Linux and Windows) written by `start`."""
    import ast
    try:
        line = next((x for x in launcher.read_text(encoding="utf-8").splitlines() if x.startswith("ENV = ")), None)
        env = ast.literal_eval(line[len("ENV = "):]) if line else {}  # none in versions up to 0.9.0
    except (OSError, ValueError, SyntaxError):
        return None
    return env if isinstance(env, dict) else None


def _job(label: str, script: str, **extra) -> dict:
    if env := job_env():
        extra["EnvironmentVariables"] = env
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


def _wait_unloaded(label: str) -> bool:
    """bootout returns before the job has stopped (a refresh in flight is still writing): wait, for
    up to ten seconds, until launchd no longer has it. Returns whether it is gone."""
    import time
    for _ in range(40):
        if not _loaded(label):
            return True
        time.sleep(0.25)
    return False


def _reload(label: str, p: Path) -> None:
    """Replace the loaded job with the definition in its file.

    bootout returns before the old job has finished stopping, and bootstrapping while it is
    still there fails ("Input/output error"), so wait for it to go, and retry briefly.
    """
    import time
    _launchctl("bootout", f"{_domain()}/{label}")
    _wait_unloaded(label)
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
    _wait_unloaded(label)   # before anything is removed: a refresh still running could recreate files
    plist_path(label).unlink(missing_ok=True)
    return found


def start(prefix: Path | None, ddir: Path, menubar: bool = True, replace_statusline: bool = False) -> list[str]:
    if sys.platform != "darwin":
        raise ValueError("`start` sets up macOS launchd jobs. On Linux run `claude-api-cost refresh` from cron "
                         "every minute.")
    ddir = Path(os.path.abspath(ddir))  # launchd jobs start in /: no relative paths
    command, app = program_paths(prefix)
    if menubar and not app.exists():
        raise ValueError(f"Menu bar app not found at {app.parent.parent.parent}. It is built by the Homebrew "
                         "formula; use --no-menubar otherwise.")
    notes = []
    if _remove(LEGACY_BREW_LABEL):
        notes.append("Replaced the old `brew services` job.")
    if menubar:
        notes.append(connect_statusline(command, replace_statusline, ddir))
    defs = jobs(prefix, ddir)
    _install(REFRESH_LABEL, defs[REFRESH_LABEL])
    notes.append(f"Report refreshes every {INTERVAL_SECONDS} seconds in the background.")
    default = Path.home() / "Library" / "Application Support" / config.APP
    if menubar and os.path.realpath(ddir) != os.path.realpath(default):
        # Any menu bar app already running shows the default folder: leave it as it is.
        notes.append(f"The menu bar app was not set up: its sandbox only lets it read {default}, and this data "
                     f"folder is {ddir}. The background job and the report work as usual.")
    elif menubar:
        _install(MENUBAR_LABEL, defs[MENUBAR_LABEL])
        notes.append("Menu bar app started, and opens at login.")
    elif _remove(MENUBAR_LABEL):
        notes.append("Menu bar app turned off.")
    return notes


def run_menubar() -> None:
    """Have launchd run the menu bar app if it isn't running (after Quit, say)."""
    import time
    service = f"{_domain()}/{MENUBAR_LABEL}"
    if "state = running" in (_launchctl("print", service).stdout or ""):
        return
    if _launchctl("kickstart", service).returncode != 0:
        _reload(MENUBAR_LABEL, plist_path(MENUBAR_LABEL))  # not loaded; loading it starts it
    time.sleep(2)  # until macOS lists the app as running: `open` would start a second one before that


def stop(ddir: Path | None = None) -> list[str]:
    notes = []
    if _remove(LEGACY_BREW_LABEL):
        notes.append("Old `brew services` job removed.")
    if _remove(MENUBAR_LABEL):
        notes.append("Menu bar app stopped and removed from login.")
    if _remove(REFRESH_LABEL):
        notes.append("Background refresh stopped.")
    if note := disconnect_statusline(ddir):
        notes.append(note)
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
    if prefix is None:  # not from Homebrew (pipx, a checkout): launchd's PATH can't tell where it is
        return updated
    for label in (REFRESH_LABEL, MENUBAR_LABEL):
        p = plist_path(label)
        if not p.exists():
            continue
        try:
            old = plistlib.loads(p.read_bytes())
            script, env = old["ProgramArguments"][2], old.get("EnvironmentVariables") or {}
        except Exception:  # unreadable: rewrite it
            old, script, env = None, "", None
        if "\nd=" in script and f"\nd={shlex.quote(str(ddir))}\n" not in script:
            continue  # the job of another data folder: this is a refresh by hand with --data-dir
        with with_job_env(env):
            job = jobs(prefix, ddir)[label]
        if old == job:
            continue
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
