import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from claude_usage_tracker import chat_export, claude_code, cycles, db, pricing, report

SEED = json.loads((Path(pricing.__file__).parent / "price_seed.json").read_text())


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
