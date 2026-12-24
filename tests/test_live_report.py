"""The live report's two forms: status/report.json for the app's window, report.html where there is no app."""

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest

import make_report_fixture as fixture
from claude_api_cost import background, cli, config, dashboard, doctor, limits, live, pricing, uninstall
from claude_api_cost.timeutil import to_iso, utcnow


@pytest.fixture
def mac(tmp_path, monkeypatch):
    """A Mac whose menu bar app shows the default data folder, and some usage to report."""
    from test_claude_api_cost import _refresh_dir
    _cli, ddir = _refresh_dir(tmp_path, monkeypatch)
    # Prices were just checked: otherwise every refresh checks them, and rewrites the report for that alone.
    pricing.save_history(ddir, {**pricing.load_history(ddir), "last_successful_check": to_iso(utcnow())})
    monkeypatch.setattr(live, "shown_by_app", lambda d: d == ddir and app["on"])
    app = {"on": True}
    return ddir, app


def _run(ddir, *args):
    return cli.main(["--data-dir", str(ddir), *args])


def test_the_app_gets_report_json_and_no_page_is_left(mac):
    ddir, app = mac
    app["on"] = False
    assert _run(ddir, "refresh", "--force") == 0
    page = (ddir / "report.html").read_text(encoding="utf-8")
    app["on"] = True  # `claude-api-cost start`: the next refresh, forced or not, switches over
    assert _run(ddir, "refresh") == 0
    data = ddir / "status" / "report.json"
    doc = json.loads(data.read_text(encoding="utf-8"))
    assert doc["version"] == dashboard.DOCUMENT_VERSION and doc["hero"]["value"] in page
    assert not (ddir / "report.html").exists()
    assert sorted(p.name for p in (ddir / "status").iterdir()) == ["report.json", "summary.json"]
    if sys.platform != "win32":
        assert data.stat().st_mode & 0o077 == 0
    app["on"] = False  # `start --no-menubar`, or stopped: back to the page
    assert _run(ddir, "refresh") == 0
    assert (ddir / "report.html").exists() and not data.exists()


def test_an_idle_refresh_with_the_app_rewrites_nothing(mac):
    ddir, _app = mac
    assert _run(ddir, "refresh", "--force") == 0
    data = ddir / "status" / "report.json"
    before = data.stat().st_mtime_ns
    assert _run(ddir, "refresh") == 0 and data.stat().st_mtime_ns == before
    old = time.time() - 700
    os.utime(data, (old, old))  # ten minutes on, the projection is brought up to date
    assert _run(ddir, "refresh") == 0 and time.time() - data.stat().st_mtime < 60


def test_open_brings_up_the_app_and_no_browser(mac, monkeypatch, capsys):
    ddir, _app = mac
    opened = []
    monkeypatch.setattr(live, "open_in_app", lambda d: opened.append(1) or True)
    monkeypatch.setattr(cli.webbrowser._load(), "open", lambda url: pytest.fail("a browser was opened"))
    assert _run(ddir, "open") == 0 and opened == [1]
    assert (ddir / "status" / "report.json").exists()  # written first if there was none
    monkeypatch.setattr(live, "open_in_app", lambda d: False)
    assert _run(ddir, "open") == 1 and "claude-api-cost start" in capsys.readouterr().out


def test_on_windows_the_tray_set_up_in_this_folder_shows_it(tmp_path, monkeypatch):
    from claude_api_cost import windows
    ddir = tmp_path / "claude-api-cost"
    ddir.mkdir()
    monkeypatch.setattr(sys, "platform", "win32")
    entry = {"is": f'"{ddir / windows.TRAY}"'}
    monkeypatch.setattr(windows, "run_entry", lambda: entry["is"])
    assert not live.shown_by_app(ddir)  # the program is missing (quarantined, say): keep the page
    (ddir / windows.TRAY).write_bytes(b"x")
    assert live.shown_by_app(ddir) and not live.shown_by_app(tmp_path / "other")
    entry["is"] = None  # --no-menubar, or stopped
    assert not live.shown_by_app(ddir)


def test_on_windows_open_runs_the_tray_with_report(tmp_path, monkeypatch):
    from claude_api_cost import windows
    calls = []

    class Popen:
        result = 0

        def __init__(self, cmd, **kw):
            calls.append(cmd)

        def wait(self, timeout):
            if self.result is None:
                raise subprocess.TimeoutExpired("tray", timeout)
            return self.result

    monkeypatch.setattr(subprocess, "Popen", Popen)
    assert windows.open_report(tmp_path) and calls == [[str(tmp_path / windows.TRAY), "--report"]]
    Popen.result = None  # none was running: this one is the tray now
    assert windows.open_report(tmp_path)
    Popen.result = 2  # a tray program too old to know --report
    assert not windows.open_report(tmp_path)


