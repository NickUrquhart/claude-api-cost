"""The status folder: the one part of the data folder the sandboxed readers (menu bar app, tray) may read.

limits.json, summary.json and (where an app shows the report) report.json live in <data>/status/ and nothing
else does, so neither sandbox can reach the usage history or the settings. Older versions kept the two files in the data
folder itself: an upgrade must not leave those behind or show their stale figures.
"""

import json
import re
import stat
import sys
from pathlib import Path

import pytest

from claude_api_cost import cli, config, limits, uninstall

ROOT = Path(__file__).resolve().parent.parent
STATUS_PATH = "/Library/Application Support/claude-api-cost/status/"


def _w(used, resets):
    return {"used_percentage": used, "resets_at": resets}


# ------------------------------------------------------------------ writers and readers

def test_limits_are_written_in_the_status_folder_only(tmp_path):
    limits.record(tmp_path, {"five_hour": _w(40, 4102444800)}, now=1.0)
    assert json.loads((tmp_path / "status" / "limits.json").read_text())["five_hour"]["used_percentage"] == 40
    assert not (tmp_path / "limits.json").exists()
    # The lock is for the writers only: it stays out of the folder the sandboxes can read.
    assert (tmp_path / ".limits.lock").exists() and not (tmp_path / "status" / ".limits.lock").exists()
    assert sorted(p.name for p in (tmp_path / "status").iterdir()) == ["limits.json"]


@pytest.mark.skipif(sys.platform == "win32", reason="no POSIX permissions on Windows")
def test_the_status_folder_and_its_files_are_private(tmp_path):
    limits.write_status(tmp_path, limits.SUMMARY, "{}\n")
    assert stat.S_IMODE((tmp_path / "status").stat().st_mode) == 0o700
    assert stat.S_IMODE((tmp_path / "status" / "summary.json").stat().st_mode) == 0o600


def test_an_old_copy_in_the_data_folder_is_removed_and_never_read(tmp_path):
    stale = {"five_hour": _w(99, 4102444800), "updated_at": 1}
    (tmp_path / "limits.json").write_text(json.dumps(stale))
    (tmp_path / "summary.json").write_text(json.dumps({"cost": 123.0, "plan_usd": 20, "plan": "Pro"}))
    # Until the new files are written, the old ones are not shown.
    assert limits.read(tmp_path) == {}
    assert limits.status_text({}, tmp_path, now=1.0, colour=False) == ""
    limits.record(tmp_path, {"seven_day": _w(10, 4102444800)}, now=2.0)
    assert not (tmp_path / "limits.json").exists()
    assert "five_hour" not in limits.read(tmp_path)  # the stale 99% did not leak into the merge
    limits.write_status(tmp_path, limits.SUMMARY, json.dumps({"cost": 6.0, "plan_usd": 20, "plan": "Pro"}))
    assert not (tmp_path / "summary.json").exists()
    assert limits.status_text({}, tmp_path, now=1.0, colour=False).endswith("$6 this cycle at API prices (0.3× Pro)")


def test_only_the_two_exact_old_names_are_removed(tmp_path):
    for name in ("limits.json.bak", "summary.json2", "config.json", "report.html"):
        (tmp_path / name).write_text("mine")
    limits.write_status(tmp_path, limits.FILE, "{}\n")
    limits.write_status(tmp_path, limits.SUMMARY, "{}\n")
    assert sorted(p.name for p in tmp_path.iterdir() if p.is_file()) == [
        "config.json", "limits.json.bak", "report.html", "summary.json2"]


def test_refresh_writes_the_summary_in_the_status_folder_and_removes_the_old_one(tmp_path, monkeypatch):
    from test_claude_api_cost import _refresh_dir
    cli_, ddir = _refresh_dir(tmp_path, monkeypatch)
    (ddir / "summary.json").write_text('{"cost": 999}')  # left by an older version
    assert cli_.main(["--data-dir", str(ddir), "refresh", "--force"]) == 0
    assert (ddir / "status" / "summary.json").is_file() and not (ddir / "summary.json").exists()
    assert sorted(p.name for p in (ddir / "status").iterdir()) == ["summary.json"]
    # Nothing but the status folder is a sandbox-readable copy of anything.
    assert not (ddir / "status" / "usage.sqlite").exists() and not (ddir / "status" / "config.json").exists()


# ------------------------------------------------------------------ leaving nothing behind

def test_the_status_folder_counts_as_ours_and_is_removed_with_the_data(tmp_path):
    ddir = tmp_path / "data"
    limits.record(ddir, {"five_hour": _w(40, 4102444800)}, now=1.0)
    (ddir / "config.json").write_text("{}")
    assert uninstall._own("status") and "status" in config.DATA_FILES
    uninstall.check_data_folder(ddir)  # does not refuse
    uninstall.remove_data_folder(ddir)
    assert not ddir.exists()


