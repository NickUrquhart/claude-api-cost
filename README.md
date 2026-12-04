# Claude API Cost

Shows what your Claude usage would cost at **Anthropic's API list prices**, each
**billing cycle**, next to what you actually pay for Pro, Max or Team. It also estimates
what the same usage would cost on a **Claude Enterprise** plan (seat price plus usage at
API rates).

What you get:

- **A live report** in your browser: this cycle's cost and projection, the comparison
  with your plan, a daily chart, and tables per model and per project.
- **Your usage limits at a glance:** the 5-hour and weekly limits in the macOS menu bar
  or the Windows tray, coloured green, yellow, orange or red as you use them up. On Linux
  the status line shows them.
- **Claude Code's status line**, showing the model, how much context is used, both limits
  and this cycle's cost.

It reads the transcripts Claude Code saves on your computer. It never needs a password,
cookie or API key, and it keeps token counts only, never your conversations.

## Install

### Ask your AI assistant (easiest)

Paste this into Claude Code, Codex, Cursor, GitHub Copilot or a similar tool on the
computer you want it on:

> Install claude-api-cost on this computer by following INSTALL-WITH-AI.md in the GitHub
> repository NickUrquhart/claude-api-cost. The repository may be private: read it with
> `gh` if that is signed in, or over SSH with git.

[INSTALL-WITH-AI.md](INSTALL-WITH-AI.md) tells the assistant how to:
- check that the computer can reach the repository;
- install it the same way as below;
- ask you for your plan, its price and the day your billing cycle starts;
- start it and check that it works.

It never uses administrator rights and never shows secrets.

### macOS 13 or later (Homebrew)

```bash
brew tap nickurquhart/claude-api-cost git@github.com:NickUrquhart/claude-api-cost.git
brew trust --formula nickurquhart/claude-api-cost/claude-api-cost
brew install claude-api-cost
claude-api-cost init     # shows the plan it detected; then set your price (see Configure)
claude-api-cost start    # live report, menu bar item, Claude Code status line
claude-api-cost open     # open the report
```

The repository is private, so Homebrew fetches it over SSH with a GitHub key that has
access to it. No token is stored. Homebrew only installs third-party formulae you have
trusted, hence the `brew trust` line. To give a computer read-only access to this
repository alone, see the deploy key steps in
[docs/ai-install/macos.md](docs/ai-install/macos.md).

### Windows 10 or 11 (Scoop)

