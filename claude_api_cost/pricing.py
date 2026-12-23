"""Dated price history built from Anthropic's official pricing pages.

Sources (official, public):
  * https://platform.claude.com/docs/en/about-claude/pricing.md  - API token prices
  * https://claude.com/pricing                                   - Enterprise seat price

There is no machine-readable pricing API, so the pages are parsed. Every price
entry has an `effective_from` timestamp. When a check finds a price that differs
from the latest entry, a new entry is appended with `effective_from` = time of
detection (you can edit it in price_history.json if Anthropic announced a
different effective date). Usage is always costed with the entry that was in
effect at the time of each request.

If a page cannot be fetched or does not parse as expected, the history is left
unchanged and a warning is shown - prices are never guessed.
"""

from __future__ import annotations

import html
import json
import re
import shutil
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import NamedTuple

from .timeutil import parse_ts, to_iso, utcnow

API_PRICING_URL = "https://platform.claude.com/docs/en/about-claude/pricing.md"
PLAN_PRICING_URL = "https://claude.com/pricing"
BEGINNING = "1970-01-01T00:00:00.000Z"
RATE_FIELDS = ["input", "cache_write_5m", "cache_write_1h", "cache_read", "output",
               "fast_input", "fast_output"]


# --------------------------------------------------------------------------- parsing

def _money(cell: str) -> float | None:
    m = re.search(r"\$\s*([\d,]+(?:\.\d+)?)", cell)
    return float(m.group(1).replace(",", "")) if m else None


def _clean_name(cell: str) -> str:
    cell = re.sub(r"<[^>]+>.*?</[^>]+>", "", cell)          # <sup>..</sup>
    cell = re.sub(r"\(\[.*?\]\(.*?\)\)", "", cell)          # ([text](link))
    cell = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", cell)    # [text](link)
    return cell.strip()


def model_id_from_name(name: str) -> str | None:
    """'Claude Opus 5.5' -> 'claude-opus-5-5'. Returns None if not a model name."""
    name = re.sub(r"\(.*?\)", "", name).strip()
    m = re.fullmatch(r"Claude\s+([A-Za-z]+)\s+(\d+(?:\.\d+)*)", name)
    if not m:
        return None
    return f"claude-{m.group(1).lower()}-{m.group(2).replace('.', '-')}"


def _tables_after(md: str, heading: str) -> list[list[str]]:
    """Rows (as cell lists) of the first markdown table after a heading."""
    idx = md.find(heading)
    if idx < 0:
        return []
    rows, started = [], False
    for line in md[idx:].splitlines()[1:]:
        s = line.strip()
        if s.startswith("|"):
            started = True
            cells = [c.strip() for c in s.strip("|").split("|")]
            if all(re.fullmatch(r":?-+:?", c) for c in cells if c):
                continue
            rows.append(cells)
        elif started:
            break
    return rows[1:]  # drop header row


def parse_api_pricing(md: str) -> dict:
    """Parse the API pricing page. Raises ValueError if the layout is not recognised."""
    models: dict[tuple[str, int], dict] = {}
    for cells in _tables_after(md, "## Model pricing"):
        if len(cells) < 6:
            continue
        raw = _clean_name(cells[0])
        mid = model_id_from_name(raw)
        vals = [_money(c) for c in cells[1:6]]
        if not mid or any(v is None for v in vals):
            continue
        tier = 0
        over = re.search(r"over\s+([\d,]+)\s+tokens", raw)
        if over:
            tier = int(over.group(1).replace(",", "")) + 1
        models[(mid, tier)] = dict(zip(RATE_FIELDS[:5], vals), model=mid, tier_min_prompt_tokens=tier)

    fast = {}
    for cells in _tables_after(md, "### Fast mode pricing"):
        if len(cells) < 3:
            continue
        fi, fo = _money(cells[1]), _money(cells[2])
        for part in _clean_name(cells[0]).split(" / "):
            mid = model_id_from_name(part.strip())
            if mid and fi is not None and fo is not None:
                fast[mid] = (fi, fo)
    for (mid, _tier), rec in models.items():
        fi, fo = fast.get(mid, (None, None))
        rec["fast_input"], rec["fast_output"] = fi, fo

    other = {}
    m = re.search(r"web search costs \*\*\$([\d.]+) USD per ([\d,]+) searches", md)
    if m:
        other["web_search_per_search"] = float(m.group(1)) / int(m.group(2).replace(",", ""))
    m = re.search(r"US-only inference.*?incurs a ([\d.]+)x multiplier", md, re.S)
    if m:
        other["us_inference_multiplier"] = float(m.group(1))

    if len(models) < 5 or "web_search_per_search" not in other or "us_inference_multiplier" not in other:
        raise ValueError(
            "API pricing page layout not recognised (found "
            f"{len(models)} model rows, extras={sorted(other)}); history left unchanged"
        )
    return {"models": list(models.values()), "other": other}


