"""Windows lifecycle: updates and removal in odd orders, code pages, the Python-free clean-up.

Everything here runs on any system (the programs Windows would run are replaced by recorders);
the real thing is checked by the scoop job in .github/workflows/windows.yml.
"""
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest
from conftest import FakeRegistry
from test_claude_api_cost import _launcher, _scoop

from claude_api_cost import config, db, scoop_manifest, uninstall, updates, windows

NS = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}
posix_only = pytest.mark.skipif(sys.platform == "win32", reason="uses flock to stand in for Windows' file locks")


class R:
    def __init__(self, rc=0, out="", err=""):
        self.returncode, self.stdout, self.stderr = rc, out, err


def recorder(monkeypatch, task_exists=True):
    """Replace windows._run; returns the list of calls and the task XML that was registered."""
    ran, xml = [], []

    def fake(exe, *args, **kw):
        ran.append((exe, *args))
        if "/XML" in args:
            xml.append(Path(args[args.index("/XML") + 1]).read_text(encoding="utf-16"))
        return R()

    monkeypatch.setattr(windows, "_run", fake)
    monkeypatch.setattr(windows, "task_exists", lambda: task_exists)
    return ran, xml


# ------------------------------------------------------------------ 1. updates that outlast the task

def test_the_task_may_run_longer_than_an_automatic_update():
    assert windows.EXECUTION_LIMIT_SECONDS > updates.INSTALL_TIMEOUT + 300
    root = ET.fromstring(windows.task_xml(Path("p.exe"), Path("l.py"), Path("w")).encode("utf-16"))
    minutes = int(re.fullmatch(r"PT(\d+)M", root.find(".//t:ExecutionTimeLimit", NS).text).group(1))
    assert minutes * 60 == windows.EXECUTION_LIMIT_SECONDS


def test_a_scoop_folder_with_a_version_but_no_current_is_an_update_not_a_removal(tmp_path, monkeypatch):
    ns, calls, ddir, _settings = _launcher(tmp_path, monkeypatch, grace=600)
    ddir.mkdir()
    (ddir / "config.json").write_text("x")
    (tmp_path / "0.8.1").mkdir()  # tmp_path stands in for apps/claude-api-cost; `current` is missing
    (tmp_path / "0.8.1" / "run.py").write_text("")
    import time
    (ddir / "program-missing-since").write_text(str(int(time.time()) - 3600))  # missing for an hour: long past 600 s
    ns["main"]()
    assert ddir.exists() and calls == []  # an interrupted update: nothing is cleaned up
    # ... but not for ever: after a week the job gives up waiting for Scoop to finish.
    (ddir / "program-missing-since").write_text(str(int(time.time()) - windows.PENDING_SECONDS - 5))
    ns["main"]()
    assert not ddir.exists() and calls


def test_a_real_uninstall_still_cleans_up(tmp_path, monkeypatch):
    ns, calls, ddir, _settings = _launcher(tmp_path, monkeypatch, grace=0)
    ddir.mkdir()
    (ddir / "config.json").write_text("x")
    (tmp_path / "0.8.1").mkdir()  # a folder without the program in it (Scoop emptied it) is not a version
    ns["main"]()
    assert not ddir.exists() and ("remove_profile",) in calls


# ------------------------------------------------------------------ 2. code pages

def test_programs_output_is_decoded_in_the_console_code_page_and_never_fails(monkeypatch):
    seen = {}

    def fake_run(cmd, **kw):
        seen.update(kw)
        return subprocess.CompletedProcess(cmd, 0, b"d\x82j\xa0 vu", b"\xff\xfe bad")

    monkeypatch.setattr(windows.subprocess, "run", fake_run)
    r = windows._as_text(windows._capture("schtasks.exe", "/Query"), windows.OEM)  # what _run is made of
    assert "text" not in seen and "universal_newlines" not in seen and seen["capture_output"]
    assert r.stdout == "d\u00e9j\u00e1 vu" and isinstance(r.stderr, str)  # cp437 stands in for OEM off Windows
    assert windows._decode(b"\xe9\xff", "utf-8") == "\ufffd\ufffd"


def test_the_trays_selftest_is_read_as_utf8(tmp_path, monkeypatch):
    (tmp_path / windows.TRAY).write_bytes(b"x")
    monkeypatch.setattr(windows.subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(
        cmd, 0, "sandbox \u2713 ok\n".encode("utf-8") + b"\xff", b""))
    rc, text = windows.check_sandbox(tmp_path)
    assert rc == 0 and text.startswith("sandbox \u2713 ok")


def test_scoops_messages_in_another_code_page_do_not_crash_uninstall(tmp_path, monkeypatch):
    _w, install, _paths = _scoop(tmp_path)
    monkeypatch.setattr(uninstall.subprocess, "run",
                        lambda cmd, **kw: subprocess.CompletedProcess(cmd, 1, b"", b"Fehler: \x84 \xff"))
    with pytest.raises(RuntimeError, match="Fehler"):
        uninstall._scoop_step(install, "uninstall", "claude-api-cost")()


# ------------------------------------------------------------------ 3. Scoop's Python goes first

