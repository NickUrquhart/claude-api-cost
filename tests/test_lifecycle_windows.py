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
    for ps in (_hook(), windows.cleanup_script()):
        assert sorted(_own_list(ps)) == sorted(config.DATA_FILES) and sorted(_own_list(ps)) == sorted(uninstall.OWN_FILES)
        assert "-ccontains" in ps and "-cmatch" in ps  # file names are compared exactly, as Python does
        assert r"'^\.(.+)\.[0-9]+\.tmp$'" in ps  # files being written: .<name>.<pid>.tmp



def test_cleanup_ps1_takes_its_folder_from_where_it_is_not_from_a_written_path():
    script = windows.cleanup_script()
    assert "$data = $PSScriptRoot" in script and "if (-not $data) { exit 1 }" in script
    assert not re.search(r"[A-Za-z]:[\\/]", script.replace("HKCU:\\", ""))  # no drive path in it


# ------------------------------------------------------------------ 5. quoting in generated scripts

QUOTES = ["'", "\u2018", "\u2019", "\u201a", "\u201b"]
AWKWARD = ["C:\\Users\\O\u2019Brien\\AppData", "C:\\Users\\\u2018A\u2019 \u201aB\u201b ' C\\x", r"C:\Users\a b\$env:X\`n\%TEMP%\$(calc)",
           "C:\\Users\\\u201cQ\u201d \u201e\\x", "C:\\Users\\\U0001F600\\x", "C:\\Users\\\u0434\u0430\\x"]


def ps_value(literal: str) -> str:
    """What PowerShell's tokenizer makes of a single-quoted literal (see windows._PS_QUOTES): it
    ends at a lone quote character, and two quote characters in a row stand for the second one."""
    assert literal[0] == "'" and literal[-1] == "'"
    out, i, body = [], 0, literal[1:-1]
    while i < len(body):
        c = body[i]
        if c in QUOTES:
            assert i + 1 < len(body) and body[i + 1] in QUOTES, f"a lone quote ends the string early: {literal!r}"
            c, i = body[i + 1], i + 1
        out.append(c)
        i += 1
    return "".join(out)


@pytest.mark.parametrize("quote", QUOTES)
def test_ps_doubles_every_character_powershell_takes_for_a_single_quote(quote):
    assert windows._ps(f"a{quote}b") == f"'a{quote}{quote}b'"
    assert ps_value(windows._ps(quote)) == quote


@pytest.mark.parametrize("text", AWKWARD)
def test_ps_gives_back_any_path_unchanged(text):
    assert ps_value(windows._ps(text)) == text
    for q in QUOTES:  # what is inside can never end the string
        assert q not in windows._ps(text)[1:-1].replace(q + q, "")


def vbs_value(expr: str) -> str:
    """Evaluate what windows._vbs makes: string literals and ChrW(n), joined by &."""
    out = []
    for part in re.findall(r'"[^"]*"|ChrW\(\d+\)', expr):
        out.append(part[1:-1] if part[0] == '"' else chr(int(part[5:-1])))
    assert expr == " & ".join(re.findall(r'"[^"]*"|ChrW\(\d+\)', expr))  # nothing else in it
    return "".join(out).encode("utf-16", "surrogatepass").decode("utf-16")


@pytest.mark.parametrize("text", AWKWARD + ['a"b', "", "plain"])
def test_vbs_builds_any_path_without_putting_a_quote_character_in_a_literal(text):
    expr = windows._vbs(text)
    assert vbs_value(expr) == text
    for literal in re.findall(r'"([^"]*)"', expr):
        assert all(0x20 <= ord(c) < 0x7F for c in literal)  # nothing in a literal VBScript could read as a quote


def test_the_wrapper_has_its_paths_built_by_vbs_and_no_const_with_a_function():
    src = windows.wrapper_source(Path("C:/Users/\u201cx\u201d/pythonw.exe"), Path("C:/d/launcher.py"), Path("C:/d"))
    assert "ChrW(8220)" in src and "ChrW(8221)" in src
    assert not re.search(r"^Const \w+ = .*ChrW", src, re.M)  # a Const can't call a function in VBScript


def test_without_vbscript_the_task_runs_python_directly(tmp_path, monkeypatch):
    monkeypatch.setattr(windows, "vbscript_present", lambda: False)  # optional in Windows from 2027
    _w, install, paths = _scoop(tmp_path)
    _ran, xml = recorder(monkeypatch)
    windows.start(install, tmp_path / "data", menubar=False)
    assert "pythonw.exe" in xml[0] and "wscript" not in xml[0] and not (tmp_path / "data" / windows.WRAPPER).exists()


