"""Install claude-api-cost for this user on Linux: no sudo, no pip, nothing outside your home.

    python3 -I packaging/linux/install.py [--source GIT-URL]

Run it from a copy of the repository (a `git clone`). It copies the program into
~/.local/lib/claude-api-cost and writes the `claude-api-cost` command to ~/.local/bin. Running
it again, which is what `claude-api-cost update` does with the newer release, replaces the program
in place. `--source` is where updates come from; by default the clone's own `origin`.

Needs Python 3.10 or later; the tool uses nothing outside Python's standard library.
"""

from __future__ import annotations

import argparse
import compileall
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
APP = "claude-api-cost"
INSTALLER = "claude-api-cost-linux"   # must match claude_api_cost/linux.py
COMMAND_TAG = "# claude-api-cost command, written by packaging/linux/install.py"
SOURCE_PATTERN = r"(?:[A-Za-z0-9._-]+@[A-Za-z0-9.-]+:[A-Za-z0-9._~/-]+|(?:ssh|https)://[A-Za-z0-9._@:-]+/[A-Za-z0-9._~/-]+|/[^\x00-\x1f\x7f]+)"

RUN_PY = """import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from claude_api_cost.cli import main
raise SystemExit(main())
"""


sys.path.insert(0, str(ROOT))  # the installer runs with -I, which leaves the current folder out
from claude_api_cost import linux, sources  # noqa: E402


def fail(msg: str) -> int:
    print(f"Error: {msg}", file=sys.stderr)
    return 1


def interpreter() -> str:
    """The Python to run the tool with: this one, or, inside a virtual environment, the one it
    was made from (a virtual environment may be deleted)."""
    if sys.prefix != sys.base_prefix:
        base = getattr(sys, "_base_executable", None)
        if base and Path(base).is_file():
            return base
    return sys.executable


