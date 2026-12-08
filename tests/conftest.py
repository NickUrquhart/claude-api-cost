"""Test isolation: no test may touch the computer it runs on.

A test once removed the owner's live background jobs, so the rule is enforced at the bottom, not
at named call sites. The autouse fixture `_isolate_from_this_computer` applies to every test in
every file, with nothing to import or remember:

* Process creation is blocked where all of it passes: `subprocess.Popen.__init__` (which run,
  call and check_output all use), `os.system/popen/exec*/spawn*/posix_spawn*/startfile`.
* `webbrowser.open*`, `ctypes.WinDLL/OleDLL/windll` and the Windows registry writers are blocked.
* The network is blocked: creating any internet socket, `socket.connect/connect_ex/bind/sendto/
  sendmsg/create_connection/create_server/getaddrinfo`, `urllib.request.urlopen` and `OpenerDirector.open`.
* The environment is a made-up one: HOME, USERPROFILE, APPDATA, LOCALAPPDATA, the XDG folders and
  the temp folders all point into the test's own folders; Homebrew, git, GitHub, ssh, Anthropic,
  Claude and Scoop variables are removed; git ignores every config file of the real user.
* PATH starts with a folder of recording fakes (launchctl, systemctl, schtasks, brew, scoop, git,
  gh, ...). Anything that finds a tool through PATH, here or in a child process, reaches a fake.

A violation raises `RealSystemTouched`, a BaseException so that `except Exception` blocks (there
are several in the program, deliberately) cannot hide it, and is also recorded; the fixture's
teardown fails the test if any was recorded, in case something catches BaseException too.

Allowlist: a process may be started only if its program is one of
  - `sys.executable` (running a script or `-I run.py` that the test wrote),
  - `/bin/sh` (running a generated wrapper script, or the shell function under test),
  - a file inside the test's own temporary folders (a program the test generated).
Anything else, any `shell=True`, and any name looked up through PATH is refused. Every allowed child
gets PATH with the fakes first, so even it cannot reach the real launchctl, brew and so on by name.
On macOS every allowed child also runs under sandbox-exec with a profile built from allow lists:
it may start only Python, the shells, a few plain tools, allowed programs and the test's own files;
write only in the test's folders and the per-user temp folder; read the real home only where Python
and this code live; and use no network, Apple events, app launching or preference writes. Without
sandbox-exec no child is started (see SANDBOX_PROGRAMS).

To allow one more program in a legitimate test, use the `allow_process` fixture:

    def test_x(allow_process):
        allow_process("/usr/bin/osascript")

Fakes' calls are recorded: `fake_tool_calls()` (a fixture) lists "tool args" lines.
A test that provokes a violation on purpose (tests/test_isolation.py) calls `guard.forgive()`.
"""
import functools
import importlib
import inspect
import os
import socket
import subprocess
import sys
import tempfile
import urllib.request
import webbrowser
from pathlib import Path

import pytest



def _real_home() -> str:
    """The real user's home, from the account database (HOME may already be redirected)."""
    try:
        import pwd
        return os.path.realpath(pwd.getpwuid(os.getuid()).pw_dir)
    except (ImportError, KeyError):
        return os.path.realpath(os.path.expanduser("~"))


# macOS: every allowed child runs inside a sandbox (sandbox-exec) built from allow lists, so a child
# can't reach the real computer even by absolute path, which a PATH of fakes can't stop. It may:
#   - start only Python, the shells and the plain tools the generated wrapper scripts use
#     (SANDBOX_PROGRAMS), programs the test allowed, and files in the test's own folders;
#   - write only in the test's own folders, the per-user temp folder and /dev/null-like devices;
#   - read the real home only where the code under test and Python live;
#   - use no network, send no Apple events, open no apps and write no preferences.
SANDBOX_EXEC = "/usr/bin/sandbox-exec"
SANDBOX_PROGRAMS = ("/bin/sh", "/bin/bash", "/bin/zsh", "/bin/dash", "/bin/echo", "/bin/cat", "/bin/rm", "/bin/mkdir",
                    "/bin/sleep", "/bin/date", "/bin/ls", "/bin/chmod", "/bin/mv", "/bin/cp", "/bin/test", "/bin/[",
                    "/usr/bin/id", "/usr/bin/true", "/usr/bin/false", "/usr/bin/env", "/usr/bin/touch",
                    "/usr/bin/osascript")  # JXA edits files; Apple events are denied below
