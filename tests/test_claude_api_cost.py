import json
import os
import sqlite3
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from claude_api_cost import chat_export, claude_code, cycles, db, pricing, report

SEED = json.loads((Path(pricing.__file__).parent / "price_seed.json").read_text())


@pytest.fixture(autouse=True)
def _isolate_from_this_computer(tmp_path_factory, monkeypatch):
    """No test may touch the real home folder, launchd, Homebrew or Claude Code settings."""
    from claude_api_cost import background, uninstall
    home = tmp_path_factory.mktemp("home")
    monkeypatch.setattr(Path, "home", staticmethod(lambda: home))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home / ".claude"))
    monkeypatch.delenv("CLAUDE_API_COST_HOME", raising=False)
    monkeypatch.setattr(background, "_launchctl", lambda *a: type("R", (), {"returncode": int(a[0] == "print"),
                                                                            "stdout": "", "stderr": ""})())

    def no_real_brew(*args):
        raise AssertionError(f"a test tried to run the real `brew {' '.join(args)}`")

    monkeypatch.setattr(uninstall, "_brew", no_real_brew)

    from claude_api_cost import windows

    def no_real_system(exe, *args):
        raise AssertionError(f"a test tried to run the real `{exe} {' '.join(args)}`")

    monkeypatch.setattr(windows, "_run", no_real_system)
    monkeypatch.setattr(windows, "_registry", lambda: FakeRegistry())
    monkeypatch.setattr(windows, "_start_tray", lambda exe, ddir: (_ for _ in ()).throw(
        AssertionError("a test tried to start the real tray")))
    monkeypatch.setenv("LOCALAPPDATA", str(home / "AppData" / "Local"))

    from claude_api_cost import linux

    def no_real_systemctl(*args):
        raise AssertionError(f"a test tried to run the real `systemctl --user {' '.join(args)}`")

    monkeypatch.setattr(linux, "_systemctl", no_real_systemctl)
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)

    from claude_api_cost import updates

    def no_real_update(*a, **kw):
        raise AssertionError("a test tried to check for or install a real update")

    monkeypatch.setattr(updates, "latest_version", lambda: (_ for _ in ()).throw(updates.CheckFailed("not in tests")))
    monkeypatch.setattr(updates, "_run", no_real_update)
    monkeypatch.setattr(updates.urllib.request, "urlopen", no_real_update)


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


def book():
    return pricing.PriceBook(json.loads(json.dumps(SEED)))


def rec(**kw):
    base = dict(id="x", source="claude_code", account="a", ts="2026-11-10T12:00:00.000Z",
                model="claude-opus-5-5", input_tokens=0, cache_write_5m=0, cache_write_1h=0,
                cache_read=0, output_tokens=0, web_search_requests=0, speed="standard",
                inference_geo="global", estimated=0, project=None, session=None)
    base.update(kw)
    return base


# ------------------------------------------------------------------ Claude Code parsing

def _line(msg_id, req, usage, model="claude-opus-5-5", ts="2026-11-10T10:00:00.000Z", block="text"):
    return json.dumps({"type": "assistant", "requestId": req, "timestamp": ts, "sessionId": "s1",
                       "uuid": f"{msg_id}-{block}",
                       "message": {"id": msg_id, "model": model, "usage": usage,
                                   "content": [{"type": block}]}})


def test_scan_dedupes_blocks_and_subagents(tmp_path):
    u = {"input_tokens": 10, "cache_creation_input_tokens": 100, "cache_read_input_tokens": 1000,
         "output_tokens": 50, "cache_creation": {"ephemeral_5m_input_tokens": 0, "ephemeral_1h_input_tokens": 100}}
    proj = tmp_path / "proj"
    (proj / "s1" / "subagents").mkdir(parents=True)
    (proj / "s1.jsonl").write_text("\n".join([
        _line("m1", "r1", u, block="thinking"), _line("m1", "r1", u, block="tool_use"),
        '{"type":"user"}', '{"type":"assistant","usage":{"inp', _line("m0", "r0", {"input_tokens": 0, "output_tokens": 0}, model="<synthetic>"),
    ]) + "\n")
    (proj / "s1" / "subagents" / "a.jsonl").write_text(_line("m2", "r2", u, model="claude-haiku-5-5") + "\n")
    recs, stats = claude_code.scan_dir(tmp_path, "work")
    assert len(recs) == 2
    m1 = next(r for r in recs if r["model"] == "claude-opus-5-5")
    assert (m1["cache_write_1h"], m1["cache_write_5m"], m1["cache_read"], m1["output_tokens"]) == (100, 0, 1000, 50)
    assert m1["project"] == "proj" and m1["account"] == "work"
    assert stats["bad_lines"] == 1


def test_scan_counts_each_iteration(tmp_path):
    u = {"input_tokens": 5, "output_tokens": 7, "server_tool_use": {"web_search_requests": 2},
         "iterations": [{"type": "compaction", "input_tokens": 900, "output_tokens": 100},
                        {"type": "message", "input_tokens": 5, "output_tokens": 7}]}
    (tmp_path / "p").mkdir()
    (tmp_path / "p" / "s.jsonl").write_text(_line("m", "r", u) + "\n")
    recs, _ = claude_code.scan_dir(tmp_path, "a")
    assert sorted(r["input_tokens"] for r in recs) == [5, 900]
    assert sum(r["web_search_requests"] for r in recs) == 2


def test_missing_cache_breakdown_counts_as_5m(tmp_path):
    u = {"input_tokens": 1, "output_tokens": 1, "cache_creation_input_tokens": 40}
    (tmp_path / "p").mkdir()
    (tmp_path / "p" / "s.jsonl").write_text(_line("m", "r", u) + "\n")
    (r,), _ = claude_code.scan_dir(tmp_path, "a")
    assert r["cache_write_5m"] == 40 and r["cache_write_1h"] == 0


def test_rescan_is_idempotent(tmp_path):
    con = db.connect(tmp_path / "u.sqlite")
    r = rec()
    assert db.upsert_usage(con, [r]) == 1
    assert db.upsert_usage(con, [r]) == 0


def test_merge_db(tmp_path):
    a, b = db.connect(tmp_path / "a.sqlite"), db.connect(tmp_path / "b.sqlite")
    db.upsert_usage(a, [rec(id="1")])
    db.upsert_usage(b, [rec(id="1"), rec(id="2")])
    b.close()
    assert db.merge_db(a, tmp_path / "b.sqlite") == 1


# ------------------------------------------------------------------ pricing

MINI_PAGE = """
## Model pricing

| Model | Base input tokens | 5m cache writes | 1h cache writes | Cache hits and refreshes | Output tokens |
| :---- | :---- | :---- | :---- | :---- | :---- |
| Claude Opus 5.5 | $4 / MTok | $5 / MTok | $8 / MTok | $0.20 / MTok<sup>2</sup> | $20 / MTok |
| Claude Opus 4.1 ([retired](https://x)) | $15 / MTok | $18.75 / MTok | $30 / MTok | $1.50 / MTok | $75 / MTok |
| Claude Sonnet 5.5 | $2 / MTok | $2.50 / MTok | $4 / MTok | $0.10 / MTok<sup>2</sup> | $10 / MTok |
| Claude Haiku 5.5 (for prompts up to 100,000 tokens) | $0.10 / MTok | $0.125 / MTok | $0.20 / MTok | $0.01 / MTok | $0.50 / MTok |
| Claude Haiku 5.5 (for prompts over 100,000 tokens) | $0.50 / MTok | $0.625 / MTok | $1 / MTok | $0.05 / MTok | $2.50 / MTok |

specifying US-only inference through the `inference_geo` parameter incurs a 1.1x multiplier on all

### Fast mode pricing

| Model | Input | Output |
| ----- | ----- | ----- |
| Claude Opus 5.5 | $8 USD / MTok | $40 USD / MTok |
| Claude Opus 5 / Claude Opus 4.8 | $10 USD / MTok | $50 USD / MTok |

On the Claude API, web search costs **$10 USD per 1,000 searches**, plus
"""


def test_parse_api_pricing():
    snap = pricing.parse_api_pricing(MINI_PAGE)
    by = {(m["model"], m["tier_min_prompt_tokens"]): m for m in snap["models"]}
    assert by[("claude-opus-5-5", 0)]["cache_read"] == 0.2
    assert by[("claude-opus-5-5", 0)]["fast_input"] == 8
    assert by[("claude-opus-4-1", 0)]["output"] == 75
    assert by[("claude-haiku-5-5", 100001)]["input"] == 0.5
    assert snap["other"] == {"web_search_per_search": 0.01, "us_inference_multiplier": 1.1}


def test_parse_rejects_unrecognised_page():
    with pytest.raises(ValueError):
        pricing.parse_api_pricing("<html>maintenance</html>")


def test_parse_plan_pricing():
    page = "<div>Enterprise</div><p>Seat price + usage at API rates</p><p>US$20/seat/month, billed annually, 20 seat minimum.</p>"
    assert pricing.parse_plan_pricing(page) == {"enterprise_seat_usd_per_month": 20.0, "enterprise_min_seats": 20.0}


def test_seed_matches_official_page_values():
    b = book()
    r = b.rates("claude-opus-5-5", "2026-11-27T00:00:00Z", 1000)
    assert (r.input, r.cache_write_5m, r.cache_write_1h, r.cache_read, r.output) == (4, 5, 8, 0.2, 20)
    assert b.other("enterprise_seat_usd_per_month", "2026-11-27T00:00:00Z") == 20


def test_mid_cycle_price_change_uses_price_in_effect():
    hist = json.loads(json.dumps(SEED))
    snap = {"models": [dict(next(e for e in hist["model_prices"] if e["model"] == "claude-opus-5-5"), input=6.0)]}
    changes = pricing.merge_snapshot(hist, snap, "test", datetime(2026, 11, 15, tzinfo=timezone.utc))
    assert any("PRICE CHANGE" in c for c in changes)
    assert pricing.merge_snapshot(hist, snap, "test") == []  # unchanged second time
    b = pricing.PriceBook(hist)
    before = pricing.cost_usd(rec(ts="2026-11-14T23:59:00Z", input_tokens=1_000_000), b)[0]
    after = pricing.cost_usd(rec(ts="2026-11-15T00:01:00Z", input_tokens=1_000_000), b)[0]
    assert (before, after) == (4.0, 6.0)
    start, end = datetime(2026, 11, 1, tzinfo=timezone.utc), datetime(2026, 12, 1, tzinfo=timezone.utc)
    assert len(b.changes_between(start, end)) == 1


