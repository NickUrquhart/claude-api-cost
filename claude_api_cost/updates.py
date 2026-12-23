"""New releases: find out whether one is out, and install it.

Only this tool's own repository is asked, and no sign-in is needed anywhere (the repository is public):
- macOS: the Homebrew tap's own git remote (HTTPS; a tap added over SSH earlier keeps working, with
  Homebrew's SSH settings).
- Linux: the git address the installer recorded (HTTPS, or SSH for an older install).
- Windows: GitHub's public HTTPS API (the bucket file on main) and release downloads, with Python's own
  urllib (no gh, no token).
- Anywhere else, "what is the latest version" is answered by that same public API.
Nothing is stored apart from the answer (a version number). No token or key is ever read,
copied or printed by this module.

What an update trusts ("updates": "auto" included): whoever can push to this repository's main
branch and publish its releases, no more. A release is installed only if its tag's commit is on
main. On Windows the zip's SHA-256 is taken from `bucket/claude-api-cost.json` on main (committed
by the release procedure after the tag, the same trust as the formula that pins a tag and commit on
macOS), never from the release itself, so editing a release's files without pushing to main
changes nothing: a swapped zip fails the hash. The Scoop manifest is rebuilt here from the running
program's own template with that version and hash. Signed tags are not checked yet:
`verify_release` is the one place to add that.

GitHub's API allows 60 requests an hour without a sign-in. Asking for the latest version on
Windows takes 2; installing takes 4 (one more for each annotated-tag level), the zip itself comes
from github.com and isn't counted.

Installing an update touches this tool only: its tap or bucket, and its own formula or app.
"""

from __future__ import annotations

import base64
import hashlib
import http.client
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from . import __version__, config, scoop_manifest, sources

REPO = "NickUrquhart/claude-api-cost"
FORMULA = config.APP
TIMEOUT = 60           # seconds for a check
INSTALL_TIMEOUT = 900  # seconds for an install (Homebrew compiles the menu bar app)
_VERSION = re.compile(r"v?(\d{1,4})\.(\d{1,4})\.(\d{1,4})")


class CheckFailed(Exception):
    """The latest version couldn't be found out (offline, rate limited, …)."""


class UpdateFailed(Exception):
    pass


def parse(v: str | None) -> tuple[int, int, int] | None:
    m = _VERSION.fullmatch((v or "").strip())
    return (int(m[1]), int(m[2]), int(m[3])) if m else None


def newest(tags) -> str | None:
    found = [(p, f"{p[0]}.{p[1]}.{p[2]}") for p in map(parse, tags) if p]
    return max(found)[1] if found else None


def is_newer(latest: str | None, current: str = __version__) -> bool:
    a, b = parse(latest), parse(current)
    return bool(a and b and a > b)


# Scoop runs in PowerShell, which writes in the console's code page; git, gh, brew and Python write UTF-8.
CONSOLE = "oem" if sys.platform == "win32" else "utf-8"


def _run(cmd: list[str], env: dict | None = None, timeout: int = TIMEOUT, quiet: bool = True,
         encoding: str = "utf-8", umask: int = -1):
    """Output is decoded leniently: on a localised Windows a byte the code page doesn't expect
    must never turn an update into a crash (text=True would use the ANSI code page, strictly).
    This program's files are private (umask 077); `umask` gives a package manager the usual one instead."""
    kw = {"creationflags": 0x08000000} if sys.platform == "win32" else {}  # no console window
    return subprocess.run(cmd, env=env, timeout=timeout, encoding=encoding, errors="replace",
                          stdin=subprocess.DEVNULL, capture_output=quiet, umask=umask, **kw)


def _last_line(r) -> str:
    """The end of a program's output, for a message that is stored or printed: git can echo the
    address it was given, so any credential in it is hidden first."""
    text = sources.redact(((r.stderr or "") + "\n" + (r.stdout or "")).strip())
    return text.splitlines()[-1][:200] if text else f"exit code {r.returncode}"


def _why(exc: BaseException) -> str:
    """Why a program couldn't run or finish, without its command line (which may hold an address)."""
    if isinstance(exc, subprocess.TimeoutExpired):
        cmd = exc.cmd[0] if isinstance(exc.cmd, (list, tuple)) and exc.cmd else exc.cmd
        return f"{Path(str(cmd)).name} timed out after {exc.timeout:g} seconds"
    return sources.redact(str(exc))[:200]


def _check_version(version: str) -> None:
    """Versions go into branch names and command lines: only plain X.Y.Z."""
    if not isinstance(version, str) or not scoop_manifest.VERSION.fullmatch(version):
        raise UpdateFailed(f"{str(version)[:30]!r} isn't a version number")


