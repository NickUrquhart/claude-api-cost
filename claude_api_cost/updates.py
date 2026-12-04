"""New releases: find out whether one is out, and install it.

Only this tool's own repository is asked, and only with access the computer already has:
- macOS: the Homebrew tap's own git remote, through Homebrew's SSH settings (your SSH key).
- Windows: gh's sign-in, kept in Windows Credential Manager.
- Either, when neither is available: GitHub's public API, which works once the repository is
  public.
Nothing is stored apart from the answer (a version number). No token or key is ever read,
copied or printed by this module.

Installing an update touches this tool only: its tap or bucket, and its own formula or app.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

from . import __version__, config

REPO = "NickUrquhart/claude-api-cost"
FORMULA = config.APP
TIMEOUT = 60           # seconds for a check
INSTALL_TIMEOUT = 900  # seconds for an install (Homebrew compiles the menu bar app)
_VERSION = re.compile(r"v?(\d{1,4})\.(\d{1,4})\.(\d{1,4})")


class CheckFailed(Exception):
    """The latest version couldn't be found out (no access, offline, …)."""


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


def _run(cmd: list[str], env: dict | None = None, timeout: int = TIMEOUT, quiet: bool = True):
    kw = {"creationflags": 0x08000000} if sys.platform == "win32" else {}  # no console window
    return subprocess.run(cmd, env=env, timeout=timeout, text=True, stdin=subprocess.DEVNULL,
                          capture_output=quiet, **kw)


def _last_line(r) -> str:
    text = ((r.stderr or "") + "\n" + (r.stdout or "")).strip()
    return text.splitlines()[-1][:200] if text else f"exit code {r.returncode}"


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
    """Never prompt (no terminal in the background job); use Homebrew's SSH settings."""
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
        raise CheckFailed(f"git: {exc}") from None
    if r.returncode != 0:
        raise CheckFailed(f"git ls-remote: {_last_line(r)}")
    found = newest(line.rsplit("refs/tags/", 1)[-1] for line in r.stdout.splitlines() if "refs/tags/" in line)
    if not found:
        raise CheckFailed("no release tags found")
    return found


def update_homebrew(hb: dict, quiet: bool) -> None:
    """Pull this tap only, then upgrade this formula only, and clean up only its old version."""
    tap = tap_dir(hb)
    if tap is None:
        raise UpdateFailed("the Homebrew tap wasn't found")
    prefix = Path(hb["prefix"])
    r = _run([_git(), "-C", str(tap), "pull", "--ff-only", "-q"], env=git_env(prefix), quiet=quiet)
    if r.returncode != 0:
        raise UpdateFailed(f"git pull of the tap: {_last_line(r)}")
    env = {**os.environ,
           "HOMEBREW_NO_AUTO_UPDATE": "1",                   # don't update other taps
           "HOMEBREW_NO_INSTALL_CLEANUP": "1",               # don't clean up other formulae
           "HOMEBREW_NO_INSTALLED_DEPENDENTS_CHECK": "1",    # don't upgrade anything that depends on it
           "HOMEBREW_NO_ENV_HINTS": "1"}
    brew = str(prefix / "bin" / "brew")
    r = _run([brew, "upgrade", "--formula", FORMULA], env=env, timeout=INSTALL_TIMEOUT, quiet=quiet)
    if r.returncode != 0:
        raise UpdateFailed(f"brew upgrade: {_last_line(r)}")
    _run([brew, "cleanup", FORMULA], env=env, timeout=INSTALL_TIMEOUT, quiet=True)  # its old version only


# ------------------------------------------------------------------ Windows (Scoop)

def find_gh(install: dict | None) -> str | None:
    if install:
        shim = Path(install["root"]) / "shims" / "gh.exe"
        if shim.is_file():
            return str(shim)
    return _which("gh")


def gh_env() -> dict:
    return {**os.environ, "GH_PROMPT_DISABLED": "1", "GH_NO_UPDATE_NOTIFIER": "1", "NO_COLOR": "1"}


