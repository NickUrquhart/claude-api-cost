"""The Scoop manifest, made in one place for both the release build and the updater.

The updater never installs a manifest that came with a release. It takes two facts from the
release (its version and the zip's SHA-256), checks them, and writes the manifest from this
template, which is the code already running. A release can therefore not add scripts
(pre_install, installer, uninstaller, ...), change what `bin` runs or point the URL anywhere.
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

REPO = "https://github.com/NickUrquhart/claude-api-cost"
VERSION = re.compile(r"\d{1,4}\.\d{1,4}\.\d{1,4}", re.ASCII)
SHA256 = re.compile(r"[0-9a-fA-F]{64}", re.ASCII)

# Scoop also runs `uninstaller` when it updates an app (for the old version). Only a real
# uninstall (scoop uninstall, or removing Scoop itself) cleans up straight away: that is when
# one of Scoop's own uninstall scripts, under Scoop's own folder, is running. After an update
# nothing is touched. If this check ever misses, the background job's own self-cleaning still
# removes everything within about 10 minutes. When `claude-api-cost uninstall` itself runs
# `scoop uninstall`, it has already done the clean-up it was asked for (perhaps keeping the
# data folder), so the hook stands back: uninstall.OWN_UNINSTALL_ENV is set.
OWN_UNINSTALL_ENV = "CLAUDE_API_COST_OWN_UNINSTALL"
UNINSTALLER = [
    "$scoopScripts = @(Get-PSCallStack | ForEach-Object ScriptName | Where-Object {",
    "    $_ -and $scoopdir -and $_.StartsWith(\"$scoopdir\\\", [StringComparison]::OrdinalIgnoreCase) })",
    f"if (-not $env:{OWN_UNINSTALL_ENV} -and",
    "    $scoopScripts -match '\\\\(libexec\\\\scoop-uninstall|bin\\\\uninstall)\\.ps1$') {",
    "    $py = Join-Path (appdir 'python' $global) 'current\\python.exe'",
    "    if (Test-Path $py) { & $py -I \"$dir\\run.py\" uninstall --yes --keep-program }",
    "}",
]


def manifest(ver: str, url: str, sha256: str) -> dict:
    return {
        "version": ver,
        "description": "What your Claude usage would cost at Anthropic API prices: a live report, "
                       "a sandboxed tray icon and a Claude Code status line.",
        "homepage": REPO,
        "license": "MIT",
        "depends": "main/python",
        "url": url,
        "hash": sha256,
        "bin": "claude-api-cost.cmd",
        "uninstaller": {"script": UNINSTALLER},
        "notes": [
            "Start it (live report, tray icon, Claude Code status line):  claude-api-cost start",
            "Open the live report:  claude-api-cost open",
            "Remove everything (job, tray, data, program, bucket):  claude-api-cost uninstall",
        ],
    }


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def from_release(release: object, version: str, zip_path: Path) -> dict:
    """The manifest to install `zip_path` as `version`, from an untrusted release manifest.

    Takes only "version" (strict X.Y.Z, equal to `version`) and "hash" (64 hex digits, equal to
    the zip's own SHA-256, which is worked out here). Raises ValueError otherwise."""
    if not isinstance(release, dict):
        raise ValueError("the release's manifest isn't a JSON object")
    if not VERSION.fullmatch(version):
        raise ValueError(f"{version!r} isn't a version number")
    got = release.get("version")
    if not isinstance(got, str) or got != version:
        raise ValueError(f"the release's manifest says version {str(got)[:30]!r}, not {version}")
    want = release.get("hash")
    if not isinstance(want, str) or not SHA256.fullmatch(want):
        raise ValueError("the release's manifest has no SHA-256 hash for the zip")
    actual = file_sha256(zip_path)
    if actual != want.lower():
        raise ValueError(f"{zip_path.name} doesn't match the SHA-256 in the release's manifest")
    return manifest(version, zip_path.resolve().as_uri(), actual)
