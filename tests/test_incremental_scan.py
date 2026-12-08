"""Incremental reading of Claude Code transcripts: only appended bytes are read, and the best line
per response still wins whichever file or refresh it arrives in."""

import json
import os
import sqlite3

import pytest

from claude_api_cost import claude_code, db
from test_claude_api_cost import _line, rec

PARTIAL = {"input_tokens": 2, "output_tokens": 15}
FULL = {"input_tokens": 2, "output_tokens": 90,
        "iterations": [{"type": "message", "input_tokens": 2, "output_tokens": 90}]}


@pytest.fixture
def env(tmp_path):
    root = tmp_path / "projects"
    (root / "p").mkdir(parents=True)
    return root, db.connect(tmp_path / "u.sqlite")


def refresh(con, root, **kw):
    return claude_code.refresh_source(con, root, "a", None, **kw)


def outputs(con):
    return sorted(tuple(r) for r in con.execute("SELECT id, output_tokens FROM usage"))


def write(path, *lines, mode="w"):
    with open(path, mode, encoding="utf-8", newline="") as fh:   # "\n" as Claude Code writes it, on every system
        fh.write("".join(x + "\n" for x in lines))


# ---------------------------------------------------------------- the best line wins, across refreshes

def test_partial_then_complete_line_in_a_later_refresh(env):
    root, con = env
    f = root / "p" / "s.jsonl"
    write(f, _line("m", "r", PARTIAL))
    refresh(con, root)
    assert outputs(con) == [("cc:m|r#0", 15)]
    write(f, _line("m", "r", FULL), mode="a")
    refresh(con, root)
    assert outputs(con) == [("cc:m|r#0", 90)]


def test_complete_line_survives_a_stale_partial_copy_in_another_file(env):
    root, con = env
    write(root / "p" / "a.jsonl", _line("m", "r", FULL))
    refresh(con, root)
    write(root / "p" / "b.jsonl", _line("m", "r", PARTIAL))  # e.g. a resumed session's older copy
    _recs, stats, _new = refresh(con, root)
    assert stats["bytes_read"] > 0                           # the new file was read...
    assert outputs(con) == [("cc:m|r#0", 90)]                # ...and refused


def test_complete_line_survives_a_partial_copy_read_first_in_the_same_refresh(env):
    root, con = env
    write(root / "p" / "a.jsonl", _line("m", "r", FULL))
    write(root / "p" / "b.jsonl", _line("m", "r", PARTIAL))
    refresh(con, root)
    assert outputs(con) == [("cc:m|r#0", 90)]


def test_resumed_session_duplicates_across_files_count_once(env):
    root, con = env
    (root / "q").mkdir()
    write(root / "p" / "a.jsonl", _line("m1", "r1", FULL), _line("m2", "r2", FULL))
    write(root / "q" / "b.jsonl", _line("m1", "r1", FULL), _line("m2", "r2", FULL), _line("m3", "r3", FULL))
    refresh(con, root)
    write(root / "q" / "c.jsonl", _line("m3", "r3", FULL))
    refresh(con, root)
    assert [r[0] for r in outputs(con)] == ["cc:m1|r1#0", "cc:m2|r2#0", "cc:m3|r3#0"]


def test_upsert_refuses_a_lower_rank_but_replaces_unknown_and_equal(tmp_path):
    con = db.connect(tmp_path / "u.sqlite")
    db.upsert_usage(con, [rec(id="x", output_tokens=5, completeness=10)])
    db.upsert_usage(con, [rec(id="x", output_tokens=1, completeness=9)])
    assert con.execute("SELECT output_tokens FROM usage").fetchone()[0] == 5
    db.upsert_usage(con, [rec(id="x", output_tokens=6, completeness=10)])
    assert con.execute("SELECT output_tokens FROM usage").fetchone()[0] == 6
    db.upsert_usage(con, [rec(id="x", output_tokens=7)])  # no rank (a chat import): replaces, as before
    assert con.execute("SELECT output_tokens FROM usage").fetchone()[0] == 7
    db.upsert_usage(con, [rec(id="x", output_tokens=8, completeness=1)])  # unknown stored rank: anything replaces
    assert con.execute("SELECT output_tokens FROM usage").fetchone()[0] == 8


# ---------------------------------------------------------------- reading only what is new

def test_second_refresh_reads_only_the_appended_bytes(env):
    root, con = env
    f = root / "p" / "big.jsonl"
    write(f, *[_line(f"m{i}", f"r{i}", FULL) for i in range(3000)])
    size = f.stat().st_size
    assert size > 500_000
    _r, first, _n = refresh(con, root)
    assert first["bytes_read"] == size                       # before: this was read again every minute
    extra = [_line("new1", "r", FULL), _line("new2", "r", FULL)]
    write(f, *extra, mode="a")
    appended = sum(len(x) + 1 for x in extra)
    recs, second, new = refresh(con, root)
    assert second["bytes_read"] == appended and new == 2 and len(recs) == 2
    _r, third, _n = refresh(con, root)
    assert third["bytes_read"] == 0                          # nothing changed: nothing opened
    assert con.execute("SELECT COUNT(*) FROM usage").fetchone()[0] == 3002


