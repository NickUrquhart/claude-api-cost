"""Read exact per-request token usage from Claude Code transcript files (*.jsonl).

Claude Code writes one JSON object per line. Each API response appears as one or
more lines of type "assistant" (one per content block), all carrying the same
message id, request id and usage. We therefore de-duplicate on
(message id, request id) across every file, including subagent transcripts.

If a response carries `usage.iterations` (server-side steps such as compaction
or model fallback), each iteration is billed separately, so we record each one.
"""

from __future__ import annotations

import json
from pathlib import Path

from .timeutil import norm_ts

SKIP_MODELS = {"<synthetic>"}


def _usage_fields(u: dict) -> dict:
    cc = u.get("cache_creation") or {}
    total_write = int(u.get("cache_creation_input_tokens") or 0)
    w5 = int(cc.get("ephemeral_5m_input_tokens") or 0)
    w1 = int(cc.get("ephemeral_1h_input_tokens") or 0)
    if w5 + w1 < total_write:
        # No (or partial) breakdown: treat the remainder as 5-minute writes,
        # the API default cache duration.
        w5 += total_write - (w5 + w1)
    stu = u.get("server_tool_use") or {}
    return {
        "input_tokens": int(u.get("input_tokens") or 0),
        "cache_write_5m": w5,
        "cache_write_1h": w1,
        "cache_read": int(u.get("cache_read_input_tokens") or 0),
        "output_tokens": int(u.get("output_tokens") or 0),
        "web_search_requests": int(stu.get("web_search_requests") or 0),
    }


def _records_from_entry(d: dict, account: str, project: str) -> list[dict]:
    msg = d.get("message") or {}
    usage = msg.get("usage")
    model = msg.get("model")
    if not usage or not model or model in SKIP_MODELS or not d.get("timestamp"):
        return []
    key = f"{msg.get('id') or ''}|{d.get('requestId') or ''}"
    if key == "|":
        key = d.get("uuid") or ""
    if not key:
        return []
    base = {
        "source": "claude_code",
        "account": account,
        "ts": norm_ts(d["timestamp"]),
        "speed": usage.get("speed") or "standard",
        "inference_geo": usage.get("inference_geo"),
        "estimated": 0,
        "project": project,
        "session": d.get("sessionId"),
    }
    iterations = usage.get("iterations") or []
    parts = iterations if iterations else [usage]
    out = []
    for i, part in enumerate(parts):
        rec = dict(base)
        rec.update(_usage_fields(part))
        if iterations and not part.get("server_tool_use"):
            # Server-tool counts are reported at the top level; attach them once.
            rec["web_search_requests"] = (
                _usage_fields(usage)["web_search_requests"] if i == len(parts) - 1 else 0
            )
        rec["model"] = part.get("model") or model
        rec["id"] = f"cc:{key}#{i}"
        out.append(rec)
    return out


def scan_dir(root: Path, account: str) -> tuple[list[dict], dict]:
    """Return (records, stats). Records are de-duplicated within this scan."""
    by_id: dict[str, dict] = {}
    stats = {"files": 0, "bad_lines": 0, "oldest": None}
    for f in sorted(root.rglob("*.jsonl")):
        stats["files"] += 1
        try:
            project = f.relative_to(root).parts[0]
        except (ValueError, IndexError):
            project = f.parent.name
        try:
            fh = f.open(encoding="utf-8", errors="replace")
        except OSError:
            continue
        with fh:
            for line in fh:
                line = line.strip()
                if not line or '"usage"' not in line:
                    continue
                try:
                    d = json.loads(line)
                except json.JSONDecodeError:
                    stats["bad_lines"] += 1  # e.g. a line still being written
                    continue
                if d.get("type") != "assistant":
                    continue
                for rec in _records_from_entry(d, account, project):
                    prev = by_id.get(rec["id"])
                    # Lines of one response repeat the same usage; keep the largest
                    # output count in case a partial line was written first.
                    if prev is None or rec["output_tokens"] >= prev["output_tokens"]:
                        by_id[rec["id"]] = rec
                    if stats["oldest"] is None or rec["ts"] < stats["oldest"]:
                        stats["oldest"] = rec["ts"]
    return list(by_id.values()), stats
