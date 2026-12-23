"""Updates: what they trust, what they refuse, and how they fail.

Nothing here runs git, scoop or brew, reaches the network or touches the real home folder:
every program is a fake that records how it was called.
"""

import base64
import email.message
import hashlib
import http.client
import importlib.util
import json
import re
import os
import subprocess
import sys
import types
import urllib.error
from pathlib import Path

import pytest

from claude_api_cost import cli, db, scoop_manifest, sources, updates
from test_claude_api_cost import _pretend_platform

# Taken before any fixture replaces it.
REAL_LATEST_VERSION = updates.latest_version
REAL_RUN = updates._run  # the fixture below replaces it

REPO_ROOT = Path(__file__).resolve().parents[1]
TOKEN = "ghp_SECRETTOKEN123456"
SSH = "git@github.com:NickUrquhart/claude-api-cost.git"
SHA = "a" * 40
ZIP_BYTES = b"pretend zip"
ZIP_SHA = hashlib.sha256(ZIP_BYTES).hexdigest()


@pytest.fixture(autouse=True)
def _nothing_real(tmp_path_factory, monkeypatch):
    """No test here may reach the real home folder, a program or the network."""
    home = tmp_path_factory.mktemp("home")
    monkeypatch.setattr(Path, "home", staticmethod(lambda: home))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    tmp = tmp_path_factory.mktemp("tmp")  # every temporary folder the code makes lands here
    monkeypatch.setattr("tempfile.tempdir", str(tmp))

    def refuse(*a, **kw):
        raise AssertionError("a test tried to run a real program or reach the network")

    monkeypatch.setattr(updates, "_run", refuse)
    monkeypatch.setattr(updates.urllib.request, "urlopen", refuse)
    monkeypatch.setattr(updates, "_OPENER", types.SimpleNamespace(open=refuse))
    monkeypatch.setattr(updates, "latest_version", refuse)
    monkeypatch.setattr(updates, "_git", lambda: "git")
    from claude_api_cost import uninstall
    monkeypatch.setattr(uninstall, "_brew", refuse)
    return tmp


@pytest.fixture
def leftovers(_nothing_real):
    """The temporary folders still there (there should be none)."""
    return lambda: sorted(p.name for p in _nothing_real.iterdir())


def done(cmd, out="", rc=0, err=""):
    return subprocess.CompletedProcess(cmd, rc, out, err)


class Fake:
    """Stands in for updates._run: `handlers` get (cmd, env) and return a result, or None to pass."""

    def __init__(self, monkeypatch, *handlers):
        self.calls, self.handlers = [], list(handlers)
        monkeypatch.setattr(updates, "_run", self)

    def __call__(self, cmd, env=None, timeout=60, quiet=True, encoding="utf-8", umask=-1):
        self.umasks = getattr(self, "umasks", []) + [umask]
        self.calls.append((list(cmd), env or {}))
        self.encodings = getattr(self, "encodings", []) + [encoding]
        for h in self.handlers:
            r = h(list(cmd), env or {})
            if isinstance(r, BaseException):
                raise r
            if r is not None:
                return r
        return done(cmd)

    def ran(self, *words):
        return [c for c, _e in self.calls if all(w in c for w in words)]


# ------------------------------------------------------------------ 1. no credentials in a source

@pytest.mark.parametrize("url, bad", [
    (f"https://user:{TOKEN}@github.com/o/r.git", True), (f"https://{TOKEN}@github.com/o/r.git", True),
    ("https://x-access-token:abc@github.com/o/r", True), (f"ssh://git:{TOKEN}@github.com/o/r.git", True),
    ("HTTPS://u:p@host/o/r", True),
    (SSH, False), ("ssh://git@github.com/o/r.git", False), ("https://github.com/o/r", False),
    ("https://host:8443/o/r", False), ("/home/me/clone", False), (None, False), (5, False)])
def test_credentials_in_an_address_are_recognised(url, bad):
    assert sources.has_credentials(url) is bad
    if bad:
        stripped = sources.strip_credentials(url)
        assert "@" not in stripped and not sources.has_credentials(stripped) and TOKEN not in stripped
        assert TOKEN not in sources.redact(f"fatal: unable to access '{url}/': 403")
    else:
        assert sources.strip_credentials(url) == url


def test_redact_keeps_ordinary_ssh_and_hides_userinfo():
    assert sources.redact(f"fatal: 'https://me:{TOKEN}@github.com/o/r' x ssh://git@host/r") == \
        "fatal: 'https://***@github.com/o/r' x ssh://git@host/r"
    assert sources.redact("no address here") == "no address here"