[Scoop](https://scoop.sh) installs programs for you only, with no administrator rights,
and keeps them in one folder. While the repository is private, downloads go through the
[GitHub CLI](https://cli.github.com) (`scoop install gh`, then `gh auth login`). It keeps
its sign-in in Windows Credential Manager.

```powershell
$d = Join-Path $env:TEMP 'claude-api-cost-release'    # Scoop remembers this folder; keep it the same
New-Item -ItemType Directory -Force $d | Out-Null
gh release download -R NickUrquhart/claude-api-cost -p 'claude-api-cost-*-windows.zip' -p 'claude-api-cost.json' -D $d --clobber
$zip = Get-Item (Join-Path $d 'claude-api-cost-*-windows.zip')
$m = Get-Content (Join-Path $d 'claude-api-cost.json') -Raw | ConvertFrom-Json
$m.url = ([Uri]$zip.FullName).AbsoluteUri    # install from the zip on disk
$m | ConvertTo-Json -Depth 5 | Set-Content -Encoding ascii (Join-Path $d 'claude-api-cost.json')
scoop install (Join-Path $d 'claude-api-cost.json')    # checks the zip against the manifest's hash first
Remove-Item -Recurse -Force $d
claude-api-cost init
claude-api-cost start    # live report, tray icon, Claude Code status line
claude-api-cost open
```

Once the repository is public, `scoop bucket add claude-api-cost https://github.com/NickUrquhart/claude-api-cost`
followed by `scoop install claude-api-cost` will do instead.

Scoop installs its own Python alongside. Windows 11 puts new tray icons behind the **^**
arrow. To keep this one in view, turn it on under Settings › Personalisation › Taskbar ›
Other system tray icons, where it is listed as `claude-api-cost-tray.exe`.

### Linux (Python 3.10 or later, git)

The installer puts everything in your home folder: no `sudo`, no `pip`, no other
packages. It installs the latest release:

```bash
repo=git@github.com:NickUrquhart/claude-api-cost.git
tag=$(git ls-remote --tags --refs --sort=-v:refname "$repo" 'v*' | head -1 | sed 's|.*refs/tags/||')
d=$(mktemp -d) && git clone --quiet --depth 1 --branch "$tag" "$repo" "$d" && python3 -I "$d/packaging/linux/install.py"
rm -rf "$d"
claude-api-cost init
claude-api-cost start    # live report, Claude Code status line, background job (systemd user timer)
claude-api-cost open     # or `claude-api-cost report` in the terminal
```

There is no tray icon on Linux, because desktops don't share one standard for it.
Claude Code's status line shows your limits instead. The background job runs while
you're logged in; `loginctl enable-linger` keeps it running when you aren't. Without
systemd user services (for example WSL without systemd, or a container), `start` sets
the status line and tells you the cron line to add.

### Anything else, or from a checkout

```bash
python -m pip install .            # or pipx install . ; add ".[chat]" for the Claude.ai chat estimate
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
- this cycle's cost at API prices, and how it compares with your plan;
- a link to the report;
- warnings when the report has stopped updating or a new version is out.

**Where the limit figures come from.** Claude Code passes them to its status line
command after each reply, so `start` sets Claude Code's status line to
`claude-api-cost statusline`. It won't replace a status line you already have unless
you add `--replace-statusline`. No login cookie, token or network request is involved.
That also means:
- the figures update after Claude Code replies in a terminal or IDE. Usage on
  claude.ai counts towards the same limits, but only shows up after your next Claude
  Code reply;
- a limit that has reset drops off until Claude Code reports it again.

**The report** is one file, `report.html` in the data folder. It covers the last
`keep_cycles` billing cycles (default 2). An open tab reloads itself every minute. The
background job rewrites the file when a Claude Code transcript changes, and at least
every 10 minutes. Nothing accumulates: the only other file it leaves is
`last_error.txt`, which holds the most recent failure and is deleted after the next
successful run.

**Other commands:**

```bash
claude-api-cost run                 # check prices, scan Claude Code, print the report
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
Your Claude Pro: $20.00 per cycle. The same usage at API list prices: $3.61 projected, 0.2x what you pay (Claude Code only; chat not imported)
Enterprise, per person: $20.00 seat + $3.61 usage = $23.61 projected
Enterprise, whole organisation: 20 seats x $20.00 = $400.00 + usage $3.61 (x1) = $403.61
```

**Several computers.** Each computer has only its own Claude Code transcripts. Install
it on each, with `default_account` set to `work` or `personal`. For one combined report,
copy one computer's `usage.sqlite` to the other and run `claude-api-cost merge-db` on
it. Records are de-duplicated, so merging again is safe.

## Updates

Once a day the background job asks this tool's own repository whether there is a newer
release. It uses access your computer already has, and stores or reads no token or key:
- **macOS:** the Homebrew tap's own git remote, over SSH. If you set Homebrew's SSH
  settings (`HOMEBREW_SSH_CONFIG_PATH`), it uses those.
- **Windows:** the GitHub CLI's sign-in, from Windows Credential Manager.
- **Linux:** the git address it was installed from, over SSH with your key.
- **Any of them, once the repository is public:** GitHub's public API, with no sign-in.

When there is a newer release, the menu and the report say *Update available: X. Run:
claude-api-cost update*. `claude-api-cost update --check` asks straight away.

`claude-api-cost update` installs it, and touches this tool only:
- **macOS:** pulls this tap only and upgrades this formula only. No other formula is
  upgraded or cleaned up, and Homebrew's own auto-update is off. Then it removes the
  previous version.
- **Linux:** clones that release into a temporary folder and runs its own installer,
  which swaps the new program in. Then it deletes the temporary folder.
- **Windows:** downloads this release only, runs `scoop update claude-api-cost`, then
  removes the previous version and its cached download. Like every
  `scoop update <app>`, Scoop also refreshes its own bucket lists if they are more than 3
  hours old. It installs nothing else.

The background job restarts the menu bar item or tray icon on the new version by
itself. With `"updates": "auto"` in `config.json`, the background job installs new
releases itself, trying at most once a day per version. If that fails, the menu says so.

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
`claude-api-cost delete-data` deletes just that folder, to start afresh.

## Configure

Settings are in `config.json` in the data folder (`claude-api-cost init` creates it):

```json
{
  "subscription": { "plan": "Claude Pro", "usd_per_month": 20 },
  "cycle_start_day": 1,
  "default_account": "personal",
  "updates": "notify",
  "keep_cycles": 2,
  "timezone": "local",
  "claude_code_sources": [],
  "chat_default_model": "claude-sonnet-5-5",
  "enterprise": { "seats": 20, "usage_multiplier": 1.0 },
  "refresh_seconds": 60
}
```

- `subscription`: what you pay, so the report can compare it with your usage at API
  prices. `init` fills in `plan` from the account Claude Code is logged in with. Set
  `usd_per_month` yourself, for example `20` for Pro billed monthly or `17` billed
  annually. Leave it `null` to hide the comparison.
- `cycle_start_day`: the day of the month your billing cycle starts. In shorter months it
  falls back to the last day of the month.
- `default_account`: a label for this computer's usage, such as `work` or `personal`.
- `updates`:
  - `"notify"` (the default): the menu and report say when a new release is out;
  - `"auto"`: the background job installs new releases itself;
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
- `refresh_seconds`: how often an open report reloads itself.

## Where things live

| | macOS | Windows | Linux |
|---|---|---|---|
| Program | `$(brew --prefix)/opt/claude-api-cost` | `~\scoop\apps\claude-api-cost` | `~/.local/lib/claude-api-cost`, command in `~/.local/bin` |
| Settings, usage data, report | `~/Library/Application Support/claude-api-cost` | `%LOCALAPPDATA%\claude-api-cost` (also holds the tray program) | `~/.local/share/claude-api-cost` |
| Background job | `~/Library/LaunchAgents/local.claude-api-cost.refresh.plist` | Task Scheduler: `claude-api-cost refresh` (every minute, no window) | `~/.config/systemd/user/claude-api-cost-refresh.{service,timer}` |
| Menu bar item / tray icon at login | `~/Library/LaunchAgents/local.claude-api-cost.menubar.plist` | Settings › Apps › Startup: `claude-api-cost` | none |
| Sandbox | `~/Library/Containers/local.claude-api-cost.menubar` | `%LOCALAPPDATA%\Packages\claude-api-cost.tray` | none (no tray program) |
| Status line | `statusLine` in Claude Code's `settings.json` | the same | the same |

To use another data folder, set `CLAUDE_API_COST_HOME` or pass `--data-dir`.

## Privacy and security

- **Nothing secret is stored.** The tool never reads or keeps passwords, session cookies
  or API keys. The optional chat import uses `ANTHROPIC_API_KEY` from the environment
  and doesn't write it anywhere.
- **Only token counts are kept.** The database (`usage.sqlite`) never holds conversation
  text, and keeps only the last `keep_cycles` billing cycles. Of everything Claude Code
  passes to the status line, only the two limit percentages and their reset times are
  saved.
- **Only you can read its files.** The data folder is `0700` and every file in it `0600`.
  On Windows it is in your own `AppData\Local`, which only you and administrators can
  open.
- **What leaves your computer:**
  - once a day, a download of Anthropic's two public pricing pages over HTTPS, with no
    identifying details;
  - once a day, a question to GitHub about this tool's newest version
    (`"updates": "off"` stops it);
  - the chat import (only if you use it) sends your exported chats' text to Anthropic's
    token-counting endpoint.

  Nothing else is sent.
- **The report is inert.** It runs no JavaScript and loads nothing from the network: a
  Content-Security-Policy blocks both. Every name taken from your data is escaped.
- **The menu bar item can't go online.** It runs in Apple's App Sandbox without the
  network entitlement, with read-only access to the data folder and nothing else. It
  only displays `limits.json` and `summary.json`. Check with
  `codesign -d --entitlements - "$(brew --prefix)/opt/claude-api-cost/libexec/Claude API Cost.app"`.
- **The Windows tray reads your data in a sandbox.** Windows won't let a sandboxed
  program show a tray icon, so the tray is two processes:
  - The part that reads `limits.json` and `summary.json` runs in an AppContainer with no
    capabilities, inside a job that stops it starting programs. It can't go online, read
    anything outside the data folder, or change that folder.
  - It sends only the text to display to a small helper outside the sandbox. The helper
    checks every line, then shows the icon and menu. It reads no files and has no network
    code.

  `claude-api-cost check-sandbox` tries each of those forbidden actions from inside the
  sandbox on your PC, and reports that Windows refused them.
- **The program runs isolated.** It runs Python in isolated mode (`-I`: no `PYTHONPATH`,
  user site-packages or current folder), from files compiled at install time. The
  background jobs are per-user and store no password: a launchd agent on macOS, a
  scheduled task on Windows and a systemd user timer on Linux. On Windows and Linux the
  job runs only while you are signed in. Updates never run `gh` or `git` from the current folder.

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
  tier, the 1.1× US-only inference multiplier, and web search at $10 per 1,000 searches.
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
- Models that aren't on the pricing page show as `unpriced`: their tokens are listed but
  not costed.

### Claude.ai chat (an estimate)

1. Export your data: claude.ai → **Settings → Privacy → Export data**. A link arrives by
   email and expires after 24 hours.
   - **Pro:** available to you.
   - **Team:** only if an Owner has turned on *"Allow members to export their own data"*.
   - Exports can't be started from the iOS or Android apps, but they include chats you
     had there.
2. Make an Anthropic API key at <https://platform.claude.com> and set
   `ANTHROPIC_API_KEY`. Token counting is free, though rate-limited. Counts are cached,
   so re-importing a newer export only counts new messages.
3. Install with the `chat` extra (for Linux and other systems), then run
   `claude-api-cost import-chat data-export.zip --account personal`.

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

```bash
python -m pip install -e ".[dev,chat]"
python -m pytest                                   # never touches your real setup
cargo test --manifest-path tray/Cargo.toml         # the Windows tray's logic (runs anywhere)
```

CI checks the full cycle on real machines. `.github/workflows/windows.yml` builds the
tray, runs its sandbox self-test and installs the tool with Scoop.
`.github/workflows/linux.yml` installs it on Ubuntu with the system's Python and a real
systemd user timer. Both check:
- start, the status line and the background job;
- an update, and the tray switching to the new version;
- the three ways of removing it.

### Releasing a new version

1. Set the same version in `pyproject.toml`, `claude_api_cost/__init__.py` and
   `tray/Cargo.toml` (and `tray/Cargo.lock`). Commit, wait for CI to pass, then tag and
   push: `git tag -a vX.Y.Z -m "…" && git push origin vX.Y.Z`.
2. The `release` workflow builds the Windows zip and manifest and publishes the GitHub
   release. Copy its `claude-api-cost.json` into `bucket/`.
3. In `Formula/claude-api-cost.rb`, set `tag` to the new tag and `revision` to its
   commit (`git rev-parse vX.Y.Z^{commit}`). Commit and push.
4. Each computer's menu (or, on Linux, the report) then shows the update within a day;
   `claude-api-cost update` installs it. Linux installs come straight from the tag, so
   they need no extra step.

## Licence

MIT; see [LICENSE](LICENSE).
