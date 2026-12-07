"""Test isolation: no test may touch the computer it runs on.

A test once removed the owner's live background jobs, so the rule is enforced at the bottom, not
at named call sites. The autouse fixture `_isolate_from_this_computer` applies to every test in
every file, with nothing to import or remember:

* Process creation is blocked where all of it passes: `subprocess.Popen.__init__` (which run,
  call and check_output all use), `os.system/popen/exec*/spawn*/posix_spawn*/startfile`.
* `webbrowser.open*`, `ctypes.WinDLL/OleDLL/windll` and the Windows registry writers are blocked.
* The network is blocked: `socket.connect/connect_ex/create_connection/getaddrinfo` and
  `urllib.request.urlopen`.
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
(A child that uses an absolute path such as /bin/launchctl is out of reach of this guard: the
tests keep such children away from it by giving them nothing installed under the test home.)

To allow one more program in a legitimate test, use the `allow_process` fixture:

    def test_x(allow_process):
        allow_process("/usr/bin/osascript")

Fakes' calls are recorded: `fake_tool_calls()` (a fixture) lists "tool args" lines.
A test that provokes a violation on purpose (tests/test_isolation.py) calls `guard.forgive()`.
"""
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


# Taken at import, before any guard replaces __init__ (a nested run, such as the self-tests', would see ours).
POPEN_SIGNATURE = inspect.signature(subprocess.Popen.__init__)


class RealSystemTouched(BaseException):
    """A test tried to reach the real computer (processes, network, registry, browser, ...)."""


# Variables that could point a test (or a child) at the real user's tools, accounts or settings.
REMOVED_PREFIXES = ("HOMEBREW_", "GIT_", "GH_", "SSH_", "ANTHROPIC_", "CLAUDE_", "SCOOP", "XDG_")
REMOVED_NAMES = ("GITHUB_TOKEN", "GITHUB_ENTERPRISE_TOKEN", "NO_PROXY", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY",
                 "http_proxy", "https_proxy", "all_proxy")
# Programs a test might reach by name; each is replaced by a fake that records the call and fails.
FAKE_TOOLS = ("launchctl", "systemctl", "schtasks", "schtasks.exe", "taskkill", "taskkill.exe", "brew", "scoop",
              "git", "gh", "open", "xdg-open", "curl", "wget", "powershell", "pwsh", "reg", "pip", "pipx")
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

    def child_env(self, env):
        """The environment for an allowed child: PATH starts with the fakes."""
        env = dict(os.environ if env is None else env)
        env["PATH"] = os.pathsep.join([str(self.stubs), env.get("PATH", "")]) if env.get("PATH") else str(self.stubs)
        return env


def _write_fakes(folder: Path):
    for name in FAKE_TOOLS:
        fake = folder / name
        fake.write_text(f'#!/bin/sh\necho "{name} $*" >> "{folder / FAKE_LOG}"\necho "fake {name}" >&2\nexit 99\n')
        fake.chmod(0o755)


def _first_program(args, executable):
    if executable:
        return executable
    if isinstance(args, (str, bytes, os.PathLike)):
        return None
    return args[0] if args else None


def _patch_processes(monkeypatch, guard: Guard):
    real_init = subprocess.Popen.__init__

    def guarded_init(self, *args, **kwargs):
        bound = POPEN_SIGNATURE.bind(self, *args, **kwargs)
        call = bound.arguments
        program = _first_program(call.get("args"), call.get("executable"))
        text = f"{call.get('args')!r}"
        if call.get("shell") or program is None or not guard.program_allowed(program):
            guard.violation(f"a test tried to start the real process {text}")
        call["env"] = guard.child_env(call.get("env"))
        bound.arguments.update(call)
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
        (socket.socket, "socket.socket", ("connect", "connect_ex")),
        (socket, "socket", ("create_connection", "getaddrinfo")),
        (urllib.request, "urllib.request", ("urlopen",)),
        (webbrowser, "webbrowser", ("open", "open_new", "open_new_tab")),
    ]:
        for name in names:
            monkeypatch.setattr(owner, name, refuse(f"{owner_name}.{name}"))
    _patch_windows_apis(monkeypatch, guard)


def _patch_windows_apis(monkeypatch, guard: Guard):
    import ctypes
    for name in ("WinDLL", "OleDLL", "windll", "oledll"):
        if hasattr(ctypes, name):
            monkeypatch.setattr(ctypes, name, _Refuser(guard, f"ctypes.{name}"))
    winreg = sys.modules.get("winreg")
    for name in REG_WRITERS:
        if winreg is not None and hasattr(winreg, name):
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


def _hermetic_environment(monkeypatch, home: Path, scratch: Path, stubs: Path):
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
    }.items():
        monkeypatch.setenv(key, str(value))
    monkeypatch.setenv("HOMEDRIVE", "")
    monkeypatch.setenv("PATH", os.pathsep.join([str(stubs), os.environ.get("PATH", "")]))
    monkeypatch.setattr(tempfile, "tempdir", str(scratch))
    monkeypatch.setattr(Path, "home", staticmethod(lambda: home))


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
    monkeypatch.setattr(updates, "latest_version", lambda: (_ for _ in ()).throw(updates.CheckFailed("not in tests")))


@pytest.fixture(autouse=True)
def _isolate_from_this_computer(tmp_path_factory, monkeypatch):
    home = tmp_path_factory.mktemp("home")
    scratch = tmp_path_factory.mktemp("scratch")
    stubs = tmp_path_factory.mktemp("fakebin")
    _write_fakes(stubs)
    guard = Guard([tmp_path_factory.getbasetemp()], stubs)
    _hermetic_environment(monkeypatch, home, scratch, stubs)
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