def _installer():
    spec = importlib.util.spec_from_file_location("installer", REPO_ROOT / "packaging" / "linux" / "install.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_installer_refuses_a_token_and_never_prints_it(capsys):
    inst = _installer()
    for url in (f"https://me:{TOKEN}@github.com/o/r.git", f"https://{TOKEN}@github.com/o/r.git"):
        assert inst.main(["--any-os", "--source", url]) == 1
        err = capsys.readouterr().err
        assert TOKEN not in err and "SSH" in err
    # No program was installed.
    assert not (Path.home() / ".local").exists()


def test_installer_records_the_commit_it_was_cloned_at(monkeypatch):
    inst = _installer()
    ok = lambda *a, **kw: done(a[0], SHA + "\n")  # noqa: E731
    monkeypatch.setattr(inst.subprocess, "run", ok)
    assert inst.commit() == SHA
    monkeypatch.setattr(inst.subprocess, "run", lambda *a, **kw: done(a[0], "not a sha", 0))
    assert inst.commit() is None
    monkeypatch.setattr(inst.subprocess, "run", lambda *a, **kw: done(a[0], SHA, 128))
    assert inst.commit() is None

    def missing(*a, **kw):
        raise OSError("no git")
    monkeypatch.setattr(inst.subprocess, "run", missing)
    assert inst.commit() is None


def test_updates_refuse_a_credentialed_source_without_running_anything(leftovers):
    url = f"https://me:{TOKEN}@github.com/o/r.git"  # _run refuses to run: any attempt fails the test
    assert not updates.valid_source(url) and updates.valid_source(SSH)
    with pytest.raises(updates.CheckFailed) as e:
        updates.latest_from_git(url)
    assert TOKEN not in str(e.value) and "SSH" in str(e.value)
    install = {"source": url, "python": "/usr/bin/python3", "program": "/nowhere"}
    with pytest.raises(updates.UpdateFailed) as e:
        updates.update_linux(install, "0.9.0", quiet=True)
    assert TOKEN not in str(e.value) and "SSH" in str(e.value)
    assert leftovers() == []


def test_git_output_is_redacted_before_it_is_kept_or_shown(monkeypatch):
    echo = f"fatal: unable to access 'https://me:{TOKEN}@github.com/o/r.git/': The requested URL returned error: 403"
    Fake(monkeypatch, lambda c, e: done(c, rc=128, err=echo))
    with pytest.raises(updates.CheckFailed) as e:
        updates.latest_from_git("https://github.com/o/r.git")
    assert TOKEN not in str(e.value) and "403" in str(e.value)
    con = db.connect(Path.home() / "u.sqlite")
    monkeypatch.setattr(updates, "latest_version", lambda: (_ for _ in ()).throw(updates.CheckFailed(echo)))
    cli._check_for_update(con)
    assert TOKEN not in db.get_meta(con, "update_error")


def _record(tmp_path, source, mode=0o640):
    program = tmp_path / "lib" / "claude-api-cost"
    program.mkdir(parents=True)
    f = program / "install.json"
    f.write_text(json.dumps({"installer": "claude-api-cost-linux", "version": "0.8.0", "source": source,
                             "python": "/usr/bin/python3", "commit": SHA}))
    f.chmod(mode)
    return program, f


def test_an_old_install_record_with_a_token_is_scrubbed_atomically(tmp_path):
    program, f = _record(tmp_path, f"https://me:{TOKEN}@github.com/o/r.git")
    note = updates.scrub_recorded_source(program)
    assert note and "revoke" in note and TOKEN not in note
    text = f.read_text()
    assert TOKEN not in text and json.loads(text)["source"] == "https://github.com/o/r.git"
    assert json.loads(text)["commit"] == SHA  # the rest is kept
    if os.name != "nt":
        assert (f.stat().st_mode & 0o7777) == 0o640  # permissions kept
    assert sorted(p.name for p in program.iterdir()) == ["install.json"]  # no temporary file left
    assert updates.scrub_recorded_source(program) is None  # nothing more to do


def test_scrub_leaves_good_records_alone_and_survives_odd_ones(tmp_path):
    program, f = _record(tmp_path, SSH)
    before = f.read_text()
    assert updates.scrub_recorded_source(program) is None and f.read_text() == before
    f.write_text("not json")
    assert updates.scrub_recorded_source(program) is None
    assert updates.scrub_recorded_source(tmp_path / "nowhere") is None


def test_scrub_failure_leaves_no_temporary_file(tmp_path, monkeypatch):
    program, f = _record(tmp_path, f"https://{TOKEN}@github.com/o/r.git")
    monkeypatch.setattr(os, "replace", lambda *a: (_ for _ in ()).throw(OSError("disk full")))
    assert updates.scrub_recorded_source(program) is None
    assert sorted(p.name for p in program.iterdir()) == ["install.json"]


def test_refresh_tells_about_the_scrub_for_a_week(tmp_path, monkeypatch):
    con = db.connect(tmp_path / "u.sqlite")
    monkeypatch.setattr(updates, "scrub_recorded_source", lambda *a: updates.SCRUBBED)
    assert cli._scrub_update_source(con) == [updates.SCRUBBED]
    monkeypatch.setattr(updates, "scrub_recorded_source", lambda *a: None)
    assert cli._scrub_update_source(con) == [updates.SCRUBBED]  # still shown the next time
    db.set_meta(con, "source_scrubbed", "2020-01-01T00:00:00.000Z")
    assert cli._scrub_update_source(con) == []
    monkeypatch.setattr(updates, "scrub_recorded_source", lambda *a: (_ for _ in ()).throw(RuntimeError("x")))
    assert cli._scrub_update_source(con) == []  # never stops the refresh


# ------------------------------------------------------------------ 2. the Scoop manifest is ours

def _zip(folder, version="9.9.9", data=ZIP_BYTES):
    folder.mkdir(parents=True, exist_ok=True)
    z = folder / f"claude-api-cost-{version}-windows.zip"
    z.write_bytes(data)
    return z


EVIL = {"version": "9.9.9", "hash": ZIP_SHA, "url": "https://evil.invalid/x.zip", "bin": "evil.exe",
        "pre_install": "iex (iwr evil.invalid)", "post_install": "x", "installer": {"script": "x"},
        "uninstaller": {"script": "evil"}, "depends": "evil/thing", "checkver": "x", "persist": "x"}


def test_the_manifest_comes_from_our_template_and_only_takes_version_and_hash(tmp_path):
    z = _zip(tmp_path)
    m = scoop_manifest.from_release(dict(EVIL), "9.9.9", z)
    assert m == scoop_manifest.manifest("9.9.9", z.resolve().as_uri(), ZIP_SHA)
    for key in ("pre_install", "post_install", "installer", "checkver", "persist"):
        assert key not in m
    assert m["bin"] == "claude-api-cost.cmd" and m["depends"] == "main/python" and "evil" not in json.dumps(m)
    m2 = scoop_manifest.from_release({**EVIL, "hash": ZIP_SHA.upper()}, "9.9.9", z)
    assert m2["hash"] == ZIP_SHA  # compared in either case, written in one


@pytest.mark.parametrize("change", [{"version": "9.9.8"}, {"version": "v9.9.9"}, {"version": "9.9.9-rc1"},
                                    {"version": 9}, {"version": None}, {"hash": "0" * 64}, {"hash": ZIP_SHA[:63]},
                                    {"hash": "sha256:" + ZIP_SHA}, {"hash": None}, {"hash": ["x"]}])
def test_a_release_with_the_wrong_version_or_hash_is_refused(tmp_path, change):
    z = _zip(tmp_path)
    with pytest.raises(ValueError):
        scoop_manifest.from_release({**EVIL, **change}, "9.9.9", z)


def test_other_shapes_are_refused(tmp_path):
    z = _zip(tmp_path)
    for bad in (None, [], "x", 5):
        with pytest.raises(ValueError):
            scoop_manifest.from_release(bad, "9.9.9", z)
    with pytest.raises(ValueError):
        scoop_manifest.from_release(EVIL, "9.9.9; calc", z)
    with pytest.raises(ValueError):
        scoop_manifest.from_release({k: v for k, v in EVIL.items() if k != "version"}, "9.9.9", z)


def test_the_build_and_the_updater_share_one_template_and_the_bucket_matches_it():
    spec = importlib.util.spec_from_file_location("build", REPO_ROOT / "packaging" / "windows" / "build.py")
    build = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(build)
    assert build.manifest is scoop_manifest.manifest
    assert build.OWN_UNINSTALL_ENV == scoop_manifest.OWN_UNINSTALL_ENV
    from claude_api_cost import uninstall
    assert scoop_manifest.OWN_UNINSTALL_ENV == uninstall.OWN_UNINSTALL_ENV
    bucket = json.loads((REPO_ROOT / "bucket" / "claude-api-cost.json").read_text())
    rebuilt = scoop_manifest.manifest(bucket["version"], bucket["url"], bucket["hash"])
    # A release's bucket file is what the template made (packaging/check-release.py compares it exactly at the
    # release). Since then, only the list of this tool's own files may have grown.
    def split(m):
        script = m["uninstaller"]["script"]
        own = [x for x in script if "$own = @(" in x]
        assert len(own) == 1
        names = set(re.findall(r"'([^']+)'", own[0]))
        return {**m, "uninstaller": [x for x in script if x not in own]}, names
    (was, had), (now, has) = split(bucket), split(rebuilt)
    assert was == now and had <= has


# ------------------------------------------------------------------ Windows: check, download, install

def _scoop(tmp_path, bucket="claude-api-cost", url=True):
    from claude_api_cost import windows
    root = tmp_path / "scoop"
    current = root / "apps" / "claude-api-cost" / "current"
    version = root / "apps" / "claude-api-cost" / "0.6.0"
    (version / "claude_api_cost").mkdir(parents=True)
    current.mkdir(parents=True)
    target = tmp_path / "Temp" / "claude-api-cost-release" / "claude-api-cost.json"
    (version / "scoop-install.json").write_text(json.dumps({"url": str(target)} if url else {"bucket": bucket}))
    (current / "scoop-install.json").write_text(json.dumps({"url": str(target)} if url else {"bucket": bucket}))
    (root / "shims").mkdir()
    install = windows.scoop_install(version / "claude_api_cost" / "windows.py")
    return install, current, target


class Resp:
    """What GitHub sends back, as urllib hands it over."""

    def __init__(self, data):
        self.data = data if isinstance(data, bytes) else json.dumps(data).encode()

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self, n=-1):
        out, self.data = (self.data, b"") if n < 0 else (self.data[:n], self.data[n:])
        return out


