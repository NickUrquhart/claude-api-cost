"""SQLite storage for usage records. Imports are idempotent (primary key = record id)."""

from __future__ import annotations

import contextlib
import os
import re
import sqlite3
import sys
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
    session           TEXT,
    completeness      INTEGER             -- how complete the transcript line was (see claude_code); NULL = unknown
);
CREATE INDEX IF NOT EXISTS usage_ts ON usage(ts);

-- How far each Claude Code transcript has been read, so a refresh reads only what was appended.
-- Only file names, sizes, times and byte positions: nothing from inside the files.
CREATE TABLE IF NOT EXISTS scanned_files (
    root     TEXT NOT NULL,     -- the transcript folder
    path     TEXT NOT NULL,     -- the file, relative to it
    file_id  TEXT NOT NULL,     -- device:inode, to tell a replaced file from a grown one
    size     INTEGER NOT NULL,
    mtime_ns INTEGER NOT NULL,
    offset   INTEGER NOT NULL,  -- start of the first line not yet fully read
    PRIMARY KEY (root, path)
);

-- The working directory each project folder was named after, found in the first line that said so.
CREATE TABLE IF NOT EXISTS project_labels (folder TEXT PRIMARY KEY, label TEXT NOT NULL);

-- Token counts for chat-export text, so re-importing does not recount.
-- Keyed by the export's message id and the message's own timestamp, never by anything from the text.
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
    "inference_geo", "estimated", "project", "session", "completeness",
]


SCHEMA_VERSION = 2  # 2: usage.completeness, scanned_files, project_labels
BUSY_SECONDS = 30  # how long a reader or writer waits for another process before "database is locked"


def connect(path: Path) -> sqlite3.Connection:
    """Open the database for use by several processes at once (refresh, report, the status line).

    Write-ahead logging lets a report read while a refresh writes, instead of failing with
    "database is locked"; the data stays in this one folder (the -wal and -shm files are listed in
    config.DATA_FILES and disappear when the last connection closes). The menu bar app and tray
    never open the database, they read the JSON files, so the extra files affect nothing else."""
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path, timeout=BUSY_SECONDS)
    con.row_factory = sqlite3.Row
    con.execute(f"PRAGMA busy_timeout={BUSY_SECONDS * 1000}")
    con.execute("PRAGMA trusted_schema=OFF")  # merge-db attaches files from elsewhere: run no code from them
    new_schema = con.execute("PRAGMA user_version").fetchone()[0] < SCHEMA_VERSION
    if new_schema:
        con.execute("PRAGMA auto_vacuum=INCREMENTAL")  # only takes effect on a new file; see _reclaim
    try:
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("PRAGMA synchronous=NORMAL")  # safe with WAL; fewer disk syncs on every minute's write
    except sqlite3.OperationalError:
        pass  # e.g. a file system without shared memory: the default journal works, only less concurrently
    if new_schema:
        con.executescript(SCHEMA)  # not on every connect: it needs the write lock
        _migrate(con)
        con.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
    migrate_chat_privacy(con)
    return con


def _migrate(con: sqlite3.Connection) -> None:
    """Bring a database from an earlier version up to date, keeping its data.

    Existing rows get no completeness (NULL): any line read later may replace them, so a rescan
    can still improve a partial record. The next refresh then reads every transcript from the
    start (no saved positions yet, and the "nothing changed" shortcut is cleared) and fills the
    completeness in for everything inside the window."""
    if "completeness" not in [r[1] for r in con.execute("PRAGMA table_info(usage)")]:
        con.execute("ALTER TABLE usage ADD COLUMN completeness INTEGER")
    con.execute("DELETE FROM meta WHERE key='scanned_signature'")
    con.commit()  # a later VACUUM cannot run inside an open transaction


_IS_CHAT = "lower(trim(source))='chat'"


def _neutralise_chat_titles(con: sqlite3.Connection) -> int:
    """Chat rows under the neutral label, and token-cache keys only of the current form."""
    n = con.execute(f"UPDATE usage SET project=? WHERE {_IS_CHAT} AND project IS NOT ?",
                    (CHAT_PROJECT_LABEL, CHAT_PROJECT_LABEL)).rowcount
    if "msg_key" in [r[1] for r in con.execute("PRAGMA table_info(token_cache)")]:
        stale = [(k,) for (k,) in con.execute("SELECT DISTINCT msg_key FROM token_cache") if not is_cache_key(k)]
        con.executemany("DELETE FROM token_cache WHERE msg_key=?", stale)
        n += len(stale)
    return n


# The only form a token-cache key may have: the export's message id, "@", the message's timestamp.
_CACHE_KEY = re.compile(r"[A-Za-z0-9-]{1,64}@[0-9T:.Z+-]{1,40}")


def is_cache_key(key) -> bool:
    """Shared by the writer (chat_export.cache_key) and the purge above: one definition."""
    return isinstance(key, str) and _CACHE_KEY.fullmatch(key) is not None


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


