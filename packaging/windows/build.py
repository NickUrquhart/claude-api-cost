"""Build the Windows release: a zip for Scoop and its manifest.

    python packaging/windows/build.py --tray-x64 X.exe --tray-arm64 A.exe --out dist [--url URL]

The zip holds the Python program, the tray and job programs for both processor types (each job
program is taken from beside its tray program, where cargo puts both), and the two small launchers. The zip is reproducible (same inputs, same bytes, same hash) given the same
Rust toolchain, which tray/rust-toolchain.toml pins.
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
sys.path.insert(0, str(ROOT))
# The manifest template is shared with the updater, which rebuilds the manifest from it rather
# than trusting the one in a release.
from claude_api_cost.scoop_manifest import OWN_UNINSTALL_ENV, REPO, manifest  # noqa: E402,F401


def version() -> str:
    text = (ROOT / "claude_api_cost" / "__init__.py").read_text(encoding="utf-8")
    return re.search(r'__version__ = "([^"]+)"', text).group(1)


def files(tray_x64: Path, tray_arm64: Path) -> list[tuple[str, Path]]:
    out = [("claude-api-cost.cmd", HERE / "claude-api-cost.cmd"), ("run.py", HERE / "run.py"),
           ("README.md", ROOT / "README.md"),
           ("tray/x64/claude-api-cost-tray.exe", tray_x64), ("tray/arm64/claude-api-cost-tray.exe", tray_arm64),
           ("tray/x64/claude-api-cost-job.exe", tray_x64.with_name("claude-api-cost-job.exe")),
           ("tray/arm64/claude-api-cost-job.exe", tray_arm64.with_name("claude-api-cost-job.exe"))]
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
