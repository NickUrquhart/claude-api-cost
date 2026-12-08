"""After a release: check the Homebrew formula and the Scoop bucket say what the release is.

    python3 packaging/check-release.py 0.8.2 --zip downloaded/claude-api-cost-0.8.2-windows.zip

Run it from a clone, after committing Formula/claude-api-cost.rb and bucket/claude-api-cost.json
and downloading the release's zip (e.g. `gh release download v0.8.2 --pattern '*.zip' --dir downloaded`).
It checks that
- the formula's tag is vX.Y.Z and its revision is the commit that tag points to (git rev-parse), and
- the bucket manifest is exactly what the shared template makes for that version, with the URL of the
  release's zip and the SHA-256 of the zip you downloaded.
Exit status 0 if all is well, 1 if anything differs (each difference is printed).
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from claude_api_cost import scoop_manifest  # noqa: E402

FORMULA = ROOT / "Formula" / "claude-api-cost.rb"
BUCKET = ROOT / "bucket" / "claude-api-cost.json"


def formula_pin(text: str) -> tuple[str | None, str | None]:
    """(tag, revision) from the formula's `url ... tag: ..., revision: ...`."""
    tag = re.search(r'^\s*tag:\s*"([^"]*)"', text, re.M)
    rev = re.search(r'^\s*revision:\s*"([^"]*)"', text, re.M)
    return (tag[1] if tag else None), (rev[1] if rev else None)


def problems(version: str, formula_text: str, tag_commit: str | None, bucket: object, zip_sha256: str) -> list[str]:
    if not scoop_manifest.VERSION.fullmatch(version):
        return [f"{version!r} isn't a version number (X.Y.Z)"]
    out = []
    tag, rev = formula_pin(formula_text)
    if tag != f"v{version}":
        out.append(f"Formula: tag is {tag!r}, expected 'v{version}'")
    if not tag_commit or not re.fullmatch(r"[0-9a-f]{40}", tag_commit):
        out.append(f"git has no commit for tag v{version}")
    elif rev != tag_commit:
        out.append(f"Formula: revision is {rev!r}, but v{version} points at {tag_commit}")
    url = f"{scoop_manifest.REPO}/releases/download/v{version}/claude-api-cost-{version}-windows.zip"
    want = scoop_manifest.manifest(version, url, zip_sha256)
    if not isinstance(bucket, dict):
        out.append("bucket manifest isn't a JSON object")
    else:
        for key in sorted(set(want) | set(bucket)):
            if bucket.get(key) != want.get(key):
                shown = "missing" if key not in bucket else "unexpected" if key not in want else "differs"
                out.append(f"bucket manifest: {key} {shown}" + (f" (expected {want[key]!r})" if key in ("version", "url", "hash") else ""))
    return out


def tag_commit(version: str) -> str | None:
    r = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--verify", "--quiet", f"refs/tags/v{version}^{{commit}}"],
                       capture_output=True, text=True, timeout=30)
    return r.stdout.strip() if r.returncode == 0 else None


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("version", help="X.Y.Z, without the v")
    ap.add_argument("--zip", type=Path, required=True, help="the release's Windows zip, as downloaded")
    a = ap.parse_args(argv)
    try:
        bucket = json.loads(BUCKET.read_text(encoding="utf-8"))
        formula = FORMULA.read_text(encoding="utf-8")
        sha = scoop_manifest.file_sha256(a.zip)
    except (OSError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    found = problems(a.version, formula, tag_commit(a.version) if scoop_manifest.VERSION.fullmatch(a.version) else None,
                     bucket, sha)
    for line in found:
        print(f"MISMATCH: {line}")
    if not found:
        print(f"OK: Formula and bucket match v{a.version} (zip sha256 {sha}).")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
