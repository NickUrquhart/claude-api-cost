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

Every line is shape-checked. One that is valid JSON but not a usage record (a string
where an object belongs, a negative or non-numeric count, an unreadable timestamp) is
counted as a bad line and skipped; it never stops the scan. Only token counts are kept
in memory: each line is reduced to its rows as soon as it is read, so no message text
is held while the rest of the files are read.

How a refresh avoids re-reading everything every minute: each transcript's position is saved
(db.scanned_files: file identity, size, modification time and the byte offset of the first line
not yet fully read), so only appended bytes are read. A response's lines can be spread over
several files (subagents, resumed sessions) and an early partial line is superseded by a later
one, so each stored row carries the rank of the line it came from (`completeness`) and the
database refuses a replacement of lower rank, within a read and across reads. That is what
lets a late partial copy in one file never overwrite the complete line another file gave
earlier. A file is read again from its start whenever it was not plainly appended to (replaced,
truncated, touched without growing, or its offset no longer follows a line break), which is
safe because every row is keyed by its response. The offset never moves past a line still
being written. A full scan (the `scan` command, the first run after an upgrade) ignores the
saved positions and starts them afresh. Only names, sizes, times and offsets are saved, never
anything from inside the files.
"""

from __future__ import annotations

import json
import math
import os
import re
import stat
from pathlib import Path
from typing import NamedTuple

from . import db
from .timeutil import norm_ts

SKIP_MODELS = {"<synthetic>"}
MAX_TOKENS = 10**12  # far beyond any real response; also keeps values inside SQLite's 64-bit integers


class BadLine(ValueError):
    """A transcript line that is valid JSON but not shaped like a Claude Code usage record."""


def _count(value) -> int:
    """A token count: absent means 0; anything but a sane non-negative whole number is a bad line."""
    if value is None:
        return 0
    if isinstance(value, float) and math.isfinite(value) and value == int(value):
        value = int(value)
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= MAX_TOKENS:
        raise BadLine(f"bad token count {value!r}")
    return value


def _obj(value, what: str) -> dict:
    """An optional JSON object (absent or empty counts as {})."""
    if not value:
        return {}
    if not isinstance(value, dict):
        raise BadLine(f"{what} is not an object")
    return value


def _text(value) -> str | None:
    return value if isinstance(value, str) and value else None


def _usage_fields(u: dict) -> dict:
    cc = _obj(u.get("cache_creation"), "cache_creation")
    total_write = _count(u.get("cache_creation_input_tokens"))
    w5 = _count(cc.get("ephemeral_5m_input_tokens"))
    w1 = _count(cc.get("ephemeral_1h_input_tokens"))
    if w5 + w1 < total_write:
        # No (or partial) breakdown: treat the remainder as 5-minute writes,
        # the API default cache duration.
        w5 += total_write - (w5 + w1)
    stu = _obj(u.get("server_tool_use"), "server_tool_use")
    return {
        "input_tokens": _count(u.get("input_tokens")),
        "cache_write_5m": w5,
        "cache_write_1h": w1,
        "cache_read": _count(u.get("cache_read_input_tokens")),
        "output_tokens": _count(u.get("output_tokens")),
        "web_search_requests": _count(stu.get("web_search_requests")),
    }


def _response_key(d: dict) -> str | None:
    """Identity of the API response a transcript line belongs to, or None if it is not billable.

    Raises BadLine if the line claims to be billable but is malformed."""
    msg = d.get("message")
    if not msg:
        return None
    if not isinstance(msg, dict):
        raise BadLine("message is not an object")
    model, usage, ts = msg.get("model"), msg.get("usage"), d.get("timestamp")
    if not usage or not model or not ts:
        return None
    if not isinstance(usage, dict) or not isinstance(model, str) or not isinstance(ts, str):
        raise BadLine("usage, model or timestamp has the wrong type")
    if model in SKIP_MODELS:
        return None
    key = f"{_text(msg.get('id')) or ''}|{_text(d.get('requestId')) or ''}"
    if key == "|":
        key = _text(d.get("uuid")) or ""
    return key or None


def _iterations(usage: dict) -> list[dict]:
    its = usage.get("iterations")
    if not its:
        return []
    if not isinstance(its, list) or not all(isinstance(x, dict) for x in its):
        raise BadLine("iterations is not a list of objects")
    return its


def _completeness(d: dict) -> tuple[bool, int]:
    """Rank lines of one response: the final line has the iteration breakdown and full output."""
    u = d["message"]["usage"]
    its = _iterations(u)
    return bool(its), sum(_count(x.get("output_tokens")) for x in (its or [u]))


def _rank(d: dict) -> int:
    """_completeness as one integer, so the database can compare it (output is capped well above MAX_TOKENS)."""
    iterations, output = _completeness(d)
    return (int(iterations) << 41) | min(output, (1 << 40) - 1)


def _records_from_entry(d: dict, key: str) -> list[dict]:
    """The rows for one response: token counts only (the account and project are added later)."""
    msg = d["message"]
    usage = msg["usage"]
    base = {
        "source": "claude_code",
        "ts": norm_ts(d["timestamp"]),
        "speed": _text(usage.get("speed")) or "standard",
        "inference_geo": _text(usage.get("inference_geo")),
        "estimated": 0,
        "session": _text(d.get("sessionId")),
    }
    iterations = _iterations(usage)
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
        rec["model"] = _text(part.get("model")) or msg["model"]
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


def _parse_line(d, pdir: str, labels: dict) -> tuple[str, int, list[dict]] | None:
    """(response key, rank, rows) for a billable assistant line; None if it is not one.

    Only token counts leave this function: the line itself, message text included, is dropped."""
    if not isinstance(d, dict) or d.get("type") != "assistant":
        return None
    key = _response_key(d)
    if key is None:
        return None
    rank = _rank(d)
    rows = _records_from_entry(d, key)
    for r in rows:
        r["completeness"] = rank
    cwd = d.get("cwd")
    if pdir not in labels and isinstance(cwd, str) and _encode_path(cwd) == pdir:
        labels[pdir] = _pretty_path(cwd)
    return key, rank, rows


def transcript_files(root: Path, since: float | None = None):
    """(file, stat) for transcripts under root, skipping those last modified before `since` (a POSIX time)."""
    for f in sorted(root.rglob("*.jsonl")):
        try:
            st = f.stat()
        except OSError:  # e.g. a broken symlink
            continue
        if stat.S_ISREG(st.st_mode) and (since is None or st.st_mtime >= since):
            yield f, st


def transcript_signature(root: Path, since: float | None = None) -> tuple[int, int, float]:
    """(file count, total size, newest mtime) of the transcripts in the window.

    The newest mtime alone misses files restored or copied in with older timestamps; a changed
    count or size catches those."""
    count = size = 0
    newest = 0.0
    for _f, st in transcript_files(root, since):
        count += 1
        size += st.st_size
        newest = max(newest, st.st_mtime)
    return count, size, newest


class Mark(NamedTuple):
    """What was seen of a transcript when it was last read."""
    file_id: str   # device:inode
    size: int
    mtime_ns: int
    offset: int    # start of the first line not yet fully read


def _file_id(st: os.stat_result) -> str:
    return f"{st.st_dev}:{st.st_ino}"  # text: a Windows file index can exceed SQLite's integers


def _resume_at(mark: Mark | None, st: os.stat_result) -> int:
    """Where to continue reading a file seen before; 0 unless it was plainly appended to.

    Same file, strictly larger, not older: appended. Anything else (replaced, truncated, rewritten
    or merely touched at the same size) is read again from the start. That costs a re-read, never
    a wrong answer, because every row is keyed by its response."""
    if mark is None or mark.file_id != _file_id(st):
        return 0
    if st.st_size <= mark.size or st.st_size < mark.offset or st.st_mtime_ns < mark.mtime_ns:
        return 0
    return mark.offset


def _read_file(f: Path, mark: Mark | None, pdir: str, labels: dict, best: dict, stats: dict) -> Mark | None:
    """Read the unread part of one transcript into `best`; the Mark to save, or None if unreadable."""
    try:
        with f.open("rb") as fh:
            st = os.fstat(fh.fileno())  # the open file's own identity: it cannot be swapped under us
            pos = _resume_at(mark, st)
            if pos:  # a saved offset always follows a line break; if not, the file is not what we left
                fh.seek(pos - 1)
                if fh.read(1) != b"\n":
                    pos = 0
            fh.seek(pos)
            for raw in fh:
                stats["bytes_read"] += len(raw)
                if raw.endswith(b"\n"):
                    pos += len(raw)  # a line still being written is read again next time, from its start
                if b'"usage"' not in raw:
                    continue
                try:
                    parsed = _parse_line(json.loads(raw.decode("utf-8", errors="replace")), pdir, labels)
                except (ValueError, TypeError, AttributeError, OverflowError, RecursionError):
                    stats["bad_lines"] += 1  # a line still being written, or not a usage record
                    continue
                if parsed is None:
                    continue
                key, rank, rows = parsed
                if key not in best or rank >= best[key][0]:
                    best[key] = (rank, rows, pdir)
    except OSError:  # the file vanished or became unreadable: its position is not advanced
        return None
    return Mark(_file_id(st), st.st_size, st.st_mtime_ns, pos)


def scan_incremental(root: Path, account: str, since: float | None, known: dict, labels: dict):
    """Return (records, stats, marks): what is new in the transcripts since the saved positions.

    `known` maps each file (relative to root) to its Mark, `labels` maps project folders to the
    working directory they were named after (updated here with any found). `marks` is the new
    state for every file in the window. Records are de-duplicated within this read; the database
    keeps the best across reads. Files last modified before `since` can only hold older usage,
    so they are not read.
    """
    best: dict[str, tuple] = {}     # response key -> (rank, rows, project folder)
    stats = {"files": 0, "bad_lines": 0, "oldest": None, "bytes_read": 0}
    marks: dict[str, Mark] = {}
    for f, st in transcript_files(root, since):
        stats["files"] += 1
        rel = f.relative_to(root)
        pdir = rel.parts[0] if len(rel.parts) > 1 else root.name
        mark = known.get(rel.as_posix())
        if mark and (mark.file_id, mark.size, mark.mtime_ns) == (_file_id(st), st.st_size, st.st_mtime_ns):
            marks[rel.as_posix()] = mark  # untouched since last time
            continue
        mark = _read_file(f, mark, pdir, labels, best, stats)
        if mark:
            marks[rel.as_posix()] = mark
    records = []
    for _rank_, rows, pdir in best.values():
        for r in rows:
            r["account"], r["project"] = account, labels.get(pdir, pdir)
        records += rows
    if records:
        stats["oldest"] = min(r["ts"] for r in records)
    return records, stats, marks


def scan_dir(root: Path, account: str, since: float | None = None) -> tuple[list[dict], dict]:
    """Return (records, stats) from reading every transcript in the window from its start."""
    records, stats, _marks = scan_incremental(root, account, since, {}, {})
    return records, stats


def refresh_source(con, root: Path, account: str, since: float | None, full: bool = False):
    """Bring the database up to date with one transcript folder. Returns (records, stats, new rows).

    Reads only what was appended since the saved positions; `full` ignores them and reads
    everything in the window (the positions are then saved afresh)."""
    known = {} if full else {p: Mark(*m) for p, m in db.load_marks(con, str(root)).items()}
    labels = db.load_labels(con)
    found = dict(labels)
    records, stats, marks = scan_incremental(root, account, since, known, found)
    new = db.upsert_usage(con, records)
    db.save_labels(con, {k: v for k, v in found.items() if labels.get(k) != v})
    db.save_marks(con, str(root), marks)  # last: a crash before this just repeats a harmless read
    return records, stats, new