SANDBOX_DEVICES = ("/dev/null", "/dev/zero", "/dev/tty", "/dev/dtracehelper")
# macOS's bash 3.2 writes here-document text to /tmp/sh-thd-<number> whatever TMPDIR says; only those.
SANDBOX_HEREDOC = r"^/private/tmp/sh-thd-[0-9]+$"
# Denied last, so no computed allow can ever cover them: the real home's private folders, and the
# tools that change the computer (also absent from SANDBOX_PROGRAMS; this is the backstop).
SANDBOX_PRIVATE_FOLDERS = (".claude", ".ssh", ".gnupg", ".aws", ".config", ".netrc", "Library/Keychains",
                           "Library/LaunchAgents", "Library/Cookies", "Library/Application Support/claude-api-cost")
SANDBOX_DENIED_TOOLS = ("/bin/launchctl", "/usr/bin/open", "/usr/bin/defaults", "/usr/bin/git", "/usr/bin/curl",
                        "/usr/bin/security", "/usr/bin/crontab", "/usr/bin/tccutil", "/usr/bin/sfltool",
                        "/opt/homebrew/bin/brew", "/usr/local/bin/brew")
_CS_DARWIN_USER_TEMP_DIR = 65537  # confstr name: /var/folders/../T, where Foundation stages atomic writes
REPO = Path(__file__).resolve().parents[1]


def _sb_string(text: str) -> str:
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _real(path) -> str:
    return os.path.realpath(os.fspath(path))


def _user_temp_dir() -> list[str]:
    if sys.platform != "darwin":
        return []  # only the macOS sandbox uses it (and Windows has no confstr)
    try:
        return [_real(os.confstr(_CS_DARWIN_USER_TEMP_DIR))]
    except (ValueError, OSError):
        return []


def _not_above(paths, home: str) -> list[str]:
    """Drop the home folder itself and anything above it: an allow there would undo the deny."""
    home = _real(home)
    return [p for p in paths if not (home == _real(p) or home.startswith(_real(p).rstrip(os.sep) + os.sep))]


def python_locations() -> list[str]:
    """Where this Python and the code it imports live (which may be inside the real home)."""
    places = {sys.prefix, sys.base_prefix, sys.exec_prefix, os.path.dirname(sys.executable), REPO}
    places.update(p for p in sys.path if p and os.path.isdir(p))
    return sorted({_real(p) for p in places})


def python_programs() -> list[str]:
    """This Python's interpreter binaries, and nothing else from its folders (no pip, no scripts)."""
    found = [sys.executable, getattr(sys, "_base_executable", sys.executable),
             os.path.join(sys.base_prefix, "Resources", "Python.app", "Contents", "MacOS", "Python")]  # framework
    return [p for p in found if p and os.path.isfile(p)]


def sandbox_profile(home: str, writable, programs, runnable) -> str:
    """The sandbox-exec profile. Later rules win: each allow list follows its deny, and the private
    folders and dangerous tools are denied once more at the very end. `runnable`: folders whose
    files may be started (the test's own); `programs`: single programs."""
    def rules(kind, paths):  # each path as given and resolved: either may be what the sandbox checks
        forms = dict.fromkeys(f for p in paths for f in (os.path.abspath(os.fspath(p)), _real(p)))
        return " ".join(f"({kind} {_sb_string(f)})" for f in forms)
    writable = _not_above(writable, home)
    readable = _not_above(python_locations(), home)
    runnable = _not_above(runnable, home)
    private = [os.path.join(_real(home), f) for f in SANDBOX_PRIVATE_FOLDERS]
    return ("(version 1)(allow default)"
            "(deny network*)(deny appleevent-send)(deny lsopen)(deny user-preference-write)"
            f"(deny file-write*)(allow file-write* {rules('subpath', writable)} {rules('literal', SANDBOX_DEVICES)}"
            f" {rules('subpath', ['/dev/fd'])} (literal \"/private/tmp\") (regex #\"{SANDBOX_HEREDOC}\"))"
            f"(deny file-read-data (subpath {_sb_string(_real(home))}))"
            f"(allow file-read-data {rules('subpath', [*readable, *writable])})"
            f"(deny process-exec*)(allow process-exec* {rules('literal', [*programs, *python_programs()])}"
            f" {rules('subpath', runnable)})"
            f"(deny file-read-data file-write* {rules('subpath', private)})"
            f"(deny process-exec* {rules('literal', SANDBOX_DENIED_TOOLS)})")


