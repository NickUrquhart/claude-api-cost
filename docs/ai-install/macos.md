# Install claude-api-cost on a Mac (for an AI assistant)

Read [INSTALL-WITH-AI.md](../../INSTALL-WITH-AI.md) first: its rules apply throughout.
Do the parts in order.

## 1. Before you start

- `sw_vers -productVersion` must be 13 or later.
- **Homebrew:** `brew --version`. If it is missing, stop and ask the person to install it
  from <https://brew.sh>, because that needs their administrator password.
- **Xcode Command Line Tools** (Homebrew builds the menu bar app with them):
  `xcode-select -p`. If they are missing, ask the person to run `xcode-select --install`.

## 2. Access to the repository

Homebrew fetches the repository over SSH. Check:

```sh
git ls-remote git@github.com:NickUrquhart/claude-api-cost.git HEAD
```

If that prints a commit, go to the `brew tap` line at the end of this part. Otherwise
the person needs read access to the (private) repository. Two ways:

- **Their own GitHub account already has access:** they add an SSH key to it
  (<https://docs.github.com/authentication/connecting-to-github-with-ssh>), then check
  again.
- **A read-only deploy key** opens this one repository only. This suits a work computer,
  because it stays apart from any other GitHub key there:
  1. Ask the person to run these two commands in a **separate Terminal window**. Both ask
     for a passphrase: they choose one, and the second command stores it in their
     Keychain.
     ```sh
     ssh-keygen -t ed25519 -f ~/.ssh/claude-api-cost-deploy -C "claude-api-cost read-only"
     ssh-add --apple-use-keychain ~/.ssh/claude-api-cost-deploy
     ```
  2. Show them `~/.ssh/claude-api-cost-deploy.pub`; it is a public key, so it is safe to
     show. The repository's owner adds it at
     <https://github.com/NickUrquhart/claude-api-cost/settings/keys/new> with **"Allow
     write access" left off**.
  3. Give Homebrew, and only Homebrew, its own SSH settings. Homebrew ignores
     `~/.gitconfig` for downloads but follows `HOMEBREW_SSH_CONFIG_PATH`. Write
     `~/.ssh/homebrew-ssh-config`, mode 600:
     ```
     IgnoreUnknown UseKeychain
     Host github.com
       User git
       IdentityFile ~/.ssh/claude-api-cost-deploy
       IdentitiesOnly yes
       UseKeychain yes
       AddKeysToAgent yes
     ```
     Add this line to `~/.homebrew/brew.env` (or to `$XDG_CONFIG_HOME/homebrew/brew.env`
     if `XDG_CONFIG_HOME` is set). Write the full path out, because Homebrew doesn't
     expand it:
     ```
     HOMEBREW_SSH_CONFIG_PATH=/Users/<name>/.ssh/homebrew-ssh-config
     ```
     If they already have SSH-based Homebrew taps on github.com, add those keys to the
     same `Host` block rather than breaking them.
  4. Check that `ssh -F ~/.ssh/homebrew-ssh-config -T git@github.com` greets
     `NickUrquhart/claude-api-cost`. It exits 1, which is normal.

Then add the tap. This also puts these instructions on the Mac, at
`$(brew --repository nickurquhart/claude-api-cost)/docs/ai-install/macos.md`.

```sh
brew tap nickurquhart/claude-api-cost git@github.com:NickUrquhart/claude-api-cost.git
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
  prints `Report updated: ...`. Then `report.html` and `status/summary.json` exist in
  the data folder (`generated_at` in the latter is the time of that refresh, in Unix
  seconds), and there is no `last_error.txt`. The background job runs every minute, but
  only rewrites the report when something has changed or after 10 minutes, so don't
  expect the files to change every minute.
- The status line is this tool's. After `start`, read only `statusLine.command` from
  `~/.claude/settings.json` (never print the whole file). It should be
  `claude-api-cost statusline` or a full path ending in that. If `start` said it kept
  another status line, tell the person: the menu bar item has no limit figures until
  `--replace-statusline` is used.
- `claude-api-cost update --check` answers. It needs the repository access from part 2.
- The person sees the menu bar item. `claude-api-cost open` shows the report.

Then tell the person what INSTALL-WITH-AI.md asks you to. If you made a deploy key, also
say that removing it later means deleting it on GitHub, both `~/.ssh` files and the
`brew.env` line.
