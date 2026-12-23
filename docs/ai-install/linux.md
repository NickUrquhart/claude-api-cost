# Install claude-api-cost on Linux (for an AI assistant)

Read [INSTALL-WITH-AI.md](../../INSTALL-WITH-AI.md) first: its rules apply throughout.
Do the parts in order. Everything goes in the person's home folder: no `sudo`, no `pip`.

## 1. Before you start

- `python3 --version` must be 3.10 or later. If it isn't, stop and tell the person.
  Installing a newer Python needs administrator rights.
- `git --version` must work.
- Use the account that runs Claude Code. The tool reads that account's `~/.claude`.
- `systemctl --user show-environment` should succeed. That means systemd user services
  are available, so the report refreshes in the background. If they aren't (for
  example WSL without systemd, or a container), the tool still works, but the person
  adds a cron line instead (part 4).

## 2. Reach the repository

The repository is public: HTTPS needs no sign-in, SSH key or token.

```sh
git ls-remote https://github.com/NickUrquhart/claude-api-cost.git HEAD
```

If that prints a commit, go on. Otherwise report the error (usually no network, or a
proxy) and stop: don't ask the person for credentials.

## 3. Install

```sh
repo=https://github.com/NickUrquhart/claude-api-cost.git
tag=$(git ls-remote --tags --refs --sort=-v:refname "$repo" 'v*' | head -1 | sed 's|.*refs/tags/||')
d=$(mktemp -d) && git clone --quiet --depth 1 --branch "$tag" "$repo" "$d" && python3 -I "$d/packaging/linux/install.py"
rm -rf "$d"
export PATH="$HOME/.local/bin:$PATH"   # for this terminal, if the installer says it isn't on the PATH
```

That installs the latest release: the program goes in `~/.local/lib/claude-api-cost`
and the command in `~/.local/bin/claude-api-cost`. If the installer says `~/.local/bin`
isn't on PATH, use the full path for now and tell the person.

If it is already installed, run `claude-api-cost update` instead. It keeps the person's
data.

## 4. Set up and start

```sh
claude-api-cost init
```

Set what the person told you in `~/.local/share/claude-api-cost/config.json`, keeping
the other keys:
- `"default_account"`
- `"subscription": {"plan": "<plan>", "usd_per_month": <price>}`
- `"cycle_start_day"`
- `"updates"`: `auto` installs new code unattended; use it only if the person chose it
  knowingly (see INSTALL-WITH-AI.md).

Running `init` again never overwrites this file, so the person can edit it later.

```sh
claude-api-cost start
```

- If `start` says Claude Code already has a different status line, it kept it. Tell the
  person the limits won't show until this tool's is used, and use
  `claude-api-cost start --replace-statusline` only if they agree.
- If it says systemd user services aren't available, show the person the cron line it
  printed. Add it with `crontab -e` only if they agree.

The background job runs while the person is logged in. `loginctl enable-linger` keeps it
running when they aren't; it's optional, so ask first.

## 5. Check

- `systemctl --user is-active claude-api-cost-refresh.timer` says `active`.
- A refresh runs, and nothing failed. Run `claude-api-cost refresh --force --verbose`: it
  prints `Report updated: ...`. Then `report.html` and `status/summary.json` exist in
  `~/.local/share/claude-api-cost` (`generated_at` in the latter is the time of that
  refresh, in Unix seconds), and there is no `last_error.txt`. The timer runs every
  minute, but the report is only rewritten when something has changed or after 10
  minutes, so don't expect the files to change every minute.
- The status line is this tool's. After `start`, read only `statusLine.command` from
  `~/.claude/settings.json` (never print the whole file). It should be
  `claude-api-cost statusline` or a full path ending in that. If `start` said it kept
  another status line, tell the person: the limits won't show in Claude Code until
  `--replace-statusline` is used.
- `claude-api-cost update --check` answers.
- `claude-api-cost report` prints this cycle's figures. `claude-api-cost open` opens the
  report in a browser, if there is one.

There is no tray icon on Linux: the limits show in Claude Code's status line. Then tell
the person what INSTALL-WITH-AI.md asks you to.
