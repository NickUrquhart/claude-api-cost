"""Aggregate usage per billing cycle and cost it with the dated price history."""

from __future__ import annotations

import csv
import io
from datetime import datetime, timezone

from . import cycles
from .config import GROUPINGS
from .pricing import PriceBook, cost_detail, normalise_model
from .timeutil import parse_ts, utcnow

TOKEN_COLS = ["input_tokens", "cache_write_5m", "cache_write_1h", "cache_read", "output_tokens",
              "web_search_requests"]
CHAT_PROJECT = "(Claude.ai chats)"


def _group(r: dict, by: str) -> str:
    if by == "project":
        return CHAT_PROJECT if r["source"] == "chat" else (r.get("project") or "(unknown)")
    return normalise_model(r["model"])  # dated snapshot ids share a line with their model


def build(rows, book: PriceBook, start_day: int, tz, account: str | None = None,
          by: str = "model") -> list[dict]:
    """Return one dict per cycle (newest first) with per-(source, account, model or project) lines."""
    return build_all(rows, book, start_day, tz, account, (by,))[by]


def build_all(rows, book: PriceBook, start_day: int, tz, account: str | None = None,
              groupings: tuple[str, ...] = GROUPINGS) -> dict[str, list[dict]]:
    """build() for several groupings at once: each request is read, dated and costed only once."""
    for by in groupings:
        if by not in GROUPINGS:
            raise ValueError(f"unknown grouping {by!r}; use one of {', '.join(GROUPINGS)}")
    cyc: dict[tuple, dict] = {}
    current = None  # the cycle of the previous request: usually the next one's too
    for r in rows:
        r = dict(r)
        if account and r["account"] != account:
            continue
        ts = parse_ts(r["ts"])
        if current is None or not current["from"] <= ts < current["to"]:
            start, end = cycles.cycle_for(ts, start_day, tz)
            current = cyc.setdefault((start, end), {
                "start": start, "end": end, "lines": {by: {} for by in groupings}, "warnings": set(), "days": {},
                "from": start.astimezone(timezone.utc), "to": end.astimezone(timezone.utc)})
        c = current
        local_day = (ts.astimezone(tz) if tz is not None else ts.astimezone()).date()
        day = c["days"].get(local_day)
        if day is None:
            day = c["days"][local_day] = {"requests": 0, "cost_low": 0.0, "cost_high": 0.0}
        day["requests"] += 1
        low, warn, priced_as = cost_detail(r, book, when=ts)
        if warn:
            c["warnings"].add(warn)
        high = low
        if low is not None:
            if r["estimated"]:
                high = cost_detail(r, book, treat_cache_as_input=True, when=ts)[0]
            day["cost_low"] += low
            day["cost_high"] += high
        for by, lines in c["lines"].items():
            group = _group(r, by)
            key = (r["source"], r["account"], group)
            line = lines.get(key)
            if line is None:
                line = lines[key] = dict(
                    source=r["source"], account=r["account"], group=group, requests=0,
                    cost_low=0.0, cost_high=0.0, unpriced=0, price_estimated=0, estimated_cost=0.0,
                    **{k: 0 for k in TOKEN_COLS})
            line["requests"] += 1
            for k in TOKEN_COLS:
                line[k] += r[k] or 0
            if low is None:
                line["unpriced"] += 1
                continue
            if priced_as:  # a model with no price of its own, costed like its nearest relative
                line["price_estimated"] += 1
                line["estimated_cost"] += low
            line["cost_low"] += low
            line["cost_high"] += high
    newest_first = sorted(cyc.values(), key=lambda c: c["start"], reverse=True)
    return {by: [_finish(c, by, book) for c in newest_first] for by in groupings}


def _finish(c: dict, by: str, book: PriceBook) -> dict:
    lines = sorted(c["lines"][by].values(), key=lambda l: (l["source"], l["account"], -l["cost_high"]))
    return {
        "start": c["start"], "end": c["end"], "label": cycles.label(c["start"], c["end"]), "lines": lines, "by": by,
        "days": c["days"],
        "warnings": sorted(c["warnings"]),
        "price_changes": book.changes_between(c["start"], c["end"]),
        "cost_low": sum(l["cost_low"] for l in lines),
        "cost_high": sum(l["cost_high"] for l in lines),
        # Requests costed at a related model's price, and requests with no price at all (cost not counted).
        "price_estimated": sum(l["price_estimated"] for l in lines),
        "estimated_cost": sum(l["estimated_cost"] for l in lines),
        "unpriced": sum(l["unpriced"] for l in lines),
    }


def _fmt_tokens(n: int) -> str:
    return f"{n:,}"


def _money(lo: float, hi: float) -> str:
    return f"${lo:,.2f}" if abs(hi - lo) < 0.005 else f"${lo:,.2f} - ${hi:,.2f}"


def _times(value: float, price: float) -> str:
    return cycles.fmt_times(value / price) if price else "-"


def price_notes(c: dict) -> list[str]:
    """Plain sentences about usage whose model has no price of its own, for the report and the page."""
    notes = []
    if c.get("price_estimated"):
        notes.append(f"{c['price_estimated']:,} requests (about ${c['estimated_cost']:,.2f}) are for models with no "
                     "listed price yet and are costed at the nearest known version of the same model family: "
                     "an estimate.")
    if c.get("unpriced"):
        notes.append(f"{c['unpriced']:,} requests are for models with no price at all and are not in the cost.")
    return notes