class RealSystemTouched(BaseException):
    """A test tried to reach the real computer (processes, network, registry, browser, ...)."""


# Variables that could point a test (or a child) at the real user's tools, accounts or settings.
REMOVED_PREFIXES = ("HOMEBREW_", "GIT_", "GH_", "SSH_", "ANTHROPIC_", "CLAUDE_", "SCOOP", "XDG_")
# Variables that name a home, data, config or temporary folder: a child may only have them inside the
# test's own folders (Guard.child_env).
HOME_LIKE = ("HOME", "USERPROFILE", "HOMEPATH", "APPDATA", "LOCALAPPDATA", "CLAUDE_CONFIG_DIR", "TMPDIR", "TEMP",
             "TMP", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME", "GIT_CONFIG_GLOBAL")
REMOVED_NAMES = ("GITHUB_TOKEN", "GITHUB_ENTERPRISE_TOKEN", "NO_PROXY", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY",
                 "http_proxy", "https_proxy", "all_proxy")
# Programs a test might reach by name; each is replaced by a fake that records the call and fails.
FAKE_TOOLS = ("launchctl", "systemctl", "schtasks", "schtasks.exe", "taskkill", "taskkill.exe", "brew", "scoop",
              "git", "gh", "open", "xdg-open", "curl", "wget", "powershell", "pwsh", "reg", "pip", "pipx", "crontab")
FAKE_LOG = "calls.log"
REG_WRITERS = ("CreateKey", "CreateKeyEx", "SetValue", "SetValueEx", "DeleteKey", "DeleteKeyEx", "DeleteValue",
               "OpenKey", "OpenKeyEx", "ConnectRegistry")


class Guard:
    """What the fixture hands to tests that care: the recorded violations and the allowlist."""

    def __init__(self, tmp_roots, stubs: Path):
        self.violations: list[str] = []
        self.tmp_roots = [str(Path(p).resolve()) for p in tmp_roots]
        self.stubs = stubs
        self.allowed: set[str] = set()
        self.in_popen = False  # True while an allowed Popen starts its child (3.13 uses os.posix_spawn)
        self.sandbox_writable = [*self.tmp_roots, *_user_temp_dir()]  # macOS: where a child may write
        self.hermetic: dict[str, str] = {}  # the made-up environment, forced on every child

    def violation(self, what: str):
        self.violations.append(what)
        raise RealSystemTouched(what)

    def forgive(self) -> list[str]:
        """For the self-tests: take the recorded violations so teardown doesn't fail on them."""
        taken, self.violations = self.violations, []
        return taken

    def fake_calls(self) -> list[str]:
        log = self.stubs / FAKE_LOG
        return log.read_text().splitlines() if log.exists() else []

    def program_allowed(self, program) -> bool:
        try:
            path = os.fspath(program)
        except TypeError:
            return False
        if not os.path.isabs(path):
            return False  # looked up through PATH: not a program the test named
        real = os.path.realpath(path)
        if real in self.allowed or path in self.allowed:
            return True
        if real in (os.path.realpath(sys.executable), "/bin/sh", os.path.realpath("/bin/sh")):
            return True
        return any(real.startswith(root + os.sep) for root in self.tmp_roots)

    def in_tmp(self, value) -> bool:
        if not value or not os.path.isabs(value):
            return False
        real = os.path.realpath(value)
        return any(real == root or real.startswith(root + os.sep) for root in self.tmp_roots)

    def child_env(self, env):
        """The environment for an allowed child: never the real home, PATH starts with the fakes.

        The guards in this file are patches inside the test process; a child doesn't inherit them.
        So whatever environment a test hands its child, every home-like variable either points into
        the test's own folders or gets the made-up value. Left unset, HOME would make the child's
        expanduser fall back to the account's real home."""
        env = {k: v for k, v in (os.environ if env is None else env).items() if k not in REMOVED_NAMES}
        for key, value in self.hermetic.items():
            if key in HOME_LIKE and self.in_tmp(env.get(key)):
                continue  # the test's own choice, inside its own folders
            env[key] = value
        env["PATH"] = os.pathsep.join([str(self.stubs), env.get("PATH", "")]) if env.get("PATH") else str(self.stubs)
        return env


def _write_fakes(folder: Path):
    for name in FAKE_TOOLS:
        if sys.platform == "win32" and "." in name:
            continue  # a text file named .exe would be found first and fail to start, not record
        fake = folder / name
        fake.write_text(f'#!/bin/sh\necho "{name} $*" >> "{folder / FAKE_LOG}"\necho "fake {name}" >&2\nexit 99\n')
        fake.chmod(0o755)
        if sys.platform == "win32" and "." not in name:
            # What cmd.exe and PowerShell find through PATH and PATHEXT (they don't run the sh script).
            (folder / f"{name}.cmd").write_text(f'@>>"{folder / FAKE_LOG}" echo {name} %*\r\n'
                                                f'@echo fake {name} 1>&2\r\n@exit /b 99\r\n', newline="")


def _first_program(args, executable):
    if executable:
        return executable
    if isinstance(args, (str, bytes, os.PathLike)):
        return None
    return args[0] if args else None


def _sandboxed(call, guard: "Guard") -> None:
    """On macOS, run the allowed child inside the sandbox (see SANDBOX_PROGRAMS). Fails closed: no
    sandbox-exec, no child."""
    if sys.platform != "darwin":
        return
    if not os.path.exists(SANDBOX_EXEC):
        guard.violation(f"{SANDBOX_EXEC} is missing: a child would run without the sandbox")
    args = call["args"]
    args = [args] if isinstance(args, (str, bytes, os.PathLike)) else list(args)
    if call.get("executable"):
        args[0] = call.pop("executable")
    profile = sandbox_profile(_real_home(), guard.sandbox_writable, [*SANDBOX_PROGRAMS, *sorted(guard.allowed)],
                              guard.tmp_roots)
    call["args"] = [SANDBOX_EXEC, "-p", profile, *args]


def _patch_processes(monkeypatch, guard: Guard):
    real_init = subprocess.Popen.__init__
    # The signature of the real __init__, even when another guard (a nested run's) is in the way.
    signature = inspect.signature(inspect.unwrap(real_init))

    @functools.wraps(real_init)
    def guarded_init(self, *args, **kwargs):
        bound = signature.bind(self, *args, **kwargs)
        call = bound.arguments
        program = _first_program(call.get("args"), call.get("executable"))
        text = f"{call.get('args')!r}"
        if call.get("shell") or kwargs.get("shell") or program is None or not guard.program_allowed(program):
            guard.violation(f"a test tried to start the real process {text}")
        call["env"] = env = guard.child_env(call.get("env"))
        _sandboxed(call, guard)
        assert bound.arguments["env"] is env  # the child really gets the fakes-first PATH
        guard.in_popen = True
        try:
            return real_init(*bound.args, **bound.kwargs)
        finally:
            guard.in_popen = False

    monkeypatch.setattr(subprocess.Popen, "__init__", guarded_init)

    def refuse(name):
        real = getattr(os, name, None)

        def refused(*a, **kw):
            if guard.in_popen and name.startswith("posix_spawn"):
                return real(*a, **kw)  # subprocess itself, already checked above
            guard.violation(f"a test tried to call os.{name}{a[:2]!r}")
        return refused

    for name in ("system", "popen", "startfile", "posix_spawn", "posix_spawnp", "execl", "execle", "execlp",
                 "execlpe", "execv", "execve", "execvp", "execvpe", "spawnl", "spawnle", "spawnlp", "spawnlpe",
                 "spawnv", "spawnve", "spawnvp", "spawnvpe"):
        if hasattr(os, name):
            monkeypatch.setattr(os, name, refuse(name))


def _patch_network_and_desktop(monkeypatch, guard: Guard):
    def refuse(name):
        def refused(*a, **kw):
            guard.violation(f"a test tried to use {name}")
        return refused

    for owner, owner_name, names in [
        (socket.socket, "socket.socket", ("connect", "connect_ex", "bind", "sendto", "sendmsg")),
        (socket, "socket", ("create_connection", "create_server", "getaddrinfo")),
        (urllib.request, "urllib.request", ("urlopen",)),
        (urllib.request.OpenerDirector, "urllib.request.OpenerDirector", ("open",)),
        (webbrowser, "webbrowser", ("open", "open_new", "open_new_tab")),
    ]:
        for name in names:
            if hasattr(owner, name):
                monkeypatch.setattr(owner, name, refuse(f"{owner_name}.{name}"))

    real_socket_init = socket.socket.__init__

    def socket_init(self, family=-1, type=-1, proto=-1, fileno=None):
        # Any internet socket, whatever it would be used for (an unset family means AF_INET).
        if fileno is None and family in (-1, socket.AF_INET, getattr(socket, "AF_INET6", None)):
            guard.violation("a test tried to open an internet socket")
        return real_socket_init(self, family, type, proto, fileno)

    monkeypatch.setattr(socket.socket, "__init__", socket_init)
    _patch_windows_apis(monkeypatch, guard)


def _patch_windows_apis(monkeypatch, guard: Guard):
    import ctypes
    for name in ("WinDLL", "OleDLL", "windll", "oledll"):
        if hasattr(ctypes, name):
            monkeypatch.setattr(ctypes, name, _Refuser(guard, f"ctypes.{name}"))
    # Loaded here on Windows (not only if something imported it first), so it is always guarded.
    winreg = importlib.import_module("winreg") if sys.platform == "win32" else sys.modules.get("winreg")
    if winreg is None:
        return
    missing = [name for name in REG_WRITERS if not hasattr(winreg, name)]
    assert not missing, f"the registry guard would miss winreg.{missing}"
    for name in REG_WRITERS:
        monkeypatch.setattr(winreg, name, _Refuser(guard, f"winreg.{name}"))


class _Refuser:
    """Stands in for a Windows library or function: calling it or reading from it is a violation."""

    def __init__(self, guard, name):
        self._guard, self._name = guard, name

    def __call__(self, *a, **kw):
        self._guard.violation(f"a test tried to use {self._name}")

    def __getattr__(self, attr):
        if attr.startswith("_"):
            raise AttributeError(attr)  # introspection (copy, repr, ...) is not a use
        self._guard.violation(f"a test tried to use {self._name}.{attr}")


def _hermetic_environment(monkeypatch, home: Path, scratch: Path, stubs: Path) -> dict[str, str]:
    """Set the made-up environment; return it, for the children (Guard.child_env)."""
    made_up = {}
    for key in list(os.environ):
        if key.startswith(REMOVED_PREFIXES) or key in REMOVED_NAMES:
            monkeypatch.delenv(key)
    xdg = {"XDG_CONFIG_HOME": home / ".config", "XDG_DATA_HOME": home / ".local" / "share",
           "XDG_STATE_HOME": home / ".local" / "state", "XDG_CACHE_HOME": home / ".cache"}  # linux.py reads CONFIG
    git_config = scratch / "empty-gitconfig"
    git_config.write_text("")
    for key, value in {
        "HOME": home, "USERPROFILE": home, "HOMEPATH": home, "APPDATA": home / "AppData" / "Roaming",
        "LOCALAPPDATA": home / "AppData" / "Local", "CLAUDE_CONFIG_DIR": home / ".claude",
        "TMPDIR": scratch, "TEMP": scratch, "TMP": scratch, **xdg,
        "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": git_config, "GIT_TERMINAL_PROMPT": "0",
        "HOMEDRIVE": "",
    }.items():
        monkeypatch.setenv(key, str(value))
        made_up[key] = str(value)
    monkeypatch.setenv("PATH", os.pathsep.join([str(stubs), os.environ.get("PATH", "")]))
    monkeypatch.setattr(tempfile, "tempdir", str(scratch))
    monkeypatch.setattr(Path, "home", staticmethod(lambda: home))
    return made_up


def _refuse_named_call_sites(monkeypatch, guard: Guard):
    """Belt and braces: the program's own wrappers around the real tools, refused by name."""
    from claude_api_cost import background, linux, uninstall, updates, windows

    def refuse(what):
        def refused(*a, **kw):
            guard.violation(f"a test tried to run the real {what} {' '.join(map(str, a))}".strip())
        return refused

    not_loaded = type("R", (), {"returncode": 1, "stdout": "", "stderr": ""})()  # `launchctl print`: not loaded
    monkeypatch.setattr(background, "_launchctl", lambda *a: not_loaded)
    monkeypatch.setattr(uninstall, "_brew", refuse("brew"))
    monkeypatch.setattr(windows, "_run", refuse("Windows tool"))
    monkeypatch.setattr(FakeRegistry, "store", {})  # not shared between tests
    monkeypatch.setattr(windows, "_registry", lambda: FakeRegistry())
    monkeypatch.setattr(windows, "_start_tray", refuse("tray"))
    monkeypatch.setattr(linux, "_systemctl", refuse("systemctl --user"))
    monkeypatch.setattr(linux, "_crontab_list", lambda: "")  # the user's crontab is not looked at
    monkeypatch.setattr(updates, "latest_version", lambda: (_ for _ in ()).throw(updates.CheckFailed("not in tests")))


@pytest.fixture(autouse=True)
def _isolate_from_this_computer(tmp_path_factory, monkeypatch):
    home = tmp_path_factory.mktemp("home")
    scratch = tmp_path_factory.mktemp("scratch")
    stubs = tmp_path_factory.mktemp("fakebin")
    _write_fakes(stubs)
    guard = Guard([tmp_path_factory.getbasetemp()], stubs)
    guard.hermetic = _hermetic_environment(monkeypatch, home, scratch, stubs)
    _patch_processes(monkeypatch, guard)
    _patch_network_and_desktop(monkeypatch, guard)
    _refuse_named_call_sites(monkeypatch, guard)
    yield guard
    assert not guard.violations, "a test reached the real computer: " + "; ".join(guard.violations)


class FakeRegistry:
    """Stands in for winreg: one shared in-memory HKEY_CURRENT_USER."""
    HKEY_CURRENT_USER, KEY_SET_VALUE, REG_SZ = "HKCU", 2, 1
    store: dict = {}

    class _Key:
        def __init__(self, path):
            self.path = path

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def CreateKeyEx(self, root, path, *a):
        FakeRegistry.store.setdefault(path, {})
        return self._Key(path)

    def OpenKey(self, root, path, *a):
        if path not in FakeRegistry.store:
            raise FileNotFoundError(path)
        return self._Key(path)

    def SetValueEx(self, key, name, _r, _t, value):
        FakeRegistry.store[key.path][name] = value

    def QueryValueEx(self, key, name):
        try:
            return FakeRegistry.store[key.path][name], 1
        except KeyError:
            raise FileNotFoundError(name) from None

    def DeleteValue(self, key, name):
        try:
            del FakeRegistry.store[key.path][name]
        except KeyError:
            raise FileNotFoundError(name) from None


@pytest.fixture
def guard(_isolate_from_this_computer) -> Guard:
    return _isolate_from_this_computer


@pytest.fixture
def allow_process(guard):
    """Allow one more program (absolute path) for this test only; see the module docstring."""
    def allow(path):
        guard.allowed.add(os.fspath(path))
    return allow


@pytest.fixture
def fake_tool_calls(guard):
    """A function returning what the fake launchctl, brew, git, ... were asked, as "tool args" lines."""
    return guard.fake_calls
