"""When a refresh rewrites the report, what a changed setting does, start-up cost, and `doctor`."""
import json
import os
import signal
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest
from test_claude_api_cost import _fake_claude_home, _home

from claude_api_cost import background, claude_code, cli, config, db, doctor, limits, pricing, report

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def env(tmp_path, monkeypatch):
    proj = _fake_claude_home(tmp_path)
    ddir = tmp_path / "data"
    ddir.mkdir()
    monkeypatch.setattr(pricing, "update_prices", lambda d: ([], []))
    monkeypatch.setattr(cli, "utcnow", lambda: datetime(2026, 11, 27, 12, tzinfo=timezone.utc))

    def configure(account="home", **settings):
        (ddir / "config.json").write_text(json.dumps(
            {"timezone": "UTC", "claude_code_sources": [{"path": str(proj.parent), "account": account}], **settings}))
    configure()
    # Prices were just checked: otherwise every refresh checks them, and rewrites the report for that alone.
    pricing.save_history(ddir, {**pricing.load_history(ddir), "last_successful_check": "2026-11-27T12:00:00+00:00"})
    refresh = lambda: cli.main(["--data-dir", str(ddir), "refresh"])  # noqa: E731
    assert refresh() == 0
    return proj, ddir, configure, refresh


def _rows(ddir, columns="account, ts"):
    con = db.connect(ddir / "usage.sqlite")
    try:
        return [tuple(r) for r in con.execute(f"SELECT {columns} FROM usage ORDER BY ts")]
    finally:
        con.close()


def test_a_changed_setting_shows_at_the_next_refresh(env):
    _proj, ddir, configure, refresh = env
    page = ddir / "report.html"
    before = page.stat().st_mtime_ns
    assert refresh() == 0 and page.stat().st_mtime_ns == before  # nothing changed: left alone
    configure(subscription={"plan": "Claude Max", "usd_per_month": 100})
    assert refresh() == 0 and "Claude Max" in page.read_text(encoding="utf-8")


def test_an_upgrade_rewrites_the_report_so_the_update_notice_goes(env, monkeypatch):
    _proj, ddir, _configure, refresh = env
    before = (ddir / "report.html").stat().st_mtime_ns
    monkeypatch.setattr(cli, "__version__", "99.0.0")
    assert refresh() == 0 and (ddir / "report.html").stat().st_mtime_ns != before


def test_merged_usage_shows_at_the_next_refresh(env, tmp_path):
    _proj, ddir, _configure, refresh = env
    other = db.connect(tmp_path / "other.sqlite")
    db.upsert_usage(other, [dict(id="x", source="claude_code", account="work", ts="2026-11-12T00:00:00.000Z",
                                 model="claude-opus-5-5", input_tokens=0, cache_write_5m=0, cache_write_1h=0,
                                 cache_read=0, output_tokens=2_000_000, web_search_requests=0, estimated=0)])
    other.close()
    assert cli.main(["--data-dir", str(ddir), "merge-db", str(tmp_path / "other.sqlite")]) == 0
    assert refresh() == 0 and "$60.00" in (ddir / "report.html").read_text(encoding="utf-8")


def test_a_new_account_label_applies_to_usage_already_read(env):
    _proj, ddir, configure, refresh = env
    configure(account="work")
    assert refresh() == 0 and _rows(ddir) == [("work", "2026-11-10T10:00:00.000Z")]


def test_a_longer_window_brings_back_usage_still_in_the_transcripts(env):
    _proj, ddir, configure, refresh = env
    configure(keep_cycles=4)
    assert refresh() == 0 and [ts[:7] for _a, ts in _rows(ddir)] == ["2026-08", "2026-11"]


def test_only_changed_positions_are_written(tmp_path):
    con = db.connect(tmp_path / "u.sqlite")
    marks = {f"{i}.jsonl": claude_code.Mark("1:1", i, i, 0) for i in range(5)}
    db.save_marks(con, "r", marks)
    db.save_marks(con, "other", marks)
    before = con.total_changes
    marks["2.jsonl"] = claude_code.Mark("1:1", 99, 99, 0)
    del marks["4.jsonl"]
    db.save_marks(con, "r", marks)
    assert con.total_changes - before <= 3
    assert db.load_marks(con, "r") == {k: tuple(v) for k, v in marks.items()} and len(db.load_marks(con, "other")) == 5
    con.close()