def test_cost_components():
    b = book()
    c, _ = pricing.cost_usd(rec(input_tokens=1_000_000, cache_write_5m=1_000_000, cache_write_1h=1_000_000,
                                cache_read=1_000_000, output_tokens=1_000_000, web_search_requests=3), b)
    assert c == pytest.approx(4 + 5 + 8 + 0.2 + 20 + 0.03)


def test_fast_mode_and_us_geo():
    b = book()
    fast, _ = pricing.cost_usd(rec(speed="fast", input_tokens=1_000_000, cache_read=1_000_000,
                                   output_tokens=1_000_000), b)
    assert fast == pytest.approx(8 + 0.05 * 8 + 40)
    us, _ = pricing.cost_usd(rec(inference_geo="us", input_tokens=1_000_000), b)
    assert us == pytest.approx(4.4)


def test_haiku_long_prompt_tier():
    b = book()
    small, _ = pricing.cost_usd(rec(model="claude-haiku-5-5", input_tokens=100_000), b)
    big, _ = pricing.cost_usd(rec(model="claude-haiku-5-5", input_tokens=1, cache_read=100_000), b)
    assert small == pytest.approx(0.01)
    assert big == pytest.approx((1 * 0.5 + 100_000 * 0.05) / 1e6)


def test_model_normalisation_and_unknown():
    b = book()
    assert b.rates("claude-sonnet-4-5-20250929", "2026-01-01Z", 0).input == 3
    assert b.rates("claude-opus-4-6[1m]", "2026-01-01Z", 0).input == 5
    assert pricing.cost_usd(rec(model="claude-3-5-sonnet-20241022", input_tokens=1), b) == (
        None, "no price for model claude-3-5-sonnet-20241022")


# ------------------------------------------------------------------ cycles

def test_cycle_start_day_and_short_months():
    tz = ZoneInfo("UTC")
    s, e = cycles.cycle_for(datetime(2026, 3, 10, tzinfo=timezone.utc), 15, tz)
    assert (s.date().isoformat(), e.date().isoformat()) == ("2026-02-15", "2026-03-15")
    s, e = cycles.cycle_for(datetime(2026, 2, 28, 12, tzinfo=timezone.utc), 31, tz)
    assert (s.date().isoformat(), e.date().isoformat()) == ("2026-02-28", "2026-03-31")


def test_cycle_timezone_boundary():
    # 23:30 UTC on 31 Oct is 00:30 on 1 Nov in Berlin (UTC+1 in winter).
    ts = datetime(2026, 10, 31, 23, 30, tzinfo=timezone.utc)
    s, _ = cycles.cycle_for(ts, 1, ZoneInfo("Europe/Berlin"))
    assert s.date().isoformat() == "2026-11-01"
    s, _ = cycles.cycle_for(ts, 1, ZoneInfo("UTC"))
    assert s.date().isoformat() == "2026-10-01"


# ------------------------------------------------------------------ chat export

class FakeCounter:
    def count(self, model, text):
        return len(text.split())


def test_chat_records_linear_and_branches():
    conv = {"uuid": "c1", "name": "t", "chat_messages": [
        {"uuid": "h1", "sender": "human", "created_at": "2026-11-01T10:00:00Z", "text": "one two three",
         "attachments": [{"file_name": "a.txt", "extracted_content": "four five"}], "files": [{"file_name": "img.png"}]},
        {"uuid": "a1", "sender": "assistant", "created_at": "2026-11-01T10:00:05Z",
         "content": [{"type": "thinking", "thinking": "hmm"}, {"type": "text", "text": "six seven"}]},
        {"uuid": "h2", "sender": "human", "created_at": "2026-11-01T10:01:00Z", "text": "eight"},
        {"uuid": "a2", "sender": "assistant", "created_at": "2026-11-01T10:01:05Z", "text": "nine ten eleven"},
    ]}
    recs, stats = chat_export.build_records([conv], "personal", "claude-sonnet-5-5", FakeCounter())
    r1, r2 = sorted(recs, key=lambda r: r["ts"])
    assert (r1["input_tokens"], r1["cache_read"], r1["output_tokens"]) == (5, 0, 3)
    assert (r2["input_tokens"], r2["cache_read"], r2["output_tokens"]) == (1, 8, 3)
    assert stats["missing_attachments"] == 1 and stats["model_assumed"] == 1
    assert all(r["estimated"] == 1 for r in recs)

    # Branch: a regenerated reply to h1 must not include the other branch.
    conv["chat_messages"] = [dict(m, parent_message_uuid=p) for m, p in zip(
        conv["chat_messages"], [None, "h1", "a1", "h2"])]
    conv["chat_messages"].append({"uuid": "a1b", "sender": "assistant", "created_at": "2026-11-01T10:05:00Z",
                                  "text": "x", "parent_message_uuid": "h1"})
    recs, _ = chat_export.build_records([conv], "p", "claude-sonnet-5-5", FakeCounter())
    alt = next(r for r in recs if r["id"].endswith("a1b"))
    assert (alt["input_tokens"], alt["cache_read"]) == (5, 0)


def test_chat_low_high_costs():
    b = book()
    r = rec(source="chat", estimated=1, model="claude-sonnet-5-5", input_tokens=1_000_000, cache_read=1_000_000)
    rows = report.build([r], b, 1, ZoneInfo("UTC"))
    assert rows[0]["cost_low"] == pytest.approx(2 + 0.1)
    assert rows[0]["cost_high"] == pytest.approx(4)


def test_token_counter_caches_and_subtracts_overhead(tmp_path):
    class Client:
        calls = 0

        class messages:
            @staticmethod
            def count_tokens(model, messages):
                Client.calls += 1
                return type("R", (), {"input_tokens": 7 + len(messages[0]["content"].split())})()

    con = db.connect(tmp_path / "u.sqlite")
    tc = chat_export.TokenCounter(con, client=Client())
    assert tc.count("m", "a b c") == 3
    assert tc.count("m", "a b c") == 3
    assert Client.calls == 2  # overhead probe + one count; second call cached


# ------------------------------------------------------------------ review additions

def test_partial_line_superseded_by_final_iterations(tmp_path):
    # Claude Code first writes a line with partial usage, then the final one with iterations.
    partial = {"input_tokens": 2, "output_tokens": 15, "cache_creation_input_tokens": 100}
    final = {"input_tokens": 4, "output_tokens": 30, "cache_creation_input_tokens": 100,
             "iterations": [
                 {"type": "message", "input_tokens": 2, "output_tokens": 10, "cache_creation_input_tokens": 100},
                 {"type": "advisor_message", "model": "claude-opus-5-5", "input_tokens": 900, "output_tokens": 50},
                 {"type": "message", "input_tokens": 2, "output_tokens": 20},
             ]}
    (tmp_path / "p").mkdir()
    (tmp_path / "p" / "s.jsonl").write_text(
        _line("m", "r", partial, model="claude-sonnet-5-5") + "\n"
        + _line("m", "r", final, model="claude-sonnet-5-5", block="tool_use") + "\n")
    recs, _ = claude_code.scan_dir(tmp_path, "a")
    got = sorted((r["model"], r["input_tokens"], r["output_tokens"]) for r in recs)
    # Advisor tokens are billed at the advisor's model; executor iterations add up to the top level.
    assert got == [("claude-opus-5-5", 900, 50), ("claude-sonnet-5-5", 2, 10), ("claude-sonnet-5-5", 2, 20)]


def test_project_label_from_working_directory(tmp_path):
    import os
    cwd = os.path.join(str(Path.home()), "Developer", "My_App")
    folder = claude_code._encode_path(cwd)  # how Claude Code names the folder, on any OS
    (tmp_path / folder).mkdir()
    line = json.loads(_line("m", "r", {"input_tokens": 1, "output_tokens": 1}))
    line["cwd"] = cwd
    (tmp_path / folder / "s.jsonl").write_text(json.dumps(line) + "\n")
    try:
        (tmp_path / folder / "gone.jsonl").symlink_to(tmp_path / "missing.jsonl")  # broken link is skipped
    except OSError:
        pass  # Windows without the right to make links
    (r,), stats = claude_code.scan_dir(tmp_path, "a")
    assert r["project"] == os.path.join("~", "Developer", "My_App")
    assert stats["files"] == 1


def test_report_groups_dated_model_ids_and_by_project():
    b = book()
    rows = [rec(id="1", model="claude-haiku-4-5-20251001", output_tokens=1_000_000, project="~/a"),
            rec(id="2", model="claude-haiku-4-5", output_tokens=1_000_000, project="~/b")]
    (c,) = report.build(rows, b, 1, ZoneInfo("UTC"))
    assert [(l["group"], l["requests"]) for l in c["lines"]] == [("claude-haiku-4-5", 2)]
    (c,) = report.build(rows, b, 1, ZoneInfo("UTC"), by="project")
    assert sorted(l["group"] for l in c["lines"]) == ["~/a", "~/b"]
    assert "project" in report.render_csv([c]).splitlines()[0]


def test_subscription_and_enterprise_lines():
    b = book()
    rows = [rec(ts="2026-10-10T00:00:00Z", output_tokens=2_000_000)]  # $40 at Opus 5.5 output price
    data = report.build(rows, b, 1, ZoneInfo("UTC"))
    cfg = {"subscription": {"plan": "Claude Pro", "usd_per_month": 20}, "enterprise": {"seats": 20}}
    text = report.render_text(data, b, cfg, now=datetime(2026, 11, 27, tzinfo=timezone.utc))
    assert "Your Claude Pro: $20.00 per cycle. The same usage at API list prices: $40.00 this cycle, 2.0x" in text
    assert "Enterprise, per person: $20.00 seat + $40.00 usage = $60.00 this cycle" in text
    assert "20 seats x $20.00 = $400.00 + usage $40.00 (x1) = $440.00" in text


def test_detect_plan(tmp_path, monkeypatch):
    from claude_api_cost import config
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    assert config.detect_claude_plan() is None
    (tmp_path / ".claude.json").write_text(json.dumps({"oauthAccount": {"organizationType": "claude_pro"}}))
    assert config.detect_claude_plan() == "Claude Pro"


# ------------------------------------------------------------------ live report, pruning, data folder

