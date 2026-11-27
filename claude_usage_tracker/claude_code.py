"""Read exact per-request token usage from Claude Code transcript files (*.jsonl).

Claude Code writes one JSON object per line. Each API response appears as one or
more lines of type "assistant" (one per content block), all carrying the same
message id and request id. Early lines can carry a partial usage block that is
superseded by later ones, so for every response we keep only its most complete
line, de-duplicated on (message id, request id) across every file, including
subagent transcripts and resumed sessions.

If a response carries `usage.iterations`, each iteration is billed separately and
recorded as its own row. Top-level usage is the sum of the executor's "message"
iterations only: "advisor_message" iterations (the advisor tool's sub-inference,
billed at the advisor model's rates) and compaction steps are not included in it.
"""

from __future__ import annotations

import json
import os
import re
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


def _response_key(d: dict) -> str | None:
    """Identity of the API response a transcript line belongs to, or None if it is not billable."""
    msg = d.get("message") or {}
    model = msg.get("model")
    if not msg.get("usage") or not model or model in SKIP_MODELS or not d.get("timestamp"):
        return None
    key = f"{msg.get('id') or ''}|{d.get('requestId') or ''}"
    if key == "|":
        key = d.get("uuid") or ""
    return key or None


def _completeness(d: dict) -> tuple[bool, int]:
    """Rank lines of one response: the final line has the iteration breakdown and full output."""
    u = d["message"]["usage"]
    its = u.get("iterations") or []
    return bool(its), sum(int(x.get("output_tokens") or 0) for x in (its or [u]))


def _records_from_entry(d: dict, key: str, account: str, project: str) -> list[dict]:
    msg = d["message"]
    usage = msg["usage"]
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
        rec["model"] = part.get("model") or msg["model"]
        rec["id"] = f"cc:{key}#{i}"
        out.append(rec)
    return out


def _encode_path(path: str) -> str:
    """How Claude Code names a project folder after its working directory."""
    return re.sub(r"[^A-Za-z0-9]", "-", path)


def _pretty_path(path: str) -> str:
    home = str(Path.home())
    if path == home or path.startswith(home + os.sep):
        return "~" + path[len(home):]
    return path


def transcript_files(root: Path, since: float | None = None):
    """Transcript files under root, skipping those last modified before `since` (a POSIX time)."""
    for f in sorted(root.rglob("*.jsonl")):
        try:
            st = f.stat()
        except OSError:  # e.g. a broken symlink
            continue
        if f.is_file() and (since is None or st.st_mtime >= since):
            yield f, st.st_mtime


def scan_dir(root: Path, account: str, since: float | None = None) -> tuple[list[dict], dict]:
    """Return (records, stats). Records are de-duplicated within this scan.

    Files last modified before `since` can only hold older usage, so they are not read.
    """
    best: dict[str, tuple] = {}     # response key -> (rank, line, project folder)
    labels: dict[str, str] = {}     # project folder -> the working directory it was named after
    stats = {"files": 0, "bad_lines": 0, "oldest": None}
    for f, _mtime in transcript_files(root, since):
        stats["files"] += 1
        parts = f.relative_to(root).parts
        pdir = parts[0] if len(parts) > 1 else root.name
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
                key = _response_key(d)
                if key is None:
                    continue
                cwd = d.get("cwd")
                if pdir not in labels and isinstance(cwd, str) and _encode_path(cwd) == pdir:
                    labels[pdir] = _pretty_path(cwd)
                rank = _completeness(d)
                if key not in best or rank >= best[key][0]:
                    best[key] = (rank, d, pdir)
    records = []
    for key, (_rank, d, pdir) in best.items():
        records += _records_from_entry(d, key, account, labels.get(pdir, pdir))
    if records:
        stats["oldest"] = min(r["ts"] for r in records)
    return records, stats
