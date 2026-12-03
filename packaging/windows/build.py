"""Build the Windows release: a zip for Scoop and its manifest.

    python packaging/windows/build.py --tray-x64 X.exe --tray-arm64 A.exe --out dist [--url URL]

The zip holds the Python program, the tray program for both processor types, and the
two small launchers. It is reproducible: same inputs, same bytes, same hash.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
REPO = "https://github.com/NickUrquhart/claude-api-cost"


def version() -> str:
    text = (ROOT / "claude_api_cost" / "__init__.py").read_text(encoding="utf-8")
    return re.search(r'__version__ = "([^"]+)"', text).group(1)


def files(tray_x64: Path, tray_arm64: Path) -> list[tuple[str, Path]]:
    out = [("claude-api-cost.cmd", HERE / "claude-api-cost.cmd"), ("run.py", HERE / "run.py"),
           ("README.md", ROOT / "README.md"),
           ("tray/x64/claude-api-cost-tray.exe", tray_x64), ("tray/arm64/claude-api-cost-tray.exe", tray_arm64)]
    for p in sorted((ROOT / "claude_api_cost").iterdir()):
        if p.suffix in (".py", ".json") and p.is_file():
            out.append((f"claude_api_cost/{p.name}", p))
    if (ROOT / "LICENSE").exists():
        out.append(("LICENSE", ROOT / "LICENSE"))
    return sorted(out)


def build_zip(dest: Path, tray_x64: Path, tray_arm64: Path) -> str:
    with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for name, src in files(tray_x64, tray_arm64):
            info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            data = src.read_bytes()
            if src.suffix in (".py", ".md", ".json", ".cmd"):
                data = data.replace(b"\r\n", b"\n")
                if src.suffix == ".cmd":
                    data = data.replace(b"\n", b"\r\n")  # cmd.exe wants CRLF
            z.writestr(info, data)
    return hashlib.sha256(dest.read_bytes()).hexdigest()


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


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tray-x64", type=Path, required=True)
    ap.add_argument("--tray-arm64", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--url", help="where the zip will be downloaded from (default: the GitHub release)")
    a = ap.parse_args()
    ver = version()
    a.out.mkdir(parents=True, exist_ok=True)
    name = f"claude-api-cost-{ver}-windows.zip"
    sha = build_zip(a.out / name, a.tray_x64, a.tray_arm64)
    url = a.url or f"{REPO}/releases/download/v{ver}/{name}"
    (a.out / "claude-api-cost.json").write_text(json.dumps(manifest(ver, url, sha), indent=4) + "\n", encoding="utf-8")

    print(f"{name} sha256 {sha}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
