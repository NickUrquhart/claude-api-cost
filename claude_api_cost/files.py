"""Replacing a file safely. Kept apart from the report code so the status line, which runs after
every Claude Code reply, doesn't have to load that."""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path


def write_atomic(path: Path, text: str) -> None:
    """Replace the file in one step (an open tab never reads half a page), readable only by you."""
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")  # unique per writer
    tmp.unlink(missing_ok=True)  # one left by a crashed run with this pid (a link is removed, not followed)
    # O_EXCL (and O_NOFOLLOW): a new file of our own, never one put there in the meantime.
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    replace(tmp, path)


def replace(tmp: Path, path: Path) -> None:
    """os.replace, retried briefly on Windows, where a reader holding the file open blocks it."""
    for attempt in range(40):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if sys.platform != "win32" or attempt == 39:
                tmp.unlink(missing_ok=True)
                raise
            time.sleep(0.05)