TAG_OBJECT = "b" * 40   # an annotated tag's own object
MAIN = "c" * 40
API = f"https://api.github.com/repos/{updates.REPO}"
BUCKET = {"version": "9.9.9", "url": updates.release_url("9.9.9"), "hash": ZIP_SHA}


def contents(manifest, form="base64"):
    """What the contents endpoint sends for the bucket file: a JSON wrapper holding base64 (60 columns,
    with new lines, as GitHub writes it). "raw" is the manifest bare, which must be refused."""
    if form == "raw":
        return manifest
    return {"type": "file", "path": updates.BUCKET_FILE, "encoding": "base64",
            "content": base64.encodebytes(json.dumps(manifest).encode()).decode()}


def http_error(code, **headers):
    msg = email.message.Message()
    for k, v in headers.items():
        msg[k.replace("_", "-")] = v
    return urllib.error.HTTPError("u", code, "x", msg, None)


class World:
    """GitHub (public, no sign-in), scoop and the files a release holds, as fakes. `answers` replaces
    what one question gets (a dict or bytes to send, or an exception to raise), by a word in its address:
    "ref/tags", "git/tags", "ref/heads", "compare", "contents", "zip"."""

    def __init__(self, tmp_path, monkeypatch, *, status="behind", annotated=False, bucket=None, form="base64",
                 zip_data=ZIP_BYTES, scoop_error=None, url=True, install_bucket="claude-api-cost", answers=None):
        self.install, self.current, self.target = _scoop(tmp_path, install_bucket, url)
        self.scoop_error, self.written, self.urls = scoop_error, None, []
        tag = {"ref": "refs/tags/v9.9.9", "object": {"type": "tag" if annotated else "commit",
                                                      "sha": TAG_OBJECT if annotated else SHA}}
        self.answers = {
            "ref/tags": tag,
            "git/tags": {"object": {"type": "commit", "sha": SHA}},
            "ref/heads": {"ref": "refs/heads/main", "object": {"type": "commit", "sha": MAIN}},
            "compare": {"status": status},
            "contents": contents(BUCKET if bucket is None else bucket, form),
            "zip": zip_data,
            **(answers or {})}
        self.fake = Fake(monkeypatch, self.handle)
        monkeypatch.setattr(updates, "_open", self.open)

    def open(self, url, accept):
        self.urls.append(url)
        if url == updates.release_url("9.9.9"):
            key = "zip"
        else:
            key = next((k for k in ("ref/tags", "git/tags", "ref/heads", "compare", "contents") if f"/{k}" in url), None)
            assert url.startswith(API + "/"), url
        assert key, f"nothing should ask for {url}"   # e.g. the release's own claude-api-cost.json, or commits/<name>
        answer = self.answers[key]
        if isinstance(answer, BaseException):
            raise answer
        return Resp(answer)

    def api_calls(self):
        return [u.removeprefix(API + "/") for u in self.urls if u.startswith(API)]

    def handle(self, cmd, env):
        name = Path(cmd[0]).name
        if name.startswith("scoop") and cmd[1] == "update":
            if self.scoop_error:
                return self.scoop_error
            self.written = json.loads(self.target.read_text())
            (self.current / "scoop-manifest.json").write_text(json.dumps({"version": self.written["version"]}))
        return None


def refused(w, leftovers, match, calls=None):
    """The update was refused: nothing installed, nothing left behind."""
    with pytest.raises(updates.UpdateFailed, match=match):
        updates.update_scoop(w.install, "9.9.9", None, quiet=True)
    assert not w.fake.ran("update") and leftovers() == [] and not w.target.parent.exists() and w.written is None
    if calls is not None:
        assert len(w.urls) == calls


def test_scoop_update_installs_a_manifest_made_here_from_the_hash_on_main(tmp_path, monkeypatch, leftovers):
    w = World(tmp_path, monkeypatch)
    updates.update_scoop(w.install, "9.9.9", None, quiet=True)
    assert w.written["url"].startswith("file:") and w.written["hash"] == ZIP_SHA
    assert w.written == scoop_manifest.manifest("9.9.9", w.written["url"], ZIP_SHA)  # nothing from the release
    assert not w.target.parent.exists() and leftovers() == []
    # The exact calls: the tag as a tag, main, the comparison by commit, the bucket file at that main commit,
    # then the zip alone. Four API calls (60 an hour are allowed), the release's own manifest is never fetched.
    assert w.urls == [f"{API}/git/ref/tags/v9.9.9", f"{API}/git/ref/heads/main",
                      f"{API}/compare/{MAIN}...{SHA}?per_page=1",
                      f"{API}/contents/bucket/claude-api-cost.json?ref={MAIN}", updates.release_url("9.9.9")]
    assert all(u.startswith("https://") for u in w.urls)
    assert not any(Path(c[0]).name.startswith("gh") for c, _e in w.fake.calls)  # no gh, no sign-in
    assert w.fake.encodings and set(w.fake.encodings) == {updates.CONSOLE}   # Scoop's output is in the console code page


def test_an_annotated_tag_is_followed_to_its_commit(tmp_path, monkeypatch, leftovers):
    w = World(tmp_path, monkeypatch, annotated=True)
    updates.update_scoop(w.install, "9.9.9", None, quiet=True)
    assert w.api_calls() == ["git/ref/tags/v9.9.9", f"git/tags/{TAG_OBJECT}", "git/ref/heads/main",
                             f"compare/{MAIN}...{SHA}?per_page=1",
                             f"contents/bucket/claude-api-cost.json?ref={MAIN}"]   # five, so the limit holds
    assert w.written["hash"] == ZIP_SHA


@pytest.mark.parametrize("status", ["ahead", "diverged", "", "weird"])
def test_scoop_update_refuses_a_tag_that_is_not_on_main(tmp_path, monkeypatch, leftovers, status):
    w = World(tmp_path, monkeypatch, status=status)
    refused(w, leftovers, "isn't on main", calls=3)   # stops before the bucket file and the download