def test_a_folder_with_a_foreign_file_next_to_status_is_still_refused(tmp_path):
    limits.write_status(tmp_path, limits.FILE, "{}\n")
    (tmp_path / "notes.txt").write_text("not ours")
    with pytest.raises(ValueError, match="notes.txt"):
        uninstall.check_data_folder(tmp_path)


def test_old_root_names_are_still_ours_so_an_old_install_can_be_removed():
    assert uninstall._own("limits.json") and uninstall._own("summary.json")


# ------------------------------------------------------------------ the sandboxes' own text

def test_the_macos_entitlement_grants_the_status_folder_and_only_that():
    import plistlib
    ent = plistlib.loads((ROOT / "menubar" / "entitlements.plist").read_bytes())
    assert ent == {"com.apple.security.app-sandbox": True,
                   "com.apple.security.temporary-exception.files.home-relative-path.read-only": [STATUS_PATH]}
    for rel in (".github/workflows/macos.yml", "Formula/claude-api-cost.rb"):
        text = (ROOT / rel).read_text()
        assert f'["{STATUS_PATH}"]' in text, rel
        assert '["/Library/Application Support/claude-api-cost/"]' not in text, rel


def test_the_menu_bar_app_reads_the_status_folder():
    swift = (ROOT / "menubar" / "main.swift").read_text()
    assert 'Library/Application Support/claude-api-cost/status"' in swift
    assert 'Library/Application Support/claude-api-cost"' not in swift
    assert "ratio_so_far" in swift and "plan_usd" in swift


def test_the_report_window_is_native_and_reads_only_the_status_folder():
    main, window = ((ROOT / "menubar" / f).read_text() for f in ("main.swift", "Report.swift"))
    assert 'dataDir.appendingPathComponent("report.json")' in main and "report.html" not in main + window
    # No web view, nothing that starts another program or opens a link, and text is never interpreted.
    for word in ("WebKit", "WKWebView", "Process(", "NSWorkspace.shared.open", "Link(", "URLSession", "AttributedString(markdown"):
        assert word not in window, word
    assert not re.search(r"Text\((?!verbatim:)", window)
    assert not (ROOT / "menubar" / "open-report").exists()
    for rel in (".github/workflows/macos.yml", "Formula/claude-api-cost.rb"):
        text = (ROOT / rel).read_text()
        assert "menubar/*.swift" in text and "Helpers" not in text, rel


def test_the_windows_reader_reads_the_status_folder_and_is_granted_only_that():
    win = ROOT / "tray" / "src" / "win"
    reader = (win / "reader.rs").read_text()
    assert 'status.join("limits.json")' in reader and 'status.join("report.json")' in reader
    # The helper, outside the sandbox, reads no data file and opens nothing: it draws what the reader sends.
    for name in ("tray.rs", "window.rs", "launcher.rs"):
        code = (win / name).read_text().split("#[cfg(test)]")[0]
        assert "read_json" not in code and "ShellExecute" not in code and "report.json" not in code and "fs::read" not in code, name
    sandbox = (win / "sandbox.rs").read_text()
    # The data folder itself is never granted, only revoked (an older version granted it).
    assert "grant_folder(&status, sid)" in sandbox and "revoke_folder(dir, sid)" in sandbox
    assert "grant_folder(dir, " not in sandbox and "grant_folder(&dir" not in sandbox
    assert "grant_read" not in (win / "launcher.rs").read_text()
    assert "sandbox::prepare" in (win / "launcher.rs").read_text()
    assert 'STATUS_DIR_NAME: &str = "status"' in (win / "util.rs").read_text()
    assert config.DATA_FILES >= {re.search(r'STATUS_DIR_NAME: &str = "(\w+)"', (win / "util.rs").read_text()).group(1)}


def test_the_tray_selftest_checks_that_the_data_folder_is_out_of_reach():
    text = (ROOT / "tray" / "src" / "win" / "selftest.rs").read_text()
    assert "cannot read the rest of the data folder" in text and "cannot list the data folder" in text
    assert config.DATA_FILES >= {"selftest-probe.txt", "selftest-write.tmp"}  # the probe files are ours to remove


# ------------------------------------------------------------------ the status line still reads it

def test_the_statusline_command_records_and_shows_from_the_status_folder(tmp_path, monkeypatch, capsys):
    import io
    session = {"rate_limits": {"five_hour": _w(30, 4102444800)}}
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(session)))
    monkeypatch.setenv("NO_COLOR", "1")
    assert cli.main(["--data-dir", str(tmp_path), "statusline"]) == 0
    assert "5h 30%" in capsys.readouterr().out
    assert (tmp_path / "status" / "limits.json").is_file() and not (tmp_path / "limits.json").exists()
