"""The isolation in conftest.py must itself be proven: if a guard silently stopped working, the next
careless test could remove the owner's real background jobs again."""
import os
import socket
import subprocess
import sys
import tempfile
import urllib.request
import webbrowser
from pathlib import Path

import pytest
from conftest import FakeRegistry, RealSystemTouched

pytest_plugins = ["pytester"]  # to run a throwaway test file under the real conftest.py

CONFTEST = Path(__file__).with_name("conftest.py")


def _attempts():
    """Each real-system touch the guard must stop, as (id, callable)."""
    items = [
        ("subprocess.run", lambda: subprocess.run(["/bin/echo", "hi"])),
        ("subprocess.check_output", lambda: subprocess.check_output(["/usr/bin/id"])),
        ("subprocess.Popen", lambda: subprocess.Popen(["/bin/ls"])),
        ("bare name via PATH", lambda: subprocess.run(["launchctl", "list"])),
        ("shell=True", lambda: subprocess.run("echo hi", shell=True)),
        ("os.system", lambda: os.system("echo hi")),
        ("os.popen", lambda: os.popen("echo hi")),
        ("os.execv", lambda: os.execv("/bin/echo", ["echo"])),
        ("os.spawnv", lambda: os.spawnv(os.P_WAIT, "/bin/echo", ["echo"])),
        ("webbrowser.open", lambda: webbrowser.open("https://example.invalid/")),
        ("socket.connect", lambda: socket.socket().connect(("127.0.0.1", 9))),
        ("socket.connect_ex", lambda: socket.socket().connect_ex(("127.0.0.1", 9))),
        ("socket.create_connection", lambda: socket.create_connection(("127.0.0.1", 9))),
        ("socket.getaddrinfo", lambda: socket.getaddrinfo("example.invalid", 443)),
        ("urlopen", lambda: urllib.request.urlopen("https://example.invalid/")),
        ("OpenerDirector.open", lambda: urllib.request.build_opener().open("https://example.invalid/")),
        ("internet socket", lambda: socket.socket(socket.AF_INET, socket.SOCK_DGRAM)),
        ("default socket", lambda: socket.socket()),
        ("socket.create_server", lambda: socket.create_server(("127.0.0.1", 0))),
    ]
    if hasattr(os, "startfile"):
        items.append(("os.startfile", lambda: os.startfile("x")))
    import ctypes
    if hasattr(ctypes, "WinDLL"):
        items.append(("ctypes.WinDLL", lambda: ctypes.WinDLL("userenv")))
        items.append(("ctypes.windll", lambda: ctypes.windll.userenv))
    return items


@pytest.mark.parametrize("attempt", _attempts(), ids=lambda a: a[0])
def test_every_guard_blocks_even_inside_except_exception(attempt, guard):
    _name, touch = attempt
    swallowed = False
    try:
        touch()
    except Exception:  # what pricing.update_prices, cli._auto_update and others do
        swallowed = True
    except RealSystemTouched:
        pass
    assert not swallowed, "the guard's exception is an ordinary Exception: code could hide it"
    assert len(guard.forgive()) == 1  # recorded as well, so teardown would fail the test


def test_fake_tools_are_first_on_path_and_record_calls(guard, fake_tool_calls):
    import shutil
    assert os.environ["PATH"].split(os.pathsep)[0] == str(guard.stubs)
    for tool in ("launchctl", "systemctl", "schtasks", "brew", "scoop", "git", "gh"):
        assert shutil.which(tool) == str(guard.stubs / tool)
    r = subprocess.run(["/bin/sh", "-c", "launchctl bootout x; brew list"], capture_output=True, text=True)
    assert r.returncode == 99 and fake_tool_calls() == ["launchctl bootout x", "brew list"]


def test_allowed_children_get_path_with_fakes_first_whatever_env_they_pass(tmp_path, guard):
    script = tmp_path / "show.py"
    script.write_text("import os; print(os.environ['PATH'].split(os.pathsep)[0])")
    out = subprocess.run([sys.executable, "-I", str(script)], env={"PATH": "/usr/bin:/bin"},
                         capture_output=True, text=True)
    assert out.stdout.strip() == str(guard.stubs)
    own = tmp_path / "own-program"
    own.write_text("#!/bin/sh\necho ok\n")
    own.chmod(0o755)
    assert subprocess.run([str(own)], capture_output=True, text=True).stdout.strip() == "ok"  # under the temp folders