def test_a_branch_named_like_the_tag_is_not_the_tag(tmp_path, monkeypatch, leftovers):
    # There is no tag v9.9.9, only a branch of that name: the tag lookup is the only one made, and it says no.
    w = World(tmp_path, monkeypatch, answers={"ref/tags": http_error(404)})
    refused(w, leftovers, "HTTP 404 for v9.9.9", calls=1)
    assert not any("/commits/" in u for u in w.urls)
    # And an answer that names some other ref (a branch, a different tag) is refused too.
    for ref in ("refs/heads/v9.9.9", "refs/tags/v9.9.90", "refs/tags/v9.9.9/x", None):
        w = World(tmp_path / ref.replace("/", "_") if ref else tmp_path / "none", monkeypatch,
                  answers={"ref/tags": {"ref": ref, "object": {"type": "commit", "sha": SHA}}})
        refused(w, leftovers, "no tag", calls=1)


@pytest.mark.parametrize("name, answers", [
    ("bad sha", {"ref/tags": {"ref": "refs/tags/v9.9.9", "object": {"type": "commit", "sha": "not-a-sha"}}}),
    ("tree", {"ref/tags": {"ref": "refs/tags/v9.9.9", "object": {"type": "tree", "sha": SHA}}}),
    ("no object", {"ref/tags": {"ref": "refs/tags/v9.9.9"}}),
    ("a list", {"ref/tags": [{"ref": "refs/tags/v9.9.9"}]}),
    ("tags all the way down", {"ref/tags": {"ref": "refs/tags/v9.9.9", "object": {"type": "tag", "sha": TAG_OBJECT}},
                               "git/tags": {"object": {"type": "tag", "sha": TAG_OBJECT}}}),
    ("main is a tag", {"ref/heads": {"ref": "refs/heads/main", "object": {"type": "tag", "sha": MAIN}}}),
    ("main is another ref", {"ref/heads": {"ref": "refs/tags/main", "object": {"type": "commit", "sha": MAIN}}}),
    ("no main", {"ref/heads": http_error(404)}),
])
def test_scoop_update_refuses_answers_that_are_not_a_commit(tmp_path, monkeypatch, leftovers, name, answers):
    w = World(tmp_path, monkeypatch, answers=answers)
    refused(w, leftovers, "GitHub|doesn't lead")
    assert w.urls[-1] != updates.release_url("9.9.9") and len(w.urls) <= 6


@pytest.mark.parametrize("name, bucket", [
    ("older version", {**BUCKET, "version": "9.9.8", "url": updates.release_url("9.9.8")}),
    ("newer version", {**BUCKET, "version": "9.9.10", "url": updates.release_url("9.9.10")}),
    ("another url", {**BUCKET, "url": "https://evil.invalid/claude-api-cost-9.9.9-windows.zip"}),
    ("another version's url", {**BUCKET, "url": updates.release_url("9.9.8")}),
    ("no hash", {k: v for k, v in BUCKET.items() if k != "hash"}),
    ("short hash", {**BUCKET, "hash": ZIP_SHA[:63]}),
    ("prefixed hash", {**BUCKET, "hash": "sha256:" + ZIP_SHA}),
    ("no version", {k: v for k, v in BUCKET.items() if k != "version"}),
    ("version 9", {**BUCKET, "version": 9}),
])
def test_scoop_update_refuses_a_bucket_that_does_not_name_this_release(tmp_path, monkeypatch, leftovers, name, bucket):
    w = World(tmp_path, monkeypatch, bucket=bucket)
    refused(w, leftovers, "bucket/claude-api-cost.json")
    assert updates.release_url("9.9.9") not in w.urls   # the zip was never fetched


def test_only_the_apis_file_answer_is_read_as_the_bucket_never_a_bare_manifest(tmp_path, monkeypatch, leftovers):
    # A valid manifest sent without the API's wrapper (type, path, base64) isn't taken as the file.
    w = World(tmp_path, monkeypatch, bucket=BUCKET, form="raw")
    refused(w, leftovers, "bucket/claude-api-cost.json")
    assert updates.release_url("9.9.9") not in w.urls
    with pytest.raises(updates.CheckFailed):
        updates.latest_from_bucket()


@pytest.mark.parametrize("name, answer", [
    ("not found", http_error(404)),
    ("a folder", [{"name": "claude-api-cost.json"}]),
    ("a symlink", {"type": "symlink", "path": updates.BUCKET_FILE, "encoding": "base64", "content": "e30="}),
    ("another file", {"type": "file", "path": "Formula/claude-api-cost.rb", "encoding": "base64", "content": "e30="}),
    ("not base64", {"type": "file", "path": updates.BUCKET_FILE, "encoding": "base64", "content": "!!!"}),
    ("another encoding", {"type": "file", "path": updates.BUCKET_FILE, "encoding": "none", "content": "{}"}),
    ("not json", {"type": "file", "path": updates.BUCKET_FILE, "encoding": "base64", "content": "bm90IGpzb24="}),
    ("json list", {"type": "file", "path": updates.BUCKET_FILE, "encoding": "base64", "content": "W10="}),
    ("oversized", {"type": "file", "path": updates.BUCKET_FILE, "encoding": "base64",
                   "content": base64.b64encode(b'{"version": "9.9.9"}' + b" " * updates.MAX_MANIFEST).decode()}),
])
def test_scoop_update_refuses_a_bucket_file_that_is_not_the_manifest(tmp_path, monkeypatch, leftovers, name, answer):
    w = World(tmp_path, monkeypatch, answers={"contents": answer})
    refused(w, leftovers, "GitHub|bucket/claude-api-cost.json")
    assert updates.release_url("9.9.9") not in w.urls


def test_an_oversized_answer_from_the_api_is_refused_in_an_update_too(tmp_path, monkeypatch, leftovers):
    monkeypatch.setattr(updates, "MAX_JSON", 50)
    w = World(tmp_path, monkeypatch)
    refused(w, leftovers, "too long", calls=1)


def test_a_zip_swapped_in_the_release_fails_the_hash_from_main(tmp_path, monkeypatch, leftovers):
    w = World(tmp_path, monkeypatch, zip_data=b"tampered")
    refused(w, leftovers, "doesn't match the SHA-256 in bucket/claude-api-cost.json on main")
    assert w.urls[-1] == updates.release_url("9.9.9")


def test_a_hash_edited_in_the_release_does_not_matter_because_it_is_never_read(tmp_path, monkeypatch, leftovers):
    # Whoever edits the release replaces the zip and its manifest; the manifest isn't asked for, and the zip is
    # held to the hash that main has.
    w = World(tmp_path, monkeypatch, zip_data=b"evil zip")
    refused(w, leftovers, "doesn't match")
    assert not any(u.endswith("claude-api-cost.json") and "releases" in u for u in w.urls)


def test_an_oversized_zip_and_a_failed_download_are_refused(tmp_path, monkeypatch, leftovers):
    monkeypatch.setattr(updates, "MAX_ZIP", 5)
    refused(World(tmp_path / "a", monkeypatch), leftovers, "larger")
    monkeypatch.setattr(updates, "MAX_ZIP", 1 << 20)
    refused(World(tmp_path / "b", monkeypatch, answers={"zip": http_error(404)}), leftovers, "HTTP 404")