def test_recent_cycles_and_prune(tmp_path):
    tz = ZoneInfo("UTC")
    wins = cycles.recent(datetime(2026, 11, 27, tzinfo=timezone.utc), 1, tz, 2)
    assert [(s.date().isoformat(), e.date().isoformat()) for s, e in wins] == [
        ("2026-11-01", "2026-12-01"), ("2026-10-01", "2026-11-01")]
    con = db.connect(tmp_path / "u.sqlite")
    db.upsert_usage(con, [rec(id="old", ts="2026-09-30T23:59:59.000Z"), rec(id="new", ts="2026-10-01T00:00:00.000Z")])
    assert db.prune(con, "2026-10-01T00:00:00.000Z") == 1
    assert [r[0] for r in con.execute("SELECT id FROM usage")] == ["new"]


def test_dashboard_escapes_data_and_blocks_scripts():
    from claude_api_cost import dashboard
    b = book()
    evil = '<script>alert(1)</script>"><img src=x onerror=alert(2)>'
    rows = [rec(ts="2026-11-10T12:00:00Z", output_tokens=1_000_000, project=evil, model=evil)]
    tz = ZoneInfo("UTC")
    now = datetime(2026, 11, 27, tzinfo=timezone.utc)
    wins = cycles.recent(now, 1, tz, 2)
    page = dashboard.render(wins, report.build(rows, b, 1, tz), report.build(rows, b, 1, tz, by="project"), b,
                            {"subscription": {"plan": evil, "usd_per_month": 20}}, now, tz, [evil])
    assert "<script" not in page and "<img" not in page and "onerror=alert" not in page.replace("onerror=alert(2)&gt;", "")
    assert "default-src 'none'" in page and 'http-equiv="refresh" content="60"' in page
    assert "http://" not in page and "https://" not in page  # nothing loaded from the network
    assert "1 – 30 Nov 2026" in page and "1 – 31 Oct 2026" in page  # both cycles, even the empty one


def _fake_claude_home(tmp_path):
    proj = tmp_path / "claude" / "projects" / "p"
    proj.mkdir(parents=True)
    lines = [_line("m1", "r1", {"input_tokens": 0, "output_tokens": 1_000_000}, ts="2026-11-10T10:00:00.000Z"),
             _line("m0", "r0", {"input_tokens": 0, "output_tokens": 1_000_000}, ts="2026-08-10T10:00:00.000Z")]
    (proj / "s.jsonl").write_text("\n".join(lines) + "\n")
    return proj


def test_refresh_writes_one_report_and_prunes(tmp_path, monkeypatch):
    from claude_api_cost import cli
    proj = _fake_claude_home(tmp_path)
    ddir = tmp_path / "data"
    ddir.mkdir()
    (ddir / "config.json").write_text(json.dumps({"claude_code_sources": [{"path": str(proj.parent)}]}))
    def offline(d):  # like a failed check: records when it was tried, keeps the prices
        hist = pricing.load_history(d)
        hist["last_checked"] = "2026-11-27T00:00:00.000Z"
        pricing.save_history(d, hist)
        return [], ["offline"]

    monkeypatch.setattr(pricing, "update_prices", offline)
    monkeypatch.setattr(cli, "utcnow", lambda: datetime(2026, 11, 27, tzinfo=timezone.utc))
    assert cli.main(["--data-dir", str(ddir), "refresh"]) == 0
    page = (ddir / "report.html").read_text()
    assert "$20.00" in page and "Prices could not be checked: offline" in page  # 1M Opus 5.5 output tokens
    con = db.connect(ddir / "usage.sqlite")
    assert [r[0] for r in con.execute("SELECT ts FROM usage")] == ["2026-11-10T10:00:00.000Z"]  # August pruned
    assert sorted(p.name for p in ddir.iterdir()) == ["config.json", "price_history.json", "report.html",
                                                      "summary.json", "usage.sqlite"]
    if sys.platform != "win32":  # Windows has no POSIX permissions; the folder is in the user's own profile
        assert (ddir / "report.html").stat().st_mode & 0o077 == 0 and ddir.stat().st_mode & 0o077 == 0
    # Nothing changed: the second run leaves the page alone.
    before = (ddir / "report.html").stat().st_mtime_ns
    assert cli.main(["--data-dir", str(ddir), "refresh"]) == 0
    assert (ddir / "report.html").stat().st_mtime_ns == before


def test_delete_data_only_removes_its_own_folder(tmp_path, capsys):
    from claude_api_cost import cli
    ddir = tmp_path / "data"
    assert cli.main(["--data-dir", str(ddir), "init"]) == 0
    (ddir / "report.html").write_text("x")
    (ddir / "notes.txt").write_text("not ours")
    assert cli.main(["--data-dir", str(ddir), "delete-data", "--yes"]) == 2  # refuses: foreign file
    assert ddir.exists()
    (ddir / "notes.txt").unlink()
    assert cli.main(["--data-dir", str(ddir), "delete-data", "--yes"]) == 0
    assert not ddir.exists()


def test_version_flag(capsys):
    from claude_api_cost import __version__, cli
    with pytest.raises(SystemExit):
        cli.main(["--version"])
    assert __version__ in capsys.readouterr().out


# ------------------------------------------------------------------ uninstall

def _fake_brew(tmp_path, monkeypatch, fail=()):
    from claude_api_cost import uninstall
    calls = []
    cache = tmp_path / "brew-cache"
    (cache / "claude-api-cost--git").mkdir(parents=True)
    (cache / "other-formula--git").mkdir()
    logs = tmp_path / "brew-logs"
    (logs / "claude-api-cost").mkdir(parents=True)
    monkeypatch.setenv("HOMEBREW_LOGS", str(logs))

    def brew(*args):
        calls.append(args)
        out = str(cache) if args == ("--cache",) else ""
        err = "Service `claude-api-cost` is not started." if args[:2] == ("services", "stop") else ""
        code = 1 if args[0] in fail or args[:2] == ("services", "stop") else 0
        return type("R", (), {"returncode": code, "stdout": out, "stderr": err})()

    monkeypatch.setattr(uninstall, "_brew", brew)
    return calls, cache, logs


def test_uninstall_removes_everything_in_order(tmp_path, monkeypatch):
    from claude_api_cost import cli, uninstall
    calls, cache, logs = _fake_brew(tmp_path, monkeypatch)
    ddir = tmp_path / "data"
    assert cli.main(["--data-dir", str(ddir), "init"]) == 0
    hb = {"prefix": tmp_path, "tap": "someone/claude-api-cost"}
    steps = uninstall.plan(ddir, hb=hb)
    assert uninstall.run(steps) == []  # a service that isn't running is not a problem
    assert not ddir.exists()
    assert not (cache / "claude-api-cost--git").exists() and (cache / "other-formula--git").exists()
    assert not (logs / "claude-api-cost").exists()
    brew_actions = [c[0] for c in calls if c != ("--cache",)]
    assert brew_actions == ["uninstall", "untrust", "untap"]
    assert ("uninstall", "--formula", "someone/claude-api-cost/claude-api-cost") in calls


def test_uninstall_refuses_before_touching_anything(tmp_path, monkeypatch):
    from claude_api_cost import uninstall
    calls, _cache, _logs = _fake_brew(tmp_path, monkeypatch)
    ddir = tmp_path / "data"
    ddir.mkdir()
    (ddir / "family-photos").mkdir()
    with pytest.raises(ValueError):
        uninstall.plan(ddir, hb={"prefix": tmp_path, "tap": "someone/claude-api-cost"})
    assert calls == [] and (ddir / "family-photos").exists()


def test_uninstall_reports_failures_and_keeps_going(tmp_path, monkeypatch):
    from claude_api_cost import uninstall
    _fake_brew(tmp_path, monkeypatch, fail=("uninstall",))
    ddir = tmp_path / "data"
    problems = uninstall.run(uninstall.plan(ddir, hb={"prefix": tmp_path, "tap": "someone/claude-api-cost"}))
    assert len(problems) == 1 and problems[0].startswith("the program")


def test_homebrew_install_detection(tmp_path, monkeypatch):
    from claude_api_cost import uninstall
    monkeypatch.setattr(uninstall.shutil, "which", lambda name: "/usr/bin/true")
    keg = tmp_path / "Cellar" / "claude-api-cost" / "0.3.1"
    (keg / "libexec" / "claude_api_cost").mkdir(parents=True)
    (keg / "INSTALL_RECEIPT.json").write_text(json.dumps({"source": {"tap": "someone/claude-api-cost"}}))
    found = uninstall.homebrew_install(keg / "libexec" / "claude_api_cost" / "uninstall.py")
    assert found == {"prefix": tmp_path, "tap": "someone/claude-api-cost"}
    assert uninstall.homebrew_install(tmp_path / "src" / "claude_api_cost" / "uninstall.py") is None


# ------------------------------------------------------------------ usage limits, status line, menu bar

def test_limits_merge_keeps_highest_in_window_and_newest_window():
    from claude_api_cost import limits
    w = lambda used, resets: {"used_percentage": used, "resets_at": resets}
    a = limits.merge(None, {"five_hour": w(20, 1000), "seven_day": w(40, 9000)}, now=1)
    assert a["five_hour"] == w(20, 1000) and a["updated_at"] == 1
    b = limits.merge(a, {"five_hour": w(10, 1030)}, now=2)          # idle session, same window, older figure
    assert b["five_hour"]["used_percentage"] == 20 and b["seven_day"] == w(40, 9000)
    c = limits.merge(b, {"five_hour": w(3, 19000)}, now=3)          # new window after the reset
    assert c["five_hour"] == w(3, 19000)
    d = limits.merge(c, {"five_hour": w(90, 1000)}, now=4)          # late report from the old window
    assert d["five_hour"] == w(3, 19000)
    assert limits.merge(d, None, now=5) is None                     # nothing reported: nothing to write
    assert limits.merge(d, {"five_hour": {"used_percentage": "x"}}, now=6) is None
    assert [limits.band(p) for p in (0, 49.9, 50, 74.9, 75, 89.9, 90, 120)] == [
        "good", "good", "warning", "warning", "serious", "serious", "critical", "critical"]


def test_statusline_records_only_numbers_and_never_fails(tmp_path, monkeypatch, capsys):
    import io
    from claude_api_cost import cli
    ddir = tmp_path / "data"
    session = {"session_id": "s", "transcript_path": "/secret/path.jsonl", "cwd": "/home/x",
               "model": {"display_name": "Opus"}, "context_window": {"used_percentage": 12},
               "rate_limits": {"five_hour": {"used_percentage": 82.4, "resets_at": 4102444800},
                               "seven_day": {"used_percentage": 41, "resets_at": 4102444800}}}
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(session)))
    monkeypatch.setenv("NO_COLOR", "1")
    assert cli.main(["--data-dir", str(ddir), "statusline"]) == 0
    out = capsys.readouterr().out
    assert "Opus · ctx 12% · 5h 82%" in out and "7d 41%" in out
    stored = (ddir / "limits.json").read_text()
    assert "secret" not in stored and "/home/x" not in stored and "session" not in stored
    if sys.platform != "win32":
        assert (ddir / "limits.json").stat().st_mode & 0o077 == 0
    monkeypatch.setattr("sys.stdin", io.StringIO("not json {"))
    assert cli.main(["--data-dir", str(ddir), "statusline"]) == 0  # garbage in: still a clean exit
    monkeypatch.delenv("NO_COLOR")
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(session)))
    cli.main(["--data-dir", str(ddir), "statusline"])
    assert "\033[38;5;208m82%" in capsys.readouterr().out  # 82% is in the orange band