@pytest.mark.skipif(sys.platform != "win32", reason="runs the wrapper with the Windows Script Host")
@pytest.mark.parametrize("versions, cleans", [(["3.15.3"], False), ([], True), (None, True)])
def test_an_interrupted_python_update_is_not_a_removal(tmp_path, allow_process, versions, cleans):
    """`scoop update python` takes the `current` link away before it installs: the usage data must survive
    that being interrupted. The clean-up script here is a harmless stand-in that only leaves a mark."""
    import os
    import time
    cscript = str(windows.system32() / "cscript.exe")
    allow_process(cscript)
    ddir, apps, mark = tmp_path / "data", tmp_path / "apps" / "python", tmp_path / "cleaned"
    ddir.mkdir()
    if versions is not None:
        apps.mkdir(parents=True)
        for v in versions:
            (apps / v).mkdir()
            (apps / v / "pythonw.exe").write_text("")
    (ddir / windows.CLEANUP).write_text(f"New-Item -ItemType File -Path {windows._ps(str(mark))}", encoding="utf-8-sig")
    marker = ddir / windows.PY_MARKER
    marker.write_text("")
    hour_ago = time.time() - 3600
    os.utime(marker, (hour_ago, hour_ago))
    script = ddir / windows.WRAPPER
    script.write_text(windows.wrapper_source(apps / "current" / "pythonw.exe", ddir / "launcher.py", ddir), encoding="utf-16")
    r = subprocess.run([cscript, "//B", "//Nologo", str(script)], capture_output=True, timeout=60)
    assert r.returncode == 0
    for _ in range(100 if cleans else 20):
        if mark.exists():
            break
        time.sleep(0.25)
    assert mark.exists() == cleans


def _parse_script(ps_exe, text, tmp_path):
    """The string constants PowerShell's own parser finds in `text`, and its parse errors. The text is
    only parsed (never run): Parser.ParseInput builds a syntax tree and executes nothing."""
    script = tmp_path / "in.ps1"
    script.write_text(text, encoding="utf-8-sig")
    probe = tmp_path / "probe.ps1"
    probe.write_text(
        "$t = [IO.File]::ReadAllText($args[0])\n"
        "$e = $null; $tokens = $null\n"
        "$ast = [System.Management.Automation.Language.Parser]::ParseInput($t, [ref]$tokens, [ref]$e)\n"
        "$strings = @($ast.FindAll({ param($n) $n -is [System.Management.Automation.Language.StringConstantExpressionAst] "
        "-and $n.StringConstantType -eq 'SingleQuoted' }, $true) | ForEach-Object { $_.Value })\n"
        "[Console]::OutputEncoding = [Text.Encoding]::UTF8\n"
        "ConvertTo-Json -Compress -InputObject @{ errors = @($e | ForEach-Object { $_.Message }); strings = $strings }\n",
        encoding="utf-8-sig")
    r = subprocess.run([ps_exe, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(probe), str(script)],
                       capture_output=True, encoding="utf-8-sig", timeout=120)
    assert r.returncode == 0, r.stderr
    import json
    return json.loads(r.stdout)


@pytest.mark.skipif(sys.platform != "win32", reason="needs Windows PowerShell's parser")
def test_powershell_parses_the_generated_scripts_and_reads_the_values_back(tmp_path, allow_process):
    import os
    ps_exe = str(Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe")
    allow_process(ps_exe)
    # The data folder is not written into cleanup.ps1; the other strings are fixed names.
    got = _parse_script(ps_exe, windows.cleanup_script(), tmp_path)
    assert got["errors"] == []
    assert windows.TASK in got["strings"] and windows.SANDBOX in got["strings"] and windows.MARKER in got["strings"]
    # The quoting itself, with every quote character and the awkward ones: the parser must read back exactly what went in.
    paths = [p for p in AWKWARD + ["".join(QUOTES)]]
    text = "\n".join(f"$p{i} = {windows._ps(p)}" for i, p in enumerate(paths))
    got = _parse_script(ps_exe, text, tmp_path)
    assert got["errors"] == [] and got["strings"] == paths
    # The Scoop hook's script (in the manifest) parses too.
    assert _parse_script(ps_exe, _hook(), tmp_path)["errors"] == []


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
