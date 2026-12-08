"""The live report: one self-contained HTML page covering the kept billing cycles.

The page is rewritten in place on every refresh (never one file per run) and
reloads itself, so an open browser tab stays current. It runs no JavaScript and
loads nothing from the network: its Content-Security-Policy blocks scripts and
remote resources, and every value taken from the data is HTML-escaped.
"""

from __future__ import annotations

import html
import math
import os
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path

from . import cycles
from .report import price_notes

TOP_PROJECTS = 12


def _e(value) -> str:
    return html.escape(str(value), quote=True)


def _usd(v: float) -> str:
    return f"${v:,.2f}"


def _usd_range(lo: float, hi: float) -> str:
    return _usd(lo) if abs(hi - lo) < 0.005 else f"{_usd(lo)} to {_usd(hi)}"


def _compact(n: float) -> str:
    for div, suffix in ((1e9, "B"), (1e6, "M"), (1e3, "K")):
        if abs(n) >= div:
            v = n / div
            return f"{v:.{2 if v < 10 else 1 if v < 100 else 0}f}{suffix}"
    return f"{n:,.0f}"


def _axis_usd(v: float) -> str:
    return f"${v:,.0f}" if v >= 10 or v == 0 else f"${v:,.2f}".rstrip("0").rstrip(".")


def _day_label(d: date) -> str:
    return f"{d.day} {d:%b}"


def _span(start: datetime, end: datetime) -> str:
    last = (end - timedelta(days=1)).date()
    first = start.date()
    if first.year == last.year:
        head = f"{first.day} {first:%b}" if first.month != last.month else f"{first.day}"
        return f"{head} – {last.day} {last:%b %Y}"
    return f"{first.day} {first:%b %Y} – {last.day} {last:%b %Y}"


def _nice_scale(v: float) -> tuple[float, float]:
    """A clean axis maximum and tick step for values up to v (about four ticks)."""
    if v <= 0:
        return 1.0, 0.25
    raw = v / 4
    mag = 10 ** math.floor(math.log10(raw))
    step = next(m * mag for m in (1, 2, 2.5, 5, 10) if m * mag >= raw)
    return step * math.ceil(v / step - 1e-9), step


def _bar(x: float, y: float, w: float, h: float) -> str:
    """A column with a 4px rounded data end, square at the baseline."""
    r = min(4.0, w / 2, h)
    return (f'<path class="bar" d="M{x:.1f},{y + h:.1f}V{y + r:.1f}A{r:.1f},{r:.1f} 0 0 1 {x + r:.1f},{y:.1f}'
            f'H{x + w - r:.1f}A{r:.1f},{r:.1f} 0 0 1 {x + w:.1f},{y + r:.1f}V{y + h:.1f}Z"/>')


def daily_chart(days: dict, first: date, n_days: int, today: date | None, label: str) -> str:
    W, H, L, R, T, B = 720, 210, 52, 8, 22, 28
    pw, ph = W - L - R, H - T - B
    band = pw / n_days
    bw = min(24.0, band - 4)
    dates = [first + timedelta(i) for i in range(n_days)]
    vals = [days.get(d, {}).get("cost_low", 0.0) for d in dates]
    top, step = _nice_scale(max(vals, default=0))
    out = [f'<svg class="chart" viewBox="0 0 {W} {H}" role="img" aria-label="{_e(label)}">']
    k = 0
    while k * step <= top + 1e-9:
        yy = T + ph - (k * step / top) * ph
        out.append(f'<line class="{"base" if k == 0 else "grid"}" x1="{L}" x2="{W - R}" y1="{yy:.1f}" y2="{yy:.1f}"/>')
        out.append(f'<text class="tick" x="{L - 8}" y="{yy + 4:.1f}" text-anchor="end">{_e(_axis_usd(k * step))}</text>')
        k += 1
    peak = max(range(n_days), key=lambda i: vals[i]) if any(vals) else None
    for i, d in enumerate(dates):
        info = days.get(d)
        x0 = L + i * band
        if today is not None and d > today:
            tip = f"{d:%a} {_day_label(d)}: still to come"
        elif not info:
            tip = f"{d:%a} {_day_label(d)}: no usage"
        else:
            tip = f"{d:%a} {_day_label(d)}: {_usd_range(info['cost_low'], info['cost_high'])}, {info['requests']:,} requests"
        out.append(f'<g class="day"><title>{_e(tip)}</title>'
                   f'<rect class="hit" x="{x0:.1f}" y="{T}" width="{band:.1f}" height="{ph}"/>')
        if vals[i] > 0:
            h = max(ph * vals[i] / top, 1.0)
            out.append(_bar(x0 + (band - bw) / 2, T + ph - h, bw, h))
            if i == peak:
                out.append(f'<text class="peak" x="{x0 + band / 2:.1f}" y="{T + ph - h - 6:.1f}" '
                           f'text-anchor="middle">{_e(_usd(vals[i]))}</text>')
        out.append("</g>")
        if i == 0 or d.day == 1 or (d.day % 5 == 0 and d.day < 30 and i < n_days - 1):
            text = _day_label(d) if (i == 0 or d.day == 1) else str(d.day)
            cls = "tick today" if d == today else "tick"
            out.append(f'<text class="{cls}" x="{x0 + band / 2:.1f}" y="{H - 8}" text-anchor="middle">{_e(text)}</text>')
    out.append("</svg>")
    return "".join(out)


