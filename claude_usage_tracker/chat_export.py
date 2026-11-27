"""Estimate Claude.ai (web, desktop, mobile) chat token usage from a data export.

Anthropic does not show token counts for claude.ai chats, so these are
ESTIMATES. How it works:

* The export (Settings > Privacy > Export data) contains conversations.json.
  Its schema is not officially documented, so parsing is defensive and
  unknown shapes are reported rather than guessed at.
* Each message's text (plus extracted text of attachments) is counted with
  Anthropic's token-counting endpoint (free, needs an Anthropic API key).
* For every assistant reply we record:
    input_tokens = the new human turn(s) since the previous reply
    cache_read   = all earlier messages in that branch (the context resent)
    output       = the reply itself (including any exported thinking text)
  The report costs this two ways: LOW assumes the earlier context was a
  cache hit, HIGH assumes no caching (all context at full input price).

Not visible in the export and therefore NOT counted: claude.ai's own system
prompt, tool definitions, web-search/tool traffic not written to the export,
hidden reasoning, images/PDFs whose text was not extracted, and retries.
"""

from __future__ import annotations

import hashlib
import json
import zipfile
from pathlib import Path

from .timeutil import norm_ts


MAX_EXPORT_BYTES = 4_000_000_000


def load_conversations(path: Path) -> list[dict]:
    if path.suffix.lower() == ".zip":
        with zipfile.ZipFile(path) as z:
            names = [n for n in z.namelist() if n.endswith("conversations.json")]
            if not names:
                raise ValueError("conversations.json not found in the zip")
            if z.getinfo(names[0]).file_size > MAX_EXPORT_BYTES:
                raise ValueError(f"conversations.json is larger than {MAX_EXPORT_BYTES:,} bytes; not imported")
            data = json.loads(z.read(names[0]).decode("utf-8"))
    else:
        data = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(data, dict) and "conversations" in data:
        data = data["conversations"]
    if not isinstance(data, list):
        raise ValueError("unexpected conversations.json layout (expected a list)")
    return data


def _block_text(block: dict) -> str:
    t = block.get("type")
    if t == "text":
        return block.get("text") or ""
    if t == "thinking":
        return block.get("thinking") or ""
    if t == "tool_use":
        return json.dumps(block.get("input") or {}, ensure_ascii=False)
    if t == "tool_result":
        inner = block.get("content")
        if isinstance(inner, list):
            return "\n".join(_block_text(b) for b in inner if isinstance(b, dict))
        return inner if isinstance(inner, str) else ""
    return block.get("text") or ""


def message_text(msg: dict) -> tuple[str, int]:
    """Return (text, number of attachments/files whose content is not in the export)."""
    parts = []
    content = msg.get("content")
    if isinstance(content, list) and content:
        parts += [_block_text(b) for b in content if isinstance(b, dict)]
    elif msg.get("text"):
        parts.append(msg["text"])
    missing = 0
    for a in msg.get("attachments") or []:
        if a.get("extracted_content"):
            parts.append(a["extracted_content"])
        else:
            missing += 1
    missing += len(msg.get("files") or [])
    return "\n".join(p for p in parts if p), missing


def _ordered_branch_contexts(msgs: list[dict]) -> list[tuple[dict, list[dict]]]:
    """For each message, the list of earlier messages it was answered with.

    Uses parent_message_uuid when present (so edited/regenerated branches are
    handled); otherwise falls back to chronological order.
    """
    msgs = sorted(msgs, key=lambda m: m.get("created_at") or "")
    by_id = {m.get("uuid"): m for m in msgs if m.get("uuid")}
    has_parents = any(m.get("parent_message_uuid") in by_id for m in msgs)
    out = []
    for i, m in enumerate(msgs):
        if has_parents:
            chain, seen, p = [], set(), m.get("parent_message_uuid")
            while p in by_id and p not in seen:
                seen.add(p)
                chain.append(by_id[p])
                p = by_id[p].get("parent_message_uuid")
            out.append((m, list(reversed(chain))))
        else:
            out.append((m, msgs[:i]))
    return out