# ------------------------------------------------------------------ macOS (Homebrew)

def tap_dir(hb: dict) -> Path | None:
    """The tap's git clone: <repository>/Library/Taps/<user>/homebrew-<name>."""
    if not hb or not hb.get("tap"):
        return None
    user, name = hb["tap"].split("/", 1)
    prefix = Path(hb["prefix"])
    repo = prefix / "Homebrew" if (prefix / "Homebrew" / "Library").is_dir() else prefix  # Intel: /usr/local/Homebrew
    d = repo / "Library" / "Taps" / user / f"homebrew-{name}"
    return d if (d / ".git").exists() else None


def brew_ssh_config(prefix: Path) -> str | None:
    """HOMEBREW_SSH_CONFIG_PATH, found the way `brew` finds it: its brew.env files, the user's last."""
    value = os.environ.get("HOMEBREW_SSH_CONFIG_PATH")
    xdg = os.environ.get("XDG_CONFIG_HOME")
    user = Path(xdg) / "homebrew" if xdg else Path.home() / ".homebrew"
    for f in (Path("/etc/homebrew/brew.env"), Path(prefix) / "etc" / "homebrew" / "brew.env", user / "brew.env"):
        try:
            lines = f.read_text(encoding="utf-8").splitlines()
        except OSError:
            continue
        for line in lines:
            if line.startswith("HOMEBREW_SSH_CONFIG_PATH="):
                value = line.split("=", 1)[1].strip() or value
    return value


# Git may only use these transports here: no transport helpers (ext::), plain git:// or http://.
ALLOWED_PROTOCOLS = "ssh:https:file"


