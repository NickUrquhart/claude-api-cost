"""The isolation in conftest.py must itself be proven: if a guard silently stopped working, the next
careless test could remove the owner's real background jobs again."""
import json
import os
import socket
import subprocess
import sys
import tempfile
import urllib.request
import webbrowser
from pathlib import Path

import pytest
from conftest import HOME_LIKE, FakeRegistry, RealSystemTouched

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


def test_fake_tools_are_first_on_path_and_record_calls(guard, fake_tool_calls, allow_process):
    import shutil
    assert os.environ["PATH"].split(os.pathsep)[0] == str(guard.stubs)
    suffix = ".cmd" if sys.platform == "win32" else ""
    for tool in ("launchctl", "systemctl", "schtasks", "brew", "scoop", "git", "gh"):
        assert os.path.normcase(shutil.which(tool) or "") == os.path.normcase(str(guard.stubs / tool) + suffix)
    if sys.platform == "win32":
        allow_process(os.environ["COMSPEC"])
        r = subprocess.run([os.environ["COMSPEC"], "/d", "/c", "schtasks /Query /TN x & scoop list"],
                           capture_output=True, text=True)
        assert r.returncode == 99 and fake_tool_calls() == ["schtasks /Query /TN x", "scoop list"]
    else:
        r = subprocess.run(["/bin/sh", "-c", "launchctl bootout x; brew list"], capture_output=True, text=True)
        assert r.returncode == 99 and fake_tool_calls() == ["launchctl bootout x", "brew list"]


def test_allowed_children_get_path_with_fakes_first_whatever_env_they_pass(tmp_path, guard):
    script = tmp_path / "show.py"
    script.write_text("import os; print(os.environ['PATH'].split(os.pathsep)[0])")
    out = subprocess.run([sys.executable, "-I", str(script)], env={**os.environ, "PATH": "/usr/bin:/bin"},
                         capture_output=True, text=True)
    assert out.stdout.strip() == str(guard.stubs)
    if sys.platform == "win32":
        own = tmp_path / "own-program.cmd"
        own.write_text("@echo ok\r\n", newline="")
    else:
        own = tmp_path / "own-program"
        own.write_text("#!/bin/sh\necho ok\n")
        own.chmod(0o755)
    assert subprocess.run([str(own)], capture_output=True, text=True).stdout.strip() == "ok"  # under the temp folders


@pytest.mark.parametrize("given", ["unset", "elsewhere", "own"])
def test_children_never_get_the_real_home_whatever_env_they_pass(tmp_path, guard, given):
    # The guards are patches in this process; a child started without HOME would fall back to the
    # account's real home. So the home-like variables a child sees are the made-up ones, unless the
    # test points them into its own folders.
    script = tmp_path / "show.py"
    script.write_text(f"import json, os; print(json.dumps({{k: os.environ.get(k) for k in {HOME_LIKE!r}}}))")
    env = {k: v for k, v in os.environ.items() if k not in HOME_LIKE}
    own = str(tmp_path / "own-home")
    if given == "elsewhere":
        env.update({k: os.path.abspath(os.sep) for k in HOME_LIKE})  # the root folder: outside the test's folders
    elif given == "own":
        env["HOME"] = own
    out = subprocess.run([sys.executable, "-I", str(script)], env=env, capture_output=True, text=True)
    seen = json.loads(out.stdout)
    for key in HOME_LIKE:
        assert seen[key] == (own if given == "own" and key == "HOME" else guard.hermetic[key]), key


# A harmless program outside the test's folders, by absolute path.
OTHER_PROGRAM = ([os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "hostname.exe")]
                 if sys.platform == "win32" else ["/bin/echo", "hi"])


def test_other_programs_need_an_explicit_opt_in(guard, allow_process):
    with pytest.raises(RealSystemTouched):
        subprocess.run(OTHER_PROGRAM)
    assert len(guard.forgive()) == 1
    allow_process(OTHER_PROGRAM[0])
    r = subprocess.run(OTHER_PROGRAM, capture_output=True, text=True)
    assert r.returncode == 0 and r.stdout.strip()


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


macos_only = pytest.mark.skipif(sys.platform != "darwin", reason="macOS sandbox-exec")


@macos_only
def test_allowed_children_run_inside_the_sandbox(guard):
    import conftest
    r = subprocess.run(["/bin/sh", "-c", "exit 0"], capture_output=True)
    assert r.args[:2] == [conftest.SANDBOX_EXEC, "-p"] and r.args[3:] == ["/bin/sh", "-c", "exit 0"]