def _daily_table(days: dict, first: date, n_days: int, today: date | None) -> str:
    rows = []
    for i in range(n_days):
        d = first + timedelta(i)
        if today is not None and d > today:
            break
        info = days.get(d)
        cost = _usd_range(info["cost_low"], info["cost_high"]) if info else "–"
        reqs = f"{info['requests']:,}" if info else "–"
        rows.append(f'<tr><th scope="row">{_e(f"{d:%a} {_day_label(d)}")}</th>'
                    f'<td class="num">{_e(reqs)}</td><td class="num">{_e(cost)}</td></tr>')
    return ('<details><summary>Daily figures</summary><table class="data"><thead><tr><th scope="col">Day</th>'
            '<th scope="col" class="num">Requests</th><th scope="col" class="num">Cost</th></tr></thead>'
            f'<tbody>{"".join(rows)}</tbody></table></details>')


def _name(line: dict, many_accounts: bool, mark_chat: bool = True) -> str:
    name = line["group"]
    if mark_chat and line["source"] == "chat":
        name += " (chat, estimated)"
    return f"{line['account']} · {name}" if many_accounts else name


def _projects(lines: list[dict], many_accounts: bool) -> str:
    lines = sorted(lines, key=lambda l: -l["cost_high"])
    shown, rest = lines[:TOP_PROJECTS], lines[TOP_PROJECTS:]
    rows = [(_name(l, many_accounts, mark_chat=False), l["cost_low"], l["cost_high"], l["requests"]) for l in shown]
    if rest:
        rows.append((f"{len(rest)} other project{'s' if len(rest) > 1 else ''}", sum(l["cost_low"] for l in rest),
                     sum(l["cost_high"] for l in rest), sum(l["requests"] for l in rest)))
    peak = max((r[2] for r in rows), default=0) or 1
    body = "".join(
        f'<tr><th scope="row" title="{_e(n)}">{_e(n)}</th>'
        f'<td class="meter-cell"><span class="meter"><span style="width:{max(hi / peak * 100, 0.5):.1f}%"></span></span></td>'
        f'<td class="num">{_e(_usd_range(lo, hi))}</td><td class="num">{req:,}</td></tr>'
        for n, lo, hi, req in rows)
    return ('<table class="data projects"><thead><tr><th scope="col">Project</th><th scope="col"><span class="sr">Share</span></th>'
            '<th scope="col" class="num">Cost</th><th scope="col" class="num">Requests</th></tr></thead>'
            f'<tbody>{body}</tbody></table>')


def _models(lines: list[dict], many_accounts: bool) -> str:
    body = "".join(
        f'<tr><th scope="row">{_e(_name(l, many_accounts))}</th><td class="num">{l["requests"]:,}</td>'
        f'<td class="num">{_compact(l["input_tokens"])}</td>'
        f'<td class="num">{_compact(l["cache_write_5m"] + l["cache_write_1h"])}</td>'
        f'<td class="num">{_compact(l["cache_read"])}</td><td class="num">{_compact(l["output_tokens"])}</td>'
        f'<td class="num">{_e(_usd_range(l["cost_low"], l["cost_high"]))}'
        + (f' <span class="flag">{l["unpriced"]:,} unpriced</span>' if l["unpriced"] else "")
        + (f' <span class="flag" title="No price of its own: costed at the nearest known version of the same model family">'
           f'{l["price_estimated"]:,} estimated</span>' if l.get("price_estimated") else "") + "</td></tr>"
        for l in sorted(lines, key=lambda l: -l["cost_high"]))
    return ('<table class="data"><thead><tr><th scope="col">Model</th><th scope="col" class="num">Requests</th>'
            '<th scope="col" class="num">Input</th><th scope="col" class="num">Cache write</th>'
            '<th scope="col" class="num">Cache read</th><th scope="col" class="num">Output</th>'
            f'<th scope="col" class="num">Cost</th></tr></thead><tbody>{body}</tbody></table>')