def git_env(prefix: Path) -> dict:
    """Never prompt (no terminal in the background job); SSH, if the remote uses it, follows Homebrew's SSH settings."""
    ssh = "ssh -o BatchMode=yes -o ConnectTimeout=20"
    cfg = brew_ssh_config(prefix)
    if cfg:
        ssh += f" -F {shlex.quote(cfg)}"
    return {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_SSH_COMMAND": ssh, "GIT_ALLOW_PROTOCOL": ALLOWED_PROTOCOLS}


def _which(name: str) -> str | None:
    """Like shutil.which, but never the current folder (Windows would look there first)."""
    exts = (".exe", ".cmd") if sys.platform == "win32" else ("",)
    for d in os.environ.get("PATH", "").split(os.pathsep):
        if d and os.path.isabs(d):
            for ext in exts:
                p = Path(d) / f"{name}{ext}"
                if p.is_file() and os.access(p, os.X_OK):
                    return str(p)
    return None


def _git() -> str:
    return _which("git") or "/usr/bin/git"


def latest_from_tap(hb: dict) -> str:
    tap = tap_dir(hb)
    if tap is None:
        raise CheckFailed("the Homebrew tap wasn't found")
    try:
        r = _run([_git(), "-C", str(tap), "ls-remote", "--tags", "--refs", "--", "origin"], env=git_env(hb["prefix"]))
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise CheckFailed(f"git: {_why(exc)}") from None
    if r.returncode != 0:
        raise CheckFailed(f"git ls-remote: {_last_line(r)}")
    found = newest(line.rsplit("refs/tags/", 1)[-1] for line in r.stdout.splitlines() if "refs/tags/" in line)
    if not found:
        raise CheckFailed("no release tags found")
    return found


FORMULA_FILE = "Formula/claude-api-cost.rb"
_PIN = {"tag": re.compile(r'^\s*tag:\s*"v(\d{1,4}\.\d{1,4}\.\d{1,4})"', re.M),
        "revision": re.compile(r'^\s*revision:\s*"([0-9a-f]{40})"', re.M)}


def brew_env(prefix: Path) -> dict:
    """What `brew upgrade` runs with. It clones the formula's tag over HTTPS (no sign-in), or over SSH
    if the formula says so, so the same rules as the tap pull apply: never prompt (a passphrase or
    a new host key would otherwise stall the background job until INSTALL_TIMEOUT), and use
    Homebrew's SSH settings. Homebrew leaves GIT_SSH_COMMAND and GIT_TERMINAL_PROMPT alone when
    they are set."""
    env = {k: v for k, v in git_env(prefix).items() if k != "GIT_ALLOW_PROTOCOL"}  # brew also fetches over https
    for ask in ("SSH_ASKPASS", "GIT_ASKPASS"):
        env.pop(ask, None)
    cfg = brew_ssh_config(prefix)
    if cfg:
        env["HOMEBREW_SSH_CONFIG_PATH"] = cfg
    env.update({"HOMEBREW_NO_AUTO_UPDATE": "1",                   # don't update other taps
                "HOMEBREW_NO_INSTALL_CLEANUP": "1",               # don't clean up other formulae
                "HOMEBREW_NO_INSTALLED_DEPENDENTS_CHECK": "1",    # don't upgrade anything that depends on it
                "HOMEBREW_NO_ENV_HINTS": "1"})
    return env


def verify_formula(tap: Path, version: str, env: dict) -> str:
    """Before `brew upgrade` builds from the tap: its formula must pin the tag of `version`, and the
    commit it pins must be on main (the tap was just pulled fast-forward only). Returns that commit."""
    try:
        text = (tap / FORMULA_FILE).read_text(encoding="utf-8")
    except (OSError, ValueError) as exc:
        raise UpdateFailed(f"the tap's formula can't be read: {_why(exc)}") from None
    tag, rev = _PIN["tag"].search(text), _PIN["revision"].search(text)
    if not tag or not rev:
        raise UpdateFailed("the tap's formula doesn't pin a release tag and commit")
    if tag[1] != version:
        raise UpdateFailed(f"the tap's formula pins v{tag[1]}, not v{version}")
    verify_release(lambda *a: _run([_git(), "-C", str(tap), *a], env=env), rev[1], f"{FORMULA_FILE} of the tap")
    return rev[1]


def verify_release(git, commit: str, what: str) -> None:
    """Refuse a release whose commit isn't on main. `git(*args)` runs git in a copy that has main
    as origin/main. Signed tags would be checked here too, once there is a key to check them with."""
    try:
        r = git("merge-base", "--is-ancestor", commit, "refs/remotes/origin/main")
    except (OSError, subprocess.SubprocessError) as exc:
        raise UpdateFailed(f"checking {what} against main: {_why(exc)}") from None
    if r.returncode == 1:
        raise UpdateFailed(f"{what} pins commit {commit[:12]}, which isn't on main: not installing it")
    if r.returncode != 0:
        raise UpdateFailed(f"couldn't check {what} against main: {_last_line(r)}")


def update_homebrew(hb: dict, quiet: bool, version: str) -> None:
    """Pull this tap only, then upgrade this formula only, and clean up only its old version."""
    tap = tap_dir(hb)
    if tap is None:
        raise UpdateFailed("the Homebrew tap wasn't found")
    prefix = Path(hb["prefix"])
    r = _run([_git(), "-C", str(tap), "pull", "--ff-only", "-q"], env=git_env(prefix), quiet=quiet,
             umask=0o022)
    if r.returncode != 0:
        raise UpdateFailed(f"git pull of the tap: {_last_line(r)}")
    verify_formula(tap, version, git_env(prefix))
    env = brew_env(prefix)
    brew = str(prefix / "bin" / "brew")
    r = _run([brew, "upgrade", "--formula", FORMULA], env=env, timeout=INSTALL_TIMEOUT, quiet=quiet, umask=0o022)
    if r.returncode != 0:
        raise UpdateFailed(f"brew upgrade: {_last_line(r)}")
    _run([brew, "cleanup", FORMULA], env=env, timeout=INSTALL_TIMEOUT, quiet=True)  # its old version only


# ------------------------------------------------------------------ Windows (Scoop)

# GitHub answers from these hosts only: the API, the site (release downloads) and the host release
# files are served from (objects.githubusercontent.com, release-assets.githubusercontent.com, ...).
API = "https://api.github.com"
MAX_JSON = 1 << 20           # bytes: an answer from the API
MAX_ZIP = 200 * (1 << 20)    # bytes: a release's zip (the real one is far smaller)
MAX_MANIFEST = 1 << 16       # bytes: the bucket's manifest, decoded
BUCKET_FILE = "bucket/claude-api-cost.json"   # the release procedure commits each release's manifest here
_SHA1 = re.compile(r"[0-9a-f]{40}", re.ASCII)
MAX_TAG_DEPTH = 3            # annotated tags pointing at annotated tags: more than this is not a release


def _github_host(url: str) -> bool:
    p = urllib.parse.urlsplit(url)
    try:
        port = p.port
    except ValueError:
        return False
    host = (p.hostname or "").lower()
    return (p.scheme == "https" and not p.username and not p.password and port in (None, 443)
            and (host in ("api.github.com", "github.com") or host.endswith(".githubusercontent.com")))


class _GitHubOnly(urllib.request.HTTPRedirectHandler):
    """A redirect may only lead to another GitHub host over HTTPS (never to http:// or elsewhere)."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not _github_host(newurl):
            raise urllib.error.URLError("GitHub sent the download somewhere else: refused")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_OPENER = urllib.request.build_opener(_GitHubOnly)


def _open(url: str, accept: str):
    """An open HTTPS answer from GitHub, with no sign-in. Any other address is refused."""
    if not _github_host(url):
        raise UpdateFailed("not a GitHub address")
    req = urllib.request.Request(url, headers={"Accept": accept, "User-Agent": "claude-api-cost"})
    return _OPENER.open(req, timeout=TIMEOUT)


def _get_json(path: str):
    with _open(f"{API}/{path}", "application/vnd.github+json") as resp:
        data = resp.read(MAX_JSON + 1)
    if len(data) > MAX_JSON:
        raise ValueError("GitHub's answer is too long")
    return json.loads(data)


def _download(url: str, dest: Path, limit: int) -> str:
    """Save a release file and return its SHA-256, worked out as it arrives; refuse one larger than `limit`."""
    size = 0
    digest = hashlib.sha256()
    with _open(url, "application/octet-stream") as resp, open(dest, "wb") as out:
        for chunk in iter(lambda: resp.read(1 << 20), b""):
            size += len(chunk)
            if size > limit:
                raise UpdateFailed(f"{dest.name} is larger than {limit >> 10} KB: not downloading it")
            digest.update(chunk)
            out.write(chunk)
    return digest.hexdigest()


def latest_from_api() -> str:
    """GitHub's public API: the newest published release."""
    try:
        tag = _get_json(f"repos/{REPO}/releases/latest").get("tag_name")
    except urllib.error.HTTPError as exc:
        raise CheckFailed("GitHub has no release to show" if exc.code == 404 else f"GitHub: HTTP {exc.code}") from None
    except (OSError, ValueError, AttributeError, http.client.HTTPException) as exc:  # a dropped connection too
        raise CheckFailed(f"GitHub: {_why(exc)}") from None
    found = newest([tag]) if isinstance(tag, str) else None
    if not found:
        raise CheckFailed("GitHub gave no release version")
    return found


def scoop_info(install: dict) -> dict:
    """Scoop's record of the current install: "url" (the manifest file) for an install from a
    manifest on disk, or "bucket". Both checked (see windows.install_record)."""
    from . import windows
    return windows.install_record(Path(install["root"]) / "apps" / FORMULA / "current")


def installed_version(install: dict) -> str | None:
    """The version Scoop has installed now, from its copy of the manifest (scoop-manifest.json;
    manifest.json in older Scoop)."""
    current = Path(install["root"]) / "apps" / FORMULA / "current"
    for name in ("scoop-manifest.json", "manifest.json"):
        try:
            v = json.loads((current / name).read_text(encoding="utf-8-sig")).get("version")
        except (OSError, ValueError, AttributeError):
            continue
        return v if isinstance(v, str) else None
    return None


def _local_manifest(info: dict) -> Path | None:
    """The manifest file Scoop installed from, if it is one: an absolute local path (no URL, no
    network share) to a file named claude-api-cost.json, the name Scoop takes the app's name from."""
    url = info.get("url")
    if not isinstance(url, str) or "://" in url or url.startswith(("\\\\", "//")):
        return None
    p = Path(url)
    if not p.is_absolute() or p.name.lower() != f"{FORMULA}.json" or ".." in p.parts:
        return None
    return p


def _release_files(folder: Path, version: str | None = None) -> tuple[Path, Path]:
    manifest = folder / f"{FORMULA}.json"
    zips = [folder / f"{FORMULA}-{version}-windows.zip"] if version else sorted(folder.glob(f"{FORMULA}-*-windows.zip"))
    if not manifest.is_file() or len(zips) != 1 or not zips[0].is_file() or zips[0].is_symlink():
        raise UpdateFailed(f"expected {FORMULA}.json and one {FORMULA}-<version>-windows.zip in {folder}")
    return manifest, zips[0]


def _failure(exc: BaseException, what: str) -> str:
    """Why a GitHub question went unanswered, in words for the user."""
    if isinstance(exc, urllib.error.HTTPError):
        remaining = exc.headers.get("X-RateLimit-Remaining") if exc.headers is not None else None
        if exc.code == 429 or (exc.code == 403 and remaining == "0"):
            return "GitHub's limit for requests without a sign-in (60 an hour) is used up: try again later"
        return f"GitHub: HTTP {exc.code} for {what}"
    return f"GitHub: {_why(exc)}"


def _api(path: str, what: str, fail=UpdateFailed) -> dict:
    """One call to GitHub's public API; the answer must be a JSON object. `fail` is the exception to raise."""
    try:
        got = _get_json(path)
    except (OSError, ValueError, http.client.HTTPException) as exc:
        raise fail(_failure(exc, what)) from None
    if not isinstance(got, dict):
        raise fail(f"GitHub gave an unexpected answer for {what}")
    return got


def _commit_of(ref: dict, what: str, fail=UpdateFailed) -> tuple[str, str]:
    """(object type, sha) of a git ref answer, checked."""
    obj = ref.get("object")
    kind, sha = (obj.get("type"), obj.get("sha")) if isinstance(obj, dict) else (None, None)
    if kind not in ("commit", "tag") or not isinstance(sha, str) or not _SHA1.fullmatch(sha):
        raise fail(f"GitHub gave no commit for {what}")
    return kind, sha


def main_commit(fail=UpdateFailed) -> str:
    """The commit main points at now. Later calls name this commit, not "main", so they can't see
    different states of the branch, and no tag called "main" can be taken for it."""
    ref = _api(f"repos/{REPO}/git/ref/heads/main", "main", fail)
    kind, sha = _commit_of(ref, "main", fail)
    if ref.get("ref") != "refs/heads/main" or kind != "commit":
        raise fail("GitHub gave no commit for main")
    return sha


def verify_tag_on_main(version: str) -> tuple[str, str]:
    """(the release tag's commit, the commit main points at), if the tag is on main. Asked of
    GitHub's public API; nothing is downloaded. Only a real tag counts (`git/ref/tags/`, not
    `commits/<name>`, which would take a branch of that name too), and an annotated tag is followed
    to the commit it points at."""
    what = f"v{version}"
    ref = _api(f"repos/{REPO}/git/ref/tags/{what}", what)
    if ref.get("ref") != f"refs/tags/{what}":
        raise UpdateFailed(f"GitHub gave no tag {what}")
    kind, sha = _commit_of(ref, what)
    for _ in range(MAX_TAG_DEPTH):
        if kind == "commit":
            break
        kind, sha = _commit_of(_api(f"repos/{REPO}/git/tags/{sha}", what), what)
    if kind != "commit":
        raise UpdateFailed(f"tag {what} doesn't lead to a commit")
    main = main_commit()
    # Comparing main with the tag's commit: "behind" or "identical" mean that commit is on main.
    status = _api(f"repos/{REPO}/compare/{main}...{sha}?per_page=1", what).get("status")
    if status not in ("behind", "identical"):
        raise UpdateFailed(f"release {what} is at commit {sha[:12]}, which isn't on main: not installing it")
    return sha, main


def release_url(version: str) -> str:
    return f"https://github.com/{REPO}/releases/download/v{version}/{FORMULA}-{version}-windows.zip"


def bucket_release(main: str, fail=UpdateFailed) -> tuple[str, str]:
    """(version, zip SHA-256) that `bucket/claude-api-cost.json` names at commit `main`. The file must
    name a version, the one public release address for it, and a hash. Only the API's answer for a
    file is accepted (asked for with Accept: application/vnd.github+json): this very path, a file,
    its content in base64. Nothing else is read as the manifest, whatever keys it has."""
    got = _api(f"repos/{REPO}/contents/{BUCKET_FILE}?ref={main}", BUCKET_FILE, fail)
    try:
        if got.get("type") != "file" or got.get("path") != BUCKET_FILE or got.get("encoding") != "base64":
            raise ValueError("it isn't the file")
        text = got.get("content")
        if not isinstance(text, str) or len(text) > 2 * MAX_MANIFEST:
            raise ValueError("the file is too long")
        raw = base64.b64decode("".join(text.split()), validate=True)
        if len(raw) > MAX_MANIFEST:
            raise ValueError("the file is too long")
        got = json.loads(raw.decode("utf-8-sig"))
        version, want, url = (got.get(k) if isinstance(got, dict) else None for k in ("version", "hash", "url"))
        if not isinstance(version, str) or not scoop_manifest.VERSION.fullmatch(version):
            raise ValueError("it names no version")
        if not isinstance(want, str) or not scoop_manifest.SHA256.fullmatch(want):
            raise ValueError("it has no SHA-256 hash")
        if url != release_url(version):
            raise ValueError(f"it doesn't point at the public release address of v{version}")
    except (ValueError, UnicodeDecodeError) as exc:  # includes bad base64 and bad JSON
        raise fail(f"{BUCKET_FILE} on main can't be used: {_why(exc)}") from None
    return version, want.lower()


def latest_from_bucket() -> str:
    """Windows: the version `bucket/claude-api-cost.json` on main names. The release procedure commits
    it after tagging, so a release is offered only once that is done: between the tag and that commit
    the older version is still the answer, which is no error. Two API calls."""
    return bucket_release(main_commit(CheckFailed), CheckFailed)[0]


def download_release(work: Path, version: str) -> str:
    """The release's zip, from its public download address into `work`. Returns its SHA-256, worked
    out as it arrives. Nothing else of the release is downloaded: its own manifest isn't trusted."""
    try:
        return _download(release_url(version), work / f"{FORMULA}-{version}-windows.zip", MAX_ZIP)
    except urllib.error.HTTPError as exc:
        raise UpdateFailed(f"download of release v{version}: HTTP {exc.code}") from None
    except (OSError, http.client.HTTPException) as exc:
        raise UpdateFailed(f"download of release v{version}: {_why(exc)}") from None


def release_manifest(work: Path, version: str) -> tuple[dict, Path]:
    """The manifest to install from a folder holding a release's two files (`--from`: files the user
    gave). Nothing in that manifest is used except its version and the zip's hash, both checked."""
    manifest, zip_ = _release_files(work, version)
    try:
        return scoop_manifest.from_release(json.loads(manifest.read_text(encoding="utf-8")), version, zip_), zip_
    except (OSError, ValueError) as exc:  # includes bad JSON
        raise UpdateFailed(f"the release files can't be used: {_why(exc)}") from None


def downloaded_manifest(version: str, work: Path) -> dict:
    """Check the tag is on main, take the zip's hash from the bucket file on that same main commit,
    download the zip and require that hash, and make the manifest here. Raises UpdateFailed."""
    _tag, main = verify_tag_on_main(version)
    named, want = bucket_release(main)
    if named != version:
        raise UpdateFailed(f"{BUCKET_FILE} on main names v{named}, not v{version}: not installing it "
                           "(a release is complete once its manifest is committed there)")
    got = download_release(work, version)
    if got != want:
        raise UpdateFailed(f"{FORMULA}-{version}-windows.zip doesn't match the SHA-256 in {BUCKET_FILE} on main: "
                           "not installing it")
    return scoop_manifest.manifest(version, (work / f"{FORMULA}-{version}-windows.zip").resolve().as_uri(), got)


def update_scoop(install: dict, version: str, source: Path | None, quiet: bool) -> None:
    """Update this app only, and clean up only its old version and cached download.

    Installed from a manifest on disk: get the release's zip (downloaded from GitHub into a
    temporary folder, after checking the tag is on main and its hash is the one on main; or the
    two files in `source`, which the user gave), write a manifest made here where Scoop remembers
    the old one, pointing at the zip, and `scoop update`. Installed from a bucket: pull that bucket only, then `scoop update`.
    """
    import tempfile
    _check_version(version)
    root = Path(install["root"])
    scoop = str(root / "shims" / "scoop.cmd")
    info = scoop_info(install)
    target = _local_manifest(info)
    temp: Path | None = None
    created: list[Path] = []
    try:
        if target is None:
            bucket = info.get("bucket")  # a plain name (windows.install_record)
            buckets = (root / "buckets").resolve()
            folder = (buckets / bucket).resolve() if bucket else None
            if folder and bucket not in ("main", "extras", "versions") and folder.parent == buckets \
                    and (folder / ".git").exists():
                r = _run([_git(), "-C", str(folder), "pull", "--ff-only", "-q"], env=plain_git_env(), quiet=quiet)
                if r.returncode != 0:
                    raise UpdateFailed(f"git pull of the bucket: {_last_line(r)}")
        else:
            if source is None:
                work = temp = Path(tempfile.mkdtemp(prefix=f"{FORMULA}-"))
                m = downloaded_manifest(version, work)
            else:
                m, _zip = release_manifest(source, version)
            if not target.parent.exists():
                target.parent.mkdir(parents=True)
                created.append(target.parent)
            if not target.exists():
                created.insert(0, target)
            target.write_text(json.dumps(m, indent=4) + "\n", encoding="ascii")
        r = _run([scoop, "update", FORMULA, "--independent"], timeout=INSTALL_TIMEOUT, quiet=quiet,
                 encoding=CONSOLE)
        if r.returncode != 0:
            raise UpdateFailed(f"scoop update: {_last_line(r)}")
        installed = installed_version(install)
        if installed != version:
            raise UpdateFailed(f"Scoop still has {installed or 'no version'} installed, not {version}"
                               + (f" (it read the manifest at {target})" if target else ""))
        _run([scoop, "cleanup", FORMULA, "--cache"], timeout=INSTALL_TIMEOUT, quiet=True, encoding=CONSOLE)
    finally:
        if temp is not None:
            shutil.rmtree(temp, ignore_errors=True)
        for p in created:  # a manifest pointing at a deleted zip helps nobody
            try:
                p.rmdir() if p.is_dir() else p.unlink()
            except OSError:
                pass


# ------------------------------------------------------------------ Linux (its own installer)

def plain_git_env() -> dict:
    """Never prompt (no terminal in the background job)."""
    return {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_ALLOW_PROTOCOL": ALLOWED_PROTOCOLS,
            "GIT_SSH_COMMAND": "ssh -o BatchMode=yes -o ConnectTimeout=20"}


def valid_source(source) -> bool:
    """A git address an update may come from: the installer's patterns, and no credentials in it."""
    from . import linux
    return linux.valid_source(source) and not sources.has_credentials(source)


def _source_problem(source) -> str:
    shown = sources.redact(source) if isinstance(source, str) else repr(source)
    why = sources.ADVICE if sources.has_credentials(source) else "it isn't a git address this tool uses"
    return f"the update source recorded at install ({shown!r}) can't be used: {why}"


def latest_from_git(source: str) -> str:
    if not valid_source(source):
        raise CheckFailed(_source_problem(source))
    try:
        r = _run([_git(), "ls-remote", "--tags", "--refs", "--", source], env=plain_git_env())
    except (OSError, subprocess.SubprocessError) as exc:
        raise CheckFailed(f"git: {_why(exc)}") from None
    if r.returncode != 0:
        raise CheckFailed(f"git ls-remote: {_last_line(r)}")
    found = newest(line.rsplit("refs/tags/", 1)[-1] for line in r.stdout.splitlines() if "refs/tags/" in line)
    if not found:
        raise CheckFailed("no release tags found")
    return found


def scrub_recorded_source(program: Path | None = None) -> str | None:
    """An install made with an https address that carried a token (the installer refuses these now)
    has it in install.json. Remove it, rewriting the file atomically with its permissions kept, and
    return what to tell the user (None if there was nothing to remove). Linux only."""
    if program is None:
        if not sys.platform.startswith("linux"):
            return None
        from . import linux
        inst = linux.linux_install()
        if inst is None:
            return None
        program = Path(inst["program"])
    f = program / "install.json"
    try:
        rec = json.loads(f.read_text(encoding="utf-8"))
        old = rec.get("source") if isinstance(rec, dict) else None
        if not sources.has_credentials(old):
            return None
        rec["source"] = sources.strip_credentials(old)
        mode = f.stat().st_mode & 0o7777
        tmp = f.with_name(f".install.json.{os.getpid()}.tmp")
        try:
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as out:
                out.write(json.dumps(rec, indent=2) + "\n")
            os.chmod(tmp, mode)
            os.replace(tmp, f)
        finally:
            tmp.unlink(missing_ok=True)
    except (OSError, ValueError):
        return None
    return SCRUBBED


SCRUBBED = ("The update source recorded at install had a user name or token in it. It has been removed from "
            "the install record, but treat that token as exposed (it was in a file and on command lines): "
            "revoke it. Updates now use the plain address https://github.com/NickUrquhart/claude-api-cost.git "
            "(no sign-in needed): install again with --source, or edit the address in the install record.")


def clone_release(src: Path, source: str, version: str) -> str:
    """Clone `source` at the tag of `version` into `src`, with its branches (full history: whether the
    tag is on main needs it). Returns the tag's commit, which is on main or this raises. A source that
    is a folder on this computer is trusted as the computer itself is; there is no main to check."""
    r = _run([_git(), "-c", "advice.detachedHead=false", "clone", "--quiet", "--branch", f"v{version}", "--",
              source, str(src)], env=plain_git_env(), timeout=INSTALL_TIMEOUT)
    if r.returncode != 0:
        raise UpdateFailed(f"git clone: {_last_line(r)}")

    def git(*args):
        return _run([_git(), "-C", str(src), *args], env=plain_git_env())
    r = git("rev-parse", "--verify", f"refs/tags/v{version}^{{commit}}")
    commit = (r.stdout or "").strip()
    if r.returncode != 0 or not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise UpdateFailed(f"release {version} has no tag commit: {_last_line(r)}")
    if not source.startswith("/"):
        verify_release(git, commit, f"release v{version}")
    # `clone --branch` prefers a branch to a tag of the same name: what was checked must be what runs.
    r = git("rev-parse", "--verify", "HEAD^{commit}")
    if r.returncode != 0 or (r.stdout or "").strip() != commit:
        raise UpdateFailed(f"the copy fetched isn't the tag v{version}; not installing it")
    return commit


def recorded_commit(program: Path) -> str | None:
    try:
        c = json.loads((program / "install.json").read_text(encoding="utf-8")).get("commit")
    except (OSError, ValueError, AttributeError):
        return None
    return c if isinstance(c, str) else None


def update_linux(install: dict, version: str, quiet: bool) -> None:
    """Fetch that release (this repository only) into a temporary folder and run its own installer,
    which replaces the program in place. The temporary folder is deleted afterwards."""
    import tempfile
    from . import linux
    if not valid_source(install.get("source")):
        raise UpdateFailed(_source_problem(install.get("source")) if install.get("source") else
                           "no git source was recorded at install: install the new version the way you did "
                           "before (see README)")
    _check_version(version)
    temp = Path(tempfile.mkdtemp(prefix=f"{FORMULA}-"))
    try:
        src = temp / "src"
        commit = clone_release(src, install["source"], version)
        installer = src / "packaging" / "linux" / "install.py"
        if not installer.is_file():
            raise UpdateFailed(f"release {version} has no Linux installer")
        # The recorded Python can be gone after a Python upgrade; the one running this works.
        python = install["python"] if os.access(install["python"], os.X_OK) else sys.executable
        r = _run([python, "-I", str(installer), "--source", install["source"]],
                 timeout=INSTALL_TIMEOUT, quiet=quiet)
        if r.returncode != 0:
            raise UpdateFailed(f"installer: {_last_line(r)}")
        now = linux.read_record(Path(install["program"]))
        if not now or now.get("version") != version:
            raise UpdateFailed(f"the program still says {(now or {}).get('version') or 'nothing'}, not {version}")
        done = recorded_commit(Path(install["program"]))
        if done != commit:  # the installer ran from the clone just checked: it must say so
            raise UpdateFailed(f"the install record says commit {(done or 'none')[:12]}, not the verified {commit[:12]}")
    finally:
        shutil.rmtree(temp, ignore_errors=True)


# ------------------------------------------------------------------ both

def latest_version() -> str:
    """The newest released version. Raises CheckFailed, and only that."""
    try:
        return _latest_version()
    except (OSError, subprocess.SubprocessError, http.client.HTTPException, ValueError) as exc:
        raise CheckFailed(_why(exc)) from None


def _latest_version() -> str:
    """Linux and macOS ask the address they were installed from (HTTPS, or SSH for an older
    install); Windows asks the bucket file on main; any other copy asks GitHub's public API."""
    from . import uninstall
    if sys.platform.startswith("linux"):
        from . import linux
        inst = linux.linux_install()
        if inst and inst.get("source"):
            return latest_from_git(inst["source"])
    elif sys.platform == "win32":
        return latest_from_bucket()
    else:
        hb = uninstall.homebrew_install()
        if hb:
            return latest_from_tap(hb)
    return latest_from_api()


def install(version: str, source: Path | None = None, quiet: bool = True) -> None:
    """Install `version` (or the release files in `source`, Windows). Raises UpdateFailed, and
    only that: a program that can't run or times out is reported the same way."""
    try:
        _install(version, source, quiet)
    except (OSError, subprocess.SubprocessError, http.client.HTTPException) as exc:
        raise UpdateFailed(_why(exc)) from None


def _install(version: str, source: Path | None, quiet: bool) -> None:
    from . import uninstall
    _check_version(version)
    if sys.platform == "win32":
        from . import windows
        inst = windows.scoop_install()
        if inst is None:
            raise UpdateFailed("this copy wasn't installed with Scoop: update it the way you installed it")
        update_scoop(inst, version, source, quiet)
    elif sys.platform.startswith("linux"):
        from . import linux
        inst = linux.linux_install()
        if inst is None:
            raise UpdateFailed("this copy wasn't installed with the Linux installer: update it the way you "
                               "installed it (e.g. git pull, then python -m pip install .)")
        update_linux(inst, version, quiet)
    else:
        hb = uninstall.homebrew_install()
        if hb is None:
            raise UpdateFailed("this copy wasn't installed with Homebrew: update it the way you installed it "
                               "(e.g. git pull, then pip install .)")
        update_homebrew(hb, quiet, version)


def source_version(source: Path) -> str:
    """The version of the release files in `source`. Only read here; install() checks the rest."""
    manifest, _zip = _release_files(source)
    try:
        v = json.loads(manifest.read_text(encoding="utf-8")).get("version")
    except (OSError, ValueError, AttributeError) as exc:
        raise UpdateFailed(f"{manifest} can't be read: {_why(exc)}") from None
    if not isinstance(v, str) or not scoop_manifest.VERSION.fullmatch(v):
        raise UpdateFailed(f"no version in {manifest}")
    return v
