"""Claude.ai chat import: the HTTPS client, the confirmation, and what is (not) stored."""

import io
import json
import re
import sqlite3
import sys
import urllib.error
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from claude_api_cost import chat_export, cli, db

KEY = "fake-test-key-SECRETSECRETSECRET"
TITLE = "My divorce lawyer notes"
TEXT = "very private words about my health"


@pytest.fixture(autouse=True)
def _isolated(tmp_path_factory, monkeypatch):
    home = tmp_path_factory.mktemp("home")
    monkeypatch.setattr(Path, "home", staticmethod(lambda: home))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv(chat_export.KEY_VAR, KEY)
    monkeypatch.setattr(chat_export, "_sleep", lambda s: None)


class FakeResp:
    def __init__(self, body: bytes):
        self.body = body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self, n=-1):
        return self.body if n < 0 else self.body[:n]


def http_error(code, body=b"", headers=None):
    return urllib.error.HTTPError(chat_export.COUNT_URL, code, "x", headers or {}, io.BytesIO(body))


class FakeNet:
    """Replaces chat_export._open: plays back a script of responses/exceptions."""

    def __init__(self, script):
        self.script = list(script)
        self.requests = []

    def __call__(self, req):
        self.requests.append(req)
        item = self.script.pop(0) if self.script else FakeResp(b'{"input_tokens": 9}')
        if isinstance(item, Exception):
            raise item
        return item


def net(monkeypatch, *script):
    fake = FakeNet(script)
    monkeypatch.setattr(chat_export, "_open", fake)
    return fake


# ------------------------------------------------------------------ client

def test_request_shape(monkeypatch):
    fake = net(monkeypatch, FakeResp(b'{"input_tokens": 42}'))
    assert chat_export.CountTokensClient().count_tokens("claude-sonnet-5-5", "hello") == 42
    req = fake.requests[0]
    assert req.full_url == "https://api.anthropic.com/v1/messages/count_tokens"
    assert req.get_method() == "POST"
    h = {k.lower(): v for k, v in req.header_items()}
    assert h["x-api-key"] == KEY and h["anthropic-version"] == chat_export.API_VERSION
    assert h["content-type"] == "application/json"
    assert h["user-agent"].startswith("claude-api-cost/") and "@" not in h["user-agent"]
    assert json.loads(req.data) == {"model": "claude-sonnet-5-5", "messages": [{"role": "user", "content": "hello"}]}


def test_missing_or_odd_key_is_refused_without_echo(monkeypatch):
    monkeypatch.delenv(chat_export.KEY_VAR)
    with pytest.raises(chat_export.ChatApiError, match="ANTHROPIC_API_KEY"):
        chat_export.CountTokensClient()
    monkeypatch.setenv(chat_export.KEY_VAR, "fake-bad\nkey")
    with pytest.raises(chat_export.ChatApiError) as e:
        chat_export.CountTokensClient()
    assert "fake-bad" not in str(e.value)


def test_retries_honour_retry_after_with_cap(monkeypatch):
    waits = []
    monkeypatch.setattr(chat_export, "_sleep", waits.append)
    fake = net(monkeypatch, http_error(429, headers={"retry-after": "7"}), http_error(529, headers={"retry-after": "9999"}),
               http_error(500), FakeResp(b'{"input_tokens": 3}'))
    assert chat_export.CountTokensClient().count_tokens("m", "t") == 3
    assert len(fake.requests) == 4
    assert waits[0] == 7 and waits[1] == chat_export.MAX_WAIT_S and 0 < waits[2] <= 31


def test_gives_up_after_max_attempts(monkeypatch):
    fake = net(monkeypatch, *[http_error(529)] * 20)
    with pytest.raises(chat_export.ChatApiError, match="529"):
        chat_export.CountTokensClient().count_tokens("m", "t")
    assert len(fake.requests) == chat_export.MAX_ATTEMPTS


def test_network_errors_are_retried_then_reported(monkeypatch):
    fake = net(monkeypatch, *[urllib.error.URLError("boom " + KEY)] * 20)
    with pytest.raises(chat_export.ChatApiError) as e:
        chat_export.CountTokensClient().count_tokens("m", "t")
    assert len(fake.requests) == chat_export.MAX_ATTEMPTS and KEY not in str(e.value)


@pytest.mark.parametrize("code,word", [(401, "rejected"), (403, "not allowed"), (404, "model"), (400, "rejected"), (413, "too large")])
def test_clear_errors_that_do_not_retry_or_leak(monkeypatch, code, word):
    body = json.dumps({"type": "error", "error": {"type": "invalid_request_error",
                                                  "message": f"{TEXT} {KEY}"}}).encode()
    fake = net(monkeypatch, http_error(code, body))
    with pytest.raises(chat_export.ChatApiError) as e:
        chat_export.CountTokensClient().count_tokens("claude-x", TEXT)
    msg = str(e.value)
    assert word in msg and len(fake.requests) == 1
    assert KEY not in msg and TEXT not in msg and e.value.__cause__ is None and e.value.__suppress_context__


