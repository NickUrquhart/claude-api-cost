# Claude API Cost

Shows what your Claude usage would cost at **Anthropic's API list prices**, each
**billing cycle**, next to what you actually pay for Pro, Max or Team. It also estimates
what the same usage would cost on a **Claude Enterprise** plan (seat price plus usage at
API rates).

What you get:

- **A live report**, in the app's own window on macOS and Windows, and in your browser on Linux: this
  cycle's cost and projection, the comparison
  with your plan, a daily chart, and tables per model and per project.
- **Your usage limits at a glance:** the 5-hour and weekly limits in the macOS menu bar
  or the Windows tray, coloured green, yellow, orange or red as you use them up. On Linux
  the status line shows them.
- **Claude Code's status line**, showing the model, how much context is used, both limits
  and this cycle's cost.

It reads the transcripts Claude Code saves on your computer. It never needs a password or
cookie, and it keeps token counts only, never your conversations. Only the optional
Claude.ai chat estimate needs an API key (your own), and it sends the chat text to
Anthropic to be counted (see [Claude.ai chat](#claudeai-chat-an-estimate)).

This is an independent tool. It is not made, endorsed or supported by Anthropic.

## Install

New here? You need no GitHub account, sign-in or SSH key: everything comes from this
public repository over HTTPS. Pick your system below, run the commands, then
`claude-api-cost init` and `claude-api-cost start`. Claude Code must already have been used
on that computer, because the tool reads the transcripts it saves. To remove everything
again, run `claude-api-cost uninstall`.

| System | You need | Then |
| --- | --- | --- |
| macOS 13 or later | [Homebrew](https://brew.sh) and the Xcode Command Line Tools | [Homebrew install](#macos-13-or-later-homebrew) |
| Windows 10 or 11 | [Scoop](https://scoop.sh) | [Scoop install](#windows-10-or-11-scoop) |
| Linux | Python 3.10 or later and git | [Linux install](#linux-python-310-or-later-git) |

### Ask your AI assistant (easiest)

Paste this into Claude Code, Codex, Cursor, GitHub Copilot or a similar tool on the
computer you want it on:

> Install claude-api-cost on this computer by following INSTALL-WITH-AI.md in the GitHub
> repository NickUrquhart/claude-api-cost (https://github.com/NickUrquhart/claude-api-cost).

[INSTALL-WITH-AI.md](INSTALL-WITH-AI.md) tells the assistant how to:
- check that the computer can reach the repository;
- install it the same way as below;
- ask you for your plan, its price and the day your billing cycle starts;
- start it and check that it works.

It never uses administrator rights and never shows secrets.

### macOS 13 or later (Homebrew)

You need [Homebrew](https://brew.sh) and the Xcode Command Line Tools
(`xcode-select --install`), because Homebrew builds the menu bar app from source.

```bash
brew tap nickurquhart/claude-api-cost https://github.com/NickUrquhart/claude-api-cost.git
brew trust --formula nickurquhart/claude-api-cost/claude-api-cost
brew install claude-api-cost
claude-api-cost init     # shows the plan it detected; then set your price (see Configure)
claude-api-cost start    # live report, menu bar item, Claude Code status line
claude-api-cost open     # open the report
```

Homebrew fetches the repository over HTTPS; nothing is signed in and no token is stored.
Homebrew only installs third-party formulae you have trusted, hence the `brew trust` line.

If you added the tap earlier with the SSH address, it keeps working. To switch it to HTTPS
(Homebrew records trust by the tap's address, so trust the formula again afterwards):

```bash
brew untrust --formula nickurquhart/claude-api-cost/claude-api-cost
git -C "$(brew --repository nickurquhart/claude-api-cost)" remote set-url origin https://github.com/NickUrquhart/claude-api-cost.git
brew trust --formula nickurquhart/claude-api-cost/claude-api-cost
```

### Windows 10 or 11 (Scoop)

[Scoop](https://scoop.sh) installs programs for you only, with no administrator rights,
and keeps them in one folder.

```powershell
scoop bucket add claude-api-cost https://github.com/NickUrquhart/claude-api-cost
scoop install claude-api-cost
claude-api-cost init
claude-api-cost start    # live report, tray icon, Claude Code status line
claude-api-cost open
```

Scoop checks the download against the SHA-256 in the bucket's manifest before it installs
anything. (An install made earlier from a downloaded manifest file keeps updating: nothing needs to
be redone.)

Scoop's installer needs PowerShell to allow local scripts. If `Get-ExecutionPolicy` says
`Restricted`, run `Set-ExecutionPolicy RemoteSigned -Scope CurrentUser` first (your account
only, no administrator rights).

Scoop installs its own Python alongside. Windows 11 puts new tray icons behind the **^**
arrow. To keep this one in view, turn it on under Settings › Personalisation › Taskbar ›
Other system tray icons, where it is listed as `claude-api-cost-tray.exe`.

### Linux (Python 3.10 or later, git)

The installer puts everything in your home folder: no `sudo`, no `pip`, no other
packages. It installs the latest release:

```bash
repo=https://github.com/NickUrquhart/claude-api-cost.git
tag=$(git ls-remote --tags --refs --sort=-v:refname "$repo" 'v*' | head -1 | sed 's|.*refs/tags/||')
d=$(mktemp -d) && git clone --quiet --depth 1 --branch "$tag" "$repo" "$d" && python3 -I "$d/packaging/linux/install.py"
rm -rf "$d"
export PATH="$HOME/.local/bin:$PATH"   # for this terminal, if the installer says it isn't on your PATH
claude-api-cost init
claude-api-cost start    # live report, Claude Code status line, background job (systemd user timer)
claude-api-cost open     # or `claude-api-cost report` in the terminal
```

There is no tray icon on Linux, because desktops don't share one standard for it.
Claude Code's status line shows your limits instead. The background job runs while
you're logged in; `loginctl enable-linger` keeps it running when you aren't. Without
systemd user services (for example WSL without systemd, or a container), `start` sets
the status line and tells you the cron line to add. `stop` and `uninstall` tell you how to
remove that line; they never edit your crontab.

If `open` shows an error page or a permission error, your browser is probably a snap (the
default Firefox on Ubuntu), which can't read hidden folders such as `~/.local`. Use
`claude-api-cost report`, or a browser that isn't a snap.

### Anything else, or from a checkout

```bash
python -m pip install .            # or: pipx install .
claude-api-cost init
claude-api-cost refresh && claude-api-cost open
```

That gives you the report and the commands, but no background job. Run
`claude-api-cost refresh` every minute from cron to keep the report current.

## Using it

| Command | What it does |
|---|---|
| `claude-api-cost start` | Starts the background job (refreshes the report every minute), the menu bar item or tray icon (also at login; not on Linux), and Claude Code's status line |
| `claude-api-cost stop` | Turns all of that off again |
| `claude-api-cost open` | Opens the live report |
| `claude-api-cost doctor` | Checks that everything is set up and working; changes nothing |
| `claude-api-cost update` | Installs a newer version (see [Updates](#updates)) |
| `claude-api-cost uninstall` | Removes everything (see [Removing it](#removing-it)) |
| `claude-api-cost check-sandbox` | Windows: proves the tray's sandbox works on this PC |

**The menu bar item and tray icon.** On macOS, the menu bar shows the 5-hour and weekly
limits, each with a coloured dot: green below 50%, yellow from 50%, orange from 75% and
red from 90%. Until there are limit figures, it shows this cycle's cost instead. On
Windows, the tray icon shows the 5-hour figure on its colour, with a bar underneath for
the weekly limit. Hover to see both.

The menu on either system shows:
- the exact percentages and when each limit resets;
- when the figures were last updated;
- this cycle's cost at API prices, and how it compares with your plan (for example
  "2.1× your Claude Pro so far": the cost so far divided by the plan's price);
- *Open Report*;
- warnings when the report has stopped updating or a new version is out.

**Where the limit figures come from.** Claude Code passes them to its status line
command after each reply, so `start` sets Claude Code's status line to
`claude-api-cost statusline`. If you already have a different status line, `start` keeps
it, sets up everything else and says so; the menu bar item and tray then have no limit
figures. To use this tool's instead, run `claude-api-cost start --replace-statusline`. Your
own line is saved in the data folder (`replaced-statusline.json`), and `stop` or `uninstall`
puts it back unless you have changed the setting since. No login cookie, token or network
request is involved. That also means:
- the figures update after Claude Code replies in a terminal or IDE. Usage on
  claude.ai counts towards the same limits, but only shows up after your next Claude
  Code reply;
- a limit that has reset drops off until Claude Code reports it again.

**The report** covers the last `keep_cycles` billing cycles (default 2). On macOS and
Windows the menu bar app or tray shows it in a window of its own (up to 12 cycles), drawn from
`status/report.json`. Point at a day in the chart to see its figures; *Daily
figures* lists them all (on Windows, the space bar opens it too). A screen reader can't
read the Windows window; `claude-api-cost report` prints the same figures in a terminal. Without the app (Linux, `start --no-menubar`, or a
data folder of your own choosing) it is a page, `report.html`, which opens in your browser and reloads itself every minute.
There is only ever one of the two files. The background job rewrites it when a Claude Code transcript or a setting changes, and at
least every 10 minutes. Nothing accumulates: the only other file it leaves is
`last_error.txt`, which holds the most recent failure and is deleted after the next
successful run.

**The status line** looks like this (the model and context come from Claude Code; each
limit shows once Claude Code has reported it):

```
Opus 5.5 · ctx 12% · 5h 34% (resets 14:20) · 7d 18% (resets Fri 09:00) · $41 this cycle at API prices (2.1× Claude Pro)
```

The last part is this cycle's cost so far at API prices, and that cost divided by your plan's
price. It needs `subscription.usd_per_month` to be set; without it, only the cost shows.
Colours follow the same bands as the menu bar item.

**Is it working?** Run `claude-api-cost doctor`. It checks the settings, transcripts,
background job, last refresh, report, prices, status line and limits, and says what to do
about anything that is wrong. It only looks, and ends with exit code 1 if something needs
attention. To check by hand, start with `claude-api-cost report`: it should show this cycle's
usage. Then check:
- **The job** is loaded:
  - macOS: `launchctl print gui/$UID/local.claude-api-cost.refresh`;
  - Windows: `schtasks /Query /TN "claude-api-cost refresh"`;
  - Linux: `systemctl --user is-active claude-api-cost-refresh.timer` says `active`.
- **The menu bar item or tray icon** is showing (macOS and Windows). On Windows 11 it may
  be behind the **^** arrow. On Linux there is none: use the status line.
- **The report** (`claude-api-cost open`) says when it was updated near the top. The job
  rewrites it when a transcript changes, and at least every 10 minutes.
- **`last_error.txt`** in the data folder should not exist. If it does, it holds the most
  recent failure. `claude-api-cost refresh --force --verbose` runs one refresh by hand and
  shows the error.
- **The status line** is set: `statusLine` in Claude Code's `settings.json` should end in
  `claude-api-cost statusline` (or `... run.py statusline` on Windows). If `start` said it
  kept your own status line, the limits are not shown; see above.
- **The limits** appear after your next Claude Code reply, not straight away.
- **Linux, after a Python upgrade:** `start` warns if the Python the program was installed
  with is gone. Re-run the installer to fix it properly.

Add `--data-dir DIR` **before** the command (`claude-api-cost --data-dir DIR report`), because
it is an option of the program, not of each command.

**Other commands:**

```bash
claude-api-cost run                 # check prices, scan Claude Code, print the report
claude-api-cost scan                # read Claude Code's transcripts into the database, nothing else
claude-api-cost report --cycles 6   # the last 6 billing cycles
claude-api-cost report --by project # one line per project folder instead of per model
claude-api-cost report --account work --csv work.csv
claude-api-cost prices              # the prices currently in effect
claude-api-cost import-chat ~/Downloads/data-export.zip --account personal   # see Claude.ai chat below
claude-api-cost merge-db other-computer/usage.sqlite                         # combine two computers
```

```
=== Billing cycle 2026-11-01 to 2026-11-30 ===
Source      Account   Model             Requests         Input   Cache write      Cache read       Output  Cost (API list price)
Code        default   claude-opus-5-5         29            59       162,477       4,963,688       41,979  $3.13

Claude Code (exact tokens):        $3.13
Total at API list prices:          $3.13
Projected full cycle (linear, 26.0 of 30 days so far): $3.61
Your Claude Pro: $20.00 per cycle. The same usage at API list prices: $3.61 projected, 0.2× what you pay (Claude Code only; chat not imported)
Enterprise, per person: $20.00 seat + $3.61 usage = $23.61 projected
Enterprise, whole organisation: 20 seats × $20.00 = $400.00 + usage $3.61 (×1) = $403.61
```

**How long your history lasts.** By default Claude Code deletes its own transcripts after 30
days (its `cleanupPeriodDays` setting). This tool's database is the longer record: the
background job reads new usage every minute and keeps token counts for the last
`keep_cycles` billing cycles, whatever happens to the transcripts. Usage from before the
tool was set up, and older than 30 days, can't be recovered. Without the background job
(a plain `pip install`), run `claude-api-cost refresh` at least every few days, or raise
`cleanupPeriodDays` in Claude Code's `settings.json`.

**Several computers.** Each computer has only its own Claude Code transcripts. Install
it on each, with `default_account` set to `work` or `personal`. For one combined report,
copy one computer's `usage.sqlite` to the other and run `claude-api-cost merge-db` on
it. Records are de-duplicated, so merging again is safe.

## Updates

Once a day the background job asks this tool's own repository whether there is a newer
release. It needs no sign-in, and stores or reads no token or key:
- **macOS:** the Homebrew tap's own git remote (HTTPS; a tap added earlier over SSH keeps
  using SSH, with Homebrew's SSH settings, `HOMEBREW_SSH_CONFIG_PATH`, if you set them).
- **Windows:** the Scoop manifest committed to this repository's `main` branch
  (`bucket/claude-api-cost.json`), read through GitHub's public API over HTTPS. The GitHub
  CLI is not needed. A release is offered once that file names it.
- **Linux:** the git address it was installed from (HTTPS, or SSH for an older install).
- **Anything else:** GitHub's public API.

When there is a newer release, the menu and the report say *Update available: X. Run:
claude-api-cost update*. `claude-api-cost update --check` asks straight away.

`claude-api-cost update` installs it, and touches this tool only:
- **macOS:** pulls this tap only and upgrades this formula only. No other formula is
  upgraded or cleaned up, and Homebrew's own auto-update is off. Then it removes the
  previous version.
- **Linux:** clones that release into a temporary folder and runs its own installer,
  which swaps the new program in. Then it deletes the temporary folder. If the update is
  stopped half way, the old program is put back.
- **Windows:** downloads this release's zip only (over HTTPS, from GitHub's public release
  address, with no sign-in), checks it against the hash in `bucket/claude-api-cost.json` on
  `main`, runs `scoop update claude-api-cost`, then
  removes the previous version and its cached download. Like every
  `scoop update <app>`, Scoop also refreshes its own bucket lists if they are more than 3
  hours old. It installs nothing else. `claude-api-cost update --from FOLDER` (Windows
  only) installs release files you have already downloaded to `FOLDER`.

The background job restarts the menu bar item or tray icon on the new version by itself.

**What you trust when you update.** An update runs new code on your computer, so the
trust is worth stating. Updates trust whoever can push to this repository's `main` branch
and publish its releases, and nothing else:
- only a release tag whose commit is on `main` is installed;
- on Windows, the zip's SHA-256 comes from `bucket/claude-api-cost.json` on `main`, not from
  the release, so changing a release's files without pushing to `main` changes nothing: the
  zip must match the hash on `main`. The Scoop manifest is rebuilt on your computer from the
  program's own template, with only that version and hash;
- tags and releases are not signature-checked yet.

With `"updates": "auto"` in `config.json`, the background job installs new releases
**unattended**, trying at most once a day per version, so that trust applies without you
looking at each release. If that fails, the menu says so. Leave `"updates"` at `"notify"`
(the default) if you would rather run `claude-api-cost update` yourself.

An update source given as a git address with a user name or token in it (such as
`https://user:token@…`) is refused; use the plain `https://github.com/…` address, which
needs no sign-in, or SSH. An older install
that has one has it removed automatically, and the tool tells you to revoke that token.

## Removing it

```bash
claude-api-cost uninstall
```

It lists everything it put on your computer, asks once, then removes it all:
- the background job;
- the menu bar item or tray icon and its sign-in entry;
- its sandbox;
- the status line setting (only if it is this tool's);
- the data folder;
- the program;
- the package manager's cached download;
- on macOS, the Homebrew trust entry and tap. On Windows, the bucket if it holds nothing
  else. On Linux, the command in `~/.local/bin`.

`--keep-data` keeps your settings, usage history and report. Claude Code's own files are
only ever read, and are left alone.

**If the program is removed some other way** (`brew uninstall`,
`scoop uninstall claude-api-cost`, or deleting its folder), it still cleans up after
itself:
- `scoop uninstall` runs the same clean-up straight away.
- Homebrew can't run anything when it uninstalls a formula, and a deleted folder can't
  either. Instead, the background job checks each time it runs that the program is still
  there. Once it has been gone for 10
  minutes, the job removes everything above, then itself. The wait means a normal
  upgrade, which removes the program for a moment, never sets it off.
- Only Homebrew's cache, trust entry and tap stay behind. Remove those with
  `brew untrust --formula nickurquhart/claude-api-cost/claude-api-cost` and
  `brew untap nickurquhart/claude-api-cost`.

The data folder is only ever deleted if it holds nothing but the tool's own files.
`claude-api-cost delete-data` deletes just that folder, to start afresh. It stops the
background job and the status line setting first (the question says so). To set up again,
run `claude-api-cost init`, then `claude-api-cost start`.

On Windows, run `claude-api-cost stop` or `uninstall` before removing Scoop's Python. If
Python goes first, the job, startup entry, tray, sandbox profile and data are still
cleaned up, but the `statusLine` entry in Claude Code's `settings.json` may remain: remove
it by hand.

## Configure

Settings are in `config.json` in the data folder. `claude-api-cost init` creates it with
these values. Where Claude Code's login is found, `plan` is filled in (for example
`"Claude Pro"`); otherwise it is `null`:

```json
{
  "keep_cycles": 2,
  "refresh_seconds": 60,
  "cycle_start_day": 1,
  "timezone": "local",
  "claude_code_sources": [],
  "default_account": "default",
  "chat_default_model": "claude-sonnet-5-5",
  "enterprise": {
    "seats": 20,
    "usage_multiplier": 1.0
  },
  "subscription": {
    "plan": null,
    "usd_per_month": null
  },
  "updates": "notify"
}
```

**Changing it later.** Edit `config.json` in a text editor and save; the next refresh
(within a minute) uses it. This is how you change your plan, its price or the day your
cycle starts. Running `init` again never overwrites an existing file. To start from the
defaults, delete `config.json` and run `init`. A wrong value is reported with the file, the key and what
was expected, and unknown keys are kept.

- `subscription`: what you pay, so the report can compare it with your usage at API
  prices. `init` fills in `plan` from the account Claude Code is logged in with. Set
  `usd_per_month` yourself (and `plan`, if it wasn't found), for example `20` for Pro
  billed monthly or `17` billed annually. Leave it `null` to hide the comparison.
- `cycle_start_day`: the day of the month your billing cycle starts. In shorter months it
  falls back to the last day of the month.
- `default_account`: a label for this computer's usage, such as `work` or `personal`
  (`default` until you change it).
- `updates`:
  - `"notify"` (the default): the menu and report say when a new release is out;
  - `"auto"`: the background job installs new releases itself, unattended (see
    [Updates](#updates) for what that trusts);
  - `"off"`: never checks.
- `keep_cycles`: how many billing cycles to keep and show, the current one included.
  Older usage is deleted.
- `timezone`: `"local"` or an IANA name such as `"Europe/London"`. It decides which cycle
  a request near midnight belongs to.
- `claude_code_sources`: leave it empty to find Claude Code's folder automatically, or
  list folders with labels, for example
  `[{"path": "~/.claude/projects", "account": "work"}]`.
- `chat_default_model`: the model assumed for chats when the export doesn't name one.
- `enterprise`:
  - `seats`: the number of seats to estimate with (the 20-seat minimum applies);
  - `usage_multiplier`: scales your usage, so `25` means "25 people using Claude like
    me".
- `refresh_seconds`: how often a report open in a browser reloads itself, in seconds (1 or more). The
  background job itself runs every minute whatever this says.

## Where things live

| | macOS | Windows | Linux |
|---|---|---|---|
| Program | `$(brew --prefix)/opt/claude-api-cost` | `~\scoop\apps\claude-api-cost` | `~/.local/lib/claude-api-cost`, command in `~/.local/bin` |
| Settings, usage data, report | `~/Library/Application Support/claude-api-cost` | `%LOCALAPPDATA%\claude-api-cost` (also holds the tray and background job programs) | `~/.local/share/claude-api-cost` |
| Background job | `~/Library/LaunchAgents/local.claude-api-cost.refresh.plist` | Task Scheduler: `claude-api-cost refresh` (every minute, no window) | `~/.config/systemd/user/claude-api-cost-refresh.{service,timer}` |
| Menu bar item / tray icon at login | `~/Library/LaunchAgents/local.claude-api-cost.menubar.plist` | Settings › Apps › Startup: `claude-api-cost` | none |
| Sandbox | `~/Library/Containers/local.claude-api-cost.menubar` | `%LOCALAPPDATA%\Packages\claude-api-cost.tray` | none (no tray program) |
| Status line | `statusLine` in Claude Code's `settings.json` | the same | the same |

Inside the data folder, `status/` holds `limits.json`, `summary.json` and, where the
app shows the report, `report.json`: the only files the menu bar app and tray can read. While the database is open you may also see
`usage.sqlite-wal` and `usage.sqlite-shm` beside it.

To use another data folder, set `CLAUDE_API_COST_HOME` or pass `--data-dir` before the
command. A folder that other users can write to is refused. The background job uses the folder
that `start` was run with. On macOS, any folder but the default gets the job but no menu bar
app, because its sandbox can read only the default one. On Windows, a folder not named
`claude-api-cost` gets the job but no tray icon. `start` says so in both cases.

If you keep Claude Code's own folder somewhere else with `CLAUDE_CONFIG_DIR`, set it before
running `claude-api-cost start`, which passes it on to the background job. Run `start` again if
you change it.

## Privacy and security

- **Nothing secret is stored.** The tool never needs or keeps passwords or session
  cookies. The optional chat import reads your own `ANTHROPIC_API_KEY` from the
  environment while it runs, and never stores or logs it.
- **Only token counts are kept.** The database (`usage.sqlite`) never holds conversation
  text, and keeps only the last `keep_cycles` billing cycles. Of everything Claude Code
  passes to the status line, only the two limit percentages and their reset times are
  saved.
- **Only you can read its files.** The data folder is `0700` and every file in it `0600`.
  On Windows it is in your own `AppData\Local`, which only you and administrators can
  open. The default folder is always made owner-only; a custom `--data-dir` that other
  users can write to is refused.
- **What leaves your computer:**
  - once a day, a download of Anthropic's two public pricing pages over HTTPS, with no
    identifying details;
  - once a day, a question to GitHub about this tool's newest version
    (`"updates": "off"` stops it);
  - the chat import (only if you use it, and only after it shows what will be sent and you
    agree) sends your exported chats' text, with the text of attachments, to Anthropic's
    token-counting endpoint using your own API key. Counting is free, but Anthropic
    receives the text.

  Nothing else is sent.
- **The report is inert.** The app's window is drawn natively on macOS and Windows, with no web view.
  The HTML page runs no JavaScript and loads nothing from the network: a
  Content-Security-Policy blocks both. Every name taken from your data is shown as plain text.
- **The menu bar item can't go online.** It runs in Apple's App Sandbox without the
  network entitlement, with read-only access to the `status` folder inside the data folder
  and nothing else. It displays the three files there: your limits, this cycle's summary, and the
  report, which holds daily costs, models and project folder names, never conversations. Your
  usage history and settings are out of its reach. Check with
  `codesign -d --entitlements - "$(brew --prefix)/opt/claude-api-cost/libexec/Claude API Cost.app"`.
- **The Windows tray reads your data in a sandbox.** Windows won't let a sandboxed
  program show a tray icon, so the tray is two processes:
  - The part that reads the three files in `status` (your limits, this cycle's summary and the
    report) runs in an AppContainer with no
    capabilities, inside a job that stops it starting programs. It can read only the
    `status` folder inside the data folder. It can't go online, read anything else, or
    change that folder.
  - It sends only the text to display to a small helper outside the sandbox. The helper
    checks every line, then shows the icon, menu and report window. It reads no data files and has no network
    code.

  `claude-api-cost check-sandbox` tries each of those forbidden actions from inside the
  sandbox on your PC, and reports that Windows refused them. That includes reading the
  rest of the data folder.
- **The program runs isolated.** It runs Python in isolated mode (`-I`: no `PYTHONPATH`,
  user site-packages or current folder), from files compiled at install time. The
  background jobs are per-user and store no password: a launchd agent on macOS, a
  scheduled task on Windows and a systemd user timer on Linux. On Windows and Linux the
  job runs only while you are signed in. Updates never run `git` or `scoop` from the current folder.

## How the cost is worked out

| Source | How | Accuracy |
|---|---|---|
| **Claude Code** (CLI, VS Code and JetBrains extensions, Claude Code in the desktop app) | Reads Claude Code's local transcripts (`~/.claude/projects/**/*.jsonl`). Every API response records its model and exact usage, which is listed below. Advisor-tool sub-calls (`usage.iterations`), which the top-level usage leaves out, are counted at the advisor model's price. | **Exact** token counts, as reported by the API. |
| **Claude.ai chat** (web, desktop and mobile apps) | Imports your account's data export and counts the text with Anthropic's free token-counting endpoint. | **An estimate.** Anthropic doesn't show chat token counts anywhere. |
| Direct API usage | Not included. | – |

The usage recorded for each Claude Code response is:
- input;
- cache writes (5-minute and 1-hour) and cache reads;
- output, thinking included;
- web searches;
- fast mode and US-only inference.

Costs are **API list prices**: what the usage *would* cost on the API or on Enterprise.
They are **not** what you pay on Pro, Max or Team, which are flat prices.

### Prices

- Token prices come from <https://platform.claude.com/docs/en/about-claude/pricing.md>.
  That covers every model, cache writes and reads, fast mode, the Haiku 5.5 long-prompt
  tier, the 1.1× US-only inference multiplier (which applies to Claude 4.6 and later only),
  and web search at $10 per 1,000 searches.
- The Enterprise seat price and minimum come from <https://claude.com/pricing>. On 27 Nov
  2026 that read: *"Seat price + usage at API rates – US$20/seat/month, billed annually,
  20 seat minimum"*.

There is no official pricing API, so the background job downloads and reads these pages
once a day (or run `claude-api-cost update-prices`). Prices are kept in
`price_history.json`, and **every price has an `effective_from` date**:
- When a price changes, the new price is **added** with the time the change was detected,
  and the old one stays. Every request is costed at the price in effect at its time, and
  the report lists any changes during each cycle.
- If Anthropic announces a different date for a change, edit that entry's
  `effective_from`. Costs are always recalculated from the stored tokens.
- If a page can't be fetched, or its layout no longer matches what the tool expects,
  **nothing is changed** and the report warns you. Prices are never guessed.
- A model id the pricing page doesn't list yet is costed at the price of the nearest known
  model of the same family, and counted as **estimated**: the report, the dashboard and
  `summary.json` say how many requests and how much cost that covers. A model from an
  unknown family shows as `unpriced`: its tokens are listed but not costed.
- The projection for a cycle is not shown until 10% of the cycle has passed, because it is
  too uncertain before that.

### Claude.ai chat (an estimate)

1. Export your data: claude.ai → **Settings → Privacy → Export data**. A link arrives by
   email and expires after 24 hours.
   - **Pro:** available to you.
   - **Team:** only if an Owner has turned on *"Allow members to export their own data"*.
   - Exports can't be started from the iOS or Android apps, but they include chats you
     had there.
2. Make your own Anthropic API key at <https://platform.claude.com> and set it as
   `ANTHROPIC_API_KEY` in your environment. It is read only while the command runs, and
   never stored or logged. Token counting is free, though rate-limited. Counts are cached,
   so re-importing a newer export only counts new messages.
3. Run `claude-api-cost import-chat data-export.zip --account personal`. It works on every
   install method, with nothing extra to install.

**This sends your chat text to Anthropic.** To count tokens, the command uploads the text
of your messages and of extracted attachments to Anthropic's token-counting endpoint,
using your key. Counting is free, but Anthropic receives the text. The command shows how
much it will send and asks first; `--yes` skips the question, and without a terminal it
refuses unless you pass `--yes`. Only token counts are kept here: no message text, no
conversation titles and no hashes. The report lists the chats as "(Claude.ai chats)",
and the only identifier kept is the conversation id. Rate-limit and server errors are
retried automatically, and errors never print your key or any text.

If you used an older version, its stored chat titles and text hashes are deleted
automatically the first time the database is opened.

Import a fresh export each cycle. Records are keyed by message id, so overlapping exports
are never counted twice.

For every reply, the estimate counts:
- **output:** the reply's text, plus any exported thinking;
- **new input:** what you sent since the previous reply;
- **context:** all earlier messages in that branch of the conversation. Edits and
  regenerations are followed when the export records them.

It gives a range:
- **low:** the context is read from the cache, at the cache-read price;
- **high:** there is no caching, so the context is charged at the full input price.

**What it can't count**, because the export doesn't contain it:
- claude.ai's own system prompt and tool definitions;
- web search, research and tool traffic;
- reasoning that wasn't exported;
- images and PDFs without extracted text (the import says how many);
- retries.

Your real chat usage is therefore likely to be **higher** than the estimate. The
export's format isn't officially documented. If it changes, the import reports what it
skipped rather than guessing.

### Enterprise

The report gives two figures for each cycle:
- **Per person:** one seat plus your usage at API prices. Compare this with your Pro, Max
  or Team price.
- **The whole organisation:** `max(seats, minimum seats) × seat price + usage at API
  prices × usage_multiplier`.

Enterprise seats are billed **annually**; the report shows the monthly equivalent.

Claude Code usage is exact; chat is estimated as above. The figures assume Enterprise
usage is billed at exactly the published API prices, with the same cache, fast-mode and
long-prompt rules. That is what "usage at API rates" says, but negotiated contracts can
differ. For a firm quote, contact Anthropic's sales team.

## Development

See [CONTRIBUTING.md](CONTRIBUTING.md) for how to set up and test changes, and
[RELEASING.md](RELEASING.md) for how a release is made. To report a security problem, see
[SECURITY.md](SECURITY.md).

## Licence

MIT; see [LICENSE](LICENSE).

This is an independent tool, not an Anthropic product. "Claude" and "Anthropic" are
Anthropic's trademarks, used here only to say what the tool works with.