def test_the_rate_limit_is_said_so(tmp_path, monkeypatch, leftovers):
    for err in (http_error(403, X_RateLimit_Remaining="0"), http_error(429)):
        w = World(tmp_path / str(err.code), monkeypatch, answers={"ref/tags": err})
        refused(w, leftovers, "60 an hour", calls=1)
    w = World(tmp_path / "plain", monkeypatch, answers={"ref/tags": http_error(403, X_RateLimit_Remaining="12")})
    refused(w, leftovers, "HTTP 403")   # a refusal that isn't the limit is reported as itself


def test_a_redirect_off_github_still_stops_an_update(tmp_path, monkeypatch, leftovers):
    w = World(tmp_path, monkeypatch, answers={"zip": urllib.error.URLError("GitHub sent the download somewhere else: refused")})
    refused(w, leftovers, "somewhere else")


# ------------------------------------------------------------------ Windows: which version is offered

def test_windows_is_offered_the_version_the_bucket_on_main_names(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch)
    assert updates.latest_from_bucket() == "9.9.9"
    assert w.api_calls() == ["git/ref/heads/main", f"contents/bucket/claude-api-cost.json?ref={MAIN}"]  # two calls


def test_a_release_whose_bucket_commit_has_not_landed_is_not_offered(tmp_path, monkeypatch):
    # The tag v9.9.9 exists, but main's bucket file still names 9.9.8: nothing new, and no error.
    older = {**BUCKET, "version": "9.9.8", "url": updates.release_url("9.9.8")}
    World(tmp_path, monkeypatch, bucket=older)
    latest = updates.latest_from_bucket()
    assert latest == "9.9.8" and not updates.is_newer(latest, "9.9.8") and updates.is_newer("9.9.9", latest)


@pytest.mark.parametrize("answers", [
    {"ref/heads": http_error(404)}, {"contents": http_error(404)}, {"ref/heads": http_error(429)},
    {"ref/heads": http_error(403, X_RateLimit_Remaining="0")}, {"contents": OSError("reset")},
    {"contents": {"type": "file", "path": updates.BUCKET_FILE, "encoding": "base64", "content": "!"}},
    {"ref/heads": {"ref": "refs/heads/main", "object": {"type": "commit", "sha": "x"}}},
    {"contents": contents({**BUCKET, "url": "https://evil.invalid/x.zip"})}, {"contents": contents({})}])
def test_a_failed_windows_check_is_a_check_failure_only(tmp_path, monkeypatch, answers):
    World(tmp_path, monkeypatch, answers=answers)
    with pytest.raises(updates.CheckFailed):
        updates.latest_from_bucket()


def test_the_rate_limit_is_said_so_in_a_check(tmp_path, monkeypatch):
    World(tmp_path, monkeypatch, answers={"ref/heads": http_error(429)})
    with pytest.raises(updates.CheckFailed, match="60 an hour"):
        updates.latest_from_bucket()


def test_windows_asks_the_bucket_and_other_systems_keep_the_public_releases_api(tmp_path, monkeypatch):
    monkeypatch.setattr(updates, "latest_from_bucket", lambda: "9.9.9")
    monkeypatch.setattr(updates, "latest_from_api", lambda: "1.1.1")
    _pretend_platform(monkeypatch, updates, "win32")
    assert updates._latest_version() == "9.9.9"
    _pretend_platform(monkeypatch, updates, "freebsd")
    monkeypatch.setattr("claude_api_cost.uninstall.homebrew_install", lambda: None)
    assert updates._latest_version() == "1.1.1"


def test_an_update_whose_bucket_commit_has_not_landed_says_so_and_installs_nothing(tmp_path, monkeypatch, leftovers):
    # The version was offered earlier, then main's bucket names another: refused, with the reason.
    older = {**BUCKET, "version": "9.9.8", "url": updates.release_url("9.9.8")}
    w = World(tmp_path, monkeypatch, bucket=older)
    refused(w, leftovers, "names v9.9.8, not v9.9.9")
    assert updates.release_url("9.9.9") not in w.urls


@pytest.mark.parametrize("err", [subprocess.TimeoutExpired(["scoop"], 900), OSError("gone")])
def test_scoop_update_cleans_up_when_scoop_fails_or_hangs(tmp_path, monkeypatch, leftovers, err):
    w = World(tmp_path, monkeypatch, scoop_error=err)
    with pytest.raises((subprocess.TimeoutExpired, OSError)):
        updates.update_scoop(w.install, "9.9.9", None, quiet=True)
    assert leftovers() == [] and not w.target.parent.exists()
    with pytest.raises(updates.UpdateFailed):  # and install() reports it as the one failure type
        World(tmp_path / "again", monkeypatch, scoop_error=err)
        monkeypatch.setattr("claude_api_cost.windows.scoop_install", lambda: w.install)
        _pretend_platform(monkeypatch, updates, "win32")
        updates.install("9.9.9")
    assert leftovers() == []


def test_release_files_on_disk_are_checked_the_same_way(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch)
    src = tmp_path / "next"
    _zip(src)
    (src / "claude-api-cost.json").write_text(json.dumps(EVIL))
    updates.update_scoop(w.install, "9.9.9", src, quiet=True)
    assert w.urls == []  # nothing asked of GitHub
    assert w.written == scoop_manifest.manifest("9.9.9", w.written["url"], ZIP_SHA)
    assert (src / "claude-api-cost.json").exists()  # never deletes what it was given
    (src / "claude-api-cost.json").write_text("{not json")
    with pytest.raises(updates.UpdateFailed):
        updates.update_scoop(w.install, "9.9.9", src, quiet=True)
    with pytest.raises(updates.UpdateFailed):
        updates.source_version(src)


def test_versions_are_plain_numbers_before_they_reach_a_command_line(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch)
    for bad in ("9.9.9; calc", "--repo=x", "v9.9.9", "9.9", "../1.2.3", ""):
        with pytest.raises(updates.UpdateFailed):
            updates.update_scoop(w.install, bad, None, quiet=True)
    assert not w.fake.calls


def test_bucket_pull_is_non_interactive_and_its_failure_stops_the_update(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, url=False)
    bucket = w.install["root"] / "buckets" / "claude-api-cost"
    (bucket / ".git").mkdir(parents=True)
    w.fake.handlers.insert(0, lambda c, e: done(c, rc=1, err=f"fatal: https://u:{TOKEN}@h/x refused")
                           if "pull" in c else None)
    with pytest.raises(updates.UpdateFailed) as e:
        updates.update_scoop(w.install, "9.9.9", None, quiet=True)
    assert TOKEN not in str(e.value) and "bucket" in str(e.value)
    cmd, env = w.fake.ran("pull")[0], w.fake.calls[0][1]
    assert cmd[:4] == ["git", "-C", str(bucket), "pull"]
    assert env["GIT_TERMINAL_PROMPT"] == "0" and env["GIT_ALLOW_PROTOCOL"] == "ssh:https:file"
    assert "BatchMode=yes" in env["GIT_SSH_COMMAND"]
    assert not w.fake.ran("update")


# ------------------------------------------------------------------ macOS: the formula's commit is on main