def test_open_asks_macos_to_open_the_installed_app(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(uninstall, "homebrew_install", lambda: {"prefix": tmp_path / "brew"})
    monkeypatch.setattr(subprocess, "run", lambda cmd, **kw: calls.append(cmd) or subprocess.CompletedProcess(cmd, 0))
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(background, "run_menubar", lambda: calls.append("launchd first"))
    assert live.open_in_app(tmp_path)
    app = tmp_path / "brew" / "opt" / "claude-api-cost" / "libexec" / background.APP_NAME
    assert calls == ["launchd first", ["/usr/bin/open", "-a", str(app), "--args", "--report"]]
    monkeypatch.setattr(subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(cmd, 1))
    assert not live.open_in_app(tmp_path)


def test_the_menu_bar_app_is_only_ever_run_by_its_own_job(monkeypatch):
    """One that `open` started outside launchd would outlive `stop` and `uninstall`."""
    calls, state = [], {"print": "state = running", "kickstart": 0}

    def launchctl(verb, *args):
        calls.append(verb)
        return subprocess.CompletedProcess(verb, state["kickstart"] if verb == "kickstart" else 0, stdout=state["print"])

    monkeypatch.setattr(background, "_domain", lambda: "gui/501")  # Windows has no os.getuid
    monkeypatch.setattr(background, "_launchctl", launchctl)
    monkeypatch.setattr(background, "_reload", lambda label, p: calls.append(("reload", label)))
    monkeypatch.setattr("time.sleep", lambda s: None)
    background.run_menubar()
    assert calls == ["print"]
    calls.clear(); state["print"] = "state = not running"  # after Quit
    background.run_menubar()
    assert calls == ["print", "kickstart"]
    calls.clear(); state["kickstart"] = 113  # not loaded
    background.run_menubar()
    assert calls == ["print", "kickstart", ("reload", background.MENUBAR_LABEL)]


def test_the_mac_app_needs_no_compiler_plugin():
    """Homebrew builds it with the Command Line Tools, which lack the plug-ins that SwiftUI's macros need."""
    for p in sorted((Path(__file__).parents[1] / "menubar").glob("*.swift")):
        code = "\n".join(l.split("//")[0] for l in p.read_text(encoding="utf-8").splitlines())
        found = re.findall(r"@(?:State|Entry|Observable|Bindable|Previewable)\b|#Preview\b", code)
        assert not found, f"{p.name}: {found}"


def test_only_the_default_folder_with_the_app_set_up_is_shown_by_it(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    default = background.Path.home() / "Library" / "Application Support" / config.APP
    assert not live.shown_by_app(default)  # no menu bar job: --no-menubar, stopped, or never started
    plist = background.plist_path(background.MENUBAR_LABEL)
    plist.parent.mkdir(parents=True, exist_ok=True)
    plist.write_bytes(b"")
    assert live.shown_by_app(default) and not live.shown_by_app(tmp_path / "other")
    monkeypatch.setattr(sys, "platform", "linux")
    assert not live.shown_by_app(default)


def test_doctor_looks_at_the_report_the_app_shows(mac):
    ddir, _app = mac
    assert doctor._report(ddir)[0] is False
    assert _run(ddir, "refresh", "--force") == 0
    assert doctor._report(ddir) == (True, "written just now")


def test_report_json_is_ours_to_remove(tmp_path):
    ddir = tmp_path / "data"
    limits.write_status(ddir, limits.SUMMARY, "{}\n")
    (ddir / "status" / live.FILE).write_text("{}")
    uninstall.check_data_folder(ddir)
    uninstall.remove_data_folder(ddir)
    assert not ddir.exists()


# ------------------------------------------------------------------ what the apps read

def test_the_shared_fixture_is_what_this_version_writes(tmp_path):
    """The Swift and Rust tests read the committed copy. If this fails after a deliberate change to the
    report, run: python tests/make_report_fixture.py"""
    text = dashboard.document_json(fixture.document(tmp_path))
    assert json.loads(fixture.FIXTURE.read_text(encoding="utf-8")) == json.loads(text)
    doc = json.loads(text)
    assert [bool(c["empty"]) for c in doc["cycles"]] == [False, False, True]
    names = [r["cells"][0] for c in doc["cycles"] for t in c["tables"] for r in t["rows"]]
    assert set(fixture.PROJECTS) <= set(names)


def test_report_json_always_fits_what_the_apps_accept(tmp_path):
    doc = fixture.document(tmp_path)
    cycle = doc["cycles"][0]
    assert len(json.loads(dashboard.document_json({**doc, "cycles": [cycle] * 40}))["cycles"]) == dashboard.MAX_CYCLES
    # The worst there can be: far too many models and projects, all with very long names.
    row = {"cells": ["\U0001f600" * 2000] + ["1,234,567"] * 6}
    many = {**cycle, "tables": [{"title": "By model", "columns": ["x"] * 7, "rows": [row] * 5000}] * 2}
    text = dashboard.document_json({**doc, "cycles": [many] * 5})
    assert len(text.encode()) <= dashboard.MAX_DOCUMENT and len(json.loads(text)["cycles"]) >= 1


def test_a_folder_name_that_is_not_text_does_not_stop_the_report(tmp_path):
    doc = fixture.document(tmp_path)
    doc["hero"]["label"] = "bad \udcff name"
    dashboard.document_json(doc).encode("utf-8")


def test_the_apps_and_the_writer_agree_on_the_limits():
    swift = (background.Path(__file__).resolve().parents[1] / "menubar" / "Report.swift").read_text(encoding="utf-8")
    assert f"maxBytes = {dashboard.MAX_DOCUMENT:_}" in swift and f"doc.version == {dashboard.DOCUMENT_VERSION}" in swift
    rust = (background.Path(__file__).resolve().parents[1] / "tray" / "src" / "report.rs").read_text(encoding="utf-8")
    for name, value in (("MAX_REPORT: usize", f"{dashboard.MAX_DOCUMENT:_}"), ("VERSION: f64", f"{dashboard.DOCUMENT_VERSION}.0"),
                        ("MAX_TEXT: usize", dashboard.MAX_TEXT), ("MAX_ROWS: usize", dashboard.MAX_ROWS),
                        ("MAX_CYCLES: usize", dashboard.MAX_CYCLES)):
        assert f"const {name} = {value};" in rust, name