def test_refresh_writes_summary_for_menu_bar(tmp_path, monkeypatch):
    from claude_api_cost import cli
    proj = _fake_claude_home(tmp_path)
    ddir = tmp_path / "data"
    ddir.mkdir()
    (ddir / "config.json").write_text(json.dumps({"claude_code_sources": [{"path": str(proj.parent)}],
                                                  "subscription": {"plan": "Claude Pro", "usd_per_month": 20}}))
    monkeypatch.setattr(pricing, "update_prices", lambda d: ([], []))
    monkeypatch.setattr(cli, "utcnow", lambda: datetime(2026, 11, 16, tzinfo=timezone.utc))
    assert cli.main(["--data-dir", str(ddir), "refresh", "--force"]) == 0
    s = json.loads((ddir / "summary.json").read_text())
    assert s["cost"] == 20.0 and s["plan"] == "Claude Pro" and s["projected"] == pytest.approx(40.0)
    assert s["ratio"] == 2.0 and s["cycle"] == "1 – 30 Nov 2026"


def test_statusline_strips_escape_codes_from_model_name(tmp_path):
    from claude_api_cost import limits
    text = limits.status_text({"model": {"display_name": "Opus\x1b]0;pwned\x07"}}, tmp_path, colour=False)
    assert "\x1b" not in text and "\x07" not in text and text.startswith("Opus")


# ------------------------------------------------------------------ background jobs and self-cleaning

def _home(tmp_path, monkeypatch):
    from claude_api_cost import background
    calls = []
    monkeypatch.setattr(background.sys, "platform", "darwin")
    monkeypatch.setattr(background.Path, "home", staticmethod(lambda: tmp_path))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    monkeypatch.setattr(background, "_launchctl", lambda *a: calls.append(a) or type(
        "R", (), {"returncode": int(a[0] == "print"), "stdout": "", "stderr": ""})())  # print: not loaded
    prefix = tmp_path / "brew"
    command, app = background.program_paths(prefix)
    for f in (command, app):
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("#!/bin/sh\n")
        f.chmod(0o755)
    (tmp_path / "claude").mkdir()
    return background, calls, prefix


@pytest.mark.skipif(sys.platform == "win32", reason="macOS launchd and /bin/sh")
def test_start_and_stop(tmp_path, monkeypatch):
    import plistlib
    background, calls, prefix = _home(tmp_path, monkeypatch)
    settings = tmp_path / "claude" / "settings.json"
    settings.write_text(json.dumps({"statusLine": {"type": "command", "command": "other.sh"}, "theme": "dark"}))
    legacy = background.plist_path(background.LEGACY_BREW_LABEL)
    legacy.parent.mkdir(parents=True)
    legacy.write_text("old")
    ddir = tmp_path / "data"
    with pytest.raises(ValueError):
        background.start(prefix, ddir)  # someone else's status line: left alone unless asked
    background.start(prefix, ddir, replace_statusline=True)
    refresh = plistlib.loads(background.plist_path(background.REFRESH_LABEL).read_bytes())
    menu = plistlib.loads(background.plist_path(background.MENUBAR_LABEL).read_bytes())
    assert refresh["StartInterval"] == 60 and refresh["ProgramArguments"][:2] == ["/bin/sh", "-c"]
    assert "/opt/claude-api-cost/bin/claude-api-cost" in refresh["ProgramArguments"][2]  # survives brew upgrade
    assert menu["KeepAlive"] == {"SuccessfulExit": False}
    assert not legacy.exists()
    assert background.is_ours(json.loads(settings.read_text())["statusLine"])
    background.stop()
    assert not background.plist_path(background.REFRESH_LABEL).exists()
    assert not background.plist_path(background.MENUBAR_LABEL).exists()
    assert json.loads(settings.read_text()) == {"theme": "dark"}


def _run_wrapper(background, tmp_path, check, ddir, label, grace):
    import subprocess
    log = tmp_path / "launchctl.log"
    stub = tmp_path / "launchctl"
    stub.write_text(f"#!/bin/sh\necho \"$@\" >> {log}\n")
    stub.chmod(0o755)
    script = background.wrapper([str(check), "refresh"], check, label, ddir,
                                keep_alive=False, grace=grace, launchctl=str(stub))
    r = subprocess.run(["/bin/sh", "-c", script], capture_output=True, text=True, timeout=60)
    return r, (log.read_text() if log.exists() else "")


@pytest.mark.skipif(sys.platform != "darwin", reason="uses macOS osascript")
def test_wrapper_cleans_up_after_program_removed(tmp_path, monkeypatch):
    background, _calls, prefix = _home(tmp_path, monkeypatch)
    command, app = background.program_paths(prefix)
    ddir = tmp_path / "data"
    ddir.mkdir()
    for f in ("config.json", "usage.sqlite", "report.html", "limits.json", ".limits.lock", ".report.html.42.tmp"):
        (ddir / f).write_text("x")
    settings = tmp_path / "claude" / "settings.json"
    settings.write_text(json.dumps({"statusLine": {"type": "command", "command": f"{command} statusline"},
                                    "theme": "dark", "model": "opus"}, indent=2))
    settings.chmod(0o600)
    for label in (background.REFRESH_LABEL, background.MENUBAR_LABEL):
        background.plist_path(label).parent.mkdir(parents=True, exist_ok=True)
        background.plist_path(label).write_text("x")
    background.container_path().mkdir(parents=True)
    command.unlink()  # `brew uninstall`

    # Inside the grace period (an upgrade in progress, say): nothing is touched.
    r, log = _run_wrapper(background, tmp_path, command, ddir, background.REFRESH_LABEL, grace=600)
    assert r.returncode == 0 and ddir.exists() and background.marker_path().exists() and log == ""

    # Past it: everything goes, the refresh job removing itself last.
    r, log = _run_wrapper(background, tmp_path, command, ddir, background.REFRESH_LABEL, grace=0)
    assert r.returncode == 0, r.stderr
    assert not ddir.exists() and not background.container_path().exists()
    assert not any(background.plist_path(l).exists() for l in (background.REFRESH_LABEL, background.MENUBAR_LABEL))
    assert json.loads(settings.read_text()) == {"theme": "dark", "model": "opus"}
    assert settings.stat().st_mode & 0o777 == 0o600
    assert not background.marker_path().exists()
    lines = log.strip().splitlines()
    assert lines[0].endswith(background.MENUBAR_LABEL) and lines[-1].endswith(background.REFRESH_LABEL)


@pytest.mark.skipif(sys.platform != "darwin", reason="uses macOS osascript")
def test_wrapper_runs_program_and_spares_foreign_data(tmp_path, monkeypatch):
    background, _calls, prefix = _home(tmp_path, monkeypatch)
    command, _app = background.program_paths(prefix)
    out = tmp_path / "ran"
    command.write_text(f"#!/bin/sh\necho \"$@\" > {out}\n")
    background.marker_path().parent.mkdir(parents=True)
    background.marker_path().write_text("1")
    ddir = tmp_path / "data"
    ddir.mkdir()
    r, _ = _run_wrapper(background, tmp_path, command, ddir, background.REFRESH_LABEL, grace=0)
    assert out.read_text().strip() == "refresh" and not background.marker_path().exists()  # installed: just runs
    (ddir / "..hidden-notes").write_text("x")
    command.unlink()
    r, _ = _run_wrapper(background, tmp_path, command, ddir, background.REFRESH_LABEL, grace=0)
    assert (ddir / "..hidden-notes").exists()  # not only our files: the folder is left alone


@pytest.mark.skipif(sys.platform == "win32", reason="macOS launchd and /bin/sh")
def test_uninstall_also_removes_background_pieces(tmp_path, monkeypatch):
    from claude_api_cost import uninstall
    background, _calls, _prefix = _home(tmp_path, monkeypatch)
    background.plist_path(background.REFRESH_LABEL).parent.mkdir(parents=True)
    background.plist_path(background.REFRESH_LABEL).write_text("x")
    background.container_path().mkdir(parents=True)
    descs = [d for d, _ in uninstall.plan(tmp_path / "nodata", hb={})]
    assert descs == ["the background jobs, the menu bar app and its login item, and the Claude Code status line "
                     "setting", "the menu bar app's sandbox folder"]


@pytest.mark.skipif(sys.platform == "win32", reason="macOS launchd and /bin/sh")
@pytest.mark.parametrize("name", [
    "config.json", "report.html", ".limits.lock", "app", "price_history.tmp",
    ".report.html.42.tmp", ".usage.sqlite.7.tmp", ".config.json.123456.tmp",
    ".diary.tmp", ".tmp", "..tmp", ".report.html.tmp", ".report.html.x.tmp", ".report.html.1.2.tmp",
    ".report.html.evil.12.tmp", ".notes.txt.12.tmp", "report.html.1.tmp", "notes.txt", "Config.json", "app2",
])
def test_shell_and_python_agree_on_which_files_are_ours(name):
    import subprocess
    from claude_api_cost import background, uninstall
    script = background.ours_name_function() + '\nours_name "$1" && echo yes || echo no'
    shell = subprocess.run(["/bin/sh", "-c", script, "sh", name], capture_output=True, text=True).stdout.strip()
    assert (shell == "yes") == uninstall._own(name), name


@pytest.mark.skipif(sys.platform != "darwin", reason="uses macOS osascript")
def test_wrapper_keeps_folder_with_lookalike_temp_file(tmp_path, monkeypatch):
    background, _calls, prefix = _home(tmp_path, monkeypatch)
    command, _app = background.program_paths(prefix)
    ddir = tmp_path / "data"
    ddir.mkdir()
    (ddir / "config.json").write_text("x")
    (ddir / ".report.html.42.tmp").write_text("x")
    (ddir / ".diary.tmp").write_text("not ours")
    command.unlink()
    _run_wrapper(background, tmp_path, command, ddir, background.REFRESH_LABEL, grace=0)
    assert (ddir / ".diary.tmp").exists()
    (ddir / ".diary.tmp").unlink()
    background.marker_path().unlink(missing_ok=True)
    _run_wrapper(background, tmp_path, command, ddir, background.REFRESH_LABEL, grace=0)
    assert not ddir.exists()  # only our files (including a real temp file) left: removed