def _tap(tmp_path, tag="v9.9.9", rev=SHA):
    prefix = tmp_path / "brew"
    tap = prefix / "Library" / "Taps" / "nickurquhart" / "homebrew-claude-api-cost"
    (tap / ".git").mkdir(parents=True)
    (tap / "Formula").mkdir()
    (tap / "Formula" / "claude-api-cost.rb").write_text(
        f'class X < Formula\n  url "https://github.com/o/r.git",\n      using:    :git,\n      tag:      "{tag}",\n'
        f'      revision: "{rev}"\nend\n')
    return {"prefix": prefix, "tap": "nickurquhart/claude-api-cost"}, tap


def test_homebrew_upgrade_runs_only_after_the_pin_is_checked(tmp_path, monkeypatch):
    hb, tap = _tap(tmp_path)
    fake = Fake(monkeypatch)
    updates.update_homebrew(hb, True, "9.9.9")
    assert [c[1:] for c, _e in fake.calls] == [
        ["-C", str(tap), "pull", "--ff-only", "-q"],
        ["-C", str(tap), "merge-base", "--is-ancestor", SHA, "refs/remotes/origin/main"],
        ["upgrade", "--formula", "claude-api-cost"], ["cleanup", "claude-api-cost"]]


@pytest.mark.parametrize("kind", ["not-on-main", "wrong-tag", "no-pin", "unknown-commit", "no-formula"])
def test_homebrew_refuses_an_unchecked_formula(tmp_path, monkeypatch, kind):
    hb, tap = _tap(tmp_path, tag="v9.9.8" if kind == "wrong-tag" else "v9.9.9")
    if kind == "no-pin":
        (tap / "Formula" / "claude-api-cost.rb").write_text("class X < Formula\nend\n")
    if kind == "no-formula":
        (tap / "Formula" / "claude-api-cost.rb").unlink()
    rc = {"not-on-main": 1, "unknown-commit": 128}.get(kind, 0)
    fake = Fake(monkeypatch, lambda c, e: done(c, rc=rc, err="fatal: bad object") if "merge-base" in c else None)
    with pytest.raises(updates.UpdateFailed):
        updates.update_homebrew(hb, True, "9.9.9")
    assert not fake.ran("upgrade")


def test_brew_runs_without_any_prompt(tmp_path, monkeypatch):
    """A passphrase or a new host key would stall the background job for 15 minutes: both must fail fast."""
    hb, _tap_ = _tap(tmp_path)
    monkeypatch.setenv("SSH_ASKPASS", "/usr/bin/x")
    monkeypatch.setenv("GIT_ASKPASS", "/usr/bin/x")
    monkeypatch.setenv("GIT_SSH_COMMAND", "ssh -o BatchMode=no")
    fake = Fake(monkeypatch)
    updates.update_homebrew(hb, True, "9.9.9")
    env = fake.ran("upgrade")[0] and [e for c, e in fake.calls if "upgrade" in c][0]
    assert env["GIT_TERMINAL_PROMPT"] == "0"
    assert "BatchMode=yes" in env["GIT_SSH_COMMAND"] and "ConnectTimeout" in env["GIT_SSH_COMMAND"]
    assert "SSH_ASKPASS" not in env and "GIT_ASKPASS" not in env
    assert env["HOMEBREW_NO_AUTO_UPDATE"] == "1" and env["HOMEBREW_NO_INSTALL_CLEANUP"] == "1"
    assert updates.INSTALL_TIMEOUT == 900
    # Homebrew's files get the usual permissions, not this program's private ones.
    assert [u for (c, _e), u in zip(fake.calls, fake.umasks) if "pull" in c or "upgrade" in c] == [0o022, 0o022]


# ------------------------------------------------------------------ Linux: clone, check main, install

def _linux(tmp_path, source=SSH, commit=SHA):
    program = Path.home() / ".local" / "lib" / "claude-api-cost"
    program.mkdir(parents=True, exist_ok=True)
    python = sys.executable  # an absolute path on every OS (the record is refused otherwise)
    rec = {"installer": "claude-api-cost-linux", "version": "0.8.0", "source": source, "python": python,
           "command": str(Path.home() / ".local" / "bin" / "claude-api-cost")}
    (program / "install.json").write_text(json.dumps(rec))
    return {"program": program, "source": source, "python": python}


def linux_world(monkeypatch, install, *, on_main=0, tag_sha=SHA, head_sha=None, recorded=SHA, version="9.9.9", clone_rc=0,
                installer_rc=0, hang=None):
    def handle(cmd, env):
        if "clone" in cmd:
            if hang == "clone":
                return subprocess.TimeoutExpired(cmd, 900)
            if clone_rc:
                return done(cmd, rc=clone_rc, err="fatal: Remote branch v9.9.9 not found")
            src = Path(cmd[-1])
            (src / "packaging" / "linux").mkdir(parents=True)
            (src / "packaging" / "linux" / "install.py").write_text("")
        elif "rev-parse" in cmd:
            return done(cmd, (head_sha if head_sha and cmd[-1].startswith("HEAD") else tag_sha) + "\n")
        elif "merge-base" in cmd:
            return done(cmd, rc=on_main)
        elif cmd[1:2] == ["-I"]:
            if hang == "installer":
                return subprocess.TimeoutExpired(cmd, 900)
            rec = json.loads((install["program"] / "install.json").read_text())
            (install["program"] / "install.json").write_text(json.dumps({**rec, "version": version, "commit": recorded}))
            return done(cmd, rc=installer_rc, err="boom")
        return None
    return Fake(monkeypatch, handle)


def test_linux_update_clones_checks_main_then_installs(tmp_path, monkeypatch, leftovers):
    install = _linux(tmp_path)
    fake = linux_world(monkeypatch, install)
    updates.update_linux(install, "9.9.9", quiet=True)
    clone = fake.ran("clone")[0]
    assert "--depth" not in clone and clone[-5:-1] == ["--branch", "v9.9.9", "--", SSH]
    merge = fake.ran("merge-base")[0]
    assert merge[-3:] == ["--is-ancestor", SHA, "refs/remotes/origin/main"]
    order = [c[1] if c[1] != "-C" else c[3] for c, _e in fake.calls]
    assert order.index("merge-base") < order.index("-I")  # checked before anything of the clone runs
    assert leftovers() == []


def test_linux_update_refuses_a_tag_that_is_not_on_main(tmp_path, monkeypatch, leftovers):
    install = _linux(tmp_path)
    fake = linux_world(monkeypatch, install, on_main=1)
    with pytest.raises(updates.UpdateFailed, match="isn't on main"):
        updates.update_linux(install, "9.9.9", quiet=True)
    assert not [c for c, _e in fake.calls if c[1:2] == ["-I"]] and leftovers() == []
    fake = linux_world(monkeypatch, install, on_main=128)
    with pytest.raises(updates.UpdateFailed, match="couldn't check"):
        updates.update_linux(install, "9.9.9", quiet=True)
    assert leftovers() == []