def test_lines_ending_in_crlf_are_read_and_resumed_like_any_other(env):
    root, con = env
    f = root / "p" / "s.jsonl"
    f.write_bytes((_line("m1", "r1", FULL) + "\r\n").encode())   # a transcript saved by a Windows editor
    refresh(con, root)
    assert db.load_marks(con, str(root))["p/s.jsonl"][3] == f.stat().st_size
    with open(f, "ab") as fh:
        fh.write((_line("m2", "r2", FULL) + "\r\n").encode())
    _r, stats, new = refresh(con, root)
    assert new == 1 and stats["bytes_read"] == len(_line("m2", "r2", FULL)) + 2
    assert [r[0] for r in outputs(con)] == ["cc:m1|r1#0", "cc:m2|r2#0"]


def test_a_line_half_written_is_read_once_it_is_complete(env):
    root, con = env
    f = root / "p" / "s.jsonl"
    first, second = _line("m1", "r1", FULL), _line("m2", "r2", FULL)
    f.write_bytes((first + "\n" + second[:40]).encode())
    refresh(con, root)
    assert [r[0] for r in outputs(con)] == ["cc:m1|r1#0"]
    saved = db.load_marks(con, str(root))["p/s.jsonl"]
    assert saved[3] == len(first) + 1                        # the offset stops before the unfinished line
    with open(f, "a", encoding="utf-8", newline="") as fh:
        fh.write(second[40:] + "\n")
    _r, stats, _n = refresh(con, root)
    assert stats["bytes_read"] == len(second) + 1
    assert [r[0] for r in outputs(con)] == ["cc:m1|r1#0", "cc:m2|r2#0"]


def test_an_unterminated_but_valid_last_line_counts_and_is_read_again_harmlessly(env):
    root, con = env
    f = root / "p" / "s.jsonl"
    f.write_bytes((_line("m1", "r1", PARTIAL)).encode())                 # no newline yet
    refresh(con, root)
    assert outputs(con) == [("cc:m1|r1#0", 15)]
    f.write_bytes((_line("m1", "r1", FULL) + "\n").encode())             # the writer finished the line differently
    refresh(con, root)
    assert outputs(con) == [("cc:m1|r1#0", 90)]


# ---------------------------------------------------------------- files that change under us

def test_truncated_and_rewritten_file_is_read_again_from_the_start(env):
    root, con = env
    f = root / "p" / "s.jsonl"
    write(f, *[_line(f"m{i}", "r", FULL) for i in range(5)])
    refresh(con, root)
    write(f, _line("m0", "r", FULL), _line("n1", "r", FULL))  # same inode, shorter
    _r, stats, _n = refresh(con, root)
    assert stats["bytes_read"] == f.stat().st_size
    ids = [r[0] for r in outputs(con)]
    assert ids == sorted(["cc:m%d|r#0" % i for i in range(5)] + ["cc:n1|r#0"])  # nothing lost, nothing doubled


def test_touching_a_file_without_growing_it_rereads_it(env):
    root, con = env
    f = root / "p" / "s.jsonl"
    write(f, _line("m1", "r", FULL))
    refresh(con, root)
    st = f.stat()
    os.utime(f, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))
    _r, stats, _n = refresh(con, root)
    assert stats["bytes_read"] == st.st_size


def test_file_replaced_by_a_different_file_of_the_same_name(env):
    root, con = env
    f = root / "p" / "s.jsonl"
    write(f, _line("m1", "r", FULL))
    refresh(con, root)
    other = root / "p" / "new.tmp"
    write(other, _line("x1", "r", FULL), _line("x2", "r", FULL), _line("x3", "r", FULL))
    other.replace(f)                                         # bigger, newer, and a different inode
    _r, stats, _n = refresh(con, root)
    assert stats["bytes_read"] == f.stat().st_size
    assert [r[0] for r in outputs(con)] == ["cc:m1|r#0", "cc:x1|r#0", "cc:x2|r#0", "cc:x3|r#0"]


def test_a_saved_offset_that_no_longer_follows_a_line_break_means_read_from_the_start(env):
    root, con = env
    f = root / "p" / "s.jsonl"
    line = _line("m1", "r", FULL)
    write(f, line)
    refresh(con, root)
    f.write_bytes(("XXXXX" + line + "\n" + _line("m2", "r", FULL) + "\n").encode())  # rewritten in place, and larger
    _r, stats, _n = refresh(con, root)
    assert stats["bytes_read"] == f.stat().st_size
    assert "cc:m2|r#0" in [r[0] for r in outputs(con)]