def test_other_programs_need_an_explicit_opt_in(guard, allow_process):
    with pytest.raises(RealSystemTouched):
        subprocess.run(["/bin/echo", "hi"])
    assert len(guard.forgive()) == 1
    allow_process("/bin/echo")
    assert subprocess.run(["/bin/echo", "hi"], capture_output=True, text=True).stdout.strip() == "hi"


def test_environment_is_made_up(tmp_path):
    home = Path.home()
    assert str(home).startswith(str(tmp_path.parent))  # inside this run's temp folders, not the real home
    for name in ("HOME", "USERPROFILE", "HOMEPATH"):
        assert os.environ[name] == str(home)
    assert os.environ["APPDATA"].startswith(str(home)) and os.environ["LOCALAPPDATA"].startswith(str(home))
    assert os.environ["CLAUDE_CONFIG_DIR"] == str(home / ".claude")
    for name in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME"):
        assert os.environ[name].startswith(str(home))
    assert "XDG_RUNTIME_DIR" not in os.environ
    for name in ("TMPDIR", "TEMP", "TMP"):
        assert os.environ[name].startswith(str(tmp_path.parent))
    assert tempfile.gettempdir() == os.environ["TMPDIR"]
    assert os.environ["GIT_CONFIG_NOSYSTEM"] == "1" and Path(os.environ["GIT_CONFIG_GLOBAL"]).read_text() == ""


def test_inherited_tool_and_account_variables_are_removed(monkeypatch, pytester):
    # Set them in this process, then let a nested run apply the real conftest on top.
    for name in ("HOMEBREW_PREFIX", "GH_TOKEN", "SSH_AUTH_SOCK", "ANTHROPIC_API_KEY", "CLAUDE_API_COST_HOME",
                 "SCOOP", "GIT_DIR", "XDG_RUNTIME_DIR"):
        monkeypatch.setenv(name, "/x")
    pytester.makeconftest(CONFTEST.read_text())
    pytester.makepyfile(test_env="""
        import os
        def test_gone():
            bad = [k for k in os.environ if k.startswith(("HOMEBREW_", "GH_", "SSH_", "ANTHROPIC_", "SCOOP", "GIT_DIR",
                                                          "CLAUDE_API_COST", "XDG_RUNTIME"))]
            assert not bad, bad
            assert os.environ["CLAUDE_CONFIG_DIR"].endswith(".claude")
    """)
    pytester.runpytest_inprocess().assert_outcomes(passed=1)


def test_a_violation_fails_the_test_at_teardown_even_when_swallowed(pytester):
    pytester.makeconftest(CONFTEST.read_text())
    pytester.makepyfile(test_new_file="""
        import subprocess

        def test_swallows_everything():          # a brand-new file: the fixture applies with no setup
            try:
                subprocess.run(["/bin/echo", "x"])
            except BaseException:
                pass

        def test_clean():
            assert 1 + 1 == 2
    """)
    result = pytester.runpytest_inprocess()
    result.assert_outcomes(passed=2, errors=1)
    result.stdout.fnmatch_lines(["*a test reached the real computer*"])


def test_the_registry_is_not_shared_between_tests_1():
    FakeRegistry.store["Software\\x"] = {"leak": 1}


def test_the_registry_is_not_shared_between_tests_2():
    assert FakeRegistry.store == {}


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS sandbox-exec")
def test_allowed_children_cannot_reach_real_tools_by_absolute_path(guard):
    # /bin/sh is allowed, but inside the sandbox it cannot start the real launchctl (here only
    # `version`, which changes nothing, in case the sandbox were missing) nor write to the real ~/.claude.
    from conftest import _real_home
    probe = os.path.join(_real_home(), ".claude", ".claude-api-cost-isolation-probe")
    r = subprocess.run(["/bin/sh", "-c", f'/bin/launchctl version; echo "rc=$?"; : > "{probe}"; echo "w=$?"'],
                       capture_output=True, text=True)
    assert "rc=0" not in r.stdout and "w=0" not in r.stdout
    assert not os.path.exists(probe)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows registry")
def test_every_registry_writer_is_guarded(guard):
    import winreg
    from conftest import REG_WRITERS
    for name in REG_WRITERS:
        with pytest.raises(RealSystemTouched):
            getattr(winreg, name)(winreg.HKEY_CURRENT_USER, "Software")
    assert len(guard.forgive()) == len(REG_WRITERS)
