"""Regression tests for the core pipeline: scanning, projection, config, pricing, limits, database, CLI errors."""

import json
import os
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from claude_api_cost import claude_code, cli, config, cycles, dashboard, db, limits, pricing, report
from test_claude_api_cost import _fake_claude_home, _line, book, rec

UTC = ZoneInfo("UTC")
GOOD = {"input_tokens": 1, "output_tokens": 10}


# ------------------------------------------------------------------ 1. one bad line never aborts the scan

def _entry(**over):
    d = {"type": "assistant", "requestId": "r", "timestamp": "2026-11-10T10:00:00.000Z", "sessionId": "s",
         "message": {"id": "m", "model": "claude-opus-5-5", "usage": dict(GOOD), "content": "secret text"}}
    for k, v in over.items():
        if k.startswith("u_"):
            d["message"]["usage"][k[2:]] = v
        else:
            d[k] = v
    return d


BAD_ENTRIES = {
    "message is a string": _entry(message="a message", usage="x"),
    "message is a list": _entry(message=["usage"]),
    "usage is a string": _entry(message={"id": "m", "model": "claude-opus-5-5", "usage": "lots"}),
    "usage is a list": _entry(message={"id": "m", "model": "claude-opus-5-5", "usage": [1]}),
    "timestamp is words": _entry(timestamp="yesterday"),
    "timestamp is a number": _entry(timestamp=12345),
    "timestamp is an object": _entry(timestamp={"a": 1}),
    "output is text": _entry(u_output_tokens="abc"),
    "output is a list": _entry(u_output_tokens=[1]),
    "output is negative": _entry(u_output_tokens=-5),
    "output is huge": _entry(u_output_tokens=10**30),
    "output is a fraction": _entry(u_output_tokens=1.5),
    "output is a bool": _entry(u_output_tokens=True),
    "iterations is text": _entry(u_iterations="x"),
    "iterations holds numbers": _entry(u_iterations=[1, 2]),
    "iteration count is text": _entry(u_iterations=[{"output_tokens": "z"}]),
    "cache_creation is text": _entry(u_cache_creation="x"),
    "server_tool_use is a list": _entry(u_server_tool_use=[1]),
    "model is a number": _entry(message={"id": "m", "model": 5, "usage": dict(GOOD)}),
}


@pytest.mark.parametrize("name", sorted(BAD_ENTRIES))
def test_scan_skips_a_malformed_line_and_keeps_going(tmp_path, name):
    proj = tmp_path / "p"
    proj.mkdir()
    good = _line("g1", "gr", GOOD)
    (proj / "s.jsonl").write_text(json.dumps(BAD_ENTRIES[name]) + "\n" + good + "\n")
    recs, stats = claude_code.scan_dir(tmp_path, "a")
    assert [r["id"] for r in recs] == ["cc:g1|gr#0"]
    assert stats["bad_lines"] == 1


def test_scan_survives_nan_and_non_object_lines(tmp_path):
    proj = tmp_path / "p"
    proj.mkdir()
    nan = json.dumps(_entry()).replace('"output_tokens": 10', '"output_tokens": NaN')
    (proj / "s.jsonl").write_text("\n".join([nan, '["usage"]', '"usage"', '{"usage": 1}', _line("g", "r", GOOD)]) + "\n")
    recs, stats = claude_code.scan_dir(tmp_path, "a")
    assert len(recs) == 1 and stats["bad_lines"] == 1  # only the NaN line claims to be billable; the rest are not records


def test_scan_keeps_token_counts_only(tmp_path):
    proj = tmp_path / "p"
    proj.mkdir()
    (proj / "s.jsonl").write_text(json.dumps(_entry()) + "\n")
    recs, _ = claude_code.scan_dir(tmp_path, "a")
    assert "secret text" not in json.dumps(recs)
    assert set(recs[0]) <= set(db.COLUMNS)


def test_scan_still_prefers_the_complete_line(tmp_path):
    proj = tmp_path / "p"
    proj.mkdir()
    part = _line("m", "r", {"input_tokens": 1, "output_tokens": 2})
    final = _line("m", "r", {"input_tokens": 1, "output_tokens": 50, "iterations": [{"output_tokens": 50}]})
    (proj / "s.jsonl").write_text(final + "\n" + part + "\n")
    (rec_,), _ = claude_code.scan_dir(tmp_path, "a")
    assert rec_["output_tokens"] == 50


