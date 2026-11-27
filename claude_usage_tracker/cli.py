"""Command-line interface: `claude-usage <command>` (or `python -m claude_usage_tracker`)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import chat_export, claude_code, config, cycles, db, pricing, report
from .timeutil import parse_ts, utcnow


def _ctx(args):
    ddir = Path(args.data_dir).expanduser() if args.data_dir else config.data_dir()
    ddir.mkdir(parents=True, exist_ok=True)
    cfg = config.load_config(ddir)
    return ddir, cfg, db.connect(ddir / "usage.sqlite")


def _retention_warning() -> str | None:
    """Claude Code deletes transcripts after cleanupPeriodDays (default 30)."""
    p = Path.home() / ".claude" / "settings.json"
    days = None
    try:
        days = json.loads(p.read_text(encoding="utf-8")).get("cleanupPeriodDays")
    except (OSError, ValueError):
        pass
    if days is None or days < 60:
        return (f"Claude Code deletes transcripts older than {days or 30} days. Run `scan` at least weekly, "
                f'or set "cleanupPeriodDays": 3650 in {p} to keep them longer.')
    return None


def cmd_init(args):
    ddir, cfg, con = _ctx(args)
    p = config.write_default_config(ddir)
    pricing.load_history(ddir)
    print(f"Data folder:   {ddir}\nConfig:        {p}\nPrice history: {pricing.history_path(ddir)}\n"
          f"Database:      {ddir / 'usage.sqlite'}")
    print("Claude Code folders found:", ", ".join(str(d) for d, _ in config.claude_code_sources(cfg)) or "none")
    return 0


def cmd_update_prices(args):
    ddir, _cfg, _con = _ctx(args)
    changes, warnings = pricing.update_prices(ddir)
    for c in changes:
        print(c)
    if not changes:
        print("Prices unchanged.")
    for w in warnings:
        print("WARNING (prices not updated from this source):", w, file=sys.stderr)
    return 1 if warnings else 0


def cmd_scan(args):
    _ddir, cfg, con = _ctx(args)
    sources = [(Path(args.path).expanduser(), args.account or cfg["default_account"])] if args.path \
        else config.claude_code_sources(cfg)
    if not sources:
        print("No Claude Code transcript folder found (looked in ~/.claude/projects). Use --path.")
        return 1
    for path, account in sources:
        if not path.is_dir():
            print(f"Skipping missing folder {path}")
            continue
        recs, stats = claude_code.scan_dir(path, account)
        new = db.upsert_usage(con, recs)
        print(f"{path} [{account}]: {stats['files']} files, {len(recs)} API responses, {new} new"
              + (f", {stats['bad_lines']} unreadable lines skipped" if stats["bad_lines"] else ""))
    w = _retention_warning()
    if w:
        print("NOTE:", w)
    return 0


def cmd_import_chat(args):
    _ddir, cfg, con = _ctx(args)
    convs = chat_export.load_conversations(Path(args.file).expanduser())
    model = args.model or cfg["chat_default_model"]
    counter = chat_export.TokenCounter(con)

    def progress(i, n):
        if i % 25 == 0 or i == n:
            print(f"  counted {i}/{n} conversations", file=sys.stderr)

    recs, stats = chat_export.build_records(convs, args.account or cfg["default_account"], model, counter, progress)
    new = db.upsert_usage(con, recs)
    print(f"{stats['conversations']} conversations, {stats['assistant_replies']} replies, {new} new records.")
    if stats["model_assumed"]:
        print(f"NOTE: the export did not name the model for {stats['model_assumed']} conversations; "
              f"assumed {model} (set chat_default_model in config.json or use --model).")
    if stats["missing_attachments"]:
        print(f"NOTE: {stats['missing_attachments']} attachments/files had no text in the export and "
              "are not counted.")
    if stats["skipped_messages"]:
        print(f"NOTE: {stats['skipped_messages']} replies lacked an id or timestamp and were skipped.")
    return 0


def cmd_merge_db(args):
    _ddir, _cfg, con = _ctx(args)
    print(f"{db.merge_db(con, Path(args.file).expanduser())} new records merged.")
    return 0


def cmd_report(args):
    ddir, cfg, con = _ctx(args)
    book = pricing.PriceBook(pricing.load_history(ddir))
    tz = cycles.get_tz(cfg["timezone"])
    rows = con.execute("SELECT * FROM usage").fetchall()
    data = report.build(rows, book, int(cfg["cycle_start_day"]), tz, args.account)[: args.cycles]
    if args.csv:
        Path(args.csv).expanduser().write_text(report.render_csv(data), encoding="utf-8", newline="")
        print(f"CSV written to {args.csv}")
    else:
        print(report.render_text(data, book, cfg))
        hist = book.hist
        last = hist.get("last_successful_check")
        if not last or (utcnow() - parse_ts(last)).days >= 7:
            print(f"NOTE: prices last confirmed against Anthropic's pages: {last or 'never (seed data only)'}."
                  " Run `claude-usage update-prices`.")
    return 0


def cmd_run(args):
    rc = cmd_update_prices(args)
    cmd_scan(args)
    cmd_report(args)
    return rc


def cmd_prices(args):
    ddir, _cfg, _con = _ctx(args)
    book = pricing.PriceBook(pricing.load_history(ddir))
    now = utcnow().isoformat()
    models = sorted({e["model"] for e in book.hist["model_prices"]})
    print(f"{'Model':<20}{'Prompt tier':>12}{'Input':>9}{'5m write':>10}{'1h write':>10}{'Cache hit':>11}"
          f"{'Output':>9}   USD per million tokens (current)")
    for m in models:
        for tier in sorted({e["tier_min_prompt_tokens"] for e in book.hist["model_prices"] if e["model"] == m}):
            r = book.rates(m, now, tier)
            print(f"{m:<20}{('>' + format(tier - 1, ',')) if tier else 'all':>12}{r.input:>9g}{r.cache_write_5m:>10g}"
                  f"{r.cache_write_1h:>10g}{r.cache_read:>11g}{r.output:>9g}"
                  + (f"   fast: {r.fast_input:g}/{r.fast_output:g}" if r.fast_input else ""))
    for name in sorted({e["name"] for e in book.hist["other_prices"]}):
        print(f"{name}: {book.other(name, now)}")
    print(f"Last successful check: {book.hist.get('last_successful_check') or 'never (seed data only)'}")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="claude-usage", description=__doc__)
    ap.add_argument("--data-dir", help="data folder (default: per-OS app data folder)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init", help="create config, price history and database").set_defaults(fn=cmd_init)
    sub.add_parser("update-prices", help="check Anthropic's official pricing pages and record changes") \
        .set_defaults(fn=cmd_update_prices)
    s = sub.add_parser("scan", help="read Claude Code transcripts (exact token usage)")
    s.add_argument("--path", help="a Claude Code projects folder (default: auto-detect / config)")
    s.add_argument("--account", help="account label for these records, e.g. work or personal")
    s.set_defaults(fn=cmd_scan)
    s = sub.add_parser("import-chat", help="estimate Claude.ai chat usage from a data export (.zip or conversations.json)")
    s.add_argument("file")
    s.add_argument("--account")
    s.add_argument("--model", help="model to assume when the export does not say")
    s.set_defaults(fn=cmd_import_chat)
    s = sub.add_parser("merge-db", help="merge usage.sqlite copied from another computer")
    s.add_argument("file")
    s.set_defaults(fn=cmd_merge_db)
    for name, fn, hlp in (("report", cmd_report, "show usage and cost per billing cycle"),
                          ("run", cmd_run, "update-prices + scan + report (for a daily schedule)")):
        s = sub.add_parser(name, help=hlp)
        s.add_argument("--account", help="only this account label")
        s.add_argument("--cycles", type=int, default=3, help="number of most recent cycles (default 3)")
        s.add_argument("--csv", help="write CSV to this file instead of printing")
        s.add_argument("--path", help=argparse.SUPPRESS)
        s.set_defaults(fn=fn)
    s = sub.add_parser("prices", help="show the prices currently in effect")
    s.set_defaults(fn=cmd_prices)
    args = ap.parse_args(argv)
    try:
        return args.fn(args)
    except (ValueError, FileNotFoundError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