@pytest.mark.skipif(sys.platform == "win32", reason="macOS launchd and /bin/sh")
def test_sync_jobs_updates_old_job_files_after_upgrade(tmp_path, monkeypatch):
    import plistlib
    background, calls, prefix = _home(tmp_path, monkeypatch)
    reloads = []
    monkeypatch.setattr(background, "_reload", lambda label, p: reloads.append(label))
    ddir = tmp_path / "data"
    defs = background.jobs(prefix, ddir)
    assert background.sync_jobs(prefix, ddir) == []  # not started: nothing written
    assert not background.plist_path(background.REFRESH_LABEL).exists()
    for label in defs:
        background.plist_path(label).parent.mkdir(parents=True, exist_ok=True)
        background.plist_path(label).write_bytes(plistlib.dumps({**defs[label], "ProgramArguments": ["old"]}))
    assert sorted(background.sync_jobs(prefix, ddir)) == sorted(defs)
    for label in defs:
        assert plistlib.loads(background.plist_path(label).read_bytes()) == defs[label]
    # The menu bar job is reloaded; the refresh job never unloads itself (it couldn't load again).
    assert reloads == [background.MENUBAR_LABEL]
    assert background.sync_jobs(prefix, ddir) == []  # up to date: nothing more


@pytest.mark.skipif(sys.platform == "win32", reason="macOS launchd and /bin/sh")
def test_refresh_works_like_a_launchd_job_with_minimal_path(tmp_path):
    """Regression: under launchd, PATH has no Homebrew, which once made every refresh fail."""
    import shutil
    import subprocess
    from claude_api_cost import timeutil
    keg = tmp_path / "brew" / "Cellar" / "claude-api-cost" / "9.9.9"
    shutil.copytree(Path(pricing.__file__).parent, keg / "libexec" / "claude_api_cost",
                    ignore=shutil.ignore_patterns("__pycache__"))
    (keg / "INSTALL_RECEIPT.json").write_text(json.dumps({"source": {"tap": "someone/claude-api-cost"}}))
    (keg / "libexec" / "run.py").write_text("import os, sys\nsys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))\n"
                                             "from claude_api_cost.cli import main\nraise SystemExit(main())\n")
    home, ddir = tmp_path / "home", tmp_path / "data"
    (home / ".claude" / "projects").mkdir(parents=True)
    ddir.mkdir()
    hist = json.loads(json.dumps(SEED))
    hist["last_checked"] = hist["last_successful_check"] = timeutil.to_iso(timeutil.utcnow())  # no network
    (ddir / "price_history.json").write_text(json.dumps(hist))
    (ddir / "config.json").write_text(json.dumps({"updates": "off"}))  # no network
    env = {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "HOME": str(home)}  # what launchd gives a job
    r = subprocess.run([sys.executable, "-I", str(keg / "libexec" / "run.py"), "--data-dir", str(ddir),
                        "refresh", "--force"], env=env, capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr
    assert (ddir / "report.html").exists() and not (ddir / "last_error.txt").exists()


@pytest.mark.skipif(sys.platform == "win32", reason="macOS launchd and /bin/sh")
def test_refresh_survives_upkeep_failure(tmp_path, monkeypatch):
    from claude_api_cost import background, cli
    proj = _fake_claude_home(tmp_path)
    ddir = tmp_path / "data"
    ddir.mkdir()
    (ddir / "config.json").write_text(json.dumps({"claude_code_sources": [{"path": str(proj.parent)}]}))
    monkeypatch.setattr(pricing, "update_prices", lambda d: ([], []))
    monkeypatch.setattr(background, "sync_jobs", lambda *a: (_ for _ in ()).throw(RuntimeError("boom")))
    monkeypatch.setattr(background.sys, "platform", "darwin")
    assert cli.main(["--data-dir", str(ddir), "refresh", "--force"]) == 0
    assert "Background job upkeep failed: boom" in (ddir / "report.html").read_text()


# ------------------------------------------------------------------ Windows (Scoop, Task Scheduler, tray)

def _scoop(tmp_path, bucket="claude-api-cost"):
    from claude_api_cost import windows
    root = tmp_path / "scoop"
    version = root / "apps" / "claude-api-cost" / "0.6.0"
    (version / "claude_api_cost").mkdir(parents=True)
    (version / "scoop-install.json").write_text(json.dumps({"bucket": bucket, "architecture": "64bit"}))
    install = windows.scoop_install(version / "claude_api_cost" / "windows.py")
    paths = windows.program_paths(install)
    for f in (paths["python"], paths["pythonw"], paths["run"], paths["tray"]):
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(b"x")
    return windows, install, paths


def test_scoop_install_is_found_from_where_the_code_is(tmp_path):
    windows, install, paths = _scoop(tmp_path)
    assert install == {"root": tmp_path / "scoop", "bucket": "claude-api-cost"}
    assert paths["run"] == tmp_path / "scoop" / "apps" / "claude-api-cost" / "current" / "run.py"
    assert windows.scoop_install(tmp_path / "elsewhere" / "claude_api_cost" / "windows.py") is None
    (tmp_path / "scoop" / "apps" / "claude-api-cost" / "0.6.0" / "scoop-install.json").write_text('{"bucket": "a;b"}')
    assert windows.scoop_install(tmp_path / "scoop" / "apps" / "claude-api-cost" / "0.6.0" / "x.py")["bucket"] is None


def test_windows_statusline_command_works_in_git_bash_and_powershell():
    from claude_api_cost import background, windows
    cmd = windows.statusline_command(Path("C:/Users/someone/scoop/apps/python/current/python.exe"),
                                     Path("C:/Users/someone/scoop/apps/claude-api-cost/current/run.py"))
    assert cmd == ("C:/Users/someone/scoop/apps/python/current/python.exe -I "
                   "C:/Users/someone/scoop/apps/claude-api-cost/current/run.py statusline")
    spaced = windows.statusline_command(Path("C:/Users/Some One/scoop/apps/python/current/python.exe"),
                                        Path("C:/Users/Some One/scoop/apps/claude-api-cost/current/run.py"))
    assert spaced == "claude-api-cost statusline"  # quoting differs between the shells: use the Scoop shim
    assert background.is_ours({"command": cmd}) and background.is_ours({"command": spaced})


def test_task_definition_is_valid_and_escaped(tmp_path):
    import xml.etree.ElementTree as ET
    from claude_api_cost import windows
    xml = windows.task_xml(Path(r"C:\Users\a&b\scoop\apps\python\current\pythonw.exe"),
                           Path(r"C:\Users\a&b\AppData\Local\claude-api-cost\launcher.py"),
                           Path(r"C:\Users\a&b\AppData\Local\claude-api-cost"))
    ns = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}
    root = ET.fromstring(xml.encode("utf-16"))
    assert root.find(".//t:Exec/t:Command", ns).text.endswith(r"a&b\scoop\apps\python\current\pythonw.exe")
    assert root.find(".//t:Exec/t:Arguments", ns).text == r'-I "C:\Users\a&b\AppData\Local\claude-api-cost\launcher.py"'
    assert root.find(".//t:Repetition/t:Interval", ns).text == "PT1M"
    assert root.find(".//t:LogonType", ns).text == "InteractiveToken"  # no stored password
    assert root.find(".//t:DisallowStartIfOnBatteries", ns).text == "false"


@pytest.mark.parametrize("name", [
    "config.json", "report.html", ".limits.lock", "launcher.py", "claude-api-cost-tray.exe",
    ".claude-api-cost-tray.exe.1764424800123456789.tmp", ".task.xml.42.tmp", "program-missing-since",
    ".diary.tmp", ".report.html.tmp", ".report.html.evil.12.tmp", "notes.txt", "Launcher.py", "desktop.ini",
])
def test_windows_launcher_and_uninstall_agree_on_which_files_are_ours(tmp_path, name):
    from claude_api_cost import uninstall, windows
    ns = {"__name__": "launcher"}
    exec(windows.launcher_source(tmp_path / "run.py", tmp_path / "data"), ns)
    assert ns["own"](name) == uninstall._own(name), name


def _launcher(tmp_path, monkeypatch, grace):
    """The generated launcher, with Windows' programs and registry replaced by recorders."""
    import os
    import types
    monkeypatch.chdir(tmp_path)  # the launcher changes folder; put it back afterwards
    monkeypatch.setattr(os.path, "expanduser", lambda p: str(tmp_path) if p == "~" else p)
    from claude_api_cost import background, windows
    calls = []
    reg = FakeRegistry()
    FakeRegistry.store = {windows.RUN_KEY: {windows.RUN_VALUE: "x", "Other": "y"}, windows.APPROVED_KEY: {}}
    monkeypatch.setitem(sys.modules, "winreg", types.SimpleNamespace(
        HKEY_CURRENT_USER=reg.HKEY_CURRENT_USER, KEY_SET_VALUE=2, OpenKey=reg.OpenKey, DeleteValue=reg.DeleteValue))
    ddir = tmp_path / "data"
    ns = {"__name__": "launcher"}
    exec(windows.launcher_source(tmp_path / "app" / "run.py", ddir, grace=grace), ns)
    ns["system"] = lambda exe, *args: calls.append((exe, *args))
    settings = background.settings_path()
    settings.parent.mkdir(parents=True, exist_ok=True)
    return ns, calls, ddir, settings


def test_windows_launcher_runs_refresh_while_installed(tmp_path, monkeypatch):
    ns, calls, ddir, _settings = _launcher(tmp_path, monkeypatch, grace=0)
    run = tmp_path / "app" / "run.py"
    run.parent.mkdir()
    out = tmp_path / "ran.json"
    run.write_text(f"import json, sys\nopen({str(out)!r}, 'w').write(json.dumps(sys.argv[1:]))\n")
    ddir.mkdir()
    (ddir / "program-missing-since").write_text("1")
    ns["main"]()
    assert json.loads(out.read_text()) == ["--data-dir", str(ddir), "refresh"]
    assert not (ddir / "program-missing-since").exists() and calls == []