# ------------------------------------------------------------------ 7. rescan trigger

def test_signature_notices_a_restored_file_with_an_old_timestamp(tmp_path):
    (tmp_path / "a.jsonl").write_text("x\n")
    before = claude_code.transcript_signature(tmp_path)
    older = tmp_path / "b.jsonl"
    older.write_text("yy\n")
    os.utime(older, (1_000_000_000, 1_000_000_000))
    after = claude_code.transcript_signature(tmp_path)
    assert after[2] == before[2]            # the newest modification time did not move...
    assert after != before                  # ...but the file count and size did


def test_refresh_rescans_when_an_older_transcript_appears(tmp_path, monkeypatch):
    proj = _fake_claude_home(tmp_path)
    ddir = tmp_path / "data"
    ddir.mkdir()
    (ddir / "config.json").write_text(json.dumps({"claude_code_sources": [{"path": str(proj.parent)}]}))
    monkeypatch.setattr(pricing, "update_prices", lambda d: ([], []))
    monkeypatch.setattr(cli, "utcnow", lambda: datetime(2026, 11, 27, tzinfo=timezone.utc))
    assert cli.main(["--data-dir", str(ddir), "refresh"]) == 0
    restored = proj / "restored.jsonl"
    restored.write_text(_line("m9", "r9", {"input_tokens": 0, "output_tokens": 5}, ts="2026-11-11T10:00:00.000Z") + "\n")
    stamp = datetime(2026, 10, 15, tzinfo=timezone.utc).timestamp()  # older than the transcript already read
    os.utime(restored, (stamp, stamp))
    assert cli.main(["--data-dir", str(ddir), "refresh"]) == 0
    con = db.connect(ddir / "usage.sqlite")
    assert con.execute("SELECT COUNT(*) FROM usage").fetchone()[0] == 2
    con.close()


# ------------------------------------------------------------------ 2. projection

def _early_cycle(cost_tokens=300_000, minutes=10):
    now = datetime(2026, 11, 1, 0, minutes, tzinfo=timezone.utc)  # 10 minutes into a 30-day cycle
    wins = cycles.recent(now, 1, UTC, 2)
    rows = [rec(ts="2026-11-01T00:05:00.000Z", output_tokens=cost_tokens)]  # $6 at Opus 5.5
    return now, wins, rows


def test_no_projection_early_in_the_cycle():
    now, wins, rows = _early_cycle()
    b = book()
    data = report.build(rows, b, 1, UTC)
    s = dashboard.current_summary(wins, data, {"subscription": {"plan": "Claude Pro", "usd_per_month": 20}}, now)
    assert s["cost"] == 6.0 and s["projected"] is None and s["projected_high"] is None and s["ratio"] is None
    assert s["ratio_so_far"] == 0.3
    cfg = {"subscription": {"plan": "Claude Pro", "usd_per_month": 20}, "enterprise": {"seats": 20}}
    page = dashboard.render(wins, data, report.build(rows, b, 1, UTC, by="project"), b, cfg, now, UTC, [], 60)
    assert "26,784" not in page and "projection starts around day" in page and "0.3×" in page
    text = report.render_text(data, b, cfg, now=now)
    assert "Projected full cycle: not shown yet" in text and "0.3×" in text and "linear" not in text


def test_projection_starts_after_a_tenth_of_the_cycle():
    month = 30 * 86400
    assert cycles.projection_factor(month * 0.09, month) is None
    assert cycles.projection_factor(month / 2, month) == 2.0
    assert cycles.projection_factor(month * 2, month) == 1.0  # never more than the whole cycle


def _status_file(tmp_path, name):
    (tmp_path / "status").mkdir(exist_ok=True)
    return tmp_path / "status" / name


def test_ratio_precision_and_symbol():
    assert [cycles.fmt_times(x) for x in (0.04, 0.2, 2.0, 12.34, 1339.4)] == ["0.04×", "0.2×", "2.0×", "12×", "1,339×"]