def parse_plan_pricing(page_html: str) -> dict:
    """Extract Enterprise seat price and minimum seats from claude.com/pricing."""
    t = re.sub(r"<script.*?</script>|<style.*?</style>", " ", page_html, flags=re.S)
    t = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", t)))
    m = re.search(
        r"Seat price \+ usage at API rates\s*US\$\s*([\d.]+)\s*/seat/month[^.]*?(\d+)\s*seat minimum", t
    )
    if not m:
        raise ValueError("Enterprise price not found on claude.com/pricing; history left unchanged")
    return {"enterprise_seat_usd_per_month": float(m.group(1)),
            "enterprise_min_seats": float(m.group(2))}


MAX_PAGE_BYTES = 10_000_000


def fetch(url: str, timeout: int = 30) -> str:
    if not url.startswith("https://"):
        raise ValueError(f"refusing to fetch prices over an unencrypted connection: {url}")
    import urllib.request  # slow to load, and needed once a day
    req = urllib.request.Request(url, headers={"User-Agent": "claude-api-cost"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        body = r.read(MAX_PAGE_BYTES + 1)
    if len(body) > MAX_PAGE_BYTES:
        raise ValueError(f"{url} is larger than {MAX_PAGE_BYTES:,} bytes; not parsed")
    return body.decode("utf-8", errors="replace")


# --------------------------------------------------------------------------- history

def history_path(ddir: Path) -> Path:
    return ddir / "price_history.json"


def load_history(ddir: Path) -> dict:
    p = history_path(ddir)
    if not p.exists():
        from importlib import resources
        ddir.mkdir(parents=True, exist_ok=True)
        with resources.files(__package__).joinpath("price_seed.json").open("rb") as src, \
                p.open("wb") as dst:
            shutil.copyfileobj(src, dst)
    return json.loads(p.read_text(encoding="utf-8"))


def save_history(ddir: Path, hist: dict) -> None:
    p = history_path(ddir)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(hist, indent=2) + "\n", encoding="utf-8")
    tmp.replace(p)


def _latest(entries: list[dict], match) -> dict | None:
    cands = [e for e in entries if match(e)]
    return max(cands, key=lambda e: e["effective_from"]) if cands else None


def merge_snapshot(hist: dict, snapshot: dict, source: str, when: datetime | None = None) -> list[str]:
    """Append entries for anything new or changed. Returns human-readable change notes."""
    now = to_iso(when or utcnow())
    changes = []
    for rec in snapshot.get("models", []):
        cur = _latest(hist["model_prices"], lambda e: e["model"] == rec["model"]
                      and e["tier_min_prompt_tokens"] == rec["tier_min_prompt_tokens"])
        if cur and all(cur.get(f) == rec.get(f) for f in RATE_FIELDS):
            continue
        entry = dict(rec, source=source)
        if cur is None:
            entry["effective_from"] = BEGINNING
            entry["note"] = f"first seen {now}"
            changes.append(f"new model price: {rec['model']} (tier {rec['tier_min_prompt_tokens']})")
        else:
            entry["effective_from"] = now
            entry["note"] = "change detected at this time; edit effective_from if Anthropic announced another date"
            diffs = [f"{f} {cur.get(f)} -> {rec.get(f)}" for f in RATE_FIELDS if cur.get(f) != rec.get(f)]
            changes.append(f"PRICE CHANGE {rec['model']} (tier {rec['tier_min_prompt_tokens']}): " + ", ".join(diffs))
        hist["model_prices"].append(entry)
    for name, value in snapshot.get("other", {}).items():
        cur = _latest(hist["other_prices"], lambda e: e["name"] == name)
        if cur and cur["value"] == value:
            continue
        hist["other_prices"].append({
            "name": name, "value": value, "source": source,
            "effective_from": BEGINNING if cur is None else now,
        })
        changes.append(f"{'new' if cur is None else 'PRICE CHANGE'} {name}: "
                       f"{cur['value'] if cur else '-'} -> {value}")
    return changes


def update_prices(ddir: Path, fetcher=fetch) -> tuple[list[str], list[str]]:
    """Fetch official pages, merge into the history. Returns (changes, warnings)."""
    hist = load_history(ddir)
    changes, warnings = [], []
    for url, parser in ((API_PRICING_URL, parse_api_pricing), (PLAN_PRICING_URL, parse_plan_pricing)):
        try:
            snap = parser(fetcher(url))
            if parser is parse_plan_pricing:
                snap = {"other": snap}
            changes += merge_snapshot(hist, snap, url)
        except Exception as exc:  # network or layout problem: keep existing prices
            warnings.append(f"{url}: {exc}")
    hist["last_checked"] = to_iso(utcnow())
    if not warnings:
        hist["last_successful_check"] = hist["last_checked"]
    save_history(ddir, hist)
    return changes, warnings


# --------------------------------------------------------------------------- lookup

@lru_cache(maxsize=1024)
def normalise_model(model: str) -> str:
    m = model.strip().lower()
    m = re.sub(r"\[.*?\]$", "", m)                 # e.g. claude-opus-4-6[1m]
    m = re.sub(r"^(?:[a-z]{2,4}\.)?anthropic\.", "", m)  # Bedrock prefixes
    m = re.sub(r"-v\d+:\d+$", "", m)               # Bedrock version suffix
    m = re.sub(r"[-@]\d{8}$", "", m)               # dated snapshot ids
    return m


# Suffixes that name a variant of the same model, not a different one: the price is the base model's.
VARIANT_SUFFIXES = ("-latest", "-fast", "-thinking", "-1m")
_MODEL_ID = re.compile(r"claude-([a-z]+)-(\d{1,2}(?:-\d{1,2})*)")


def parse_model(model_id: str) -> tuple[str, tuple[int, ...]] | None:
    """'claude-opus-4-6' -> ('opus', (4, 6)); None if the id does not look like a current Claude model id."""
    m = _MODEL_ID.fullmatch(model_id)
    return (m.group(1), tuple(int(x) for x in m.group(2).split("-"))) if m else None


class Rates(NamedTuple):
    model: str
    input: float
    cache_write_5m: float
    cache_write_1h: float
    cache_read: float
    output: float
    fast_input: float | None
    fast_output: float | None
    effective_from: str
    # Set when the model has no price of its own: the model whose price was used instead.
    priced_as: str | None = None


class PriceBook:
    def __init__(self, hist: dict):
        self.hist = hist
        self._by_model: dict[str, list[dict]] = {}
        for e in hist["model_prices"]:
            self._by_model.setdefault(e["model"], []).append(e)
        self._resolved: dict[str, tuple[str, bool] | None] = {}
        # Filled on first use, so a report over many thousands of requests reads each date only once.
        self._tiers: dict[str, dict[int, list[tuple[datetime, dict]]]] = {}
        self._others: dict[str, list[tuple[datetime, dict]]] = {}
        self._rates: dict[tuple[int, bool], Rates] = {}

    def resolve(self, model: str) -> tuple[str, bool] | None:
        """(price-list model, is_estimate) for a model id, or None if nothing sensible applies.

        An id with a price of its own is exact. A known variant suffix ('-fast', '-latest') is dropped.
        Otherwise a new version of a known family (claude-fable-5-3) is priced as the newest known
        version of that family at or below it (or the oldest above it), and flagged as an estimate."""
        if model in self._resolved:
            return self._resolved[model]
        name = normalise_model(model)
        out = None
        for _ in range(3):
            if name in self._by_model:
                out = (name, False)
                break
            stripped = next((name[:-len(s)] for s in VARIANT_SUFFIXES if name.endswith(s)), None)
            if stripped is None:
                break
            name = stripped
        if out is None:
            out = self._nearest(name)
        self._resolved[model] = out
        return out

    def _nearest(self, name: str) -> tuple[str, bool] | None:
        want = parse_model(name)
        if want is None:
            return None
        family, version = want
        known = sorted((v, mid) for mid in self._by_model
                       if (p := parse_model(mid)) and p[0] == family for v in [p[1]])
        if not known:
            return None
        at_or_below = [k for k in known if k[0] <= version]
        return ((at_or_below[-1] if at_or_below else known[0])[1], True)

    def _model_tiers(self, name: str) -> dict[int, list[tuple[datetime, dict]]]:
        """{prompt size a tier starts at: its price entries, dated}, smallest tier first."""
        tiers = self._tiers.get(name)
        if tiers is None:
            by_tier: dict[int, list] = {}
            for e in self._by_model.get(name, ()):
                by_tier.setdefault(e["tier_min_prompt_tokens"], []).append((parse_ts(e["effective_from"]), e))
            tiers = self._tiers[name] = dict(sorted(by_tier.items()))
        return tiers

    @staticmethod
    def _in_effect(entries: list[tuple[datetime, dict]], when: datetime) -> dict:
        """The newest entry in effect at `when`, or the oldest there is if none was yet."""
        valid = [e for t, e in entries if t <= when]
        if valid:
            return max(valid, key=lambda e: e["effective_from"])
        return min((e for _t, e in entries), key=lambda e: e["effective_from"])

    def rates(self, model: str, ts: str | datetime, prompt_tokens: int) -> Rates | None:
        found = self.resolve(model)
        tiers = self._model_tiers(found[0]) if found else None
        if not tiers:
            return None
        tier = next(iter(tiers))
        for t in tiers:
            if t <= prompt_tokens:
                tier = t
        e = self._in_effect(tiers[tier], ts if isinstance(ts, datetime) else parse_ts(ts))
        key = (id(e), found[1])  # the entries live as long as this book does
        r = self._rates.get(key)
        if r is None:
            r = self._rates[key] = Rates(model=e["model"], effective_from=e["effective_from"],
                                         priced_as=e["model"] if found[1] else None,
                                         **{f: e.get(f) for f in RATE_FIELDS})
        return r

    def other(self, name: str, ts: str | datetime) -> float | None:
        entries = self._others.get(name)
        if entries is None:
            entries = self._others[name] = [(parse_ts(e["effective_from"]), e)
                                            for e in self.hist["other_prices"] if e["name"] == name]
        if not entries:
            return None
        return self._in_effect(entries, ts if isinstance(ts, datetime) else parse_ts(ts))["value"]

    def changes_between(self, start: datetime, end: datetime) -> list[dict]:
        out = []
        for e in self.hist["model_prices"] + self.hist["other_prices"]:
            t = parse_ts(e["effective_from"])
            if start <= t < end and e["effective_from"] != BEGINNING:
                out.append(e)
        return sorted(out, key=lambda e: e["effective_from"])


@lru_cache(maxsize=1024)
def _supports_us_geo(model: str) -> bool:
    """Only Claude 4.6 and later accept inference_geo (and carry the surcharge); older models always
    use standard pricing (Anthropic's data residency pricing page). Ids we cannot read keep the surcharge."""
    parsed = parse_model(normalise_model(model))
    return parsed is None or parsed[1] >= (4, 6)


def cost_usd(rec: dict, book: PriceBook, treat_cache_as_input: bool = False) -> tuple[float | None, str | None]:
    """Cost one usage record at API list price. Returns (cost, warning)."""
    cost, warn, _priced_as = cost_detail(rec, book, treat_cache_as_input)
    return cost, warn


def cost_detail(rec: dict, book: PriceBook, treat_cache_as_input: bool = False,
                when: datetime | None = None) -> tuple[float | None, str | None, str | None]:
    """Cost one usage record at API list price. Returns (cost, warning, priced_as).

    `priced_as` is the model whose price stood in for a model with no price of its own (the cost is
    then an estimate), otherwise None. The cost is None only when no price applies at all."""
    when = when or parse_ts(rec["ts"])  # a caller that has already read the time passes it in
    cw5, cw1, cr = rec["cache_write_5m"], rec["cache_write_1h"], rec["cache_read"]
    inp = rec["input_tokens"]
    prompt = inp + cw5 + cw1 + cr
    r = book.rates(rec["model"], when, prompt)
    if r is None:
        return None, f"no price for model {rec['model']}", None
    warn = f"no price for model {rec['model']}; priced as {r.priced_as} (estimate)" if r.priced_as else None
    p_in, p_out, p_w5, p_w1, p_cr = r.input, r.output, r.cache_write_5m, r.cache_write_1h, r.cache_read
    if rec.get("speed") == "fast":
        if r.fast_input is None:
            warn = warn or f"fast mode used on {rec['model']} but no fast price listed; standard price used"
        else:
            # Pricing page: caching multipliers apply on top of fast-mode prices.
            hit_mult = r.cache_read / r.input
            p_in, p_out = r.fast_input, r.fast_output
            p_w5, p_w1, p_cr = 1.25 * p_in, 2 * p_in, hit_mult * p_in
    if treat_cache_as_input:
        inp, cw5, cw1, cr = prompt, 0, 0, 0
    tokens_cost = (inp * p_in + cw5 * p_w5 + cw1 * p_w1 + cr * p_cr + rec["output_tokens"] * p_out) / 1e6
    if (rec.get("inference_geo") or "").lower() == "us" and _supports_us_geo(rec["model"]):
        tokens_cost *= book.other("us_inference_multiplier", when) or 1.0
    search = rec.get("web_search_requests") or 0
    if search:
        tokens_cost += search * (book.other("web_search_per_search", when) or 0.0)
    return tokens_cost, warn, r.priced_as