def render_text(cycles_data: list[dict], book: PriceBook, cfg: dict, now: datetime | None = None) -> str:
    now = now or utcnow()
    seat = book.other("enterprise_seat_usd_per_month", now.isoformat())
    min_seats = book.other("enterprise_min_seats", now.isoformat()) or 0
    ent = cfg.get("enterprise", {})
    sub = cfg.get("subscription") or {}
    sub_price = sub.get("usd_per_month")
    buf = io.StringIO()
    w = buf.write
    if not cycles_data:
        return "No usage recorded yet. Run `claude-api-cost scan` (and `import-chat`) first.\n"
    for c in cycles_data:
        by = c.get("by", "model")
        width = min(max([len(by) + 2] + [len(l["group"]) + 2 for l in c["lines"]]), 44)
        w(f"\n=== Billing cycle {c['label']} ===\n")
        hdr = f"{'Source':<12}{'Account':<10}{by.capitalize():<{width}}{'Requests':>9}{'Input':>14}" \
              f"{'Cache write':>14}{'Cache read':>16}{'Output':>13}  Cost (API list price)\n"
        w(hdr)
        w("-" * (len(hdr) + 10) + "\n")
        for l in c["lines"]:
            src = "Code" if l["source"] == "claude_code" else "Chat (est.)"
            cost = _money(l["cost_low"], l["cost_high"]) + (f"  [{l['unpriced']} unpriced]" if l["unpriced"] else "") \
                + (f"  [{l['price_estimated']} at a related model's price]" if l["price_estimated"] else "")
            group = l["group"] if len(l["group"]) < width else "…" + l["group"][-(width - 3):]
            w(f"{src:<12}{l['account'][:9]:<10}{group:<{width}}{l['requests']:>9,}"
              f"{_fmt_tokens(l['input_tokens']):>14}{_fmt_tokens(l['cache_write_5m'] + l['cache_write_1h']):>14}"
              f"{_fmt_tokens(l['cache_read']):>16}{_fmt_tokens(l['output_tokens']):>13}  {cost}\n")
        code = sum(l["cost_low"] for l in c["lines"] if l["source"] == "claude_code")
        chat_lo = sum(l["cost_low"] for l in c["lines"] if l["source"] == "chat")
        chat_hi = sum(l["cost_high"] for l in c["lines"] if l["source"] == "chat")
        w(f"\nClaude Code (exact tokens):        {_money(code, code)}\n")
        if chat_hi:
            w(f"Claude.ai chat (estimated tokens): {_money(chat_lo, chat_hi)}"
              "   (low = earlier context cached, high = no caching)\n")
        w(f"Total at API list prices:          {_money(c['cost_low'], c['cost_high'])}\n")
        lo, hi = c["cost_low"], c["cost_high"]
        basis = "this cycle"
        if c["start"] <= now < c["end"]:
            elapsed = (now - c["start"]).total_seconds()
            length = (c["end"] - c["start"]).total_seconds()
            f = cycles.projection_factor(elapsed, length)
            if f is None:
                basis = "so far this cycle"
                w(f"Projected full cycle: not shown yet ({elapsed / 86400:.1f} of {length / 86400:.0f} days so far; "
                  f"too early to say, it starts around day {cycles.projection_starts(length / 86400)})\n")
            else:
                lo, hi = lo * f, hi * f
                basis = "projected"
                w(f"Projected full cycle (linear, {elapsed / 86400:.1f} of {length / 86400:.0f} days so far): "
                  f"{_money(lo, hi)}\n")
        if sub_price:
            plan = sub.get("plan") or "subscription"
            ratio = _times(lo, sub_price) if abs(hi - lo) < 0.005 else \
                f"{_times(lo, sub_price)} - {_times(hi, sub_price)}"
            w(f"Your {plan}: ${sub_price:,.2f} per cycle. The same usage at API list prices: "
              f"{_money(lo, hi)} {basis}, {ratio} what you pay"
              + ("" if chat_hi else " (Claude Code only; chat not imported)") + "\n")
        if seat:
            seats = max(int(ent.get("seats", 0)), int(min_seats))
            mult = float(ent.get("usage_multiplier", 1.0))
            seat_cost = seats * seat
            w(f"Enterprise, per person: ${seat:,.2f} seat + {_money(lo, hi)} usage = "
              f"{_money(seat + lo, seat + hi)} {basis}\n")
            w(f"Enterprise, whole organisation: {seats} seats × ${seat:,.2f} = ${seat_cost:,.2f}"
              f" + usage {_money(lo * mult, hi * mult)} (×{mult:g}) = "
              f"{_money(seat_cost + lo * mult, seat_cost + hi * mult)}\n")
        for note in price_notes(c):
            w(f"NOTE: {note}\n")
        if c["price_changes"]:
            w("Price changes during this cycle (costs use the price in effect at each request):\n")
            for e in c["price_changes"]:
                what = e.get("model") or e.get("name")
                w(f"  {e['effective_from']}  {what}\n")
        for warn in c["warnings"]:
            w(f"WARNING: {warn}\n")
    return buf.getvalue()


def render_csv(cycles_data: list[dict]) -> str:
    buf = io.StringIO()
    by = cycles_data[0].get("by", "model") if cycles_data else "model"
    cols = ["cycle_start", "cycle_end", "source", "account", by, "requests", *TOKEN_COLS,
            "cost_usd_low", "cost_usd_high", "unpriced_requests",
            "price_estimated_requests"]
    wr = csv.writer(buf)
    wr.writerow(cols)
    for c in cycles_data:
        for l in c["lines"]:
            wr.writerow([f"{c['start']:%Y-%m-%d}", f"{c['end']:%Y-%m-%d}", l["source"], l["account"], l["group"],
                         l["requests"], *[l[k] for k in TOKEN_COLS], f"{l['cost_low']:.6f}",
                         f"{l['cost_high']:.6f}", l["unpriced"], l["price_estimated"]])
    return buf.getvalue()
