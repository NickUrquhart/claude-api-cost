# Releasing a new version

For the maintainer. Nothing here is needed to use the tool.

A release is a version tag on `main`. The `release` workflow
(`.github/workflows/release.yml`) refuses to build one unless the tag is a version like
`v0.8.2`, its commit is on `main`, the version in every file matches the tag, and the
`windows` and `linux` workflows passed for that very commit.

## Steps

1. **Set the new version in four files.** They must all agree, or the workflow refuses the
   tag:
   - `pyproject.toml`
   - `claude_api_cost/__init__.py`
   - `tray/Cargo.toml`
   - `tray/Cargo.lock` (the `claude-api-cost-tray` entry)

   The Rust compiler version is separate and lives only in `tray/rust-toolchain.toml`.
2. **Merge to `main`** and wait for the `windows` and `linux` workflows to pass on the
   merge commit, and for the `macos` workflow too (tests, the menu bar app build, its
   signature and entitlements, and the formula's syntax). The release workflow checks all
   three for the tagged commit and refuses to release if one failed or doesn't finish in
   time.
3. **Tag the merge commit and push the tag:**

   ```bash
   git tag -a vX.Y.Z -m "claude-api-cost X.Y.Z" && git push origin vX.Y.Z
   ```

   The workflow then verifies the tag, tests and builds the Windows tray and zip, and
   publishes the GitHub release with the zip and `claude-api-cost.json`. Its last lines
   print that manifest. Build provenance is recorded too (`gh attestation verify`, optional:
   updates don't need it).
4. **Download the release's zip** (for example
   `gh release download vX.Y.Z --pattern '*.zip' --dir downloaded`, or the zip's link on the
   release page).
5. **Update the formula and the bucket, then commit:**
   - In `Formula/claude-api-cost.rb`, set `tag` to `vX.Y.Z` and `revision` to the commit
     it points at: `git rev-parse vX.Y.Z^{commit}`.
   - Replace `bucket/claude-api-cost.json` with the manifest the workflow printed (or the
     release's `claude-api-cost.json`).
6. **Check them:**

   ```bash
   python3 packaging/check-release.py X.Y.Z --zip downloaded/claude-api-cost-X.Y.Z-windows.zip
   ```

   It checks that the formula's tag and revision match the tag, and that the bucket
   manifest is exactly what the shared template makes for that version, with the release
   zip's URL and SHA-256. It exits 0 only if everything matches. Then push the commit.
   Pushing this commit to `main` is what makes a Windows release available: updates read the
   bucket file on `main` (to find the newest version, and as the one place the zip's SHA-256 is
   trusted from), so between the tag and this push nothing new is offered, and the zip on the
   release page can't be swapped unnoticed afterwards. Don't edit the release's files later.
7. Each computer's menu (or, on Linux, the report) shows the update within a day, and
   `claude-api-cost update` installs it. Linux installs come straight from the tag, so they
   need no extra step.

## Next release: regenerate the bucket manifest

The Scoop uninstaller hook changed since `bucket/claude-api-cost.json` was last generated.
At the next release, replace the bucket file with the new manifest as in step 5, then
restore the strict equality check in the bucket test in `tests/test_updates.py`.