@macos_only
def test_the_sandbox_lets_children_run_only_listed_programs(guard):
    # `launchctl version` and `open -h` change nothing, so the probe is harmless even if the sandbox failed.
    r = subprocess.run(["/bin/sh", "-c", "/bin/launchctl version; echo l=$?; /usr/bin/open -h; echo o=$?"],
                       capture_output=True, text=True)
    assert "l=126" in r.stdout and "o=126" in r.stdout


@macos_only
def test_the_sandbox_lets_children_write_only_in_allowed_folders(guard, tmp_path):
    allowed, other = tmp_path / "allowed", tmp_path / "other"
    allowed.mkdir()
    other.mkdir()
    guard.sandbox_writable = [str(allowed)]  # narrowed: every target here is the test's own
    r = subprocess.run(["/bin/sh", "-c", f'echo x > "{allowed}/a"; echo x > "{other}/b"; echo done'],
                       capture_output=True, text=True)
    assert r.stdout.strip() == "done"
    assert (allowed / "a").exists() and not (other / "b").exists()


@macos_only
def test_the_sandbox_denies_children_the_network_and_the_real_home(guard):
    from conftest import _real_home
    code = ("import os, socket\n"
            "try: socket.create_connection(('127.0.0.1', 9), timeout=2)\n"   # nothing listens there
            "except OSError as e: print(type(e).__name__)\n"
            f"try: os.listdir({_real_home()!r})\n"                         # read only: lists nothing out
            "except OSError as e: print(type(e).__name__)\n")
    r = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True)
    assert r.stdout.split() == ["PermissionError", "PermissionError"]


@macos_only
def test_without_sandbox_exec_no_child_starts(guard, monkeypatch, tmp_path):
    import conftest
    monkeypatch.setattr(conftest, "SANDBOX_EXEC", str(tmp_path / "missing-sandbox-exec"))
    with pytest.raises(RealSystemTouched):
        subprocess.run(["/bin/sh", "-c", "exit 0"])
    assert len(guard.forgive()) == 1


@pytest.mark.skipif(sys.platform == "win32", reason="the sandbox profile is macOS's: POSIX paths")
def test_sandbox_profile_quotes_paths_and_lists_only_what_is_allowed(tmp_path):
    import conftest
    odd = tmp_path / 'we"ird\\name'
    profile = conftest.sandbox_profile("/Users/someone", [odd], ["/bin/sh"], [tmp_path])
    assert '(subpath "' + str(odd.resolve()).replace("\\", "\\\\").replace('"', '\\"') + '")' in profile
    for rule in ("(deny network*)", "(deny appleevent-send)", "(deny file-write*)", "(deny process-exec*)",
                 '(deny file-read-data (subpath "/Users/someone"))'):
        assert rule in profile
    # The tools and private folders are denied after every allow (later rules win), never allowed.
    allows_end = profile.index("(deny file-read-data file-write*")
    assert "launchctl" not in profile[:allows_end] and "brew" not in profile[:allows_end]
    assert '(literal "/bin/launchctl")' in profile[allows_end:]
    assert '(subpath "/Users/someone/.claude")' in profile[allows_end:]


@pytest.mark.skipif(sys.platform == "win32", reason="the sandbox profile is macOS's: POSIX paths")
def test_no_computed_allow_can_cover_the_home_folder(tmp_path):
    import conftest
    home = tmp_path / "home"
    (home / "work").mkdir(parents=True)
    kept = conftest._not_above([tmp_path, home, home / "work", "/", tmp_path / "elsewhere"], str(home))
    assert [str(p) for p in kept] == [str(home / "work"), str(tmp_path / "elsewhere")]
    profile = conftest.sandbox_profile(str(home), [tmp_path], [], [tmp_path])
    assert f'(subpath "{os.path.realpath(tmp_path)}")' not in profile


def test_only_the_interpreter_itself_may_run_from_pythons_folders():
    import conftest
    programs = conftest.python_programs()
    assert programs and all(os.path.isfile(p) for p in programs)
    assert not any(os.path.basename(p).startswith(("pip", "idle", "pydoc")) for p in programs)


@macos_only
def test_here_documents_still_work_in_the_sandbox(guard):
    # macOS's bash writes here-document text to /tmp/sh-thd-N; the wrapper scripts rely on it.
    r = subprocess.run(["/bin/sh", "-c", "/bin/cat <<EOF\nfrom a here-document\nEOF"], capture_output=True, text=True)
    assert r.stdout.strip() == "from a here-document", r.stderr


@pytest.mark.skipif(sys.platform != "win32", reason="Windows registry")
def test_every_registry_writer_is_guarded(guard):
    import winreg
    from conftest import REG_WRITERS
    for name in REG_WRITERS:
        with pytest.raises(RealSystemTouched):
            getattr(winreg, name)(winreg.HKEY_CURRENT_USER, "Software")
    assert len(guard.forgive()) == len(REG_WRITERS)
