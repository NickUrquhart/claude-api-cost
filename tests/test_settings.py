"""Editing Claude Code's settings.json: every writer (start/stop in Python, the Linux and Windows
launchers, the macOS shell wrapper's JavaScript) must behave the same, and never damage the file."""

import json
import os
import shlex
import subprocess
import sys
import types
from pathlib import Path, PurePosixPath

import pytest

from claude_api_cost import background, config, settings_edit, uninstall

OURS = {"type": "command", "command": "/opt/homebrew/opt/claude-api-cost/bin/claude-api-cost statusline"}
KINDS = ["python", "linux", "windows"]
posix_only = pytest.mark.skipif(sys.platform == "win32", reason="POSIX permissions and symlinks")
mac_only = pytest.mark.skipif(sys.platform != "darwin", reason="uses macOS osascript")


@pytest.fixture
def osascript(allow_process):
    """The JXA tests run the real osascript (sandboxed on files the test made; see conftest.py)."""
    allow_process("/usr/bin/osascript")


@pytest.fixture(autouse=True)
def _isolate(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", staticmethod(lambda: tmp_path / "home"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "home" / ".claude"))
    monkeypatch.setenv("CLAUDE_API_COST_HOME", str(tmp_path / "data"))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    (tmp_path / "home" / ".claude").mkdir(parents=True)

    def no_launchctl(*args):
        raise AssertionError(f"a test tried to run launchctl {args}")

    monkeypatch.setattr(background, "_launchctl", no_launchctl)


def settings():
    return background.settings_path()


def saved(tmp_path):
    return tmp_path / "data" / config.SAVED_STATUSLINE


def put(content, mode=0o600):
    p = settings()
    p.write_bytes(content if isinstance(content, bytes) else json.dumps(content, indent=2).encode())
    p.chmod(mode)
    return p


def snapshot(p):
    return p.read_bytes(), p.stat().st_mode & 0o777


# ---------------------------------------------------------------- running each kind of writer

def disconnect_with(kind, tmp_path, monkeypatch):
    """Remove our status line the way `stop` (python) or the self-cleaning launcher does."""
    ddir = tmp_path / "data"
    ddir.mkdir(exist_ok=True)
    if kind == "python":
        return background.disconnect_statusline(ddir)
    import time
    monkeypatch.setattr(time, "sleep", lambda s: None)
    ns = {"__name__": "launcher"}
    if kind == "linux":
        from claude_api_cost import linux
        install = {"program": tmp_path / "prog", "command": tmp_path / "bin" / "claude-api-cost"}
        exec(linux.launcher_source(install, ddir, grace=0), ns)
        ns["systemctl"] = lambda *a: None
    else:
        from claude_api_cost import windows
        monkeypatch.setitem(sys.modules, "winreg", types.SimpleNamespace(
            HKEY_CURRENT_USER=0, KEY_SET_VALUE=2, DeleteValue=None,
            OpenKey=lambda *a: (_ for _ in ()).throw(OSError("no registry here"))))
        exec(windows.launcher_source(tmp_path / "prog" / "run.py", ddir, grace=0), ns)
        ns["system"] = lambda *a: None
        ns["remove_profile"] = lambda: None  # the real one calls Win32
    ns["clean_up"]()
    return ns


# ---------------------------------------------------------------- 1. permissions never widen

@posix_only
@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("mode", [0o600, 0o640, 0o644, 0o400])
def test_permissions_are_kept_even_under_systemds_umask(kind, mode, tmp_path, monkeypatch):
    p = put({"statusLine": OURS, "env": {"TOKEN": "x"}}, mode)
    old = os.umask(0o022)  # what a systemd user service runs with
    try:
        disconnect_with(kind, tmp_path, monkeypatch)
    finally:
        os.umask(old)
    assert json.loads(p.read_text()) == {"env": {"TOKEN": "x"}}
    assert p.stat().st_mode & 0o777 == mode


@posix_only
def test_the_temporary_file_is_never_wider_than_the_original(tmp_path, monkeypatch):
    p = put({"statusLine": OURS}, 0o600)
    seen = []
    real_replace = os.replace
    monkeypatch.setattr(os, "replace", lambda a, b: (seen.append(os.stat(a).st_mode & 0o777), real_replace(a, b)))
    old = os.umask(0)  # even the most permissive umask
    try:
        background.disconnect_statusline(tmp_path / "data")
    finally:
        os.umask(old)
    assert seen == [0o600] and p.stat().st_mode & 0o777 == 0o600


@posix_only
def test_a_new_file_and_the_saved_status_line_are_private(tmp_path):
    old = os.umask(0)
    try:
        background.connect_statusline("claude-api-cost statusline")
        put({"statusLine": "mine"}, 0o644)
        background.connect_statusline("claude-api-cost statusline", replace=True, ddir=tmp_path / "data")
    finally:
        os.umask(old)
    assert settings().stat().st_mode & 0o777 == 0o644  # the existing file's own mode
    assert saved(tmp_path).stat().st_mode & 0o777 == 0o600
    settings().unlink()
    old = os.umask(0)
    try:
        background.connect_statusline("claude-api-cost statusline")
    finally:
        os.umask(old)
    assert settings().stat().st_mode & 0o777 == 0o600


# ---------------------------------------------------------------- 2. symlinks

@posix_only
@pytest.mark.parametrize("kind", KINDS)
def test_a_symlinked_settings_file_stays_a_symlink(kind, tmp_path, monkeypatch):
    target = tmp_path / "dotfiles" / "claude-settings.json"
    target.parent.mkdir()
    target.write_text(json.dumps({"statusLine": OURS, "theme": "dark"}))
    target.chmod(0o640)
    settings().symlink_to(target)
    disconnect_with(kind, tmp_path, monkeypatch)
    assert settings().is_symlink() and os.readlink(settings()) == str(target)
    assert json.loads(target.read_text()) == {"theme": "dark"} and target.stat().st_mode & 0o777 == 0o640
    assert [f.name for f in target.parent.iterdir()] == ["claude-settings.json"]  # no temp file left


@posix_only
def test_connecting_through_a_symlink_edits_the_target(tmp_path):
    target = tmp_path / "dotfiles" / "settings.json"
    target.parent.mkdir()
    target.write_text('{"theme": "dark"}')
    settings().symlink_to(target)
    background.connect_statusline("claude-api-cost statusline")
    assert settings().is_symlink() and json.loads(target.read_text())["theme"] == "dark"
    assert background.statusline_is_ours()


@posix_only
@pytest.mark.parametrize("kind", KINDS)
def test_a_dangling_symlink_is_left_alone(kind, tmp_path, monkeypatch):
    settings().symlink_to(tmp_path / "gone" / "settings.json")
    disconnect_with(kind, tmp_path, monkeypatch)  # nothing to remove, nothing created
    assert settings().is_symlink() and not (tmp_path / "gone").exists()
    with pytest.raises(ValueError, match="symbolic link"):
        background.connect_statusline("claude-api-cost statusline")
    assert not (tmp_path / "gone").exists()


# ---------------------------------------------------------------- 3. robust read and write

@pytest.mark.parametrize("kind", KINDS)
def test_a_file_with_a_byte_order_mark_is_read(kind, tmp_path, monkeypatch):
    p = put(b"\xef\xbb\xbf" + json.dumps({"statusLine": OURS, "theme": "dark"}).encode())
    disconnect_with(kind, tmp_path, monkeypatch)
    assert json.loads(p.read_bytes()) == {"theme": "dark"}
    put(b"\xef\xbb\xbf" + b'{"theme": "dark"}')
    assert "set to" in background.connect_statusline("claude-api-cost statusline")
    assert background.statusline_is_ours()


def test_written_files_use_unix_line_ends_keep_non_ascii_and_are_synced(tmp_path, monkeypatch):
    put({"statusLine": OURS, "name": "Zoë \u2603"})
    opened, synced = [], []
    real_fdopen, real_fsync = os.fdopen, os.fsync
    monkeypatch.setattr(os, "fdopen", lambda fd, *a, **kw: (opened.append(kw), real_fdopen(fd, *a, **kw))[1])
    monkeypatch.setattr(os, "fsync", lambda fd: (synced.append(fd), real_fsync(fd))[1])
    background.disconnect_statusline(tmp_path / "data")
    assert opened[0]["newline"] == "\n" and opened[0]["encoding"] == "utf-8" and len(synced) == 1
    raw = settings().read_bytes()
    assert b"\r" not in raw and "Zoë \u2603".encode() in raw and raw.endswith(b"}\n")


def test_the_temporary_file_is_removed_when_writing_fails(tmp_path, monkeypatch):
    p = put({"statusLine": OURS, "theme": "dark"})
    before = snapshot(p)

    def broken(a, b):
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", broken)
    note = background.disconnect_statusline(tmp_path / "data")
    assert "not removed" in note and "disk full" not in note
    assert snapshot(p) == before
    assert [f.name for f in p.parent.iterdir()] == ["settings.json"]
    with pytest.raises(ValueError):
        background.connect_statusline("claude-api-cost statusline")
    assert [f.name for f in p.parent.iterdir()] == ["settings.json"]


def test_replacing_is_retried_on_windows_only(tmp_path, monkeypatch):
    p = put({"statusLine": OURS})
    calls, real = [], os.replace

    def flaky(a, b):
        calls.append(1)
        if len(calls) < 3:
            raise PermissionError("in use")
        real(a, b)

    monkeypatch.setattr(os, "replace", flaky)
    monkeypatch.setattr(settings_edit.time, "sleep", lambda s: None)
    monkeypatch.setattr(settings_edit, "WINDOWS", True)
    assert background.disconnect_statusline(tmp_path / "data") == "Claude Code status line setting removed."
    assert len(calls) == 3 and json.loads(p.read_text()) == {}
    put({"statusLine": OURS})
    calls.clear()
    monkeypatch.setattr(settings_edit, "WINDOWS", False)
    assert "not removed" in background.disconnect_statusline(tmp_path / "data") and len(calls) == 1


@pytest.mark.parametrize("content", [b"{not json", b"[1, 2]", b'"text"', b"null", b"\xff\xfe{\x00}\x00", b"{\"a\": 1,}"])
def test_a_file_that_is_not_a_json_object_is_never_edited(content, tmp_path, monkeypatch):
    p = put(content, 0o600)
    before = snapshot(p)
    with pytest.raises(ValueError) as e:  # `start` refuses, naming the file
        background.connect_statusline("claude-api-cost statusline", replace=True)
    assert str(p) in str(e.value) and "{" not in str(e.value).replace(str(p), "")
    assert snapshot(p) == before
    note = background.disconnect_statusline(tmp_path / "data")  # `stop` skips with a note
    assert str(p) in note and snapshot(p) == before
    assert background.statusline_is_ours() is False
    for kind in ("linux", "windows"):  # self-clean carries on with the rest
        (tmp_path / "data").mkdir(exist_ok=True)
        (tmp_path / "data" / "config.json").write_text("{}")
        disconnect_with(kind, tmp_path, monkeypatch)
        assert snapshot(p) == before and not (tmp_path / "data").exists()


@posix_only  # background.py is the macOS module (launchd domain from os.getuid)
def test_stop_carries_on_with_its_other_steps_when_settings_cannot_be_edited(tmp_path, monkeypatch):
    p = put(b"{broken")
    for label in (background.REFRESH_LABEL, background.MENUBAR_LABEL):
        background.plist_path(label).parent.mkdir(parents=True, exist_ok=True)
        background.plist_path(label).write_text("x")
    # launchctl: bootout succeeds; `print` then says the job is gone (113), as launchd does.
    monkeypatch.setattr(background, "_launchctl", lambda *a: types.SimpleNamespace(
        returncode=113 if a[0] == "print" else 0, stdout="", stderr=""))
    notes = background.stop(tmp_path / "data")
    assert not background.plist_path(background.REFRESH_LABEL).exists()
    assert "Background refresh stopped." in notes and any(str(p) in n for n in notes)
    assert p.read_bytes() == b"{broken"


def test_an_empty_settings_file_is_treated_as_empty(tmp_path):
    p = put(b"  \n")
    background.connect_statusline("claude-api-cost statusline")
    assert background.statusline_is_ours() and set(json.loads(p.read_text())) == {"statusLine"}


@pytest.mark.parametrize("value", ["echo hi", ["a", "b"], 5, {"type": "command"}, {"command": 7}])
def test_a_status_line_that_is_not_a_command_dict_is_handled(value, tmp_path, monkeypatch):
    p = put({"statusLine": value, "theme": "dark"})
    assert not background.statusline_is_ours()
    note = background.connect_statusline("claude-api-cost statusline")
    assert "different status line" in note and json.loads(p.read_text())["statusLine"] == value
    for kind in KINDS:
        disconnect_with(kind, tmp_path, monkeypatch)
        assert json.loads(p.read_text())["statusLine"] == value
        (tmp_path / "data").mkdir(exist_ok=True)
    background.connect_statusline("claude-api-cost statusline", replace=True, ddir=tmp_path / "data")
    assert background.statusline_is_ours()
    assert "back" in background.disconnect_statusline(tmp_path / "data")
    assert json.loads(p.read_text()) == {"statusLine": value, "theme": "dark"}


# ---------------------------------------------------------------- 4. ownership

OURS_FORMS = [
    "claude-api-cost statusline",
    "'claude-api-cost' statusline",
    "  claude-api-cost \t statusline\n",
    "/opt/homebrew/opt/claude-api-cost/bin/claude-api-cost statusline",
    "/usr/local/opt/claude-api-cost/bin/claude-api-cost statusline",
    "/home/me/.local/bin/claude-api-cost statusline",
    shlex.quote("/home/o'brien/.local/bin/claude-api-cost") + " statusline",
    shlex.quote("/Users/me/My Tools/bin/claude-api-cost") + " statusline",
    "C:/Users/someone/scoop/apps/python/current/python.exe -I C:/Users/someone/scoop/apps/claude-api-cost/current/run.py statusline",
    "C:/Python/PYTHON.EXE -I D:/apps/claude-api-cost/current/run.py statusline",
]
NOT_OURS = [
    "", "statusline", "claude-api-cost", "claude-api-cost statusline extra", "claude-api-cost  --x statusline",
    "~/bin/claude-api-cost-wrapper statusline", "/home/me/bin/claude-api-cost-wrapper statusline",
    "/home/me/bin/my-claude-api-cost statusline", "wrap.sh --from claude-api-cost-fork/x statusline",
    "other-tool statusline", "echo claude-api-cost statusline", "./claude-api-cost statusline",
    "bin/claude-api-cost statusline", "../claude-api-cost statusline", "~/.local/bin/claude-api-cost statusline",
    "$HOME/.local/bin/claude-api-cost statusline", "/x/Claude-API-Cost statusline", "/x/claude-api-cost/ statusline",
    "claude-api-cost statusline; rm -rf ~", "claude-api-cost statusline && echo hi", "claude-api-cost statusline | tee x",
    "claude-api-cost statusline #", "claude-api-cost statusline >/dev/null", "`claude-api-cost` statusline",
    "claude-api-cost\\ statusline", "\"$X/claude-api-cost\" statusline", "'claude-api-cost statusline",
    "claude-api-cost statusline'", "claude-api-cost 'status''line'x",
    "python3 -I /x/claude-api-cost/run.py statusline", "/usr/bin/python3 -I /x/claude-api-cost/run.py statusline",
    "C:/p/python.exe -I C:/q/other/run.py statusline", "C:/p/python.exe -I C:/q/claude-api-cost/other.py statusline",
    "C:/p/python.exe -m claude_api_cost statusline", "C:/p/python.exe -I claude-api-cost/run.py statusline",
    "python.exe -I C:/q/claude-api-cost/run.py statusline", "C:/p/python.exe C:/q/claude-api-cost/run.py statusline",
    "C:/p/python.exe -I C:/q/claude-api-cost/run.py statusline x",
    "C:/p/python.exe -I C:/q/claude-api-cost-fork/run.py statusline",
    "-I /opt/claude-api-cost/bin/claude-api-cost statusline",
]


def python_checkers(tmp_path):
    """Every Python copy of the ownership rule: the package's and each launcher's."""
    from claude_api_cost import linux, windows
    ns_linux, ns_windows = {"__name__": "l"}, {"__name__": "w"}
    exec(linux.launcher_source({"program": tmp_path, "command": tmp_path / "c"}, tmp_path / "d"), ns_linux)
    exec(windows.launcher_source(tmp_path / "run.py", tmp_path / "d"), ns_windows)
    return [background.is_ours, ns_linux["is_ours"], ns_windows["is_ours"]]


@pytest.mark.parametrize("command", OURS_FORMS)
def test_every_command_form_this_tool_writes_is_recognised(command, tmp_path):
    for check in python_checkers(tmp_path):
        assert check({"type": "command", "command": command, "padding": 0}), command
    assert settings_edit.split_command(command) == shlex.split(command)  # same words as the shell reads


@pytest.mark.parametrize("command", NOT_OURS)
def test_other_commands_are_never_treated_as_ours(command, tmp_path):
    for check in python_checkers(tmp_path):
        assert not check({"type": "command", "command": command}), command


@pytest.mark.parametrize("value", [None, "", "claude-api-cost statusline", 5, [], ["claude-api-cost", "statusline"],
                                   {}, {"command": None}, {"command": 7}, {"command": ["claude-api-cost statusline"]}])
def test_only_a_dict_with_a_command_string_can_be_ours(value, tmp_path):
    for check in python_checkers(tmp_path):
        assert check(value) is False


def test_what_the_tool_writes_is_what_it_recognises(tmp_path):
    from claude_api_cost import windows
    for exe in (PurePosixPath("/opt/homebrew/opt/claude-api-cost/bin/claude-api-cost"),  # macOS/Linux paths,
                PurePosixPath("/Users/o'brien/My Tools/claude-api-cost"),             # whatever runs the test
                PurePosixPath("/home/me/.local/bin/claude-api-cost")):
        assert background.is_ours({"command": background.statusline_command(exe)})
    for base in ("C:/Users/someone/scoop", "C:/Users/Some One/scoop"):
        cmd = windows.statusline_command(Path(base) / "apps/python/current/python.exe",
                                         Path(base) / "apps/claude-api-cost/current/run.py")
        assert background.is_ours({"command": cmd}), cmd


def jxa(*args, text=None):
    return subprocess.run(["/usr/bin/osascript", "-l", "JavaScript", "-", *args], input=text or background._JXA,
                          capture_output=True, text=True, timeout=60)


@mac_only
@pytest.mark.usefixtures("osascript")
@pytest.mark.parametrize("command", OURS_FORMS + NOT_OURS)
def test_the_macos_wrapper_agrees_on_what_is_ours(command):
    r = jxa("--ours", command)
    assert r.returncode == 0, r.stderr
    assert (r.stdout.strip() == "yes") == background.is_ours({"command": command}), command


# ---------------------------------------------------------------- 5. the status line that was replaced

def test_replacing_saves_the_users_status_line_and_stop_puts_it_back(tmp_path):
    mine = {"type": "command", "command": "~/bin/my-line.sh", "padding": 2}
    p = put({"statusLine": mine, "theme": "dark"})
    note = background.connect_statusline("claude-api-cost statusline", replace=True, ddir=tmp_path / "data")
    assert "saved" in note and background.statusline_is_ours()
    assert json.loads(saved(tmp_path).read_text()) == {"statusLine": mine}
    assert config.SAVED_STATUSLINE in config.DATA_FILES and uninstall._own(config.SAVED_STATUSLINE)
    # connecting again must not overwrite the saved one with ours
    background.connect_statusline("claude-api-cost statusline", replace=True, ddir=tmp_path / "data")
    assert json.loads(saved(tmp_path).read_text()) == {"statusLine": mine}
    assert "back" in background.disconnect_statusline(tmp_path / "data")
    assert json.loads(p.read_text()) == {"statusLine": mine, "theme": "dark"} and not saved(tmp_path).exists()


def test_nothing_is_restored_if_the_user_has_since_set_something_else(tmp_path):
    p = put({"statusLine": "old.sh"})
    background.connect_statusline("claude-api-cost statusline", replace=True, ddir=tmp_path / "data")
    put({"statusLine": {"type": "command", "command": "newer.sh"}})
    assert background.disconnect_statusline(tmp_path / "data") == ""
    assert json.loads(p.read_text()) == {"statusLine": {"type": "command", "command": "newer.sh"}}
    assert not saved(tmp_path).exists()  # the out-of-date copy is not left behind


def test_without_a_saved_status_line_ours_is_simply_removed(tmp_path):
    p = put({"theme": "dark"})
    background.connect_statusline("claude-api-cost statusline")
    assert not saved(tmp_path).exists()
    assert background.disconnect_statusline(tmp_path / "data") == "Claude Code status line setting removed."
    assert json.loads(p.read_text()) == {"theme": "dark"}


@pytest.mark.parametrize("kind", ["linux", "windows"])
def test_self_clean_restores_before_it_deletes_the_data_folder(kind, tmp_path, monkeypatch):
    mine = {"type": "command", "command": "mine.sh"}
    p = put({"statusLine": mine, "theme": "dark"}, 0o600)
    background.connect_statusline("claude-api-cost statusline", replace=True, ddir=tmp_path / "data")
    (tmp_path / "data" / "config.json").write_text("{}")
    disconnect_with(kind, tmp_path, monkeypatch)
    assert json.loads(p.read_text()) == {"statusLine": mine, "theme": "dark"}
    assert not (tmp_path / "data").exists()  # the saved file counts as ours: the folder goes


@pytest.mark.parametrize("name", [config.SAVED_STATUSLINE, f".{config.SAVED_STATUSLINE}.42.tmp", "replaced-statusline.txt"])
def test_launchers_and_uninstall_agree_the_saved_file_is_ours(name, tmp_path):
    from claude_api_cost import linux, windows
    ns_linux, ns_windows = {"__name__": "l"}, {"__name__": "w"}
    exec(linux.launcher_source({"program": tmp_path, "command": tmp_path / "c"}, tmp_path / "d"), ns_linux)
    exec(windows.launcher_source(tmp_path / "run.py", tmp_path / "d"), ns_windows)
    assert ns_linux["own"](name) == ns_windows["own"](name) == uninstall._own(name)


# ---------------------------------------------------------------- start without --replace-statusline

@posix_only
def test_linux_start_keeps_a_different_status_line_but_still_installs_the_job(tmp_path, monkeypatch):
    from claude_api_cost import linux
    program = tmp_path / "home" / ".local" / "lib" / "claude-api-cost"
    program.mkdir(parents=True)
    install = {"program": program, "python": sys.executable, "source": None, "version": "x",
               "command": str(tmp_path / "home" / ".local" / "bin" / "claude-api-cost")}
    monkeypatch.setattr(linux, "_systemctl", lambda *a: subprocess.CompletedProcess(a, 0, "", ""))
    p = put({"statusLine": {"type": "command", "command": "mine.sh"}})
    before = snapshot(p)
    notes = linux.start(install, tmp_path / "data")
    assert any("--replace-statusline" in n for n in notes) and snapshot(p) == before
    assert all(u.exists() for u in linux.unit_paths()) and (tmp_path / "data" / linux.LAUNCHER).exists()
    assert not background.statusline_is_ours()


@posix_only
def test_linux_start_refuses_an_invalid_settings_file_before_installing_anything(tmp_path, monkeypatch):
    from claude_api_cost import linux
    program = tmp_path / "home" / ".local" / "lib" / "claude-api-cost"
    program.mkdir(parents=True)
    install = {"program": program, "python": sys.executable, "source": None, "version": "x", "command": None}
    monkeypatch.setattr(linux, "_systemctl", lambda *a: subprocess.CompletedProcess(a, 0, "", ""))
    p = put(b"{oops")
    with pytest.raises(ValueError, match="settings.json"):
        linux.start(install, tmp_path / "data")
    assert p.read_bytes() == b"{oops" and not any(u.exists() for u in linux.unit_paths())


# ---------------------------------------------------------------- the macOS wrapper's JavaScript

@mac_only
@pytest.mark.usefixtures("osascript")
def test_the_macos_wrapper_script_restores_keeps_mode_and_symlink(tmp_path):
    mine = {"type": "command", "command": "mine.sh"}
    real = tmp_path / "dotfiles" / "settings.json"
    real.parent.mkdir()
    real.write_bytes(b"\xef\xbb\xbf" + json.dumps({"statusLine": OURS, "theme": "dark", "n": "Zoë"}).encode())
    real.chmod(0o600)
    settings().symlink_to(real)
    keep = tmp_path / "data" / config.SAVED_STATUSLINE
    keep.parent.mkdir()
    keep.write_text(json.dumps({"statusLine": mine}))
    old = os.umask(0o022)
    try:
        r = jxa(str(settings()), str(keep))
    finally:
        os.umask(old)
    assert r.returncode == 0, r.stderr
    assert settings().is_symlink() and real.stat().st_mode & 0o777 == 0o600
    assert json.loads(real.read_text()) == {"statusLine": mine, "theme": "dark", "n": "Zoë"} and not keep.exists()


@mac_only
@pytest.mark.usefixtures("osascript")
@pytest.mark.parametrize("content", [b"{nope", b"[]", b'{"statusLine": {"command": "~/bin/claude-api-cost-wrapper statusline"}}',
                                     b'{"statusLine": "claude-api-cost statusline"}'])
def test_the_macos_wrapper_script_leaves_unsafe_or_foreign_files_alone(content, tmp_path):
    p = put(content, 0o640)
    r = jxa(str(p), str(tmp_path / "none.json"))
    assert r.returncode == 0 and p.read_bytes() == content and p.stat().st_mode & 0o777 == 0o640
