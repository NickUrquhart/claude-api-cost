# Security

claude-api-cost is an independent tool. It is not an Anthropic product.

## Reporting a problem

Please do not open a public issue for a security problem. Use GitHub's private
vulnerability reporting on this repository: the **Security** tab, then **Report a
vulnerability**. Say what you found, which version
(`claude-api-cost --version`) and operating system, and how to reproduce it.

Fixes go into the next release. Updates reach people through `claude-api-cost update`.

## In scope

- Anything that lets another user, program, web page or update source read this tool's data,
  run code as you, or change files it shouldn't.
- Secrets (passwords, cookies, API keys, tokens) being stored, logged or sent anywhere.
- The sandboxes (the macOS menu bar app, the Windows tray reader) doing more than they
  should.
- Weaknesses in how updates are found, checked and installed.

Out of scope: problems that need an attacker who already controls your account or can
already write to your home folder, and Anthropic's own services.

## The security model, in brief

- **Local only.** The tool reads Claude Code's transcripts on your computer and keeps token
  counts, never conversation text. It needs no password or cookie.
- **Owner-only files.** The data folder is `0700` and its files `0600` (on Windows it is in
  your own `AppData\Local`). A custom `--data-dir` that other users can write to is refused.
- **Sandboxed readers.** The macOS menu bar app runs in the App Sandbox with no network and
  read-only access to the data folder's `status` subfolder. Its *Open Report* starts a small
  helper script outside the sandbox, which opens the default `report.html` and takes no input. The Windows tray reader runs in
  an AppContainer with no capabilities, can read only that `status` folder, and cannot start
  programs. `claude-api-cost check-sandbox` proves this on Windows.
- **Isolated Python.** The program runs with `python -I`, from files compiled at install
  time.
- **No elevated rights.** It never uses `sudo` or administrator rights.
- **What is sent where:**
  - once a day, a download of Anthropic's public pricing pages, with no identifying details;
  - once a day, a query for the newest release, to this tool's own repository, using access
    your computer already has (`"updates": "off"` stops it);
  - only the optional `import-chat` sends text to Anthropic: your chats' text, to the
    token-counting endpoint, with your own `ANTHROPIC_API_KEY`, after it shows what will be
    sent and asks you. The key is read from the environment while it runs and never stored
    or logged.
- **Update trust.** Updates trust whoever can push to this repository's `main` branch and
  publish its releases. Only a tag whose commit is on `main` is installed. On Windows the
  zip's SHA-256 is taken from `bucket/claude-api-cost.json` on `main` (not from the release,
  whose files can be edited without pushing to `main`), the zip must match it, and the Scoop
  manifest is rebuilt locally with only that version and hash. Tags and releases are not
  signature-checked yet. `"updates": "auto"` installs new releases unattended, so it extends
  that trust to every release; `"notify"` (the default) does not.