def test_all_groupings_at_once_equal_each_on_its_own(env):
    _proj, ddir, _configure, _refresh = env
    con = db.connect(ddir / "usage.sqlite")
    rows = con.execute("SELECT * FROM usage").fetchall()
    con.close()
    book = pricing.PriceBook(pricing.load_history(ddir))
    both = report.build_all(rows, book, 1, timezone.utc)
    assert both == {by: report.build(rows, book, 1, timezone.utc, by=by) for by in ("model", "project")}


@pytest.mark.parametrize("value", ['{"cleanupPeriodDays": "30"}', "[]", '{"cleanupPeriodDays": true}'])
def test_scan_copes_with_an_odd_retention_setting(value):
    p = config.claude_home() / "settings.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(value)
    assert "30 days" in cli._retention_warning()


# ------------------------------------------------------------------ upkeep by a refresh run by hand

@pytest.mark.skipif(sys.platform == "win32", reason="macOS launchd")
@pytest.mark.parametrize("terminal", [None, "elsewhere"])
def test_upkeep_keeps_the_folders_the_mac_job_was_started_with(tmp_path, monkeypatch, terminal):
    bg, _calls, prefix = _home(tmp_path, monkeypatch)
    ddir = tmp_path / "Library" / "Application Support" / "claude-api-cost"
    bg.start(prefix, ddir)
    plists = [bg.plist_path(label) for label in (bg.REFRESH_LABEL, bg.MENUBAR_LABEL)]
    before = [p.read_bytes() for p in plists]
    if terminal:
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / terminal))
    else:
        monkeypatch.delenv("CLAUDE_CONFIG_DIR")
    assert bg.sync_jobs(prefix, ddir) == [] and bg.sync_jobs(prefix, tmp_path / "other") == []
    assert [p.read_bytes() for p in plists] == before
    assert os.environ.get("CLAUDE_CONFIG_DIR") == (str(tmp_path / terminal) if terminal else None)
    plists[0].write_bytes(before[0].replace(b"Nice", b"Mean"))  # as an older version wrote it
    assert bg.sync_jobs(prefix, ddir) == [bg.REFRESH_LABEL] and plists[0].read_bytes() == before[0]


def test_upkeep_keeps_the_folder_a_launcher_was_started_with(tmp_path, monkeypatch):
    from claude_api_cost import linux, windows
    install, ddir = {"program": tmp_path, "command": tmp_path / "c", "python": sys.executable}, tmp_path / "d"
    ddir.mkdir()
    monkeypatch.setattr(linux, "units_dir", lambda: tmp_path / "units")
    for source in (lambda: linux.launcher_source(install, ddir), lambda: windows.launcher_source(tmp_path / "run.py", ddir)):
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
        started = source()
        (ddir / "launcher.py").write_text(started, encoding="utf-8")
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "elsewhere"))
        with background.with_job_env(background.launcher_env(ddir / "launcher.py")):
            assert source() == started
        assert os.environ["CLAUDE_CONFIG_DIR"] == str(tmp_path / "elsewhere")
    (ddir / linux.LAUNCHER).write_text(linux.launcher_source(install, ddir), encoding="utf-8")
    monkeypatch.delenv("CLAUDE_CONFIG_DIR")
    assert linux.sync(install, ddir) == []


# ------------------------------------------------------------------ start-up