def test_oversized_or_malformed_responses_are_rejected(monkeypatch):
    net(monkeypatch, FakeResp(b" " * (chat_export.MAX_RESPONSE_BYTES + 5)))
    with pytest.raises(chat_export.ChatApiError):
        chat_export.CountTokensClient().count_tokens("m", "t")
    net(monkeypatch, FakeResp(b'{"input_tokens": "many"}'))
    with pytest.raises(chat_export.ChatApiError):
        chat_export.CountTokensClient().count_tokens("m", "t")


def test_redirects_are_not_followed():
    assert chat_export._NoRedirect().redirect_request(None, None, 302, "x", {}, "http://evil/") is None


# ------------------------------------------------------------------ cache

class Counting:
    def __init__(self):
        self.calls = []

    def count_tokens(self, model, text):
        self.calls.append((model, text))
        return 7 + len(text.split())


def test_cache_keys_hold_no_text_and_separate_models_and_edits(tmp_path):
    con = db.connect(tmp_path / "u.sqlite")
    cl = Counting()
    tc = chat_export.TokenCounter(con, client=cl)
    assert tc.count("m1", "a b c", "msg1", "2026-11-01T10:00:00Z") == 3
    assert tc.count("m1", "a b c", "msg1", "2026-11-01T10:00:00Z") == 3
    assert len(cl.calls) == 2  # overhead probe + one count; second from cache
    tc.count("m2", "a b c", "msg1", "2026-11-01T10:00:00Z")  # another model is counted again
    tc.count("m1", "a b c d", "msg1", "2026-11-02T09:00:00Z")  # changed (newer updated_at): counted again
    n = len(cl.calls)
    tc.count("m1", "x y", None)  # no id: counted, never cached
    tc.count("m1", "x y", None)
    assert len(cl.calls) == n + 2
    rows = con.execute("SELECT msg_key, model FROM token_cache").fetchall()
    assert {tuple(r) for r in rows} == {("msg1@2026-11-01T10:00:00Z", "m1"), ("msg1@2026-11-01T10:00:00Z", "m2"),
                                        ("msg1@2026-11-02T09:00:00Z", "m1")}
    assert [c[1] for c in con.execute("PRAGMA table_info(token_cache)")] == ["msg_key", "model", "tokens"]


def test_per_message_memo_is_per_model(tmp_path):
    seen = []

    class C:
        def count(self, model, text, msg_id=None, version=None):
            seen.append(model)
            return 1

    msg = {"uuid": "h", "sender": "human", "created_at": "2026-11-01T10:00:00Z", "text": "hi"}
    r1 = {"uuid": "a1", "sender": "assistant", "created_at": "2026-11-01T10:00:05Z", "text": "yo", "model": "m-one",
          "parent_message_uuid": "h"}
    r2 = dict(r1, uuid="a2", model="m-two", created_at="2026-11-01T10:00:09Z")
    got = []

    class C:
        def count(self, model, text, msg_id=None, version=None):
            got.append((model, msg_id))
            return 1

    chat_export.build_records([{"uuid": "c", "chat_messages": [msg, r1, r2]}], "p", "m-conv", C())
    # The shared human message is counted once per model, not reused across models.
    assert ("m-one", "h") in got and ("m-two", "h") in got


# ------------------------------------------------------------------ records, migration

def test_records_do_not_carry_the_title():
    conv = {"uuid": "c1", "name": TITLE, "chat_messages": [
        {"uuid": "h", "sender": "human", "created_at": "2026-11-01T10:00:00Z", "text": "hi"},
        {"uuid": "a", "sender": "assistant", "created_at": "2026-11-01T10:00:05Z", "text": "yo"}]}

    class C:
        def count(self, model, text, msg_id=None, version=None):
            return 1

    recs, _ = chat_export.build_records([conv], "p", "m", C())
    assert recs[0]["project"] == db.CHAT_PROJECT_LABEL and recs[0]["session"] == "c1"
    assert TITLE not in json.dumps(recs)