@contextlib.contextmanager
def refresh_lock(ddir: Path):
    """Yields True if this process may refresh, False if another refresh is already running.

    A refresh can outlast its one-minute interval (a big first scan); two at once would only
    repeat each other's work and fight over the database."""
    fd = os.open(ddir / ".refresh.lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        try:
            if sys.platform == "win32":
                import msvcrt
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            yield False
            return
        try:
            yield True
        finally:
            if sys.platform == "win32":
                import msvcrt
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    finally:
        os.close(fd)


def upsert_usage(con: sqlite3.Connection, records: list[dict]) -> int:
    """Insert new records or replace existing ones with the same id. Returns rows new to the DB.

    A record is never replaced by a less complete one (a stale partial copy of a response, read
    again from another file or after a restart); equal or better, or unknown, replaces it."""
    if not records:
        return 0
    before = con.execute("SELECT COUNT(*) FROM usage").fetchone()[0]
    sets = ",".join(f"{c}=excluded.{c}" for c in COLUMNS if c != "id")
    sql = (
        f"INSERT INTO usage ({','.join(COLUMNS)}) VALUES ({','.join('?' * len(COLUMNS))}) "
        f"ON CONFLICT(id) DO UPDATE SET {sets} "
        "WHERE usage.completeness IS NULL OR excluded.completeness IS NULL "
        "OR excluded.completeness >= usage.completeness"
    )
    con.executemany(sql, [tuple(r.get(c) for c in COLUMNS) for r in records])
    con.commit()
    return con.execute("SELECT COUNT(*) FROM usage").fetchone()[0] - before


def load_marks(con: sqlite3.Connection, root: str) -> dict[str, tuple]:
    """{file: (file_id, size, mtime_ns, offset)} for the transcripts already read under root."""
    return {p: (fid, size, mt, off) for p, fid, size, mt, off in con.execute(
        "SELECT path, file_id, size, mtime_ns, offset FROM scanned_files WHERE root=?", (root,))}


def save_marks(con: sqlite3.Connection, root: str, marks: dict[str, tuple]) -> None:
    """Replace root's saved positions; files no longer listed (deleted, or out of the window) are forgotten."""
    known = load_marks(con, root)  # usually one or two files changed: write only those
    con.executemany("DELETE FROM scanned_files WHERE root=? AND path=?",
                    [(root, p) for p in known if p not in marks])
    con.executemany("INSERT OR REPLACE INTO scanned_files VALUES (?,?,?,?,?,?)",
                    [(root, p, *m) for p, m in marks.items() if known.get(p) != tuple(m)])
    con.commit()


def load_labels(con: sqlite3.Connection) -> dict[str, str]:
    return dict(con.execute("SELECT folder, label FROM project_labels").fetchall())


def save_labels(con: sqlite3.Connection, labels: dict[str, str]) -> None:
    """Remember newly found project labels, and relabel rows stored earlier under the folder name."""
    for folder, label in labels.items():
        con.execute("INSERT OR REPLACE INTO project_labels VALUES (?,?)", (folder, label))
        con.execute("UPDATE usage SET project=? WHERE project=? AND source='claude_code'", (label, folder))
    con.commit()


def merge_db(con: sqlite3.Connection, other: Path) -> int:
    """Copy usage rows from another tracker database (e.g. from another computer)."""
    before = con.execute("SELECT COUNT(*) FROM usage").fetchone()[0]
    con.execute("ATTACH DATABASE ? AS other", (str(other),))
    try:
        theirs = [r[1] for r in con.execute("PRAGMA other.table_info(usage)")]
        columns = [c for c in COLUMNS if c in theirs]  # a database from an older version has no completeness
        cols = ",".join(columns)
        # The other computer may still hold chat titles: replace them while copying, so they are
        # never written here (not even into pages a later UPDATE would free).
        picks = ",".join(f"CASE WHEN {_IS_CHAT} THEN ? ELSE project END" if c == "project" else c
                         for c in columns)
        con.execute(f"INSERT OR IGNORE INTO usage ({cols}) SELECT {picks} FROM other.usage", (CHAT_PROJECT_LABEL,))
        _neutralise_chat_titles(con)  # and anything already here, whatever its spelling of "chat"
        con.commit()
    finally:
        con.execute("DETACH DATABASE other")
    return con.execute("SELECT COUNT(*) FROM usage").fetchone()[0] - before


def prune(con: sqlite3.Connection, before_iso: str) -> int:
    """Delete usage older than `before_iso` (an ISO UTC timestamp). Returns rows deleted."""
    n = con.execute("DELETE FROM usage WHERE ts < ?", (before_iso,)).rowcount
    con.commit()
    if n:
        _reclaim(con)
    return n


def _reclaim(con: sqlite3.Connection) -> None:
    """Give the deleted rows' pages back to the file system. Never allowed to fail the refresh.

    A database in incremental auto-vacuum mode frees them cheaply, a few at a time. An older file
    is converted once with a full VACUUM (which rewrites the file and needs it to itself); if
    another process is using the database just then, the next prune tries again."""
    try:
        if con.execute("PRAGMA auto_vacuum").fetchone()[0] == 2:
            con.execute("PRAGMA incremental_vacuum").fetchall()  # steps one page per row fetched
        else:
            con.execute("PRAGMA auto_vacuum=INCREMENTAL")
            con.execute("VACUUM")
        con.commit()
    except sqlite3.OperationalError:
        pass


def set_meta(con, key, value):
    con.execute("INSERT OR REPLACE INTO meta VALUES (?, ?)", (key, value))
    con.commit()


def get_meta(con, key):
    row = con.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return row[0] if row else None
