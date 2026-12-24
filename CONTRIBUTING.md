# Contributing

claude-api-cost is a small tool with a strict rule: it must never harm the computer it runs
on, and its tests must never touch it either.

## Setup

You need Python 3.10 or later.

```bash
python -m pip install -e ".[dev]"
python -m pytest
```

The macOS menu bar app is written in Swift (`menubar/`). This checks its report window against
the same sample report the Python tests use, and with a folder as a second argument also saves
pictures of it there. It opens no window:

```bash
swiftc -o /tmp/report-test menubar/Report.swift tests/swift/main.swift && /tmp/report-test tests/data/report.json
```

After a deliberate change to what the report says, run `python tests/make_report_fixture.py`.

The Windows tray is written in Rust (`tray/`, with the toolchain pinned in
`tray/rust-toolchain.toml`):

```bash
cargo test --locked --manifest-path tray/Cargo.toml
```

## Tests must never touch the real system

A test once removed a real user's background jobs. Since then, `tests/conftest.py` has an
autouse fixture that applies to every test, and you must keep it that way:

- Starting programs, the network, the browser, Windows registry writes and `ctypes` calls
  are blocked. A violation raises an error that `except Exception` cannot hide.
- The environment is made up: home folders, app-data folders and variables for Homebrew,
  git, GitHub, ssh, Anthropic, Claude and Scoop point into the test's own folders or are
  removed. `PATH` starts with recording fakes of `launchctl`, `systemctl`, `schtasks`,
  `brew`, `scoop`, `git`, `gh` and similar.
- A test may start only `sys.executable`, `/bin/sh` or a file it wrote itself. To allow one
  more program, use the `allow_process` fixture:

  ```python
  def test_x(allow_process):
      allow_process("/usr/bin/osascript")
  ```

- On macOS, every child process the tests start also runs under `sandbox-exec` with an
  allow-list profile: it can write only in the test's folders, cannot use the network or
  open apps, and cannot read the real home's private folders.
- `tests/test_isolation.py` checks the guard itself.

Do not add a test that needs the real system. Do not weaken the fixture to make a test
pass.

Even so, run the suite in a container, a virtual machine or CI, not on a computer where you
have this tool installed and running for real.

## Rust checks

The tray is checked with clippy, with warnings as errors, for the Windows target (it has
Windows-only modules):

```bash
cd tray
cargo clippy --locked --all-targets -- -D warnings
```

CI runs this on Windows (`.github/workflows/windows.yml`). Use the compiler version in
`tray/rust-toolchain.toml`.

## Continuous integration

- `windows.yml`: the tray tests, clippy, build, its sandbox self-test and a full install
  with Scoop, then the Python tests.
- `linux.yml`: a real install on Ubuntu with the system's Python and a systemd user timer.
- `macos.yml`: the Python tests, the menu bar app build, its plists, signature and exact
  entitlements, and the formula's syntax. One step loads the app's real launchd job on the
  runner, to check `open` and `stop`.

The install jobs check start, the status line and the background job, an update, and the
ways of removing it. The Homebrew formula is checked for syntax only (`ruby -c`): `brew audit`
needs it inside a tap, and its pinned tag only exists after a release.

## Style

Plain, direct British English in documentation and messages: short sentences, no marketing,
accurate above all. Every command you document must exist. Never put credentials, personal
details or secrets in code, tests, docs or commit messages.

## Releases

Maintainers: see [RELEASING.md](RELEASING.md). Security problems: see
[SECURITY.md](SECURITY.md).