def _tile(label: str, value: str, caption: str) -> str:
    return (f'<div class="tile"><div class="tile-label">{_e(label)}</div>'
            f'<div class="tile-value">{_e(value)}</div><div class="tile-caption">{_e(caption)}</div></div>')


def render(windows, by_model, by_project, book, cfg: dict, now: datetime, tz,
           notes: list[str], refresh_seconds: int = 60) -> str:
    """windows: [(start, end)] newest first; by_model / by_project: report.build() output."""
    models = {c["start"]: c for c in by_model}
    projects = {c["start"]: c for c in by_project}
    local_now = now.astimezone(tz) if tz is not None else now.astimezone()
    sub = cfg.get("subscription") or {}
    plan, price = sub.get("plan") or "subscription", sub.get("usd_per_month")
    seat = book.other("enterprise_seat_usd_per_month", now.isoformat())
    accounts = {l["account"] for c in by_model for l in c["lines"]}
    has_chat = any(l["source"] == "chat" for c in by_model for l in c["lines"])

    figures = []
    for start, end in windows:
        m = models.get(start, {"lines": [], "days": {}, "cost_low": 0.0, "cost_high": 0.0, "warnings": []})
        lo, hi = m["cost_low"], m["cost_high"]
        current = start <= now < end
        length = (end - start).total_seconds()
        elapsed = min(max((now - start).total_seconds(), 1.0), length)
        # None while it is too early in the cycle for a projection to mean anything.
        f = cycles.projection_factor(elapsed, length) if current else 1.0
        figures.append(dict(start=start, end=end, m=m, p=projects.get(start, {"lines": []}), lo=lo, hi=hi,
                            current=current, proj_lo=None if f is None else lo * f,
                            proj_hi=None if f is None else hi * f,
                            day_no=int(elapsed // 86400) + 1, n_days=round(length / 86400)))

    cur = figures[0]
    w = []
    w.append(f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<meta name="referrer" content="no-referrer">
<meta http-equiv="refresh" content="{int(refresh_seconds)}">
<title>{_e(f"Claude API cost · {_usd(cur['lo'])} this cycle")}</title>
<style>{CSS}</style>
</head>
<body>
<main class="viz-root">
<header>
<h1>Claude API cost</h1>
<p class="sub">{_e(" · ".join(x for x in (sub.get("plan"), f"Updated {local_now.day} {local_now:%b %Y, %H:%M}", f"refreshes every {_every(refresh_seconds)}") if x))}</p>
</header>
""")
    projected = cur["proj_lo"] is not None
    p_lo, p_hi = (cur["proj_lo"], cur["proj_hi"]) if projected else (cur["lo"], cur["hi"])
    ratio = cycles.fmt_times((cur["proj_lo"] if projected else cur["lo"]) / price) if price else None
    soon = f"projection starts around day {cycles.projection_starts(cur['n_days'])}"
    hero_sub = (f"Day {cur['day_no']} of {cur['n_days']} · "
                + (f"projected {_usd_range(p_lo, p_hi)} for the cycle" if projected else soon)
                + (f" · {ratio} what you pay for {plan}{'' if projected else ' so far'}" if price else ""))
    notes_html = "".join(f'<div class="hero-sub flag">{_e(n)}</div>\n' for n in price_notes(models.get(cur["start"], {})))
    w.append(f"""<section class="hero card">
<div class="tile-label">This cycle at API list prices · {_e(_span(cur['start'], cur['end']))}</div>
<div class="hero-value">{_e(_usd_range(cur['lo'], cur['hi']))}</div>
<div class="hero-sub">{_e(hero_sub)}</div>
{notes_html}</section>
<section class="tiles">
""")
    w.append(_tile("Projected for this cycle", _usd_range(p_lo, p_hi) if projected else "Too early",
                   f"straight-line projection, day {cur['day_no']} of {cur['n_days']}" if projected else soon))
    if price:
        w.append(_tile(f"Value against {plan}", ratio,
                       f"projected API price ÷ {_usd(price)} a month" if projected
                       else f"API price so far ÷ {_usd(price)} a month"))
    if seat:
        w.append(_tile("Enterprise, per person", _usd_range(seat + p_lo, seat + p_hi),
                       f"{_usd(seat)} seat + usage at API rates, " + ("projected" if projected else "so far")))
    if len(figures) > 1:
        prev = figures[1]
        w.append(_tile("Previous cycle", _usd_range(prev["lo"], prev["hi"]), _span(prev["start"], prev["end"])))
    w.append("</section>\n")

    many = len(accounts) > 1
    for fig in figures:
        m, p = fig["m"], fig["p"]
        first = fig["start"].date()
        today = local_now.date() if fig["current"] else None
        reqs = sum(l["requests"] for l in m["lines"])
        status = f"current · day {fig['day_no']} of {fig['n_days']}" if fig["current"] else "complete"
        summary = f"{_usd_range(fig['lo'], fig['hi'])} at API list prices · {reqs:,} requests"
        if price:
            projected_now = fig["current"] and fig["proj_lo"] is not None
            basis = fig["proj_lo"] if projected_now else fig["lo"]
            summary += f" · {cycles.fmt_times(basis / price)} {plan}" + (
                " (projected)" if projected_now else " (so far)" if fig["current"] else "")
        w.append(f"""<section class="cycle">
<h2>{_e(_span(fig['start'], fig['end']))} <span class="badge">{_e(status)}</span></h2>
<p class="sub">{_e(summary)}</p>
<div class="card"><h3>Daily cost at API list prices</h3>
{daily_chart(m['days'], first, fig['n_days'], today, f"Daily cost, {_span(fig['start'], fig['end'])}")}
{_daily_table(m['days'], first, fig['n_days'], today)}</div>
""")
        if m["lines"]:
            w.append(f'<div class="card"><h3>By project</h3>{_projects(p["lines"], many)}</div>\n')
            w.append(f'<div class="card"><h3>By model</h3>{_models(m["lines"], many)}</div>\n')
        else:
            w.append('<div class="card"><p class="sub">No usage recorded in this cycle.</p></div>\n')
        for warn in m.get("warnings", []):
            w.append(f'<p class="warn">Warning: {_e(warn)}</p>\n')
        w.append("</section>\n")

    last = book.hist.get("last_successful_check")
    foot = [
        "Costs are what the same tokens would cost at Anthropic's API list prices, not what you pay. "
        "Claude Code token counts are exact"
        + (", Claude.ai chat counts are estimates." if has_chat else "; Claude.ai chat is not included (run import-chat)."),
        f"Prices last confirmed against Anthropic's pricing pages: {last[:10] if last else 'never (built-in prices)'}.",
        f"Only the last {len(windows)} billing cycles are kept; older usage is deleted automatically.",
    ]
    w.append('<footer>' + "".join(f"<p>{_e(t)}</p>" for t in foot)
             + "".join(f'<p class="warn">{_e(n)}</p>' for n in notes) + "</footer>\n</main>\n</body>\n</html>\n")
    return "".join(w)


def current_summary(windows, by_model, cfg: dict, now: datetime) -> dict:
    """The current cycle's headline figures, for the menu bar and the status line."""
    start, end = windows[0]
    c = next((c for c in by_model if c["start"] == start), None)
    lo, hi = (c["cost_low"], c["cost_high"]) if c else (0.0, 0.0)
    length = (end - start).total_seconds()
    f = cycles.projection_factor((now - start).total_seconds(), length)  # None: too early to project
    sub = cfg.get("subscription") or {}
    price = sub.get("usd_per_month")
    return {
        "cycle": _span(start, end),
        "cost": round(lo, 2), "cost_high": round(hi, 2),
        # null until enough of the cycle has passed for a projection to mean anything
        "projected": None if f is None else round(lo * f, 2),
        "projected_high": None if f is None else round(hi * f, 2),
        "plan": sub.get("plan"), "plan_usd": price,
        # projected cost / plan price (null when not projected); ratio_so_far uses the cost so far
        "ratio": round(lo * f / price, 3) if price and f else None,
        "ratio_so_far": round(lo / price, 3) if price else None,
        # requests costed at a related model's price (an estimate) and requests with no price (not counted)
        "estimated_requests": c.get("price_estimated", 0) if c else 0,
        "estimated_cost": round(c.get("estimated_cost", 0.0), 2) if c else 0.0,
        "unpriced_requests": c.get("unpriced", 0) if c else 0,
        "generated_at": int(now.timestamp()),
    }


def _every(seconds: int) -> str:
    if seconds % 60 == 0:
        mins = seconds // 60
        return "minute" if mins == 1 else f"{mins} minutes"
    return f"{seconds} seconds"


def write_atomic(path: Path, text: str) -> None:
    """Replace the file in one step (an open tab never reads half a page), readable only by you."""
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")  # unique per writer
    tmp.unlink(missing_ok=True)  # one left by a crashed run with this pid (a link is removed, not followed)
    # O_EXCL (and O_NOFOLLOW): a new file of our own, never one put there in the meantime.
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    replace(tmp, path)


def replace(tmp: Path, path: Path) -> None:
    """os.replace, retried briefly on Windows, where a reader holding the file open blocks it."""
    for attempt in range(40):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if sys.platform != "win32" or attempt == 39:
                tmp.unlink(missing_ok=True)
                raise
            time.sleep(0.05)


CSS = """
.viz-root{color-scheme:light;--page:#f9f9f9;--surface-1:#ffffff;--text-primary:#191919;--text-secondary:#666666;
--series-1:#257de0;--series-hover:#519ced;--track:#e7f0fb;--grid:#e7e7e7;--axis:#c2c2c2;--ring:rgba(11,11,11,.10);--warn:#8a5a00}
@media (prefers-color-scheme:dark){.viz-root{color-scheme:dark;--page:#0b0b0b;--surface-1:#191919;--text-primary:#efefef;
--text-secondary:#9c9c9c;--series-1:#338ced;--series-hover:#6aabf1;--track:#1d2a3a;--grid:#303030;--axis:#474747;
--ring:rgba(255,255,255,.10);--warn:#fbb315}}
*{box-sizing:border-box}
html,body{margin:0;background:#f9f9f9}
@media (prefers-color-scheme:dark){html,body{background:#0b0b0b}}
.viz-root{font:15px/1.45 system-ui,-apple-system,"Segoe UI",sans-serif;color:var(--text-primary);background:var(--page);
max-width:1040px;margin:0 auto;padding:28px 20px 40px}
h1{font-size:22px;margin:0 0 2px;font-weight:650}
h2{font-size:18px;margin:34px 0 2px;font-weight:650}
h3{font-size:14px;margin:0 0 10px;font-weight:600;color:var(--text-secondary)}
.sub{color:var(--text-secondary);margin:0 0 12px}
.card{background:var(--surface-1);border-radius:12px;box-shadow:0 0 0 1px var(--ring);padding:16px 18px;margin:12px 0}
.hero{padding:20px 22px}
.hero-value{font-size:52px;font-weight:650;line-height:1.1;margin:6px 0 4px}
.hero-sub{color:var(--text-secondary)}
.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:12px}
.tile{background:var(--surface-1);border-radius:12px;box-shadow:0 0 0 1px var(--ring);padding:14px 16px}
.tile-label{color:var(--text-secondary);font-size:13px}
.tile-value{font-size:24px;font-weight:650;margin:4px 0 2px}
.tile-caption{color:var(--text-secondary);font-size:12.5px}
.badge{font-size:12px;font-weight:500;color:var(--text-secondary);border:1px solid var(--grid);border-radius:999px;
padding:2px 8px;vertical-align:3px;margin-left:6px}
.chart{width:100%;height:auto;display:block}
.chart .grid{stroke:var(--grid);stroke-width:1}
.chart .base{stroke:var(--axis);stroke-width:1}
.chart .tick{fill:var(--text-secondary);font-size:11px;font-variant-numeric:tabular-nums}
.chart .tick.today{fill:var(--text-primary);font-weight:650}
.chart .peak{fill:var(--text-primary);font-size:11.5px;font-weight:600}
.chart .hit{fill:transparent}
.chart .bar{fill:var(--series-1)}
.chart .day:hover .bar{fill:var(--series-hover)}
table.data{width:100%;border-collapse:collapse;font-size:13.5px}
table.data th,table.data td{padding:6px 8px;border-top:1px solid var(--grid);text-align:left;vertical-align:middle}
table.data thead th{border-top:0;color:var(--text-secondary);font-weight:500;font-size:12.5px}
table.data tbody th{font-weight:500;max-width:340px;overflow-wrap:anywhere}
.num{text-align:right!important;font-variant-numeric:tabular-nums;white-space:nowrap}
.projects .meter-cell{width:38%}
.meter{display:block;height:8px;border-radius:4px;background:var(--track);overflow:hidden}
.meter>span{display:block;height:100%;border-radius:4px;background:var(--series-1)}
details{margin-top:10px}
summary{cursor:pointer;color:var(--text-secondary);font-size:13px}
details table{margin-top:6px;max-width:420px}
.flag,.warn{color:var(--warn)}
.sr{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0)}
footer{margin-top:30px;color:var(--text-secondary);font-size:12.5px}
footer p{margin:4px 0}
@media (forced-colors:active){.chart .bar,.meter>span{fill:CanvasText;background:CanvasText}}
"""