def test_status_line_ratio_is_the_cost_so_far(tmp_path):
    _status_file(tmp_path, "summary.json").write_text(json.dumps(
        {"cost": 6.0, "plan": "Claude Pro", "plan_usd": 20, "ratio": None, "ratio_so_far": 0.3, "projected": None}))
    assert limits.status_text({}, tmp_path, colour=False) == "$6 this cycle at API prices (0.3× Claude Pro)"
    # A summary written by an older version has no ratio_so_far: work it out from cost and price.
    _status_file(tmp_path, "summary.json").write_text(json.dumps({"cost": 6.0, "plan": "Pro", "plan_usd": 20, "ratio": 1339}))
    assert "(0.3× Pro)" in limits.status_text({}, tmp_path, colour=False)


# ------------------------------------------------------------------ 3. config validation

def _config_error(tmp_path, content):
    (tmp_path / "config.json").write_text(content if isinstance(content, str) else json.dumps(content))
    with pytest.raises(config.ConfigError) as exc:
        config.load_config(tmp_path)
    return str(exc.value)


@pytest.mark.parametrize("cfg, key", [
    ({"subscription": {"usd_per_month": "abc"}}, "subscription.usd_per_month"),
    ({"subscription": {"usd_per_month": -5}}, "subscription.usd_per_month"),
    ({"subscription": {"usd_per_month": [20]}}, "subscription.usd_per_month"),
    ({"cycle_start_day": None}, "cycle_start_day"),
    ({"cycle_start_day": 32}, "cycle_start_day"),
    ({"cycle_start_day": 1.5}, "cycle_start_day"),
    ({"enterprise": {"seats": "many"}}, "enterprise.seats"),
    ({"enterprise": {"usage_multiplier": -1}}, "enterprise.usage_multiplier"),
    ({"refresh_seconds": 0}, "refresh_seconds"),
    ({"refresh_seconds": -30}, "refresh_seconds"),
    ({"keep_cycles": 0}, "keep_cycles"),
    ({"keep_cycles": True}, "keep_cycles"),
    ({"timezone": 5}, "timezone"),
    ({"claude_code_sources": "~/x"}, "claude_code_sources"),
    ({"claude_code_sources": [{"account": "w"}]}, "claude_code_sources"),
    ({"enterprise": None}, "enterprise"),
    ({"subscription": "Pro"}, "subscription"),
])
def test_bad_config_names_the_file_and_the_key(tmp_path, cfg, key):
    msg = _config_error(tmp_path, cfg)
    assert str(tmp_path / "config.json") in msg and f'"{key}"' in msg


def test_malformed_config_json_names_file_and_line(tmp_path):
    msg = _config_error(tmp_path, '{\n  "keep_cycles": 2,\n  oops\n}\n')
    assert str(tmp_path / "config.json") in msg and "line 3" in msg
    assert "must hold a JSON object" in _config_error(tmp_path, "[1, 2]")


def test_valid_and_coerced_config_loads(tmp_path):
    (tmp_path / "config.json").write_text(json.dumps({
        "subscription": {"plan": "Claude Pro", "usd_per_month": "20"}, "cycle_start_day": "15",
        "enterprise": {"seats": 5.0, "usage_multiplier": 1.5}, "refresh_seconds": 30, "extra_key": {"x": 1}}))
    cfg = config.load_config(tmp_path)
    assert cfg["subscription"]["usd_per_month"] == 20 and cfg["cycle_start_day"] == 15
    assert cfg["enterprise"]["seats"] == 5 and isinstance(cfg["enterprise"]["seats"], int)
    assert cfg["extra_key"] == {"x": 1}
    assert config.load_config(tmp_path / "missing")["subscription"]["usd_per_month"] is None  # defaults still load


def test_bad_config_is_a_clean_cli_error(tmp_path, capsys):
    (tmp_path / "config.json").write_text(json.dumps({"subscription": {"usd_per_month": "20 dollars"}}))
    assert cli.main(["--data-dir", str(tmp_path), "report"]) == 2
    err = capsys.readouterr().err
    assert err.startswith("Error: ") and "Traceback" not in err and "usd_per_month" in err


# ------------------------------------------------------------------ 4. unknown model ids