def test_deleted_file_is_forgotten_but_its_rows_stay(env):
    root, con = env
    f = root / "p" / "s.jsonl"
    write(f, _line("m1", "r", FULL))
    refresh(con, root)
    f.unlink()
    _r, stats, _n = refresh(con, root)
    assert stats["files"] == 0 and db.load_marks(con, str(root)) == {}
    assert outputs(con) == [("cc:m1|r#0", 90)]


def test_files_older_than_the_window_are_ignored_and_forgotten(env):
    root, con = env
    old, new = root / "p" / "old.jsonl", root / "p" / "new.jsonl"
    write(old, _line("m1", "r", FULL))
    write(new, _line("m2", "r", FULL))
    os.utime(old, (1_000_000_000, 1_000_000_000))
    claude_code.refresh_source(con, root, "a", 1_500_000_000)  # window starts after "old"
    assert [r[0] for r in outputs(con)] == ["cc:m2|r#0"]
    assert list(db.load_marks(con, str(root))) == ["p/new.jsonl"]


def test_full_scan_ignores_saved_positions(env):
    root, con = env
    f = root / "p" / "s.jsonl"
    write(f, _line("m1", "r", FULL))
    refresh(con, root)
    _r, stats, _n = refresh(con, root, full=True)
    assert stats["bytes_read"] == f.stat().st_size
    assert list(db.load_marks(con, str(root))) == ["p/s.jsonl"]


# ---------------------------------------------------------------- project labels

def test_label_found_in_a_later_read_relabels_earlier_rows(env, tmp_path):
    root, con = env
    cwd = str(tmp_path / "work")
    folder = claude_code._encode_path(cwd)
    (root / folder).mkdir()
    f = root / folder / "s.jsonl"
    write(f, _line("m1", "r", FULL))                         # no cwd on this line: labelled by folder
    refresh(con, root)
    assert con.execute("SELECT project FROM usage").fetchone()[0] == folder
    d = json.loads(_line("m2", "r", FULL))
    d["cwd"] = cwd
    write(f, json.dumps(d), mode="a")
    refresh(con, root)
    labels = {r[0] for r in con.execute("SELECT project FROM usage")}
    assert labels == {claude_code._pretty_path(cwd)}
    write(f, _line("m3", "r", FULL), mode="a")               # a later read without cwd keeps the label
    refresh(con, root)
    assert {r[0] for r in con.execute("SELECT project FROM usage")} == labels


# ---------------------------------------------------------------- migration

def test_migration_from_the_previous_schema_keeps_data(tmp_path):
    path = tmp_path / "old.sqlite"
    raw = sqlite3.connect(path)
    old_schema = db.SCHEMA.split("-- How far each")[0].replace(
        ",\n    completeness      INTEGER             -- how complete the transcript line was (see claude_code); NULL = unknown", "")
    assert "completeness" not in old_schema
    raw.executescript(old_schema + "CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);")
    cols = [c for c in db.COLUMNS if c != "completeness"]
    row = rec(id="cc:m|r#0", output_tokens=15, project="proj")
    raw.execute(f"INSERT INTO usage ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})", [row[c] for c in cols])
    raw.execute("INSERT INTO meta VALUES ('scanned_signature', 'old')")
    raw.execute("INSERT INTO meta VALUES ('keep', 'me')")
    raw.execute("PRAGMA user_version=1")
    raw.commit()
    raw.close()
    con = db.connect(path)
    assert con.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION
    assert [tuple(r) for r in con.execute("SELECT id, output_tokens, project, completeness FROM usage")] == [
        ("cc:m|r#0", 15, "proj", None)]
    assert db.get_meta(con, "scanned_signature") is None and db.get_meta(con, "keep") == "me"
    assert con.execute("SELECT COUNT(*) FROM scanned_files").fetchone()[0] == 0
    # The old, rank-less row is replaceable by whatever a full read finds, and gets its rank.
    root = tmp_path / "projects"
    (root / "p").mkdir(parents=True)
    write(root / "p" / "s.jsonl", _line("m", "r", FULL))
    refresh(con, root)
    assert [tuple(r) for r in con.execute("SELECT output_tokens, completeness IS NOT NULL FROM usage")] == [(90, 1)]


def test_merge_db_accepts_a_database_from_the_previous_schema(tmp_path):
    con = db.connect(tmp_path / "a.sqlite")
    old = sqlite3.connect(tmp_path / "b.sqlite")
    cols = [c for c in db.COLUMNS if c != "completeness"]
    old.execute(f"CREATE TABLE usage ({','.join(cols)})")
    row = rec(id="z")
    old.execute(f"INSERT INTO usage VALUES ({','.join('?' * len(cols))})", [row[c] for c in cols])
    old.commit()
    old.close()
    assert db.merge_db(con, tmp_path / "b.sqlite") == 1