def test_windows_launcher_cleans_up_after_program_removed(tmp_path, monkeypatch):
    from claude_api_cost import windows
    ns, calls, ddir, settings = _launcher(tmp_path, monkeypatch, grace=600)
    ddir.mkdir()
    for f in ("config.json", "usage.sqlite", "report.html", "launcher.py", windows.TRAY, ".report.html.42.tmp"):
        (ddir / f).write_text("x")
    settings.write_text(json.dumps({"statusLine": {"command": "C:/x/python.exe -I C:/y/claude-api-cost/run.py statusline"},
                                    "theme": "dark"}))
    ns["main"]()  # within the grace period (an update in progress): nothing touched
    assert (ddir / "program-missing-since").exists() and calls == [] and "statusLine" in settings.read_text()

    ns, calls, ddir, settings = _launcher(tmp_path, monkeypatch, grace=0)
    ns["main"]()
    assert not ddir.exists()
    assert json.loads(settings.read_text()) == {"theme": "dark"}
    assert FakeRegistry.store[windows.RUN_KEY] == {"Other": "y"}
    assert calls[0][:2] == ("taskkill.exe", "/F") and calls[-1][:3] == ("schtasks.exe", "/Delete", "/TN")
    assert Path.cwd() != ddir  # it moved out of the data folder before deleting it


def test_windows_launcher_spares_foreign_files_and_status_lines(tmp_path, monkeypatch):
    ns, calls, ddir, settings = _launcher(tmp_path, monkeypatch, grace=0)
    ddir.mkdir()
    (ddir / "config.json").write_text("x")
    (ddir / "my notes.txt").write_text("mine")
    settings.write_text(json.dumps({"statusLine": {"command": "other-tool statusline"}}))
    ns["main"]()
    assert (ddir / "my notes.txt").exists() and (ddir / "config.json").exists()
    assert not (ddir / "program-missing-since").exists()
    assert "other-tool" in settings.read_text()


def test_windows_tray_is_copied_in_and_a_running_one_moved_aside(tmp_path):
    from claude_api_cost import windows
    src, ddir = tmp_path / "src.exe", tmp_path / "data"
    ddir.mkdir()
    src.write_bytes(b"build 1")
    assert windows.sync_tray(src, ddir) and (ddir / windows.TRAY).read_bytes() == b"build 1"
    assert not windows.sync_tray(src, ddir)  # same build: nothing to do
    src.write_bytes(b"build 2")
    assert windows.sync_tray(src, ddir) and (ddir / windows.TRAY).read_bytes() == b"build 2"
    assert sorted(p.name for p in ddir.iterdir()) == [windows.TRAY]  # the old one, no longer in use, is gone


def test_windows_start_sets_everything_up(tmp_path, monkeypatch):
    from claude_api_cost import background, windows
    _w, install, paths = _scoop(tmp_path)
    ran, started, xml = [], [], []

    def fake_run(exe, *args):
        ran.append((exe, *args))
        if "/XML" in args:
            xml.append(Path(args[args.index("/XML") + 1]).read_text(encoding="utf-16"))
        return type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})()

    monkeypatch.setattr(windows, "_run", fake_run)
    monkeypatch.setattr(windows, "_start_tray", lambda exe, ddir: started.append(exe))
    FakeRegistry.store = {}
    ddir = tmp_path / "data"
    notes = windows.start(install, ddir)
    assert (ddir / windows.LAUNCHER).read_text().startswith("# claude-api-cost background job (Windows)")
    assert str(ddir / windows.LAUNCHER) in xml[0] and str(paths["pythonw"]) in xml[0]
    assert f"<WorkingDirectory>{ddir}</WorkingDirectory>" not in xml[0]  # never inside the data folder
    assert ("schtasks.exe", "/Run", "/TN", windows.TASK) in ran
    assert started == [ddir / windows.TRAY] and (ddir / windows.TRAY).exists()
    assert FakeRegistry.store[windows.RUN_KEY][windows.RUN_VALUE] == f'"{ddir / windows.TRAY}"'
    assert background.statusline_is_ours()
    assert not list(ddir.glob(".task.xml.*"))  # the job definition file is not left behind
    assert any("Tray icon started" in n for n in notes)
    with pytest.raises(ValueError):
        windows.start(None, ddir)  # not installed with Scoop


def test_windows_uninstall_plan(tmp_path, monkeypatch):
    from claude_api_cost import uninstall, windows
    _w, install, _paths = _scoop(tmp_path)
    bucket = tmp_path / "scoop" / "buckets" / "claude-api-cost" / "bucket"
    bucket.mkdir(parents=True)
    (bucket / "claude-api-cost.json").write_text("{}")
    monkeypatch.setattr(windows, "is_running", lambda: True)
    windows.sandbox_profile_dir().mkdir(parents=True)
    ddir = tmp_path / "data"
    ddir.mkdir()
    (ddir / "config.json").write_text("{}")
    descs = [d for d, _ in uninstall.windows_plan(ddir, install=install)]
    assert descs[:2] == ["the background job, the tray icon and its sign-in entry, and the Claude Code status line "
                         "setting", "the tray's sandbox profile"]
    assert descs[2].startswith("the data folder") and descs[3:] == [
        "the program (scoop uninstall)", "Scoop's cached download of it", "the Scoop bucket claude-api-cost"]
    assert len(uninstall.windows_plan(ddir, install=install, keep_program=True)) == 3  # from Scoop's own hook
    (bucket / "other-app.json").write_text("{}")
    assert not uninstall.scoop_bucket_is_ours(install)  # a shared bucket is never removed
    (ddir / "photo.jpg").write_text("x")
    with pytest.raises(ValueError):
        uninstall.windows_plan(ddir, install=install)


def test_own_uninstall_tells_scoops_hook_to_stand_back(tmp_path, monkeypatch):
    """uninstall --keep-data runs `scoop uninstall`; the manifest's hook must not then delete the data."""
    import importlib.util
    from claude_api_cost import uninstall
    _w, install, paths = _scoop(tmp_path)
    calls = []
    monkeypatch.setattr(uninstall.subprocess, "run", lambda cmd, **kw: calls.append((cmd, kw))
                        or subprocess.CompletedProcess(cmd, 0, "", ""))
    uninstall._scoop_step(install, "uninstall", "claude-api-cost")()
    cmd, kw = calls[0]
    assert cmd == [str(paths["scoop"]), "uninstall", "claude-api-cost"]
    assert kw["env"][uninstall.OWN_UNINSTALL_ENV] == "1"
    assert os.environ.get(uninstall.OWN_UNINSTALL_ENV) is None  # only for that one child process
    spec = importlib.util.spec_from_file_location("build", Path(__file__).resolve().parents[1] / "packaging" / "windows" / "build.py")
    build = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(build)
    hook = "\n".join(build.manifest("1.0.0", "https://example.invalid/x.zip", "0" * 64)["uninstaller"]["script"])
    assert build.OWN_UNINSTALL_ENV == uninstall.OWN_UNINSTALL_ENV
    assert f"if (-not $env:{uninstall.OWN_UNINSTALL_ENV} -and" in hook


@pytest.mark.skipif(sys.platform == "win32", reason="macOS launchd")
def test_reload_waits_for_the_old_job_and_retries(tmp_path, monkeypatch):
    """bootstrap fails with "Input/output error" while the old job is still stopping."""
    background, _calls, _prefix = _home(tmp_path, monkeypatch)
    monkeypatch.setattr("time.sleep", lambda s: None)
    state = {"prints": 0, "bootstraps": 0}

    def launchctl(*args):
        ok = type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})()
        bad = type("R", (), {"returncode": 5, "stdout": "", "stderr": "Bootstrap failed: 5: Input/output error"})()
        if args[0] == "print":
            state["prints"] += 1
            return ok if state["prints"] <= 2 or state["bootstraps"] >= 2 else bad  # gone after a moment
        if args[0] == "bootstrap":
            state["bootstraps"] += 1
            return bad if state["bootstraps"] == 1 else ok
        return ok

    monkeypatch.setattr(background, "_launchctl", launchctl)
    background._reload(background.MENUBAR_LABEL, tmp_path / "x.plist")
    assert state["bootstraps"] == 2


# ------------------------------------------------------------------ new releases

def _completed(cmd, out="", rc=0):
    return subprocess.CompletedProcess(cmd, rc, out, "")


def test_versions_compare_as_numbers():
    from claude_api_cost import updates
    assert updates.parse("v0.10.2") == (0, 10, 2) and updates.parse("0.7") is None and updates.parse("v1.2.3-rc1") is None
    assert updates.newest(["v0.9.9", "v0.10.0", "junk", "v0.6.2"]) == "0.10.0"
    assert updates.is_newer("0.10.0", "0.9.9") and not updates.is_newer("0.6.2", "0.6.2")
    assert not updates.is_newer(None) and not updates.is_newer("rubbish")


def _tap(tmp_path):
    prefix = tmp_path / "brew"
    tap = prefix / "Library" / "Taps" / "nickurquhart" / "homebrew-claude-api-cost"
    (tap / ".git").mkdir(parents=True)
    return {"prefix": prefix, "tap": "nickurquhart/claude-api-cost"}, tap


def test_check_asks_the_taps_own_remote_with_homebrews_ssh_settings(tmp_path, monkeypatch):
    from claude_api_cost import updates
    hb, tap = _tap(tmp_path)
    (Path.home() / ".homebrew").mkdir()
    (Path.home() / ".homebrew" / "brew.env").write_text("HOMEBREW_SSH_CONFIG_PATH=/Users/me/.ssh/homebrew-ssh-config\n")
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.delenv("HOMEBREW_SSH_CONFIG_PATH", raising=False)
    calls = []
    monkeypatch.setattr(updates, "_run", lambda cmd, env=None, **kw: calls.append((cmd, env)) or _completed(
        cmd, "a1\trefs/tags/v0.6.2\nb2\trefs/tags/v0.10.0\nc3\trefs/tags/not-a-version\n"))
    assert updates.latest_from_tap(hb) == "0.10.0"
    cmd, env = calls[0]
    assert cmd[1:] == ["-C", str(tap), "ls-remote", "--tags", "--refs", "--", "origin"]
    assert env["GIT_TERMINAL_PROMPT"] == "0"
    assert env["GIT_SSH_COMMAND"] == "ssh -o BatchMode=yes -o ConnectTimeout=20 -F /Users/me/.ssh/homebrew-ssh-config"
    monkeypatch.setattr(updates, "_run", lambda cmd, env=None, **kw: _completed(cmd, rc=128))
    with pytest.raises(updates.CheckFailed):
        updates.latest_from_tap(hb)