def _old_db(path):
    con = sqlite3.connect(path)
    con.executescript("""
        CREATE TABLE usage (id TEXT PRIMARY KEY, source TEXT NOT NULL, account TEXT NOT NULL, ts TEXT NOT NULL,
            model TEXT NOT NULL, input_tokens INTEGER NOT NULL DEFAULT 0, cache_write_5m INTEGER NOT NULL DEFAULT 0,
            cache_write_1h INTEGER NOT NULL DEFAULT 0, cache_read INTEGER NOT NULL DEFAULT 0,
            output_tokens INTEGER NOT NULL DEFAULT 0, web_search_requests INTEGER NOT NULL DEFAULT 0,
            speed TEXT, inference_geo TEXT, estimated INTEGER NOT NULL DEFAULT 0, project TEXT, session TEXT);
        CREATE TABLE token_cache (sha256 TEXT NOT NULL, model TEXT NOT NULL, tokens INTEGER NOT NULL,
            PRIMARY KEY (sha256, model));
        CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
    """)
    con.execute("INSERT INTO usage (id,source,account,ts,model,project) VALUES ('c1','chat','a','2026-11-01T00:00:00Z','m',?)", (TITLE,))
    con.execute("INSERT INTO usage (id,source,account,ts,model,project) VALUES ('k1','claude_code','a','2026-11-01T00:00:00Z','m','myproj')")
    con.execute("INSERT INTO token_cache VALUES ('deadbeef','m',5)")
    con.commit()
    con.close()


def test_migration_purges_hashes_and_titles_once(tmp_path):
    path = tmp_path / "u.sqlite"
    _old_db(path)
    con = db.connect(path)
    assert con.execute("SELECT COUNT(*) FROM token_cache").fetchone()[0] == 0
    assert [c[1] for c in con.execute("PRAGMA table_info(token_cache)")] == ["msg_key", "model", "tokens"]
    proj = dict(con.execute("SELECT id, project FROM usage").fetchall())
    assert proj == {"c1": db.CHAT_PROJECT_LABEL, "k1": "myproj"}  # Claude Code projects untouched
    con.close()
    assert TITLE.encode() not in path.read_bytes() and b"deadbeef" not in path.read_bytes()
    # Second connect: nothing changes, new cache rows survive.
    con = db.connect(path)
    con.execute("INSERT INTO token_cache VALUES ('m1@2026-11-01T10:00:00Z','m',2)")
    con.commit()
    con.close()
    con = db.connect(path)
    assert con.execute("SELECT COUNT(*) FROM token_cache").fetchone()[0] == 1
    assert db.get_meta(con, "chat_privacy_v1") == "done"



class _VacuumLocked:
    """A connection whose VACUUM fails as if another process were reading the database."""

    def __init__(self, con):
        self._con = con

    def execute(self, sql, *args):
        if sql.strip().upper() == "VACUUM":
            raise sqlite3.OperationalError("database is locked")
        return self._con.execute(sql, *args)

    def __getattr__(self, name):
        return getattr(self._con, name)


def test_migration_retries_the_vacuum_when_the_database_is_busy(tmp_path):
    path = tmp_path / "u.sqlite"
    _old_db(path)
    raw = sqlite3.connect(path)
    db.migrate_chat_privacy(_VacuumLocked(raw))  # rewrite done, VACUUM refused
    assert db.get_meta(raw, "chat_privacy_v1") == "vacuum"
    raw.close()
    con = db.connect(path)  # the next connection finishes the job
    assert db.get_meta(con, "chat_privacy_v1") == "done"
    con.close()
    assert TITLE.encode() not in path.read_bytes() and b"deadbeef" not in path.read_bytes()

def test_merge_scrubs_titles_from_other_computers(tmp_path):
    other = tmp_path / "other.sqlite"
    _old_db(other)
    con = db.connect(tmp_path / "u.sqlite")
    db.merge_db(con, other)
    assert con.execute("SELECT project FROM usage WHERE id='c1'").fetchone()[0] == db.CHAT_PROJECT_LABEL
    assert con.execute("SELECT project FROM usage WHERE id='k1'").fetchone()[0] == "myproj"
    con.close()
    assert TITLE.encode() not in (tmp_path / "u.sqlite").read_bytes()  # never written, not even freed


# ------------------------------------------------------------------ the command

def _export(tmp_path):
    now = datetime.now(timezone.utc) - timedelta(hours=1)
    iso = lambda d: d.strftime("%Y-%m-%dT%H:%M:%SZ")
    conv = {"uuid": "c1", "name": TITLE, "model": "claude-sonnet-5-5", "chat_messages": [
        {"uuid": "h1", "sender": "human", "created_at": iso(now - timedelta(minutes=1)), "text": TEXT},
        {"uuid": "a1", "sender": "assistant", "created_at": iso(now), "text": "reply words here"}]}
    f = tmp_path / "conversations.json"
    f.write_text(json.dumps([conv]))
    return f


def run(tmp_path, *extra):
    return cli.main(["--data-dir", str(tmp_path / "d"), "import-chat", str(_export(tmp_path)), *extra])


class Tty:
    def __init__(self, answer):
        self.answer = answer

    def isatty(self):
        return True

    def readline(self):
        return self.answer + "\n"