def test_the_task_runs_a_wrapper_that_needs_no_python(tmp_path, monkeypatch):
    _w, install, paths = _scoop(tmp_path)
    ran, xml = recorder(monkeypatch)
    ddir = tmp_path / "claude-api-cost"
    windows.start(install, ddir, menubar=False)
    root = ET.fromstring(xml[0].encode("utf-16"))
    assert root.find(".//t:Exec/t:Command", NS).text.lower().endswith("wscript.exe")
    assert root.find(".//t:Exec/t:Arguments", NS).text == f'//B //Nologo "{ddir / windows.WRAPPER}"'
    vbs = (ddir / windows.WRAPPER).read_bytes()
    assert vbs.startswith(b"\xff\xfe")  # UTF-16 with a BOM: Windows Script Host reads it whatever the path holds
    text = vbs.decode("utf-16")
    assert str(paths["pythonw"]) in text and str(ddir / windows.PY_MARKER) in text and str(ddir / windows.CLEANUP) in text
    assert "\r\n" in text and all(line.count('"') % 2 == 0 for line in text.splitlines())
    assert (ddir / windows.CLEANUP).read_bytes().startswith(b"\xef\xbb\xbf")  # PowerShell 5 needs the BOM for UTF-8


def test_without_the_script_host_the_task_runs_python_directly(tmp_path, monkeypatch):
    _w, install, paths = _scoop(tmp_path)
    ran, xml = recorder(monkeypatch)
    monkeypatch.setattr(windows, "wsh_enabled", lambda: False)
    ddir = tmp_path / "claude-api-cost"
    windows.start(install, ddir, menubar=False)
    root = ET.fromstring(xml[0].encode("utf-16"))
    assert root.find(".//t:Exec/t:Command", NS).text == str(paths["pythonw"])
    assert not (ddir / windows.WRAPPER).exists() and not (ddir / windows.CLEANUP).exists()


def test_the_script_host_switch_is_read_from_both_hives(monkeypatch):
    FakeRegistry.store = {}
    assert windows.wsh_enabled()
    FakeRegistry.store = {r"Software\Microsoft\Windows Script Host\Settings": {"Enabled": 0}}
    assert not windows.wsh_enabled()


def test_a_job_from_before_the_wrapper_is_moved_over_after_an_update(tmp_path, monkeypatch):
    _w, install, paths = _scoop(tmp_path)
    ran, xml = recorder(monkeypatch)
    ddir = tmp_path / "claude-api-cost"
    ddir.mkdir()
    (ddir / windows.LAUNCHER).write_text("old launcher")
    updated = windows.sync(install, ddir)
    assert windows.WRAPPER in updated and windows.CLEANUP in updated
    assert "wscript.exe" in xml[0]  # the task was registered again, running the wrapper
    ran.clear()
    xml.clear()
    assert windows.sync(install, ddir) == []  # nothing more to do
    assert not xml


def _hook():
    return "\n".join(scoop_manifest.manifest("1.0.0", "https://example.invalid/x.zip", "0" * 64)["uninstaller"]["script"])


def test_the_uninstall_hook_cleans_up_in_powershell_when_python_is_gone():
    hook = _hook()
    assert hook.count("{") == hook.count("}") and hook.count("(") == hook.count(")")
    assert "if (Test-Path $py) {" in hook and "} else {" in hook
    python_branch, powershell_branch = hook.split("} else {", 1)
    assert "uninstall --yes --keep-program" in python_branch and "uninstall --yes" not in powershell_branch
    for needed in ("schtasks.exe", f"/Delete /TN '{windows.TASK}' /F", "Remove-ItemProperty", windows.RUN_KEY,
                   windows.APPROVED_KEY, "taskkill.exe", windows.TRAY, "DeleteAppContainerProfile", windows.SANDBOX,
                   "Remove-Item -LiteralPath $data -Recurse"):
        assert needed in powershell_branch, needed
    assert f"if (-not $env:{scoop_manifest.OWN_UNINSTALL_ENV} -and" in hook  # still only for a real uninstall


def _own_list(ps: str) -> list[str]:
    body = re.search(r"\$own = @\((.*)\)\n", ps).group(1)
    return re.findall(r"'((?:[^']|'')*)'", body)


def test_the_powershell_cleanup_removes_only_what_the_python_rules_call_ours(tmp_path):
    for ps in (_hook(), windows.cleanup_script(tmp_path)):
        assert sorted(_own_list(ps)) == sorted(config.DATA_FILES) and sorted(_own_list(ps)) == sorted(uninstall.OWN_FILES)
        assert "-ccontains" in ps and "-cmatch" in ps  # file names are compared exactly, as Python does
        assert r"'^\.(.+)\.[0-9]+\.tmp$'" in ps  # files being written: .<name>.<pid>.tmp
    script = windows.cleanup_script(Path("C:/Users/O'Neil/AppData/Local/claude-api-cost"))
    assert "$data = 'C:\\Users\\O''Neil" in script.replace("/", "\\") or "$data = 'C:/Users/O''Neil" in script