def origin() -> str | None:
    try:
        r = subprocess.run(["git", "-C", str(ROOT), "remote", "get-url", "origin"], capture_output=True, text=True,
                           timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout.strip() or None if r.returncode == 0 else None


def commit() -> str | None:
    """The commit this copy was cloned at, recorded so it can be checked later (None if not a clone)."""
    try:
        r = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--verify", "HEAD^{commit}"], capture_output=True,
                           text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    out = r.stdout.strip()
    return out if r.returncode == 0 and re.fullmatch(r"[0-9a-f]{40}", out) else None


def is_ours(path: Path) -> bool:
    try:
        return COMMAND_TAG in path.read_text(encoding="utf-8")[:4096]
    except (OSError, ValueError):
        return False


def wrapper(python: str, run: Path) -> str:
    """The command: the Python it was installed with, or, if that is gone (a Python upgrade moved
    it), any python3 of 3.10 or later. The first case is the fast path, one start of Python."""
    return (f"#!/bin/sh\n{COMMAND_TAG}\n"
            f"py={shlex.quote(python)}\n"
            f"[ -x \"$py\" ] && exec \"$py\" -I {shlex.quote(str(run))} \"$@\"\n"
            "for py in python3 python3.15 python3.14 python3.13 python3.12 python3.11 python3.10; do\n"
            "  \"$py\" -c 'import sys; sys.exit(sys.version_info < (3, 10))' 2>/dev/null && "
            f"exec \"$py\" -I {shlex.quote(str(run))} \"$@\"\n"
            "done\n"
            "echo 'claude-api-cost: no Python 3.10 or newer was found: run its installer again (see README)' >&2\n"
            "exit 127\n")


def runs(stage: Path, python: str, version: str) -> str | None:
    """None if the staged program starts and says it is `version`; else what went wrong."""
    try:
        r = subprocess.run([python, "-I", str(stage / "run.py"), "--version"], capture_output=True, text=True,
                           timeout=120, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError) as exc:
        return str(exc)
    if r.returncode == 0 and r.stdout.strip() == f"{APP} {version}":
        return None
    lines = (r.stderr or r.stdout).strip().splitlines()
    return lines[-1] if lines else f"it printed nothing (exit status {r.returncode})"


class SwapFailed(OSError):
    """The new program could not be put in place and the old one could not be put back either.
    The old program is then still beside it, at `kept`: it is the only copy, so nothing may delete it."""

    def __init__(self, kept: Path, program: Path, why: BaseException):
        super().__init__(f"couldn't put the new program in place ({why}), and couldn't put the old one back. "
                         f"The old program is safe in {kept}: rename it to {program} to restore it "
                         f"(the next install, update or job run does this itself)")
        self.kept = kept


def swap(stage: Path, program: Path, old: Path) -> None:
    """Put `stage` in place of `program`. If that fails half way the old program is put back, so
    there is never a moment's work lost or a missing program after an error. The old copy is
    deleted only once the new program is seen to be in place; if it can't be put back it is kept
    (SwapFailed says where) and left for linux.restore_old, which the next install and the job run."""
    had = program.exists()
    if had:
        program.rename(old)
    try:
        stage.rename(program)
        if not (program / "run.py").is_file():   # not verifiably in place: treat it as a failed swap
            raise OSError("the new program is missing its files")
    except BaseException as exc:
        if had:
            try:
                shutil.rmtree(program, ignore_errors=True)   # whatever the failed rename left, if anything
                old.rename(program)
            except OSError:
                raise SwapFailed(old, program, exc) from exc
        raise
    shutil.rmtree(old, ignore_errors=True)


def install_program(program: Path, command: Path, version: str, python: str, source: str | None) -> int:
    """Everything that changes the computer, with the install lock held."""
    # A killed install can have left the old program aside (put it back) and staging folders.
    linux.restore_old(program)
    linux.clean_leftovers(program, command)
    # Build the new copy next to the old one, then swap them, so a running job never sees half a program.
    stage = program.parent / f".{APP}.{os.getpid()}.new"
    old = program.parent / f".{APP}.{os.getpid()}.old"
    tmp = command.with_name(f".{APP}.{os.getpid()}.tmp")
    try:
        stage.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(ROOT / "claude_api_cost", stage / "claude_api_cost",
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        (stage / "run.py").write_text(RUN_PY, encoding="utf-8")
        (stage / "install.json").write_text(json.dumps(
            {"installer": INSTALLER, "version": version, "source": source, "python": python, "command": str(command),
             "commit": commit()}, indent=2) + "\n", encoding="utf-8")
        # Compile now so running it never writes into the installed files.
        if not compileall.compile_dir(str(stage), quiet=1):
            return fail("the program didn't compile")
        # The old program stays until the new one has been seen to run.
        if problem := runs(stage, python, version):
            return fail(f"the new program doesn't run with {python} ({problem}); nothing changed.")
        try:
            swap(stage, program, old)
        except SwapFailed as exc:
            return fail(str(exc))
        command.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(wrapper(python, program / "run.py"), encoding="utf-8")
        tmp.chmod(0o755)
        tmp.replace(command)
    finally:
        # `old` is not removed here: swap() removes it once the new program is in place, and keeps
        # it when it is the only copy left.
        shutil.rmtree(stage, ignore_errors=True)
        tmp.unlink(missing_ok=True)
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--source", help="git URL updates come from (default: this clone's origin)")
    ap.add_argument("--any-os", action="store_true", help=argparse.SUPPRESS)  # tests run it on macOS too
    args = ap.parse_args(argv)
    if not sys.platform.startswith("linux") and not args.any_os:
        return fail("this installer is for Linux. On macOS use Homebrew and on Windows Scoop (see README).")
    if sys.version_info < (3, 10):
        return fail(f"Python 3.10 or later is needed; this is {sys.version.split()[0]}.")
    m = re.search(r'__version__ = "([^"]+)"', (ROOT / "claude_api_cost" / "__init__.py").read_text(encoding="utf-8"))
    if not m:
        return fail("couldn't read the version")
    version = m[1]
    os.umask(0o077)

    home = Path.home()
    program, command = home / ".local" / "lib" / APP, home / ".local" / "bin" / APP
    if command.exists() and not is_ours(command):
        return fail(f"{command} exists and wasn't written by this installer (pipx or pip?). Remove that copy "
                    "first, then run this again.")
    if program.exists():
        try:
            mine = json.loads((program / "install.json").read_text(encoding="utf-8")).get("installer") == INSTALLER
        except (OSError, ValueError, AttributeError):
            mine = False
        if not mine:
            return fail(f"{program} exists and wasn't made by this installer; nothing changed.")

    source = args.source or origin()
    if source and sources.has_credentials(source):
        # Never echo it as given: it is a secret, and would end up in install.json and on command lines.
        return fail(f"the update source {sources.redact(source)!r}: {sources.ADVICE}. Give --source an address "
                    "without one.")
    if source and ("::" in source or not re.fullmatch(SOURCE_PATTERN, source)):
        return fail(f"{sources.redact(source)!r} isn't a git address updates can come from: use git@host:path, "
                    "ssh://, https:// or a folder's full path.")
    python = interpreter()
    if any(ord(c) < 32 or ord(c) == 127 for c in python + str(home)):
        return fail("the Python or home folder path has control characters in it")
    # A killed update must not leave half a program: terminate means "clean up and exit", like Ctrl-C.
    for sig in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, lambda *_: sys.exit(1))
    # One install or update at a time; the job's launcher sees the lock too and doesn't take the
    # program for missing meanwhile.
    lock = linux.lock_path(program)
    try:
        fd = linux.acquire_lock(lock, wait=300)
    except linux.InstallBusy as exc:
        return fail(str(exc))
    except OSError as exc:
        return fail(f"can't take the install lock {lock}: {exc.strerror or exc}")
    try:
        rc = install_program(program, command, version, python, source)
    finally:
        if not program.exists() and not linux.kept_olds(program):
            lock.unlink(missing_ok=True)   # a failed first install leaves nothing, not even this file
        linux.release_lock(fd)
    if rc:
        return rc

    print(f"Installed claude-api-cost {version} in {program}; the command is {command}.")
    if not source:
        print("No git source found, so `claude-api-cost update` won't be able to check for new versions.")
    on_path = any(Path(p).expanduser() == command.parent for p in os.environ.get("PATH", "").split(os.pathsep) if p)
    if not on_path:
        print(f"{command.parent} isn't on your PATH yet: log out and in again (most distributions add it once "
              f"it exists), or add it in your shell's profile. Until then, run {command} directly.")
    print("Next: claude-api-cost init   then   claude-api-cost start")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