def test_refuses_non_interactively_without_yes(tmp_path, monkeypatch, capsys):
    fake = net(monkeypatch)
    assert run(tmp_path) == 1
    assert fake.requests == []
    out = capsys.readouterr()
    assert "--yes" in out.err and "token-counting endpoint" in out.out
    assert TEXT not in out.out + out.err and TITLE not in out.out + out.err


def test_declining_sends_nothing(tmp_path, monkeypatch):
    fake = net(monkeypatch)
    monkeypatch.setattr(sys, "stdin", Tty("n"))
    monkeypatch.setattr("builtins.input", lambda prompt="": "n")
    assert run(tmp_path) == 1 and fake.requests == []


def test_no_key_stops_before_asking(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv(chat_export.KEY_VAR)
    fake = net(monkeypatch)
    assert run(tmp_path, "--yes") == 1 and fake.requests == []
    assert "ANTHROPIC_API_KEY" in capsys.readouterr().err


def test_yes_imports_and_stores_no_text_title_hash_or_key(tmp_path, monkeypatch, capsys):
    fake = net(monkeypatch)
    assert run(tmp_path, "--yes") == 0
    assert fake.requests
    out = capsys.readouterr()
    assert KEY not in out.out + out.err
    ddir = tmp_path / "d"
    for f in ddir.rglob("*"):
        if f.is_file():
            data = f.read_bytes()
            for secret in (KEY, TEXT, TITLE):
                assert secret.encode() not in data, f
    con = sqlite3.connect(ddir / "usage.sqlite")
    assert con.execute("SELECT project FROM usage").fetchall() == [(db.CHAT_PROJECT_LABEL,)]
    # Keys are the export's message id and its timestamp: nothing derived from the text.
    assert all(re.fullmatch(r"[A-Za-z0-9-]+@[0-9T:.Z+-]*", k) for (k,) in con.execute("SELECT msg_key FROM token_cache"))


def test_interactive_yes_proceeds(tmp_path, monkeypatch):
    fake = net(monkeypatch)
    monkeypatch.setattr(sys, "stdin", Tty("y"))
    monkeypatch.setattr("builtins.input", lambda prompt="": "y")
    assert run(tmp_path) == 0 and fake.requests


def test_api_failure_is_reported_without_secrets(tmp_path, monkeypatch, capsys):
    net(monkeypatch, http_error(401, b'{"error":{"type":"authentication_error","message":"bad ' + KEY.encode() + b'"}}'))
    assert run(tmp_path, "--yes") == 1
    out = capsys.readouterr()
    assert "401" in out.err and KEY not in out.out + out.err


@pytest.mark.parametrize("msg_id, version, cached", [
    ("0b6c-11ef", "2026-11-01T10:00:00.123456Z", True),
    ("0b6c-11ef", None, False),                       # no timestamp: counted, not cached
    (None, "2026-11-01T10:00:00Z", False),
    ("../etc", "2026-11-01T10:00:00Z", False),        # odd ids are never stored
    ("a@b", "2026-11-01T10:00:00Z", False),
    ("a" * 65, "2026-11-01T10:00:00Z", False),
    ("ok", "Mon 1 Nov", False),
])
def test_cache_keys_are_validated_before_they_are_stored(tmp_path, msg_id, version, cached):
    con = db.connect(tmp_path / "u.sqlite")
    tc = chat_export.TokenCounter(con, client=Counting())
    tc.count("m1", "a b c", msg_id, version)
    rows = [r[0] for r in con.execute("SELECT msg_key FROM token_cache")]
    assert rows == ([f"{msg_id}@{version}"] if cached else [])


def test_merge_scrubs_chat_titles_whatever_the_spelling_of_the_source(tmp_path):
    other = tmp_path / "other.sqlite"
    _old_db(other)
    raw = sqlite3.connect(other)
    raw.execute("UPDATE usage SET source=' Chat ' WHERE id='c1'")
    raw.commit()
    raw.close()
    con = db.connect(tmp_path / "u.sqlite")
    db.merge_db(con, other)
    assert con.execute("SELECT project FROM usage WHERE id='c1'").fetchone()[0] == db.CHAT_PROJECT_LABEL


def test_cache_keys_of_any_other_form_are_purged(tmp_path):
    con = db.connect(tmp_path / "u.sqlite")
    con.executemany("INSERT INTO token_cache VALUES (?,?,?)", [
        ("m1@2026-11-01T10:00:00Z", "m", 1), ("m2:17", "m", 2), ("m3@", "m", 3), ("x/y@2026", "m", 4)])
    db._neutralise_chat_titles(con)
    assert [k for (k,) in con.execute("SELECT msg_key FROM token_cache")] == ["m1@2026-11-01T10:00:00Z"]
