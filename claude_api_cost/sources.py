"""Update sources (addresses of the repository): no credentials in them, and none left in text we keep or show.

A token in an address (https://user:TOKEN@host/...) would sit in install.json, in the command
line of every program run with it (any user on the computer can read that with `ps`) and in
error messages. The plain https://github.com/... address needs no sign-in at all; SSH (your key) keeps secrets out of it too.
"""

from __future__ import annotations

import re

_AUTHORITY = re.compile(r"(?P<scheme>[A-Za-z][A-Za-z0-9+.-]*)://(?P<user>[^/@\s]*)@", re.ASCII)
# What to say wherever an address with a credential is refused.
ADVICE = ("addresses with a user name or token in them aren't accepted: use the plain "
          "https://github.com/NickUrquhart/claude-api-cost.git (no sign-in needed), or SSH (user@host:path)")


def has_credentials(source) -> bool:
    """True if a URL carries userinfo that could be a secret: anything before an @ in an https://
    address, or a password (user:secret@) in an ssh:// one. The usual SSH forms (user@host:path,
    ssh://user@host/...) are fine."""
    if not isinstance(source, str):
        return False
    m = _AUTHORITY.match(source)
    return bool(m) and (m["scheme"].lower() != "ssh" or ":" in m["user"])


def strip_credentials(source: str) -> str:
    """The same address without the userinfo that `has_credentials` flags."""
    m = _AUTHORITY.match(source) if has_credentials(source) else None
    return source[:m.start("user")] + source[m.end():] if m else source


_URL_USER = re.compile(r"(?P<head>\b[A-Za-z][A-Za-z0-9+.-]*://)(?P<user>[^/@\s]+)@", re.ASCII)


def redact(text: str) -> str:
    """Hide the userinfo of any https:// (or ssh://user:password@) address in `text`."""
    def hide(m):
        if m["head"].lower() == "ssh://" and ":" not in m["user"]:
            return m[0]
        return f"{m['head']}***@"
    return _URL_USER.sub(hide, text)
