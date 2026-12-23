"""The report.json all three readers are tested with: Python writes it (tests/test_live_report.py checks the
committed copy is what this version writes), and the Swift and Rust tests read it.

After a deliberate change to the report's content: python tests/make_report_fixture.py
"""
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from claude_api_cost import cycles, dashboard, pricing, report  # noqa: E402

FIXTURE = Path(__file__).with_name("data") / "report.json"
NOW = datetime(2026, 11, 20, 14, 30, tzinfo=timezone.utc)
PROJECTS = ("website", 'quotes "and" back\\slash', "R&D <b>not bold</b>", "café ☕ 日本語 👩🏽‍💻", "a-very-long-project-name-" * 5)


def _row(i: int, ts: datetime, model: str, project: str, source: str = "claude_code") -> dict:
    return dict(id=str(i), source=source, account="personal", ts=ts.strftime("%Y-%m-%dT%H:%M:%SZ"), model=model,
                project=project, input_tokens=9_000 + i * 700, cache_write_5m=40_000, cache_write_1h=0,
                cache_read=900_000 + i * 31_000, output_tokens=12_000 + i * 900, web_search_requests=0, speed="standard",
                service_tier=None, inference_geo=None, estimated=0)


def document(prices: Path) -> dict:
    models = ("claude-opus-4-5", "claude-sonnet-4-5", "claude-haiku-4-5", "some-unknown-model")
    rows = [_row(i, NOW - timedelta(hours=11 * i), models[i % 4], PROJECTS[i % 5]) for i in range(80)]
    windows = cycles.recent(NOW, 1, timezone.utc, 3)  # the oldest has no usage: the empty cycle
    book = pricing.PriceBook(pricing.load_history(prices))
    built = report.build_all(rows, book, 1, timezone.utc)
    cfg = {"subscription": {"plan": "Claude Max & co", "usd_per_month": 100}}
    return dashboard.document(windows, built["model"], built["project"], book, cfg, NOW, timezone.utc,
                              ["A note with a <tag> & an \N{SNOWMAN}"])


if __name__ == "__main__":
    import tempfile
    with tempfile.TemporaryDirectory() as empty:
        FIXTURE.write_text(dashboard.document_json(document(Path(empty))), encoding="utf-8", newline="\n")