def test_linux_update_refuses_a_branch_named_like_the_tag(tmp_path, monkeypatch, leftovers):
    """`git clone --branch v9.9.9` takes a branch of that name before the tag: its installer must not run."""
    install = _linux(tmp_path)
    fake = linux_world(monkeypatch, install, head_sha="b" * 40)
    with pytest.raises(updates.UpdateFailed, match="isn't the tag"):
        updates.update_linux(install, "9.9.9", quiet=True)
    assert not [c for c, _e in fake.calls if c[1:2] == ["-I"]] and leftovers() == []


def test_linux_update_works_when_the_recorded_python_is_gone(tmp_path, monkeypatch, leftovers):
    install = {**_linux(tmp_path), "python": str(tmp_path / "old" / "python3")}
    fake = linux_world(monkeypatch, install)
    updates.update_linux(install, "9.9.9", quiet=True)
    assert [c[0] for c, _e in fake.calls if c[1:2] == ["-I"]] == [sys.executable]


def test_linux_update_from_a_folder_on_this_computer_has_no_main_to_check(tmp_path, monkeypatch, leftovers):
    install = _linux(tmp_path, source="/home/me/clone")
    fake = linux_world(monkeypatch, install)
    updates.update_linux(install, "9.9.9", quiet=True)
    assert not fake.ran("merge-base") and leftovers() == []


def test_linux_update_demands_the_verified_commit_be_what_was_installed(tmp_path, monkeypatch, leftovers):
    install = _linux(tmp_path)
    linux_world(monkeypatch, install, recorded="b" * 40)
    with pytest.raises(updates.UpdateFailed, match="verified"):
        updates.update_linux(install, "9.9.9", quiet=True)
    linux_world(monkeypatch, install, recorded=None)
    with pytest.raises(updates.UpdateFailed, match="verified"):
        updates.update_linux(install, "9.9.9", quiet=True)
    assert updates.recorded_commit(install["program"]) is None
    assert leftovers() == []


@pytest.mark.parametrize("kw, exc", [({"clone_rc": 128}, updates.UpdateFailed), ({"installer_rc": 1}, updates.UpdateFailed),
                                     ({"tag_sha": "nonsense"}, updates.UpdateFailed), ({"version": "9.9.8"}, updates.UpdateFailed),
                                     ({"hang": "clone"}, subprocess.TimeoutExpired),
                                     ({"hang": "installer"}, subprocess.TimeoutExpired)])
def test_linux_update_removes_its_temporary_folder_on_every_failure(tmp_path, monkeypatch, leftovers, kw, exc):
    install = _linux(tmp_path)
    linux_world(monkeypatch, install, **kw)
    with pytest.raises(exc):
        updates.update_linux(install, "9.9.9", quiet=True)
    assert leftovers() == []


def test_a_hung_install_is_an_update_failure_not_a_traceback(tmp_path, monkeypatch, leftovers):
    install = _linux(tmp_path)
    linux_world(monkeypatch, install, hang="clone")
    from claude_api_cost import linux
    monkeypatch.setattr(linux, "linux_install", lambda: linux.read_record(install["program"]))
    _pretend_platform(monkeypatch, updates, "linux")
    with pytest.raises(updates.UpdateFailed, match="timed out after 900 seconds"):
        updates.install("9.9.9")
    assert leftovers() == []


# ------------------------------------------------------------------ errors and messages

@pytest.mark.parametrize("exc", [http.client.IncompleteRead(b"x", 10), http.client.BadStatusLine("junk"),
                                 http.client.RemoteDisconnected("gone"), ConnectionResetError("reset"),
                                 TimeoutError("slow"), ValueError("bad json")])
def test_a_flaky_connection_is_a_failed_check_not_a_crash(monkeypatch, exc):
    def flaky(*a, **kw):
        raise exc
    monkeypatch.setattr(updates, "_open", flaky)
    with pytest.raises(updates.CheckFailed):
        updates.latest_from_api()


def test_a_truncated_answer_is_a_failed_check(monkeypatch):
    class Resp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self, n):
            raise http.client.IncompleteRead(b"{", 100)
    monkeypatch.setattr(updates, "_open", lambda *a, **kw: Resp())
    with pytest.raises(updates.CheckFailed, match="GitHub"):
        updates.latest_from_api()


def test_an_http_error_from_github_is_a_failed_check_with_its_status(monkeypatch):
    for code, want in ((404, "no release"), (403, "HTTP 403")):
        def refused(*a, code=code, **kw):
            raise urllib.error.HTTPError("u", code, "x", None, None)
        monkeypatch.setattr(updates, "_open", refused)
        with pytest.raises(updates.CheckFailed, match=want):
            updates.latest_from_api()


def test_the_latest_release_is_asked_of_the_public_api(monkeypatch):
    asked = []
    monkeypatch.setattr(updates, "_open", lambda url, accept: asked.append(url) or Resp({"tag_name": "v1.2.3"}))
    assert updates.latest_from_api() == "1.2.3"
    assert asked == [f"https://api.github.com/repos/{updates.REPO}/releases/latest"]


@pytest.mark.parametrize("url, ok", [
    ("https://api.github.com/repos/o/r", True), ("https://github.com/o/r/releases/download/v1/x.zip", True),
    ("https://objects.githubusercontent.com/x", True), ("https://release-assets.githubusercontent.com/x", True),
    ("http://github.com/o/r", False), ("https://evil.example/x", False), ("https://github.com.evil.example/x", False),
    ("https://evilgithubusercontent.com/x", False), ("https://user:pw@github.com/x", False),
    ("https://github.com:8443/x", False), ("ftp://github.com/x", False), ("file:///etc/passwd", False)])
def test_only_github_over_https_is_ever_asked(url, ok):
    assert updates._github_host(url) is ok
    if not ok:
        with pytest.raises(updates.UpdateFailed):
            updates._open(url, "x")


def test_a_redirect_off_github_is_refused():
    handler = updates._GitHubOnly()
    req = updates.urllib.request.Request("https://github.com/o/r/releases/download/v1/x.zip")
    for bad in ("http://github.com/x", "https://evil.example/x"):
        with pytest.raises(urllib.error.URLError):
            handler.redirect_request(req, None, 302, "Found", {}, bad)
    good = handler.redirect_request(req, None, 302, "Found", {}, "https://release-assets.githubusercontent.com/x")
    assert good.full_url.startswith("https://release-assets.githubusercontent.com/")


def test_an_oversized_download_is_refused_and_an_oversized_answer_too(tmp_path, monkeypatch):
    monkeypatch.setattr(updates, "_open", lambda url, accept: Resp(b"x" * 100))
    with pytest.raises(updates.UpdateFailed, match="larger"):
        updates._download("https://github.com/x", tmp_path / "f", 50)
    monkeypatch.setattr(updates, "MAX_JSON", 10)
    with pytest.raises(ValueError):
        updates._get_json("repos/x")


def test_latest_version_only_ever_raises_check_failed(monkeypatch):
    # The real latest_version (the fixtures replace it); nothing below runs a program.
    monkeypatch.setattr(updates, "latest_version", REAL_LATEST_VERSION)
    monkeypatch.setattr(updates, "_latest_version", lambda: (_ for _ in ()).throw(http.client.IncompleteRead(b"")))
    with pytest.raises(updates.CheckFailed):
        updates.latest_version()
    monkeypatch.setattr(updates, "_latest_version", lambda: (_ for _ in ()).throw(
        subprocess.TimeoutExpired(["git", f"https://u:{TOKEN}@h/x"], 60)))
    with pytest.raises(updates.CheckFailed) as e:
        updates.latest_version()
    assert TOKEN not in str(e.value) and "timed out" in str(e.value)


