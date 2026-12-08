"""Estimate Claude.ai (web, desktop, mobile) chat token usage from a data export.

Anthropic does not show token counts for claude.ai chats, so these are
ESTIMATES. How it works:

* The export (Settings > Privacy > Export data) contains conversations.json.
  Its schema is not officially documented, so parsing is defensive and
  unknown shapes are reported rather than guessed at.
* Each message's text (plus extracted text of attachments) is counted with
  Anthropic's token-counting endpoint (free, needs an Anthropic API key from
  the ANTHROPIC_API_KEY environment variable). This SENDS the text to
  Anthropic, so the command asks first. Only the resulting token counts are
  kept here: no text, no conversation titles and no hashes of the text.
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

import json
import os
import random
import re
import ssl
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

from . import __version__
from .db import CHAT_PROJECT_LABEL
from .timeutil import norm_ts


MAX_EXPORT_BYTES = 4_000_000_000

COUNT_URL = "https://api.anthropic.com/v1/messages/count_tokens"
API_VERSION = "2026-10-21"
KEY_VAR = "ANTHROPIC_API_KEY"
TIMEOUT_S = 60
MAX_ATTEMPTS = 6
MAX_WAIT_S = 60                 # never sleep longer than this, whatever retry-after says
MAX_RESPONSE_BYTES = 1_000_000  # a count is a few bytes; refuse anything bigger
RETRY_STATUSES = {429, 500, 502, 503, 504, 529}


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


class ChatApiError(Exception):
    """A token-counting failure. Messages never contain the API key or any message text."""


def api_key() -> str:
    """The key from the environment, checked but never echoed, stored or logged."""
    key = os.environ.get(KEY_VAR, "").strip()
    if not key:
        raise ChatApiError(f"Set {KEY_VAR} in your environment to your own Anthropic API key "
                           "(console.anthropic.com), then run this again. It is read only while this runs.")
    # http.client would quote a bad header value in its error, so refuse odd keys here.
    if not (key.isascii() and key.isprintable() and " " not in key):
        raise ChatApiError(f"{KEY_VAR} does not look like an API key (unexpected characters).")
    return key


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None  # a redirect would carry the key to another host


def _open(req: urllib.request.Request):
    """Seam for tests: the one place that touches the network."""
    opener = urllib.request.build_opener(_NoRedirect, urllib.request.HTTPSHandler(context=ssl.create_default_context()))
    return opener.open(req, timeout=TIMEOUT_S)


def _sleep(seconds: float) -> None:
    time.sleep(seconds)


def _wait(attempt: int, retry_after: str | None) -> float:
    try:
        wait = float(retry_after) if retry_after else None
    except ValueError:
        wait = None
    if wait is None or wait < 0:
        wait = min(2 ** attempt, 30) + random.random()
    return min(wait, MAX_WAIT_S)


def _error_type(raw: bytes) -> str:
    """The API's error type (e.g. invalid_request_error); the human message is deliberately ignored."""
    try:
        t = json.loads(raw.decode("utf-8", "replace"))["error"]["type"]
        return t if isinstance(t, str) and t.isidentifier() and len(t) < 60 else ""
    except (ValueError, KeyError, TypeError):
        return ""


def _fail(status: int, model: str, kind: str) -> ChatApiError:
    if status == 401:
        return ChatApiError(f"Anthropic rejected the API key in {KEY_VAR} (401). Check it is correct and active.")
    if status == 403:
        return ChatApiError(f"The API key in {KEY_VAR} is not allowed to do this (403). Check its permissions.")
    if status == 404:
        return ChatApiError(f"Anthropic does not know the model {model!r} (404). Use --model or chat_default_model "
                            "to name a current model.")
    if status == 400:
        return ChatApiError(f"Anthropic rejected a count request (400{', ' + kind if kind else ''}). "
                            "Check the model name; the text is not shown here.")
    if status == 413:
        return ChatApiError("A message was too large for the token-counting endpoint (413).")
    return ChatApiError(f"Anthropic returned an error ({status}{', ' + kind if kind else ''}). Try again later.")