def test_homebrew_update_touches_this_tool_only(tmp_path, monkeypatch):
    from claude_api_cost import updates
    hb, tap = _tap(tmp_path)
    calls = []
    monkeypatch.setattr(updates, "_run", lambda cmd, env=None, **kw: calls.append((cmd, env or {})) or _completed(cmd))
    updates.update_homebrew(hb, quiet=True)
    brew = str(hb["prefix"] / "bin" / "brew")
    assert [c[0][1:] for c in calls] == [["-C", str(tap), "pull", "--ff-only", "-q"],
                                         ["upgrade", "--formula", "claude-api-cost"], ["cleanup", "claude-api-cost"]]
    assert calls[1][0][0] == brew
    for key in ("HOMEBREW_NO_AUTO_UPDATE", "HOMEBREW_NO_INSTALL_CLEANUP", "HOMEBREW_NO_INSTALLED_DEPENDENTS_CHECK"):
        assert calls[1][1][key] == "1"


def _release(folder, version="99.0.0"):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "claude-api-cost.json").write_text(json.dumps({"version": version, "url": "https://example.invalid/x.zip",
                                                             "hash": "0" * 64}))
    (folder / f"claude-api-cost-{version}-windows.zip").write_bytes(b"zip")
    return folder


def test_scoop_update_from_release_files(tmp_path, monkeypatch):
    from claude_api_cost import updates
    _w, install, _paths = _scoop(tmp_path)
    current = tmp_path / "scoop" / "apps" / "claude-api-cost" / "current"
    current.mkdir(parents=True, exist_ok=True)  # _scoop made it for the program's paths
    target = tmp_path / "Temp" / "claude-api-cost-release" / "claude-api-cost.json"  # where it was installed from
    (current / "scoop-install.json").write_text(json.dumps({"url": str(target), "architecture": "64bit"}))
    source = _release(tmp_path / "next")
    calls, seen = [], {}

    def run(cmd, env=None, **kw):
        calls.append(cmd[1:])
        if cmd[1] == "update":  # what Scoop reads at that moment, and what it then installs
            seen.update(json.loads(target.read_text()))
            (current / "scoop-manifest.json").write_text(json.dumps({"version": seen["version"]}))
        return _completed(cmd)

    monkeypatch.setattr(updates, "_run", run)
    updates.update_scoop(install, "99.0.0", source, quiet=True)
    assert calls == [["update", "claude-api-cost", "--independent"], ["cleanup", "claude-api-cost", "--cache"]]
    assert seen["version"] == "99.0.0" and seen["url"] == (source / "claude-api-cost-99.0.0-windows.zip").resolve().as_uri()
    assert not target.parent.exists()  # it made the folder, so it removed it again
    assert (source / "claude-api-cost.json").exists()  # never deletes the files it was given

    # Scoop says it is up to date and installs nothing: that is a failure, not "Updated".
    monkeypatch.setattr(updates, "_run", lambda cmd, env=None, **kw: calls.append(cmd[1:]) or _completed(cmd))
    (current / "scoop-manifest.json").unlink()
    (current / "manifest.json").write_text(json.dumps({"version": "98.0.0"}))  # older Scoop's name
    with pytest.raises(updates.UpdateFailed, match="still has 98.0.0"):
        updates.update_scoop(install, "99.0.0", source, quiet=True)

    (source / "claude-api-cost-99.0.0-windows.zip").rename(source / "claude-api-cost-98.0.0-windows.zip")
    with pytest.raises(updates.UpdateFailed):
        updates.update_scoop(install, "99.0.0", source, quiet=True)


def _refresh_dir(tmp_path, monkeypatch, **cfg):
    from claude_api_cost import cli
    proj = _fake_claude_home(tmp_path)
    ddir = tmp_path / "data"
    ddir.mkdir()
    (ddir / "config.json").write_text(json.dumps({"claude_code_sources": [{"path": str(proj.parent)}], **cfg}))
    monkeypatch.setattr(pricing, "update_prices", lambda d: ([], []))
    return cli, ddir


def test_refresh_checks_daily_and_tells_the_menu_bar_and_tray(tmp_path, monkeypatch):
    from claude_api_cost import updates
    cli, ddir = _refresh_dir(tmp_path, monkeypatch)
    checks = []
    monkeypatch.setattr(updates, "latest_version", lambda: checks.append(1) or "99.0.0")
    assert cli.main(["--data-dir", str(ddir), "refresh", "--force"]) == 0
    assert cli.main(["--data-dir", str(ddir), "refresh", "--force"]) == 0
    assert len(checks) == 1  # at most once a day
    s = json.loads((ddir / "summary.json").read_text())
    assert s["update"] == {"version": "99.0.0", "state": "available"}
    assert "Update available: 99.0.0. Run: claude-api-cost update" in (ddir / "report.html").read_text()
    (ddir / "config.json").write_text(json.dumps({"updates": "off"}))
    assert cli.main(["--data-dir", str(ddir), "refresh", "--force"]) == 0
    assert "update" not in json.loads((ddir / "summary.json").read_text())


def test_refresh_shows_nothing_when_up_to_date_or_the_check_fails(tmp_path, monkeypatch):
    from claude_api_cost import __version__, updates
    cli, ddir = _refresh_dir(tmp_path, monkeypatch)
    monkeypatch.setattr(updates, "latest_version", lambda: __version__)
    assert cli.main(["--data-dir", str(ddir), "refresh", "--force"]) == 0
    assert "update" not in json.loads((ddir / "summary.json").read_text())


def test_auto_update_tries_once_a_day_and_says_when_it_failed(tmp_path, monkeypatch):
    from claude_api_cost import updates
    cli, ddir = _refresh_dir(tmp_path, monkeypatch, updates="auto")
    monkeypatch.setattr(updates, "latest_version", lambda: "99.0.0")
    tries = []

    def install(version, source=None, quiet=True):
        tries.append(version)
        raise updates.UpdateFailed("brew upgrade: no network")

    monkeypatch.setattr(updates, "install", install)
    assert cli.main(["--data-dir", str(ddir), "refresh"]) == 0
    assert cli.main(["--data-dir", str(ddir), "refresh"]) == 0
    assert tries == ["99.0.0"]
    assert json.loads((ddir / "summary.json").read_text())["update"] == {"version": "99.0.0", "state": "failed"}


def test_update_command(tmp_path, monkeypatch, capsys):
    from claude_api_cost import __version__, cli, updates
    monkeypatch.setattr(updates, "latest_version", lambda: "99.0.0")
    installed = []
    monkeypatch.setattr(updates, "install", lambda v, source=None, quiet=True: installed.append(v))
    assert cli.main(["update", "--check"]) == 0 and not installed
    assert "Update available: 99.0.0" in capsys.readouterr().out
    assert cli.main(["update"]) == 0 and installed == ["99.0.0"]
    monkeypatch.setattr(updates, "latest_version", lambda: __version__)
    assert cli.main(["update"]) == 0 and installed == ["99.0.0"]
    assert "You have the latest version" in capsys.readouterr().out


def test_programs_are_never_found_in_the_current_folder(tmp_path, monkeypatch):
    from claude_api_cost import updates
    planted = tmp_path / "here"
    planted.mkdir()
    for n in ("gh", "gh.exe"):
        (planted / n).write_text("x")
        (planted / n).chmod(0o755)
    monkeypatch.chdir(planted)
    monkeypatch.setenv("PATH", os.pathsep.join([".", "", str(tmp_path / "empty")]))
    assert updates.find_gh(None) is None


def test_scoops_install_record_is_checked(tmp_path):
    from claude_api_cost import updates, windows
    d = tmp_path / "v"
    d.mkdir()
    for bucket in ("../../evil", "a/b", "..", "ok bucket", 5):
        (d / "scoop-install.json").write_text(json.dumps({"bucket": bucket}))
        assert windows.install_record(d)["bucket"] is None, bucket
    (d / "scoop-install.json").write_bytes(b"\xef\xbb\xbf" + json.dumps({"bucket": "claude-api-cost"}).encode())
    assert windows.install_record(d)["bucket"] == "claude-api-cost"  # a BOM is fine
    for url, ok in [("C:\\Users\\me\\Downloads\\claude-api-cost.json", sys.platform == "win32"),
                    ("/home/me/claude-api-cost.json", sys.platform != "win32"),
                    ("\\\\server\\share\\claude-api-cost.json", False), ("//server/share/claude-api-cost.json", False),
                    ("https://example.com/claude-api-cost.json", False), ("relative/claude-api-cost.json", False),
                    ("/tmp/other.json", False), ("/tmp/../etc/claude-api-cost.json", False)]:
        assert (updates._local_manifest({"url": url}) is not None) == ok, url


# ------------------------------------------------------------------ Linux

linux_only_paths = pytest.mark.skipif(sys.platform == "win32", reason="POSIX paths and shell scripts")


def _linux_install(tmp_path):
    from claude_api_cost import linux
    program = Path.home() / ".local" / "lib" / "claude-api-cost"
    program.mkdir(parents=True)
    (program / "run.py").write_text("x")
    rec = {"installer": linux.INSTALLER, "version": "0.8.0", "source": "git@github.com:NickUrquhart/claude-api-cost.git",
           "python": "/usr/bin/python3", "command": str(Path.home() / ".local" / "bin" / "claude-api-cost")}
    (program / "install.json").write_text(json.dumps(rec))
    command = Path(rec["command"])
    command.parent.mkdir(parents=True)
    command.write_text(f"#!/bin/sh\n{linux.COMMAND_TAG}\nexec x\n")
    return linux.read_record(program)


@linux_only_paths
@pytest.mark.parametrize("name", ["config.json", "launcher.py", "program-missing-since", ".report.html.42.tmp",
                                  "notes.txt", ".diary.tmp", "Launcher.py"])
def test_linux_launcher_and_uninstall_agree_on_which_files_are_ours(tmp_path, name):
    from claude_api_cost import linux, uninstall
    ns = {"__name__": "launcher"}
    exec(linux.launcher_source(_linux_install(tmp_path), tmp_path / "data"), ns)
    assert ns["own"](name) == uninstall._own(name), name


def _linux_launcher(tmp_path, monkeypatch, grace):
    from claude_api_cost import background, linux
    monkeypatch.chdir(tmp_path)
    install = _linux_install(tmp_path)
    ddir = tmp_path / "data"
    ns = {"__name__": "launcher"}
    exec(linux.launcher_source(install, ddir, grace=grace), ns)
    calls = []
    ns["systemctl"] = lambda *args: calls.append(args)
    settings = background.settings_path()
    settings.parent.mkdir(parents=True, exist_ok=True)
    for unit in linux.unit_paths():
        unit.parent.mkdir(parents=True, exist_ok=True)
        unit.write_text("[Unit]\n")
    return ns, calls, ddir, settings, install