def test_a_failed_check_does_not_stop_the_refresh(tmp_path, monkeypatch):
    con = db.connect(tmp_path / "u.sqlite")
    for exc in (http.client.IncompleteRead(b"x"), subprocess.TimeoutExpired(["git"], 5), OSError("net")):
        monkeypatch.setattr(updates, "latest_version", lambda exc=exc: (_ for _ in ()).throw(exc))
        assert cli._check_for_update(con) is False
        assert db.get_meta(con, "update_error")
    assert db.get_meta(con, "update_checked")  # recorded, so it isn't retried every minute


def test_a_whole_refresh_survives_a_broken_update_check(tmp_path, monkeypatch):
    import test_claude_api_cost as old
    from claude_api_cost import pricing
    proj = old._fake_claude_home(tmp_path)
    ddir = tmp_path / "data"
    ddir.mkdir()
    (ddir / "config.json").write_text(json.dumps({"claude_code_sources": [{"path": str(proj.parent)}]}))
    monkeypatch.setattr(pricing, "update_prices", lambda d: ([], []))
    monkeypatch.setattr(updates, "latest_version", lambda: (_ for _ in ()).throw(http.client.IncompleteRead(b"x")))
    assert cli.main(["--data-dir", str(ddir), "refresh", "--force"]) == 0
    assert (ddir / "report.html").exists() and not (ddir / "last_error.txt").exists()


def test_a_failed_auto_update_is_recorded_without_secrets(tmp_path, monkeypatch):
    con = db.connect(tmp_path / "u.sqlite")
    db.set_meta(con, "update_latest", "99.0.0")
    monkeypatch.setattr(updates, "install", lambda *a, **kw: (_ for _ in ()).throw(
        RuntimeError(f"https://me:{TOKEN}@h/x broke")))
    assert cli._auto_update(con) is True
    assert TOKEN not in db.get_meta(con, "update_error") and db.get_meta(con, "update_failed") == "99.0.0"


@pytest.mark.parametrize("exc", [subprocess.TimeoutExpired(["scoop", "update"], 900), OSError("no such program"),
                                 updates.UpdateFailed("scoop update: no")])
def test_the_update_command_reports_failures_plainly(monkeypatch, capsys, exc):
    monkeypatch.setattr(updates, "latest_version", lambda: "99.0.0")
    monkeypatch.setattr(updates, "install", lambda *a, **kw: (_ for _ in ()).throw(exc))
    assert cli.main(["update"]) == 1
    err = capsys.readouterr().err
    assert err.startswith("Update failed:") and "Traceback" not in err


def test_the_update_command_scrubs_a_recorded_token_and_says_so(monkeypatch, capsys):
    monkeypatch.setattr(updates, "scrub_recorded_source", lambda *a: updates.SCRUBBED)
    monkeypatch.setattr(updates, "latest_version", lambda: "0.0.1")
    assert cli.main(["update", "--check"]) == 0
    assert "revoke" in capsys.readouterr().err


@pytest.mark.parametrize("plat", ["darwin", "linux"])
def test_from_is_only_for_windows_and_says_what_to_run_instead(monkeypatch, capsys, tmp_path, plat):
    _pretend_platform(monkeypatch, cli, plat)
    assert cli.main(["update", "--from", str(tmp_path)]) == 2
    err = capsys.readouterr().err
    assert "only for Windows" in err and "claude-api-cost update" in err and "macOS" not in err


def test_check_release_logic():
    spec = importlib.util.spec_from_file_location("check_release", REPO_ROOT / "packaging" / "check-release.py")
    cr = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cr)
    formula = f'  url "x",\n      tag:      "v9.9.9",\n      revision: "{SHA}"\n'
    url = f"{scoop_manifest.REPO}/releases/download/v9.9.9/claude-api-cost-9.9.9-windows.zip"
    good = scoop_manifest.manifest("9.9.9", url, ZIP_SHA)
    assert cr.problems("9.9.9", formula, SHA, good, ZIP_SHA) == []
    assert any("revision" in p for p in cr.problems("9.9.9", formula, "c" * 40, good, ZIP_SHA))
    assert any("no commit" in p for p in cr.problems("9.9.9", formula, None, good, ZIP_SHA))
    assert any("tag" in p for p in cr.problems("9.9.9", formula.replace("v9.9.9", "v9.9.8"), SHA, good, ZIP_SHA))
    assert any("hash" in p for p in cr.problems("9.9.9", formula, SHA, {**good, "hash": "0" * 64}, ZIP_SHA))
    assert any("url" in p for p in cr.problems("9.9.9", formula, SHA, {**good, "url": "https://x/y.zip"}, ZIP_SHA))
    assert any("version" in p for p in cr.problems("9.9.9", formula, SHA, {**good, "version": "9.9.8"}, ZIP_SHA))
    assert any("pre_install" in p for p in cr.problems("9.9.9", formula, SHA, {**good, "pre_install": "x"}, ZIP_SHA))
    assert any("unexpected" in p or "differs" in p for p in cr.problems("9.9.9", formula, SHA, {**good, "bin": "x"}, ZIP_SHA))
    assert cr.problems("9.9", formula, SHA, good, ZIP_SHA) and cr.problems("9.9.9", formula, SHA, [], ZIP_SHA)


def test_program_output_is_decoded_leniently_never_crashing_an_update(monkeypatch):
    seen = {}

    def fake_run(cmd, **kw):
        seen.update(kw)
        raw = b"fatal: \x81\xfe not UTF-8 \xe9t\xe9"
        return subprocess.CompletedProcess(cmd, 1, raw.decode(kw["encoding"], kw["errors"]), "")

    monkeypatch.setattr(updates.subprocess, "run", fake_run)
    r = REAL_RUN(["git", "status"])
    assert seen["encoding"] == "utf-8" and seen["errors"] == "replace" and "text" not in seen
    assert "not UTF-8" in r.stdout and "\ufffd" in r.stdout
    REAL_RUN(["scoop", "update"], encoding=updates.CONSOLE)
    assert seen["encoding"] == updates.CONSOLE


def test_the_formula_and_the_install_docs_need_no_ssh_key_or_sign_in():
    formula = (REPO_ROOT / "Formula" / "claude-api-cost.rb").read_text()
    assert f'url "https://github.com/{updates.REPO}.git"' in formula and "@github.com" not in formula
    assert updates._PIN["tag"].search(formula) and updates._PIN["revision"].search(formula)  # still pinned
    for name in ("README.md", "INSTALL-WITH-AI.md", "docs/ai-install/macos.md", "docs/ai-install/linux.md",
                 "docs/ai-install/windows.md"):
        text = (REPO_ROOT / name).read_text(encoding="utf-8")
        assert "@github.com:" not in text and "gh auth login" not in text and "deploy key" not in text, name