def test_new_versions_and_variants_are_priced_and_flagged():
    b = book()
    fable, opus = b.rates("claude-fable-5-3", "2026-11-10T00:00:00Z", 0), b.rates("claude-opus-5-5", "2026-11-10T00:00:00Z", 0)
    assert fable.priced_as == "claude-fable-5-2" and fable.input == b.rates("claude-fable-5-2", "2026-11-10T00:00:00Z", 0).input
    assert b.rates("claude-opus-4-9", "2026-11-10T00:00:00Z", 0).priced_as == "claude-opus-4-8"
    fast = b.rates("claude-opus-5-5-fast", "2026-11-10T00:00:00Z", 0)      # a known suffix: the base model, exactly
    assert fast.priced_as is None and fast.input == opus.input
    assert b.rates("claude-opus-5-5-latest", "2026-11-10T00:00:00Z", 0).priced_as is None
    assert b.rates("claude-zebra-5", "2026-11-10T00:00:00Z", 0) is None    # no such family: still unpriced
    assert b.rates("gpt-5", "2026-11-10T00:00:00Z", 0) is None


def test_exact_and_normalised_ids_are_never_estimates():
    b = book()
    for m in ("claude-opus-5-5", "CLAUDE-OPUS-5-5", "claude-opus-5-5-20260101", "claude-opus-5-5[1m]",
              "anthropic.claude-opus-5-5-v1:0", "claude-opus-5-5@20260101", "claude-sonnet-4-5-20250929"):
        assert b.rates(m, "2026-11-10T00:00:00Z", 0).priced_as is None


def test_estimated_prices_are_reported_everywhere():
    b = book()
    rows = [rec(id="1", model="claude-fable-5-3", output_tokens=1_000_000),
            rec(id="2", model="claude-zebra-5", output_tokens=1_000_000),
            rec(id="3", output_tokens=1_000_000)]
    (c,) = report.build(rows, b, 1, UTC)
    assert (c["price_estimated"], c["unpriced"]) == (1, 1) and c["estimated_cost"] == pytest.approx(40.0)
    assert c["cost_low"] == pytest.approx(40.0 + 20.0)   # the estimated one counts, the unpriced one does not
    assert any("priced as claude-fable-5-2" in w for w in c["warnings"])
    now = datetime(2026, 11, 20, tzinfo=timezone.utc)
    text = report.render_text([c], b, {}, now=now)
    assert "an estimate" in text and "no price at all" in text and "related model's price" in text
    wins = cycles.recent(now, 1, UTC, 1)
    s = dashboard.current_summary(wins, [c], {}, now)
    assert (s["estimated_requests"], s["unpriced_requests"], s["estimated_cost"]) == (1, 1, 40.0)
    page = dashboard.render(wins, [c], report.build(rows, b, 1, UTC, by="project"), b, {}, now, UTC, [], 60)
    assert "an estimate" in page and "1 estimated" in page and "1 unpriced" in page
    assert "estimated_requests" in csv_header(report.render_csv([c])) or "price_estimated_requests" in csv_header(
        report.render_csv([c]))


def csv_header(text):
    return text.splitlines()[0]


def test_us_surcharge_only_for_models_that_support_it():
    b = book()
    new = pricing.cost_usd(rec(model="claude-opus-4-6", inference_geo="us", input_tokens=1_000_000), b)[0]
    old = pricing.cost_usd(rec(model="claude-haiku-4-5", inference_geo="us", input_tokens=1_000_000), b)[0]
    assert new == pytest.approx(5.5) and old == pytest.approx(1.0)  # 4.6 and later: x1.1; earlier: standard price
    assert pricing.cost_usd(rec(model="claude-opus-5-5", inference_geo="us", input_tokens=1_000_000), b)[0] == \
        pytest.approx(4.4)


# ------------------------------------------------------------------ 5. limits

def _w(used, resets):
    return {"used_percentage": used, "resets_at": resets}


def test_millisecond_and_absurd_reset_times():
    now = 1_800_000_000
    ms = limits.merge(None, {"five_hour": _w(10, (now + 3600) * 1000)}, now)
    assert ms["five_hour"]["resets_at"] == now + 3600                       # milliseconds become seconds
    assert limits.merge(None, {"five_hour": _w(10, 1e20)}, now) is None     # not a date at all
    assert limits.merge(None, {"five_hour": _w(10, float("nan"))}, now) is None
    assert limits.merge(None, {"five_hour": _w(float("inf"), now + 5)}, now) is None