def test_the_wrapper_and_launcher_markers_are_data_files():
    for name in (windows.WRAPPER, windows.CLEANUP, windows.PY_MARKER, windows.TRAY_LOCK, windows.MARKER, windows.LAUNCHER):
        assert uninstall._own(name) and name in config.DATA_FILES


# ------------------------------------------------------------------ 4. a data folder the tray can't use

def test_a_custom_data_folder_gets_the_job_but_no_tray(tmp_path, monkeypatch):
    _w, install, _paths = _scoop(tmp_path)
    ran, xml = recorder(monkeypatch)
    started = []
    monkeypatch.setattr(windows, "_start_tray", lambda exe, ddir: started.append(exe))
    monkeypatch.setattr(windows, "tray_running", lambda: True)
    monkeypatch.setattr(windows, "_stop_tray", lambda: started.append("stopped"))
    FakeRegistry.store = {windows.RUN_KEY: {windows.RUN_VALUE: "the default folder's tray"}}
    ddir = tmp_path / "elsewhere"
    notes = windows.start(install, ddir)
    assert started == [] and not (ddir / windows.TRAY).exists()
    assert FakeRegistry.store[windows.RUN_KEY][windows.RUN_VALUE] == "the default folder's tray"  # not touched
    assert any("tray icon was not set up" in n and config.APP in n for n in notes)
    assert xml and (ddir / windows.LAUNCHER).exists()  # the report still refreshes
    assert not windows.tray_can_run_in(ddir) and windows.tray_can_run_in(tmp_path / "Claude-API-Cost")


def test_a_relative_data_folder_is_made_absolute_for_the_task(tmp_path, monkeypatch):
    _w, install, _paths = _scoop(tmp_path)
    ran, xml = recorder(monkeypatch)
    monkeypatch.chdir(tmp_path)
    windows.start(install, Path("rel") / "claude-api-cost", menubar=False)
    assert str(tmp_path / "rel" / "claude-api-cost" / windows.WRAPPER) in xml[0]


# ------------------------------------------------------------------ 5. two copies of the tray at once

def test_a_copy_in_progress_by_someone_else_is_not_deleted(tmp_path):
    ddir = tmp_path / "data"
    ddir.mkdir()
    src = tmp_path / "src.exe"
    src.write_bytes(b"build 2")
    fresh = ddir / f".{windows.TRAY}.4242.tmp"
    fresh.write_bytes(b"half")  # another run's copy, just started
    stale = ddir / f".{windows.TRAY}.4343.tmp"
    stale.write_bytes(b"died")
    import os
    os.utime(stale, (1, 1))
    aside = ddir / f".{windows.TRAY}.1764424800123456789.tmp"
    aside.write_bytes(b"old build, no longer running")
    assert windows.sync_tray(src, ddir)
    assert fresh.exists() and not stale.exists() and not aside.exists()


@posix_only
def test_sync_waits_for_another_sync_and_then_gives_up(tmp_path, monkeypatch):
    import fcntl
    ddir = tmp_path / "data"
    ddir.mkdir()
    src = tmp_path / "src.exe"
    src.write_bytes(b"x")
    fd = __import__("os").open(ddir / windows.TRAY_LOCK, __import__("os").O_RDWR | __import__("os").O_CREAT)
    fcntl.flock(fd, fcntl.LOCK_EX)
    try:
        monkeypatch.setattr(windows, "LOCK_WAIT", 0.3)
        with pytest.raises(OSError, match="being put in place"):
            windows.sync_tray(src, ddir)
        assert not (ddir / windows.TRAY).exists()
    finally:
        __import__("os").close(fd)
    assert windows.sync_tray(src, ddir)  # the lock is free again


# ------------------------------------------------------------------ 6. stopping with a refresh running

def test_stop_ends_a_running_refresh_before_anything_is_removed(tmp_path, monkeypatch):
    ran, _xml = recorder(monkeypatch)
    order = []
    monkeypatch.setattr(windows, "_remove_run_entry", lambda: order.append("run entry") or False)
    monkeypatch.setattr(windows, "_stop_tray", lambda: order.append("tray") or False)
    ddir = tmp_path / "data"
    ddir.mkdir()
    windows.stop(ddir)
    sch = [a[1] for a in ran if a[0] == "schtasks.exe"]
    assert sch == ["/Change", "/End", "/Delete"]  # no new run starts, the running one ends, then the task goes
    assert ran[0][-1] == "/DISABLE"
    assert order == ["run entry", "tray"]


@posix_only
def test_stop_waits_a_bounded_time_for_the_refresh_to_let_go(tmp_path, monkeypatch):
    recorder(monkeypatch)
    ddir = tmp_path / "data"
    ddir.mkdir()
    monkeypatch.setattr(windows, "REFRESH_WAIT", 0.6)
    import time
    with db.refresh_lock(ddir) as mine:
        assert mine
        t = time.monotonic()
        windows.end_refresh(ddir)  # the refresh "still runs": gives up after the wait
        assert 0.5 <= time.monotonic() - t < 5
    t = time.monotonic()
    windows.end_refresh(ddir)  # free: returns at once
    assert time.monotonic() - t < 0.5