class CountTokensClient:
    """Minimal HTTPS client for POST /v1/messages/count_tokens (standard library only)."""

    def __init__(self, key: str | None = None):
        self._key = key or api_key()

    def count_tokens(self, model: str, text: str) -> int:
        body = json.dumps({"model": model, "messages": [{"role": "user", "content": text}]}).encode("utf-8")
        for attempt in range(MAX_ATTEMPTS):
            req = urllib.request.Request(COUNT_URL, data=body, method="POST", headers={
                "content-type": "application/json",
                "x-api-key": self._key,
                "anthropic-version": API_VERSION,
                "user-agent": f"claude-api-cost/{__version__}",
            })
            retry_after = None
            try:
                with _open(req) as resp:
                    return self._parse(resp.read(MAX_RESPONSE_BYTES + 1))
            except urllib.error.HTTPError as exc:
                raw = exc.read(65_536)
                if exc.code not in RETRY_STATUSES:
                    raise _fail(exc.code, model, _error_type(raw)) from None
                retry_after = exc.headers.get("retry-after") if exc.headers else None
                last = _fail(exc.code, model, _error_type(raw))
            except (urllib.error.URLError, OSError, TimeoutError):
                last = ChatApiError("Could not reach Anthropic (network error or timeout). Check your connection.")
            if attempt < MAX_ATTEMPTS - 1:
                _sleep(_wait(attempt, retry_after))
        raise last

    @staticmethod
    def _parse(raw: bytes) -> int:
        try:
            if len(raw) > MAX_RESPONSE_BYTES:
                raise ValueError
            n = json.loads(raw.decode("utf-8"))["input_tokens"]
            if isinstance(n, bool) or not isinstance(n, int) or n < 0:
                raise ValueError
            return n
        except (ValueError, KeyError, TypeError):
            raise ChatApiError("Anthropic sent a reply that was not a token count.") from None


_MSG_ID = re.compile(r"[A-Za-z0-9-]{1,64}")
_STAMP = re.compile(r"[0-9T:.Z+-]{1,40}")


def cache_key(msg_id, version) -> str | None:
    """The token cache's key: the export's message id and the message's own timestamp, or None
    (count without caching) unless both look exactly like those. Nothing else from the export,
    and nothing derived from the text, is ever stored."""
    if isinstance(msg_id, str) and isinstance(version, str) and _MSG_ID.fullmatch(msg_id) and _STAMP.fullmatch(version):
        return f"{msg_id}@{version}"
    return None


class TokenCounter:
    """Counts tokens with Anthropic's count_tokens endpoint, cached in the DB.

    The cache is keyed by the export's message id, the message's own updated_at
    timestamp (so a changed message is recounted) and the model: nothing derived from
    the text is kept except the token count itself.
    """

    def __init__(self, con, client=None):
        self.con = con
        self._client = client
        self._overhead: dict[str, int] = {}

    def _api(self):
        if self._client is None:
            self._client = CountTokensClient()
        return self._client

    def _raw(self, model: str, text: str) -> int:
        return int(self._api().count_tokens(model, text))

    def count(self, model: str, text: str, msg_id: str | None = None, version: str | None = None) -> int:
        if not text:
            return 0
        key = cache_key(msg_id, version)
        if key:
            row = self.con.execute("SELECT tokens FROM token_cache WHERE msg_key=? AND model=?", (key, model)).fetchone()
            if row:
                return row[0]
        if model not in self._overhead:
            # The endpoint counts message framing too; measure it once with a
            # one-character message and subtract it (keeping that character's token).
            self._overhead[model] = max(self._raw(model, ".") - 1, 0)
        n = max(self._raw(model, text) - self._overhead[model], 1)
        if key:
            self.con.execute("INSERT OR REPLACE INTO token_cache VALUES (?,?,?)", (key, model, n))
            self.con.commit()
        return n


def upload_summary(convs: list[dict]) -> tuple[int, int]:
    """(messages, characters) that counting could send, for the confirmation prompt."""
    n = chars = 0
    for conv in convs:
        for m in conv.get("chat_messages") or []:
            if isinstance(m, dict):
                n += 1
                chars += len(message_text(m)[0])
    return n, chars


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
        tok: dict[tuple[int, str], int] = {}

        def tokens(m, mdl):
            k = (id(m), mdl)  # the same message can be counted for different models
            if k not in tok:
                text, missing = message_text(m)
                stats["missing_attachments"] += missing
                version = m.get("updated_at") or m.get("created_at")
                tok[k] = counter.count(mdl, text, m.get("uuid"), version if isinstance(version, str) else None)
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
                "project": CHAT_PROJECT_LABEL,  # never the title: that is conversation content
                "session": conv.get("uuid"),
            })
            stats["assistant_replies"] += 1
        if progress:
            progress(ci + 1, len(convs))
    return records, stats