def latest_from_gh(gh: str) -> str:
    try:
        r = _run([gh, "release", "view", "--repo", REPO, "--json", "tagName", "--jq", ".tagName"], env=gh_env())
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise CheckFailed(f"gh: {exc}") from None
    if r.returncode != 0:
        raise CheckFailed(f"gh release view: {_last_line(r)}")
    found = newest([r.stdout.strip()])
    if not found:
        raise CheckFailed("gh gave no release version")
    return found


def latest_from_api() -> str:
    """GitHub's public API: answers only once the repository is public (404 while private)."""
    req = urllib.request.Request(f"https://api.github.com/repos/{REPO}/releases/latest",
                                 headers={"Accept": "application/vnd.github+json", "User-Agent": "claude-api-cost"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            tag = json.loads(resp.read(65536)).get("tag_name")
    except urllib.error.HTTPError as exc:
        raise CheckFailed("the repository is private: sign in with gh, or install with Homebrew"
                          if exc.code == 404 else f"GitHub: HTTP {exc.code}") from None
    except (OSError, ValueError, AttributeError) as exc:
        raise CheckFailed(f"GitHub: {exc}") from None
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


def _release_files(folder: Path) -> tuple[Path, Path]:
    manifest = folder / f"{FORMULA}.json"
    zips = sorted(folder.glob(f"{FORMULA}-*-windows.zip"))
    if not manifest.is_file() or len(zips) != 1:
        raise UpdateFailed(f"expected {FORMULA}.json and one {FORMULA}-<version>-windows.zip in {folder}")
    return manifest, zips[0]


def update_scoop(install: dict, version: str, source: Path | None, quiet: bool) -> None:
    """Update this app only, and clean up only its old version and cached download.

    Installed from a manifest on disk (the private-repository way): get the release's two files
    (from `source`, or downloaded with gh into a temporary folder), write the new manifest where
    Scoop remembers the old one, pointing at the zip, and `scoop update`. Installed from a
    bucket: pull that bucket only, then `scoop update`.
    """
    import tempfile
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
                _run([_git(), "-C", str(folder), "pull", "--ff-only", "-q"],
                     env={**os.environ, "GIT_TERMINAL_PROMPT": "0"}, quiet=quiet)
        else:
            work = source
            if work is None:
                gh = find_gh(install)
                if gh is None:
                    raise UpdateFailed("gh isn't installed: run `scoop install gh` and `gh auth login`")
                work = temp = Path(tempfile.mkdtemp(prefix=f"{FORMULA}-"))
                r = _run([gh, "release", "download", f"v{version}", "--repo", REPO, "--dir", str(work),
                          "--pattern", f"{FORMULA}-*-windows.zip", "--pattern", f"{FORMULA}.json"],
                         env=gh_env(), timeout=INSTALL_TIMEOUT, quiet=True)
                if r.returncode != 0:
                    raise UpdateFailed(f"gh release download: {_last_line(r)}")
            manifest, zip_ = _release_files(work)
            m = json.loads(manifest.read_text(encoding="utf-8"))
            if zip_.name != f"{FORMULA}-{m.get('version')}-windows.zip":
                raise UpdateFailed(f"{zip_.name} doesn't match the manifest's version {m.get('version')}")
            m["url"] = zip_.resolve().as_uri()  # Scoop checks the zip against the manifest's hash
            if not target.parent.exists():
                target.parent.mkdir(parents=True)
                created.append(target.parent)
            if not target.exists():
                created.insert(0, target)
            target.write_text(json.dumps(m, indent=4) + "\n", encoding="ascii")
        r = _run([scoop, "update", FORMULA, "--independent"], timeout=INSTALL_TIMEOUT, quiet=quiet)
        if r.returncode != 0:
            raise UpdateFailed(f"scoop update: {_last_line(r)}")
        installed = installed_version(install)
        if installed != version:
            raise UpdateFailed(f"Scoop still has {installed or 'no version'} installed, not {version}"
                               + (f" (it read the manifest at {target})" if target else ""))
        _run([scoop, "cleanup", FORMULA, "--cache"], timeout=INSTALL_TIMEOUT, quiet=True)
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


def latest_from_git(source: str) -> str:
    from . import linux
    if not linux.valid_source(source):
        raise CheckFailed(f"the update source recorded at install isn't a git address this tool uses: {source!r}")
    try:
        r = _run([_git(), "ls-remote", "--tags", "--refs", "--", source], env=plain_git_env())
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise CheckFailed(f"git: {exc}") from None
    if r.returncode != 0:
        raise CheckFailed(f"git ls-remote: {_last_line(r)}")
    found = newest(line.rsplit("refs/tags/", 1)[-1] for line in r.stdout.splitlines() if "refs/tags/" in line)
    if not found:
        raise CheckFailed("no release tags found")
    return found


def update_linux(install: dict, version: str, quiet: bool) -> None:
    """Fetch that release (this repository only) into a temporary folder and run its own installer,
    which replaces the program in place. The temporary folder is deleted afterwards."""
    import tempfile
    from . import linux
    if not linux.valid_source(install.get("source")) or not parse(version):
        raise UpdateFailed("no usable git source was recorded at install: install the new version the way you did "
                           "before (see README)")
    temp = Path(tempfile.mkdtemp(prefix=f"{FORMULA}-"))
    try:
        src = temp / "src"
        r = _run([_git(), "-c", "advice.detachedHead=false", "clone", "--quiet", "--depth", "1", "--branch",
                  f"v{version}", "--", install["source"], str(src)], env=plain_git_env(), timeout=INSTALL_TIMEOUT)
        if r.returncode != 0:
            raise UpdateFailed(f"git clone: {_last_line(r)}")
        installer = src / "packaging" / "linux" / "install.py"
        if not installer.is_file():
            raise UpdateFailed(f"release {version} has no Linux installer")
        r = _run([install["python"], "-I", str(installer), "--source", install["source"]],
                 timeout=INSTALL_TIMEOUT, quiet=quiet)
        if r.returncode != 0:
            raise UpdateFailed(f"installer: {_last_line(r)}")
        now = linux.read_record(Path(install["program"]))
        if not now or now.get("version") != version:
            raise UpdateFailed(f"the program still says {(now or {}).get('version') or 'nothing'}, not {version}")
    finally:
        shutil.rmtree(temp, ignore_errors=True)


# ------------------------------------------------------------------ both

def latest_version() -> str:
    """The newest released version. Raises CheckFailed."""
    from . import uninstall
    errors = []
    if sys.platform == "win32":
        from . import windows
        gh = find_gh(windows.scoop_install())
        if gh:
            try:
                return latest_from_gh(gh)
            except CheckFailed as exc:
                errors.append(str(exc))
    elif sys.platform.startswith("linux"):
        from . import linux
        inst = linux.linux_install()
        if inst and inst.get("source"):
            return latest_from_git(inst["source"])  # works for a private or a public repository
    else:
        hb = uninstall.homebrew_install()
        if hb:
            return latest_from_tap(hb)  # works for a private or a public repository
    try:
        return latest_from_api()
    except CheckFailed as exc:
        errors.append(str(exc))
    raise CheckFailed("; ".join(errors))


def install(version: str, source: Path | None = None, quiet: bool = True) -> None:
    """Install `version` (or the release files in `source`, Windows). Raises UpdateFailed."""
    from . import uninstall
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
                               "installed it (e.g. pipx upgrade)")
        update_linux(inst, version, quiet)
    else:
        hb = uninstall.homebrew_install()
        if hb is None:
            raise UpdateFailed("this copy wasn't installed with Homebrew: update it the way you installed it "
                               "(e.g. git pull, then pip install .)")
        update_homebrew(hb, quiet)


def source_version(source: Path) -> str:
    manifest, _zip = _release_files(source)
    v = json.loads(manifest.read_text(encoding="utf-8")).get("version")
    if not parse(v):
        raise UpdateFailed(f"no version in {manifest}")
    return v
