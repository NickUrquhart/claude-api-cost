"""SQLite storage for usage records. Imports are idempotent (primary key = record id)."""

from __future__ import annotations

import sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS usage (
    id                TEXT PRIMARY KEY,   -- unique per billed API response
    source            TEXT NOT NULL,      -- 'claude_code' | 'chat'
    account           TEXT NOT NULL,
    ts                TEXT NOT NULL,      -- ISO-8601 UTC, e.g. 2026-11-27T00:29:50Z
    model             TEXT NOT NULL,
    input_tokens      INTEGER NOT NULL DEFAULT 0,
    cache_write_5m    INTEGER NOT NULL DEFAULT 0,
    cache_write_1h    INTEGER NOT NULL DEFAULT 0,
    cache_read        INTEGER NOT NULL DEFAULT 0,
    output_tokens     INTEGER NOT NULL DEFAULT 0,
    web_search_requests INTEGER NOT NULL DEFAULT 0,
    speed             TEXT,               -- 'standard' | 'fast'
    inference_geo     TEXT,               -- 'global' | 'us' | ...
    estimated         INTEGER NOT NULL DEFAULT 0,  -- 1 = token counts are estimates
    project           TEXT,
    session           TEXT
);
CREATE INDEX IF NOT EXISTS usage_ts ON usage(ts);

-- Token counts for chat-export text, so re-importing does not recount.
-- Keyed by the export's message id + text length, never by anything derived from the text.
CREATE TABLE IF NOT EXISTS token_cache (
    msg_key TEXT NOT NULL,
    model   TEXT NOT NULL,
    tokens  INTEGER NOT NULL,
    PRIMARY KEY (msg_key, model)
);

CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
"""

CHAT_PROJECT_LABEL = "(Claude.ai chats)"  # chats are stored under this, never under their titles

COLUMNS = [
    "id", "source", "account", "ts", "model", "input_tokens", "cache_write_5m",
    "cache_write_1h", "cache_read", "output_tokens", "web_search_requests", "speed",
    "inference_geo", "estimated", "project", "session",
]


def connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA trusted_schema=OFF")  # merge-db attaches files from elsewhere: run no code from them
    con.executescript(SCHEMA)
    migrate_chat_privacy(con)
    return con


def _neutralise_chat_titles(con: sqlite3.Connection) -> int:
    return con.execute("UPDATE usage SET project=? WHERE source='chat' AND project IS NOT ?",
                       (CHAT_PROJECT_LABEL, CHAT_PROJECT_LABEL)).rowcount


def migrate_chat_privacy(con: sqlite3.Connection) -> None:
    """Once: drop the old text-hash cache and replace stored chat titles with a neutral label.

    Two steps, recorded in meta, so an interruption never skips the second: the rewrite, then
    a VACUUM so the old hashes and titles don't linger in free pages. If the VACUUM can't run
    now (another process is reading the database), the next connection tries it again.
    """
    state = get_meta(con, "chat_privacy_v1")
    if state == "done":
        return
    con.execute("PRAGMA secure_delete=ON")  # freed pages are zeroed even before the VACUUM runs
    if state != "vacuum":  # anything unrecognised redoes the rewrite (fail closed)
        changed = _neutralise_chat_titles(con)
        if "sha256" in [r[1] for r in con.execute("PRAGMA table_info(token_cache)")]:
            con.execute("DROP TABLE token_cache")
            con.executescript(SCHEMA)
            changed = 1
        set_meta(con, "chat_privacy_v1", "vacuum" if changed else "done")
        if not changed:
            return
    try:
        con.execute("VACUUM")
    except sqlite3.OperationalError:
        return  # e.g. "database is locked": done on a later connection
    set_meta(con, "chat_privacy_v1", "done")


def upsert_usage(con: sqlite3.Connection, records: list[dict]) -> int:
    """Insert new records or replace existing ones with the same id. Returns rows new to the DB."""
    before = con.execute("SELECT COUNT(*) FROM usage").fetchone()[0]
    sql = (
        f"INSERT OR REPLACE INTO usage ({','.join(COLUMNS)}) "
        f"VALUES ({','.join('?' * len(COLUMNS))})"
    )
    con.executemany(sql, [tuple(r.get(c) for c in COLUMNS) for r in records])
    con.commit()
    return con.execute("SELECT COUNT(*) FROM usage").fetchone()[0] - before


def merge_db(con: sqlite3.Connection, other: Path) -> int:
    """Copy usage rows from another tracker database (e.g. from another computer)."""
    before = con.execute("SELECT COUNT(*) FROM usage").fetchone()[0]
    con.execute("ATTACH DATABASE ? AS other", (str(other),))
    try:
        cols = ",".join(COLUMNS)
        # The other computer may still hold chat titles: replace them while copying, so they are
        # never written here (not even into pages a later UPDATE would free).
        picks = ",".join("CASE WHEN source='chat' THEN ? ELSE project END" if c == "project" else c
                         for c in COLUMNS)
        con.execute(f"INSERT OR IGNORE INTO usage ({cols}) SELECT {picks} FROM other.usage", (CHAT_PROJECT_LABEL,))
        con.commit()
    finally:
        con.execute("DETACH DATABASE other")
    return con.execute("SELECT COUNT(*) FROM usage").fetchone()[0] - before


def prune(con: sqlite3.Connection, before_iso: str) -> int:
    """Delete usage older than `before_iso` (an ISO UTC timestamp). Returns rows deleted."""
    n = con.execute("DELETE FROM usage WHERE ts < ?", (before_iso,)).rowcount
    con.commit()
    if n:
        con.execute("VACUUM")  # release the deleted rows' pages instead of leaving them in the file
    return n


def set_meta(con, key, value):
    con.execute("INSERT OR REPLACE INTO meta VALUES (?, ?)", (key, value))
    con.commit()


def get_meta(con, key):
    row = con.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return row[0] if row else None
