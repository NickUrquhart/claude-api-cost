# Installing claude-api-cost with an AI assistant

This file is for an AI assistant (Claude Code, Codex, Cursor, GitHub Copilot or similar)
that someone has asked to install claude-api-cost on their computer. Read all of it, then
the guide for the computer's operating system, before you run anything.

## What you are installing

claude-api-cost works out what the person's Claude usage would cost at Anthropic's API
prices, each billing cycle. It sets up:
- a background job that keeps a live HTML report up to date;
- a menu bar item (macOS) or tray icon (Windows) showing their 5-hour and weekly usage
  limits (on Linux, Claude Code's status line shows them);
- Claude Code's status line, which is where those limit figures come from.

It reads Claude Code's local transcripts and stores token counts only. It never needs
a password or cookie. Only an optional command, `import-chat` (a Claude.ai chat estimate),
needs the person's own `ANTHROPIC_API_KEY` and sends their chat text to Anthropic to be
counted. Do not run it, and do not set up a key, unless the person asks for it.

## Rules for the whole install

- **Work with the person.** Say what you are about to do before each part. Ask before
  you install a package manager, change a setting outside this tool, or remove anything.
- **No administrator rights.** Never use `sudo`, "Run as administrator" or an elevated
  shell, and never `pip install` into a system Python. If something needs them, stop and tell the person.
- **Secrets never appear in your output.** Never print, open, copy, upload or quote
  tokens, passwords, cookies, Keychain items or private keys. Don't run `gh auth token`.
  Find a file that may hold one by its name or with `grep -l` (names only).
- **Don't get round security checks.** If macOS Gatekeeper, Windows SmartScreen,
  Defender or Smart App Control blocks something, tell the person and stop. Don't add
  exclusions or turn protections off.
- **Leave Claude alone.** Don't change the Claude app, Claude Code, `~/.claude.json`, or
  anything in `~/.claude`. The one exception is the status line setting, which the tool
  sets itself.
- **Leave nothing behind.** Delete anything you download once it is installed. Don't
  make backups, copies or logs.
- **If a step fails, stop and report it.** Show the error and don't try a different
  method on your own.

## Getting these instructions

The repository `NickUrquhart/claude-api-cost` on GitHub may be private. You need read
access to it with credentials the computer already has. Try the first that works:
- `gh api repos/NickUrquhart/claude-api-cost/contents/<path> -H "Accept: application/vnd.github.raw"`
  (the GitHub CLI, if it is signed in);
- over SSH with git, as in the access part of the macOS and Linux guides:
  `git clone --depth 1 git@github.com:NickUrquhart/claude-api-cost.git` into a temporary
  folder (delete it afterwards).

If neither works, ask the person to open the file in their browser and paste it to you.

## Which guide

| Computer | Guide | What you get |
|---|---|---|
| macOS 13 or later | [docs/ai-install/macos.md](docs/ai-install/macos.md) | Homebrew install, menu bar item, background job, status line |
| Windows 10 or 11 | [docs/ai-install/windows.md](docs/ai-install/windows.md) | Scoop install, tray icon, background job, status line |
| Linux with Python 3.10 or later | [docs/ai-install/linux.md](docs/ai-install/linux.md) | Its own installer (no sudo), background job (systemd user timer), status line; no tray icon |

Each guide checks access first, then installs, sets up and starts the tool, and ends by
checking that everything works.

## Ask the person once, near the start

Ask all of these together:
1. **Plan and price:** which Claude plan this computer's Claude Code account is on, and
   what it costs a month. `claude-api-cost init` shows the plan it detects; the price
   is up to them.
2. **Billing day:** the day of the month their billing cycle starts.
3. **Label:** whether this computer is for `work` or `personal` use.
4. **Updates:** `notify` (the default) shows a message when a new version is out, and
   the person installs it with `claude-api-cost update`. `auto` **installs new code on
   their computer unattended**, trusting whoever can push to and publish releases of
   this repository, with no signature checks yet. Explain that in those words and let
   them choose. If they don't say, use `notify`.

If Claude Code already has a status line from another tool, `claude-api-cost start`
keeps it and says so. It still sets up everything else, but the menu bar item or tray
icon has no limit figures until this tool's status line is used, because only one status
line can be set. Ask the person before replacing it with `--replace-statusline`. Their
own line is saved, and `claude-api-cost stop` puts it back.

After `claude-api-cost start`, always check that the status line is this tool's. Read
only the command, never the whole file: `~/.claude/settings.json` (or `settings.json` in
`$CLAUDE_CONFIG_DIR`) can hold API keys. `statusLine.command` should be
`claude-api-cost statusline`, a full path ending in `claude-api-cost statusline`, or (on
Windows) `python.exe -I ...\run.py statusline`. If `start` printed that it left a
different status line, say so to the person rather than calling the install complete.

## When you are done, tell the person

- That it works, with what you checked.
- That their usage limits appear after their next Claude Code reply. `claude-api-cost open`
  opens the report. The status line looks like
  `Opus 5.5 · ctx 12% · 5h 34% (resets 14:20) · 7d 18% (resets Fri 09:00) · $41 this cycle at API prices (2.1× Claude Pro)`.
- How to change their plan, price or billing day later: edit `config.json` in the data
  folder (running `init` again never overwrites it).
- Commands: `claude-api-cost update` (new versions; the menu says when one is out),
  `claude-api-cost stop` / `start`, and `claude-api-cost uninstall` (removes everything).
- Anything you skipped, and why.
