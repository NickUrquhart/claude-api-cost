# Install claude-api-cost on a Mac (for an AI assistant)

Read [INSTALL-WITH-AI.md](../../INSTALL-WITH-AI.md) first: its rules apply throughout.
Do the parts in order.

## 1. Before you start

- `sw_vers -productVersion` must be 13 or later.
- **Homebrew:** `brew --version`. If it is missing, stop and ask the person to install it
  from <https://brew.sh>, because that needs their administrator password.
- **Xcode Command Line Tools** (Homebrew builds the menu bar app with them):
  `xcode-select -p`. If they are missing, ask the person to run `xcode-select --install`.

## 2. Reach the repository

The repository is public and Homebrew fetches it over HTTPS: no sign-in, SSH key or token.
Check:

```sh
git ls-remote https://github.com/NickUrquhart/claude-api-cost.git HEAD
```

If that prints a commit, go on. Otherwise report the error (usually no network, or a
proxy) and stop: don't ask the person for credentials.

Then add the tap. This also puts these instructions on the Mac, at
`$(brew --repository nickurquhart/claude-api-cost)/docs/ai-install/macos.md`.

```sh
brew tap nickurquhart/claude-api-cost https://github.com/NickUrquhart/claude-api-cost.git
```

If `brew tap` says the tap already exists with another address, leave it: it works as it
is (an SSH address keeps working for people whose SSH key is set up). To switch it to
HTTPS, with the person's agreement (Homebrew records trust by the tap's address, so untrust
before and trust again after):

```sh
brew untrust --formula nickurquhart/claude-api-cost/claude-api-cost
git -C "$(brew --repository nickurquhart/claude-api-cost)" remote set-url origin https://github.com/NickUrquhart/claude-api-cost.git
brew trust --formula nickurquhart/claude-api-cost/claude-api-cost
```

## 3. Install

```sh
brew trust --formula nickurquhart/claude-api-cost/claude-api-cost
brew install claude-api-cost
claude-api-cost init
```

If it is already installed, run `claude-api-cost update` instead of `brew install`. It
keeps the person's data.

Set what the person told you in `~/Library/Application Support/claude-api-cost/config.json`,
keeping the other keys (running `init` again never overwrites this file, so the person
can change these later by editing it):
- `"default_account": "work"` or `"personal"`
- `"subscription": {"plan": "<plan>", "usd_per_month": <price>}`
- `"cycle_start_day": <day>`
- `"updates": "notify"` or `"auto"`. `auto` installs new code unattended; use it only
  if the person chose it knowingly (see INSTALL-WITH-AI.md).

Then start it:

```sh
claude-api-cost start
```

If `start` says Claude Code already has a different status line, it kept it. Tell the
person that the menu bar item needs this tool's, and use
`claude-api-cost start --replace-statusline` only if they agree.

## 4. Check

- `brew test claude-api-cost` passes.
- `launchctl print gui/$UID/local.claude-api-cost.refresh` shows the job loaded.
- A refresh runs, and nothing failed. Run `claude-api-cost refresh --force --verbose`: it
  prints `Report updated: ...`. Then `status/report.json` and `status/summary.json` exist in
  the data folder (`generated_at` in the latter is the time of that refresh, in Unix
  seconds), and there is no `last_error.txt`. The background job runs every minute, but
  only rewrites the report when something has changed or after 10 minutes, so don't
  expect the files to change every minute.
- The status line is this tool's. After `start`, read only `statusLine.command` from
  `~/.claude/settings.json` (never print the whole file). It should be
  `claude-api-cost statusline` or a full path ending in that. If `start` said it kept
  another status line, tell the person: the menu bar item has no limit figures until
  `--replace-statusline` is used.
- `claude-api-cost update --check` answers.
- The person sees the menu bar item. `claude-api-cost open` shows the report in the
  app's own window.

Then tell the person what INSTALL-WITH-AI.md asks you to.