@linux_only_paths
def test_linux_launcher_runs_refresh_while_installed(tmp_path, monkeypatch):
    ns, calls, ddir, _settings, install = _linux_launcher(tmp_path, monkeypatch, grace=0)
    out = tmp_path / "ran.json"
    (install["program"] / "run.py").write_text(f"import json, sys\nopen({str(out)!r}, 'w').write(json.dumps(sys.argv[1:]))\n")
    ddir.mkdir()
    (ddir / "program-missing-since").write_text("1")
    ns["main"]()
    assert json.loads(out.read_text()) == ["--data-dir", str(ddir), "refresh"]
    assert not (ddir / "program-missing-since").exists() and calls == []


@linux_only_paths
def test_linux_launcher_cleans_up_after_program_removed(tmp_path, monkeypatch):
    import shutil
    from claude_api_cost import linux
    ns, calls, ddir, settings, install = _linux_launcher(tmp_path, monkeypatch, grace=600)
    shutil.rmtree(install["program"])
    ddir.mkdir()
    for f in ("config.json", "usage.sqlite", "report.html", "launcher.py"):
        (ddir / f).write_text("x")
    settings.write_text(json.dumps({"statusLine": {"command": "/home/me/.local/bin/claude-api-cost statusline"},
                                    "theme": "dark"}))
    ns["main"]()  # within the grace period (an update in progress): nothing touched
    assert (ddir / "program-missing-since").exists() and calls == [] and "statusLine" in settings.read_text()

    from claude_api_cost import background
    ns = {"__name__": "launcher"}
    exec(linux.launcher_source(install, ddir, grace=0), ns)
    ns["systemctl"] = lambda *args: calls.append(args)
    ns["main"]()
    assert not ddir.exists()
    assert json.loads(settings.read_text()) == {"theme": "dark"}
    assert not Path(install["command"]).exists()
    assert not any(p.exists() for p in linux.unit_paths())
    assert calls == [("disable", "--now", linux.TIMER), ("daemon-reload",)]  # never stops the running service


@linux_only_paths
def test_linux_launcher_spares_foreign_files_status_lines_and_commands(tmp_path, monkeypatch):
    import shutil
    ns, calls, ddir, settings, install = _linux_launcher(tmp_path, monkeypatch, grace=0)
    shutil.rmtree(install["program"])
    Path(install["command"]).write_text("#!/bin/sh\nexec pipx-thing\n")
    ddir.mkdir()
    (ddir / "config.json").write_text("x")
    (ddir / "my notes.txt").write_text("mine")
    settings.write_text(json.dumps({"statusLine": {"command": "other-tool statusline"}}))
    ns["main"]()
    assert (ddir / "my notes.txt").exists() and (ddir / "config.json").exists()
    assert Path(install["command"]).exists() and "other-tool" in settings.read_text()


@linux_only_paths
def test_linux_unit_files_quote_and_escape(tmp_path):
    from claude_api_cost import linux
    text = linux.service_text("/usr/bin/python3", Path("/home/a b/50%/launcher.py"))
    assert 'ExecStart=/usr/bin/python3 -I "/home/a b/50%%/launcher.py"' in text
    assert "ExecStart=/usr/bin/python3 -I /home/me/.local/share/claude-api-cost/launcher.py" in \
        linux.service_text("/usr/bin/python3", Path("/home/me/.local/share/claude-api-cost/launcher.py"))
    assert "OnCalendar=*-*-* *:*:00" in linux.timer_text()
    with pytest.raises(ValueError):  # a new line would start another directive
        linux.service_text("/usr/bin/python3\nExecStartPost=/bin/evil", Path("/home/me/launcher.py"))


@linux_only_paths
def test_linux_start_and_stop(tmp_path, monkeypatch):
    from claude_api_cost import background, linux
    install = _linux_install(tmp_path)
    calls = []
    monkeypatch.setattr(linux, "_systemctl", lambda *a: calls.append(a) or subprocess.CompletedProcess(a, 0, "", ""))
    ddir = tmp_path / "data"
    notes = linux.start(install, ddir)
    service = (linux.units_dir() / linux.SERVICE).read_text()
    assert f"ExecStart=/usr/bin/python3 -I {ddir / 'launcher.py'}" in service
    assert (linux.units_dir() / linux.TIMER).exists() and (ddir / "launcher.py").exists()
    assert calls == [("show-environment",), ("daemon-reload",), ("enable", "--now", linux.TIMER),
                     ("start", "--no-block", linux.SERVICE)]
    assert background.statusline_is_ours() and "systemd user timer" in notes[-1]
    calls.clear()
    assert linux.stop() == ["Background refresh stopped.", "Claude Code status line setting removed."]
    assert not any(p.exists() for p in linux.unit_paths()) and ("disable", "--now", linux.TIMER) in calls


@linux_only_paths
def test_linux_start_without_systemd_sets_the_status_line_only(tmp_path, monkeypatch):
    from claude_api_cost import background, linux
    install = _linux_install(tmp_path)
    monkeypatch.setattr(linux, "_systemctl", lambda *a: subprocess.CompletedProcess(a, 1, "", "no bus"))
    notes = linux.start(install, tmp_path / "data")
    assert background.statusline_is_ours() and not any(p.exists() for p in linux.unit_paths())
    assert "crontab -e" in notes[-1] and "claude-api-cost refresh" in notes[-1]


@linux_only_paths
def test_linux_uninstall_plan(tmp_path, monkeypatch):
    from claude_api_cost import linux, uninstall
    install = _linux_install(tmp_path)
    monkeypatch.setattr(linux, "_systemctl", lambda *a: subprocess.CompletedProcess(a, 0, "", ""))
    linux.start(install, tmp_path / "data")
    (tmp_path / "data" / "config.json").write_text("{}")
    steps = uninstall.linux_plan(tmp_path / "data", install=install)
    assert [d.split(" ")[1] for d, _ in steps] == ["background", "data", "program"]
    assert len(uninstall.linux_plan(tmp_path / "data", keep_data=True, install=install)) == 2
    assert uninstall.run(steps) == []
    assert not install["program"].exists() and not Path(install["command"]).exists() and not (tmp_path / "data").exists()


@linux_only_paths
def test_linux_installer_installs_into_home_and_replaces_in_place(tmp_path):
    from claude_api_cost import __version__, linux
    root = Path(__file__).resolve().parents[1]
    home = tmp_path / "home"
    env = {"HOME": str(home), "PATH": "/usr/bin:/bin"}

    def install():
        return subprocess.run([sys.executable, "-I", str(root / "packaging" / "linux" / "install.py"), "--any-os",
                               "--source", "/srv/claude-api-cost.git"], env=env, capture_output=True, text=True,
                              timeout=120)

    r = install()
    assert r.returncode == 0, r.stderr
    program, command = home / ".local" / "lib" / "claude-api-cost", home / ".local" / "bin" / "claude-api-cost"
    rec = linux.read_record(program)
    assert rec["version"] == __version__ and rec["source"] == "/srv/claude-api-cost.git"
    assert rec["command"] == str(command) and linux.is_our_command(command)
    out = subprocess.run([str(command), "--version"], env=env, capture_output=True, text=True, timeout=60)
    assert out.stdout.strip() == f"claude-api-cost {__version__}"
    assert linux.linux_install(program / "claude_api_cost" / "linux.py")["program"] == program
    assert install().returncode == 0 and not list(program.parent.glob(".claude-api-cost.*"))  # swapped, nothing left
    command.write_text("#!/bin/sh\nexec pipx-thing\n")
    r = install()
    assert r.returncode == 1 and "wasn't written by this installer" in r.stderr


@linux_only_paths
def test_linux_update_sources_are_checked(tmp_path):
    import importlib.util
    from claude_api_cost import linux, updates
    spec = importlib.util.spec_from_file_location("installer", Path(__file__).resolve().parents[1] / "packaging" / "linux" / "install.py")
    installer = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(installer)
    assert installer.SOURCE_PATTERN == linux.SOURCE_PATTERN
    for ok in ("git@github.com:NickUrquhart/claude-api-cost.git", "git@github-claude-api-cost:NickUrquhart/claude-api-cost.git",
               "https://github.com/NickUrquhart/claude-api-cost", "ssh://git@github.com/NickUrquhart/claude-api-cost.git",
               "/home/runner/work/claude-api-cost/claude-api-cost"):
        assert linux.valid_source(ok), ok
    for bad in ("ext::sh -c touch% /tmp/pwned", "--upload-pack=touch /tmp/x", "-oProxyCommand=x", "git://example.com/x",
                "http://example.com/x", "relative/path", "file::/x", "/home/me/x\ny", "", None, 5):
        assert not linux.valid_source(bad), bad
    with pytest.raises(updates.CheckFailed):
        updates.latest_from_git("ext::sh -c id")
    assert updates.plain_git_env()["GIT_ALLOW_PROTOCOL"] == "ssh:https:file"


@linux_only_paths
def test_linux_check_and_update_use_the_recorded_source_only(tmp_path, monkeypatch):
    from claude_api_cost import linux, updates
    monkeypatch.setattr(updates, "_run", lambda cmd, env=None, **kw: _completed(
        cmd, "a\trefs/tags/v0.7.0\nb\trefs/tags/v0.8.1\n"))
    assert updates.latest_from_git("git@github.com:NickUrquhart/claude-api-cost.git") == "0.8.1"
    install = _linux_install(tmp_path)
    calls = []

    def run(cmd, env=None, **kw):
        calls.append(cmd)
        if "clone" in cmd:
            installer = Path(cmd[-1]) / "packaging" / "linux" / "install.py"
            installer.parent.mkdir(parents=True)
            installer.write_text("")
        elif cmd[1] == "-I":  # the new release's installer: it rewrites the record
            rec = json.loads((install["program"] / "install.json").read_text())
            (install["program"] / "install.json").write_text(json.dumps({**rec, "version": "0.8.1"}))
        return _completed(cmd)

    monkeypatch.setattr(updates, "_run", run)
    updates.update_linux(install, "0.8.1", quiet=True)
    clone, installer = calls
    assert clone[-5:-1] == ["--branch", "v0.8.1", "--", install["source"]]
    assert installer[:2] == ["/usr/bin/python3", "-I"] and installer[-2:] == ["--source", install["source"]]
    assert not Path(clone[-1]).parent.exists()  # the temporary folder is gone
    with pytest.raises(updates.UpdateFailed, match="still says 0.8.1"):
        updates.update_linux(install, "0.9.0", quiet=True)