def test_a_bad_stored_reset_time_does_not_block_later_reports():
    now = 1_800_000_000
    stored = {"five_hour": _w(50, 3_000_000_000_000 // 1000 * 1000), "seven_day": _w(5, 2_000_000_000_000_0),
              "updated_at": 1}
    # The first is milliseconds (years ahead as seconds would be absurd for a 5-hour window); the second is garbage.
    fixed = limits.merge(stored, {"five_hour": _w(3, now + 7200), "seven_day": _w(9, now + 86400)}, now)
    assert fixed["five_hour"] == _w(3, now + 7200) and fixed["seven_day"] == _w(9, now + 86400)


def test_status_line_survives_unformattable_reset_and_nan_context(tmp_path):
    _status_file(tmp_path, "limits.json").write_text(json.dumps({"five_hour": _w(10, 1e20), "seven_day": _w(20, 3e10)}))
    out = limits.status_text({"context_window": {"used_percentage": float("nan")}}, tmp_path, now=1.0, colour=False)
    assert "ctx" not in out and "5h" not in out and "7d 20%" in out
    inf = limits.status_text({"context_window": {"used_percentage": float("inf")}}, tmp_path, now=1.0, colour=False)
    assert "ctx" not in inf


# ------------------------------------------------------------------ 6. database

def test_connection_settings_allow_concurrent_use(tmp_path):
    con = db.connect(tmp_path / "u.sqlite")
    assert con.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert con.execute("PRAGMA busy_timeout").fetchone()[0] == db.BUSY_SECONDS * 1000
    assert con.execute("PRAGMA auto_vacuum").fetchone()[0] == 2
    assert con.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION
    con.close()


def test_a_reader_is_not_blocked_by_a_writer(tmp_path):
    writer = db.connect(tmp_path / "u.sqlite")
    reader = db.connect(tmp_path / "u.sqlite")
    writer.execute("BEGIN IMMEDIATE")
    writer.execute("INSERT INTO usage (id, source, account, ts, model) VALUES ('a', 'x', 'a', 't', 'm')")
    reader.execute("PRAGMA busy_timeout=100")
    assert reader.execute("SELECT COUNT(*) FROM usage").fetchone()[0] == 0   # sees the committed state, no lock error
    writer.commit()
    assert reader.execute("SELECT COUNT(*) FROM usage").fetchone()[0] == 1
    writer.close()
    reader.close()


def test_prune_gives_pages_back_without_a_full_vacuum(tmp_path):
    con = db.connect(tmp_path / "u.sqlite")
    db.upsert_usage(con, [rec(id=str(i), project="p" * 200) for i in range(3000)])
    assert db.prune(con, "2027-01-01T00:00:00Z") == 3000
    assert con.execute("PRAGMA freelist_count").fetchone()[0] == 0
    con.close()


def test_an_old_database_is_converted_once_and_is_not_left_locked(tmp_path):
    raw = sqlite3.connect(tmp_path / "u.sqlite")        # as an earlier version created it
    raw.executescript(db.SCHEMA)
    raw.close()
    con = db.connect(tmp_path / "u.sqlite")
    assert con.execute("PRAGMA auto_vacuum").fetchone()[0] == 0
    db.upsert_usage(con, [rec(id="1")])
    assert db.prune(con, "2027-01-01T00:00:00Z") == 1
    assert con.execute("PRAGMA auto_vacuum").fetchone()[0] == 2
    con.close()


def test_a_failed_vacuum_never_fails_the_refresh():
    class Busy:
        def execute(self, *a):
            raise sqlite3.OperationalError("database is locked")

    db._reclaim(Busy())  # does not raise


def test_only_one_refresh_runs_at_a_time(tmp_path):
    with db.refresh_lock(tmp_path) as first:
        with db.refresh_lock(tmp_path) as second:
            assert (first, second) == (True, False)
    with db.refresh_lock(tmp_path) as again:
        assert again is True                         # released when the first finished


def test_refresh_does_nothing_while_another_one_runs(tmp_path, monkeypatch):
    proj = _fake_claude_home(tmp_path)
    ddir = tmp_path / "data"
    ddir.mkdir()
    (ddir / "config.json").write_text(json.dumps({"claude_code_sources": [{"path": str(proj.parent)}]}))
    monkeypatch.setattr(pricing, "update_prices", lambda d: ([], []))
    with db.refresh_lock(ddir):
        assert cli.main(["--data-dir", str(ddir), "refresh"]) == 0
    assert not (ddir / "report.html").exists()


# ------------------------------------------------------------------ 8-9. command line

def test_operational_failures_are_one_clean_line(tmp_path, capsys):
    not_a_folder = tmp_path / "file"
    not_a_folder.write_text("x")
    assert cli.main(["--data-dir", str(not_a_folder), "report"]) == 1
    err = capsys.readouterr().err
    assert err.startswith("Error: ") and err.count("\n") == 1 and "Traceback" not in err


def test_locked_database_message(tmp_path, monkeypatch, capsys):
    def locked(args):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(cli, "cmd_prices", locked)
    assert cli.main(["--data-dir", str(tmp_path), "prices"]) == 1
    assert "database is busy" in capsys.readouterr().err


def test_scheduled_refresh_still_records_the_traceback(tmp_path, monkeypatch, capsys):
    def broken(args):
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(cli, "_refresh", broken)
    assert cli.main(["--data-dir", str(tmp_path), "refresh"]) == 1
    assert "Traceback" in (tmp_path / "last_error.txt").read_text()
    assert "Traceback" not in capsys.readouterr().err


@pytest.mark.parametrize("n", ["0", "-2", "x"])
def test_report_cycles_must_be_positive(tmp_path, n, capsys):
    with pytest.raises(SystemExit) as exc:
        cli.main(["--data-dir", str(tmp_path), "report", "--cycles", n])
    assert exc.value.code == 2 and "whole number of 1 or more" in capsys.readouterr().err


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permissions")
def test_data_dir_permissions_only_change_for_our_own_folder(tmp_path, capsys):
    foreign = tmp_path / "Documents"
    foreign.mkdir()
    (foreign / "notes.txt").write_text("mine")
    foreign.chmod(0o755)
    cli.main(["--data-dir", str(foreign), "prices"])
    assert foreign.stat().st_mode & 0o777 == 0o755                      # someone else's folder is left alone
    ours = tmp_path / "ours"
    ours.mkdir()
    ours.chmod(0o755)
    cli.main(["--data-dir", str(ours), "prices"])
    assert ours.stat().st_mode & 0o777 == 0o700                         # a folder holding only our files is private
    cli.main(["--data-dir", str(tmp_path / "new"), "prices"])
    assert (tmp_path / "new").stat().st_mode & 0o777 == 0o700           # a folder we create is private


# ------------------------------------------------------------------ security review follow-ups

@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permissions")
def test_a_data_dir_other_users_can_write_to_is_refused(tmp_path, capsys):
    shared = tmp_path / "shared"
    shared.mkdir()
    (shared / "notes.txt").write_text("someone else's")
    shared.chmod(0o777)
    assert cli.main(["--data-dir", str(shared), "prices"]) != 0
    assert "other users" in capsys.readouterr().err
    assert not (shared / "usage.sqlite").exists()                     # nothing written there
    shared.chmod(0o755)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permissions")
def test_the_default_data_dir_is_always_private(tmp_path, monkeypatch):
    home = tmp_path / "default"
    home.mkdir()
    (home / "something-else.txt").write_text("x")                     # not only our files
    home.chmod(0o755)
    monkeypatch.setattr(config, "data_dir", lambda: home)
    cli.main(["prices"])
    assert home.stat().st_mode & 0o777 == 0o700


@pytest.mark.skipif(sys.platform == "win32", reason="symbolic links")
def test_write_atomic_never_follows_a_planted_link(tmp_path):
    target = tmp_path / "elsewhere.txt"
    target.write_text("untouched")
    (tmp_path / f".report.html.{os.getpid()}.tmp").symlink_to(target)  # planted where the temp file goes
    dashboard.write_atomic(tmp_path / "report.html", "<p>new</p>")
    assert target.read_text() == "untouched"
    assert (tmp_path / "report.html").read_text() == "<p>new</p>"
    assert not (tmp_path / "report.html").is_symlink()


def test_status_line_strips_control_characters_from_the_plan_name(tmp_path):
    _status_file(tmp_path, "summary.json").write_text(json.dumps(
        {"cost": 6.0, "plan": "Pro\x1b]0;owned\x07\x1b[2J", "plan_usd": 20, "ratio_so_far": 0.3}))
    line = limits.status_text({}, tmp_path, colour=False)
    assert "\x1b" not in line and "\x07" not in line and "(0.3× Pro]0;owned[2J)" in line


def test_config_text_settings_refuse_control_characters(tmp_path):
    cfg = config.DEFAULT_CONFIG | {"subscription": {"plan": "Pro\x1b[2J", "usd_per_month": 20}}
    assert "control characters" in _config_error(tmp_path, cfg)