class TokenCounter:
    """Counts tokens with Anthropic's count_tokens endpoint, cached in the DB."""

    def __init__(self, con, client=None):
        self.con = con
        self._client = client
        self._overhead: dict[str, int] = {}

    def _api(self):
        if self._client is None:
            try:
                import anthropic
            except ImportError as exc:
                raise SystemExit(
                    "Chat import needs the Anthropic SDK: pip install \"claude-usage-tracker[chat]\""
                ) from exc
            self._client = anthropic.Anthropic(max_retries=8)
        return self._client

    def _raw(self, model: str, text: str) -> int:
        r = self._api().messages.count_tokens(model=model, messages=[{"role": "user", "content": text}])
        return int(r.input_tokens)

    def count(self, model: str, text: str) -> int:
        if not text:
            return 0
        h = hashlib.sha256(text.encode("utf-8")).hexdigest()
        row = self.con.execute("SELECT tokens FROM token_cache WHERE sha256=? AND model=?", (h, model)).fetchone()
        if row:
            return row[0]
        if model not in self._overhead:
            # The endpoint counts message framing too; measure it once with a
            # one-character message and subtract it (keeping that character's token).
            self._overhead[model] = max(self._raw(model, ".") - 1, 0)
        n = max(self._raw(model, text) - self._overhead[model], 1)
        self.con.execute("INSERT OR REPLACE INTO token_cache VALUES (?,?,?)", (h, model, n))
        self.con.commit()
        return n


def build_records(convs: list[dict], account: str, default_model: str, counter: TokenCounter,
                  progress=None, since: str | None = None) -> tuple[list[dict], dict]:
    """Records for assistant replies; replies before `since` (ISO UTC) are skipped and not counted."""
    stats = {"conversations": 0, "assistant_replies": 0, "missing_attachments": 0,
             "model_from_export": 0, "model_assumed": 0, "skipped_messages": 0}
    records = []
    for ci, conv in enumerate(convs):
        msgs = [m for m in (conv.get("chat_messages") or []) if isinstance(m, dict)]
        if not msgs:
            continue
        stats["conversations"] += 1
        model = conv.get("model") or default_model
        stats["model_from_export" if conv.get("model") else "model_assumed"] += 1
        tok: dict[int, int] = {}

        def tokens(m, mdl):
            k = id(m)
            if k not in tok:
                text, missing = message_text(m)
                stats["missing_attachments"] += missing
                tok[k] = counter.count(mdl, text)
            return tok[k]

        for m, context in _ordered_branch_contexts(msgs):
            if m.get("sender") != "assistant":
                continue
            if not m.get("created_at") or not m.get("uuid"):
                stats["skipped_messages"] += 1
                continue
            if since and norm_ts(m["created_at"]) < since:
                continue
            mdl = m.get("model") or model
            # New turn = trailing human messages after the last assistant message.
            split = len(context)
            while split > 0 and context[split - 1].get("sender") != "assistant":
                split -= 1
            records.append({
                "id": f"chat:{conv.get('uuid')}:{m['uuid']}",
                "source": "chat",
                "account": account,
                "ts": norm_ts(m["created_at"]),
                "model": mdl,
                "input_tokens": sum(tokens(c, mdl) for c in context[split:]),
                "cache_write_5m": 0,
                "cache_write_1h": 0,
                "cache_read": sum(tokens(c, mdl) for c in context[:split]),
                "output_tokens": tokens(m, mdl),
                "web_search_requests": 0,
                "speed": "standard",
                "inference_geo": None,
                "estimated": 1,
                "project": conv.get("name"),
                "session": conv.get("uuid"),
            })
            stats["assistant_replies"] += 1
        if progress:
            progress(ci + 1, len(convs))
    return records, stats