def _loaded(code):
    r = subprocess.run([sys.executable, "-I", "-c", f"import sys; sys.path.insert(0, {str(ROOT)!r})\n{code}\n"
                        "print('\\n' + ' '.join(sys.modules))"], input="{}", capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    return set(r.stdout.splitlines()[-1].split())


def test_the_status_line_does_not_load_what_it_does_not_use(tmp_path):
    got = _loaded(f"from claude_api_cost.cli import main\nmain(['--data-dir', {str(tmp_path / 'd')!r}, 'statusline'])")
    assert not got & {"urllib.request", "ssl", "sqlite3", "plistlib", "webbrowser", "claude_api_cost.pricing",
                      "claude_api_cost.updates", "claude_api_cost.dashboard"}


def test_version_loads_every_module_so_installers_notice_a_broken_copy():
    got = _loaded("from claude_api_cost.cli import main\ntry: main(['--version'])\nexcept SystemExit: pass")
    assert {f"claude_api_cost.{m}" for m in ("updates", "pricing", "dashboard", "db", "chat_export", "uninstall")} <= got


def test_the_status_line_reads_utf8_whatever_the_console_uses(tmp_path):
    session = json.dumps({"cwd": "C:/Users/Ánna/\u65e5", "rate_limits": {
        "five_hour": {"used_percentage": 41, "resets_at": time.time() + 3600}}}, ensure_ascii=False).encode()
    code = (f"import sys; sys.path.insert(0, {str(ROOT)!r})\nfor s in (sys.stdin, sys.stdout): s.reconfigure(encoding='cp1252')\n"
            f"from claude_api_cost.cli import main\nmain(['--data-dir', {str(tmp_path / 'd')!r}, 'statusline'])")
    subprocess.run([sys.executable, "-I", "-c", code], input=session, capture_output=True, timeout=60, check=True)
    assert limits.read(tmp_path / "d")["five_hour"]["used_percentage"] == 41


@pytest.mark.skipif(sys.platform == "win32", reason="SIGTERM")
def test_a_stopped_refresh_cleans_up_and_leaves_no_error(tmp_path, monkeypatch):
    before = signal.getsignal(signal.SIGTERM)
    cleaned = []

    def stopped(args):
        try:
            os.kill(os.getpid(), signal.SIGTERM)
            time.sleep(5)
        finally:
            cleaned.append(True)
    monkeypatch.setattr(cli, "_refresh", stopped)
    with pytest.raises(SystemExit) as exc:
        cli.main(["--data-dir", str(tmp_path), "refresh"])
    assert exc.value.code == 143 and cleaned and not (tmp_path / "last_error.txt").exists()
    assert signal.getsignal(signal.SIGTERM) == before


def test_open_says_so_when_there_is_no_browser(env, monkeypatch, capsys):
    import webbrowser
    monkeypatch.setattr(webbrowser, "open", lambda url: False)
    assert cli.main(["--data-dir", str(env[1]), "open"]) == 1
    assert "report.html" in (out := capsys.readouterr().out) and "No browser" in out


# ------------------------------------------------------------------ doctor

def test_doctor_on_a_working_setup(env, monkeypatch, capsys):
    _proj, ddir, _configure, _refresh = env
    monkeypatch.setattr(doctor, "job_loaded", lambda: True)
    hist = pricing.load_history(ddir)
    hist["last_successful_check"] = datetime.now(timezone.utc).isoformat()
    pricing.save_history(ddir, hist)
    from claude_api_cost import windows
    background.connect_statusline(
        windows.statusline_command(Path("C:/scoop/apps/python/current/python.exe"), Path("C:/scoop/apps/claude-api-cost/current/run.py"))
        if sys.platform == "win32" else Path("/opt/x/bin/claude-api-cost"))
    limits.record(ddir, {"five_hour": {"used_percentage": 5, "resets_at": time.time() + 60}})
    before = {p.name: p.stat().st_mtime_ns for p in ddir.iterdir()}
    assert cli.main(["--data-dir", str(ddir), "doctor"]) == 0
    out = capsys.readouterr().out
    assert "Everything is working." in out and "BAD" not in out
    assert {p.name: p.stat().st_mtime_ns for p in ddir.iterdir()} == before  # it only looks


def test_doctor_names_what_is_wrong_and_creates_nothing(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(doctor, "job_loaded", lambda: False)
    ddir = tmp_path / "none"
    assert cli.main(["--data-dir", str(ddir), "doctor"]) == 1
    out = capsys.readouterr().out
    assert "claude-api-cost init" in out and "not loaded" in out and "claude-api-cost start" in out
    assert not ddir.exists()
    ddir.mkdir()
    (ddir / "config.json").write_text('{"cycle_start_day": 99}')
    (ddir / "last_error.txt").write_text("2026-11-27 UTC\nTraceback\nValueError: \x1b[31mbroken\n")
    assert cli.main(["--data-dir", str(ddir), "doctor"]) == 1
    out = capsys.readouterr().out
    assert "cycle_start_day" in out and "ValueError: [31mbroken" in out and "\x1b" not in out
