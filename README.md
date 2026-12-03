# Claude API Cost

Works out what your Claude usage would cost at **Anthropic's API list prices**, per
**billing cycle**, and compares it with what you pay for your Pro, Max or Team plan.
It counts the tokens of every request, prices each one with a dated price history (so a
mid-cycle price change applies from the moment it took effect), and also estimates
the cost on a **Claude Enterprise** plan (seat price + usage at API rates).

Runs on macOS, Windows and Linux. Needs Python 3.10+; no other dependencies,
except the Anthropic SDK for the optional Claude.ai chat estimate.

## What is tracked, and how accurately

| Source | How | Accuracy |
|---|---|---|
| **Claude Code** (CLI, VS Code / JetBrains extensions, Claude Code in the desktop app) | Reads the transcripts Claude Code saves locally (`~/.claude/projects/**/*.jsonl`). Every API response records its model and exact usage: input, 5-minute and 1-hour cache writes, cache reads, output (thinking included), web searches, fast mode, US-only inference. Advisor-tool sub-calls (`usage.iterations`), which the top-level usage leaves out, are counted at the advisor model's price. | **Exact** token counts, as reported by the API. |
| **Claude.ai chat** (web, desktop app, mobile) | Imports your account data export and counts the text with Anthropic's free token-counting endpoint. | **Estimate.** Anthropic doesn't show chat token counts anywhere. See [limits](#limits-of-the-chat-estimate). |
| Direct API usage | Not included (you said you don't use it). | – |

Costs are **API list prices**. They are what the usage *would* cost on the API or on
Enterprise; they are **not** what you pay on Pro or Team, which are flat seat prices.

## Pricing: where it comes from and how changes are handled

* Token prices: <https://platform.claude.com/docs/en/about-claude/pricing.md>
  (all models, cache writes and reads, fast mode, the Haiku 5.5 long-prompt tier,
  the 1.1x US-only inference multiplier, and web search at $10 per 1,000 searches).
* Enterprise seat price and minimum: <https://claude.com/pricing>
  (on 27 Nov 2026: *"Seat price + usage at API rates – US$20/seat/month, billed
  annually, 20 seat minimum"*).

There's no official pricing API, so `update-prices` downloads these pages and parses
them. Your prices live in `price_history.json`, where **every price has an
`effective_from` date**:

* A price that differs from the last one stored is **added as a new entry** dated at
  the moment the change was detected. The old entry stays. Every request is costed
  at the price in effect at its timestamp, and the report lists the changes that
  happened during each cycle.
* If Anthropic announces a different effective date, edit that entry's
  `effective_from` in `price_history.json` and re-run `report`. Costs are always
  recalculated from the stored tokens.
* If a page can't be fetched, or its layout no longer matches what the parser
  expects, **nothing is changed** and you get a warning. Prices are never guessed.
* The tool ships with prices taken from those pages on 2026-11-27.
* Models that aren't on the pricing page show as `unpriced`: their tokens are listed
  but given no cost.

Run `update-prices` at least daily (the `run` command does it for you), so a change
is detected close to when it happens.

## Install

### macOS (Homebrew)

```bash
brew tap nickurquhart/claude-api-cost git@github.com:NickUrquhart/claude-api-cost.git
brew trust --formula nickurquhart/claude-api-cost/claude-api-cost
brew install claude-api-cost
claude-api-cost start    # live report, menu bar app, Claude Code status line
claude-api-cost open     # open the report
```

The repository is private, so Homebrew fetches it over SSH with your own GitHub key;
no token is stored. Homebrew only installs third-party formulae you have trusted,
hence the `brew trust` line.

Everything the tool uses lives in these places, all managed for you:

| What | Where |
|---|---|
| The program and menu bar app | `$(brew --prefix)/opt/claude-api-cost` (Homebrew's folder) |
| Settings, usage data, report | `~/Library/Application Support/claude-api-cost` |
| Background jobs | `~/Library/LaunchAgents/local.claude-api-cost.refresh.plist` and `…menubar.plist` |
| Menu bar app's sandbox | `~/Library/Containers/local.claude-api-cost.menubar` (created by macOS) |
| Status line | the `statusLine` entry in Claude Code's `settings.json` |

`claude-api-cost stop` turns the jobs, menu bar app and status line off again. When a
new version is out, the menu bar says so; install it with `claude-api-cost update` (see
[Updates](#updates)). The background job restarts the menu bar app on the new version
by itself.

### Removing it

```bash
claude-api-cost uninstall
```

One command removes everything it put on your Mac, after listing it and asking once:
the background jobs, the menu bar app (its login item and sandbox folder), the Claude
Code status line setting, the data folder, the program, Homebrew's cached download and
install log for it, the trust entry and the tap. Use `--keep-data` to keep your
settings and report. Claude Code's own files are only ever read and are left alone.

**If you use `brew uninstall` instead,** the tool cleans up after itself. Homebrew
can't run anything when it uninstalls a formula, so each background job checks, every
time it runs, that the program is still there. Once it has been gone for 10 minutes,
the job removes the status line setting (only if it is this tool's), both jobs, the
menu bar app's sandbox folder and the data folder, then itself. The wait means
`brew upgrade` and `brew reinstall`, which remove the program for a moment, never set
it off. Only Homebrew's own cache, trust entry and tap remain; remove those with
`brew untrust --formula nickurquhart/claude-api-cost/claude-api-cost` and
`brew untap nickurquhart/claude-api-cost`.

The data folder is only ever deleted if it holds nothing but the tool's own files.
`claude-api-cost delete-data` deletes just that folder, to start afresh.

### Windows (Scoop)

[Scoop](https://scoop.sh) installs programs for you only, without administrator rights,
and keeps them in one folder.

```powershell
scoop bucket add claude-api-cost https://github.com/NickUrquhart/claude-api-cost
scoop install claude-api-cost
claude-api-cost start    # live report, tray icon, Claude Code status line
claude-api-cost open     # open the report
```

Scoop installs its own Python alongside (`main/python`). Windows 11 puts new tray icons
behind the **^** arrow; to keep it in view, turn it on under Settings › Personalisation
› Taskbar › Other system tray icons (it is listed as `claude-api-cost-tray.exe`).

| What | Where |
|---|---|
| The program | `~\scoop\apps\claude-api-cost` (Scoop's folder) |
| Settings, usage data, report, the tray program | `%LOCALAPPDATA%\claude-api-cost` |
| Background job | Task Scheduler: `claude-api-cost refresh` (every minute, no window) |
| Tray icon at sign-in | Settings › Apps › Startup: `claude-api-cost` |
| Tray's sandbox | `%LOCALAPPDATA%\Packages\claude-api-cost.tray` (created by Windows) |
| Status line | the `statusLine` entry in Claude Code's `settings.json` |

When a new version is out, the tray's menu says so; install it with
`claude-api-cost update` (see [Updates](#updates)). The tray restarts itself on the new
version.

**From a release zip** (no bucket, e.g. while the repository is private): download
`claude-api-cost-<version>-windows.zip` and `claude-api-cost.json` from the release
into one folder, then in PowerShell, in that folder:

```powershell
$zip = Get-Item claude-api-cost-*-windows.zip
$m = Get-Content claude-api-cost.json -Raw | ConvertFrom-Json
$m.url = ([Uri]$zip.FullName).AbsoluteUri      # install from this file on disk
$m | ConvertTo-Json -Depth 5 | Set-Content claude-api-cost.json   # keep the name: Scoop names the app after it
scoop install (Resolve-Path claude-api-cost.json).Path   # checks the zip against the manifest's hash first
claude-api-cost start
```

`claude-api-cost update` installs newer releases the same way, with the GitHub CLI
(`scoop install gh`, then `gh auth login`): it downloads the two files to a temporary
folder, writes the manifest where Scoop remembers it and runs `scoop update`.

**Removing it.** `claude-api-cost uninstall` lists everything and asks once, then
removes the background job, the tray icon and its sign-in entry, the tray's sandbox,
the status line setting (only if it is this tool's), the data folder, the program,
Scoop's cached download and the bucket (`--keep-data` keeps your settings and report).
**`scoop uninstall claude-api-cost` does the same** (except the bucket and cache, which
belong to Scoop), straight away: Scoop runs
the clean-up as it removes the program. If the program disappears any other way, the
background job notices and cleans up after 10 minutes, as on macOS. Scoop's Python
stays installed; remove it with `scoop uninstall python` if nothing else needs it.

### Other systems, or from a checkout

```bash
python -m pip install .            # Claude Code tracking only
python -m pip install ".[chat]"    # plus the Claude.ai chat estimate
claude-api-cost init
```

Use a virtual environment or `pipx install .` where the system Python doesn't allow
`pip install`. On Windows use `py -m pip install .`. If `claude-api-cost` isn't on your
PATH, use `python -m claude_api_cost <command>`.

The data folder is:

| OS | Data folder |
|---|---|
| macOS | `~/Library/Application Support/claude-api-cost` |
| Windows | `%LOCALAPPDATA%\claude-api-cost` |
| Linux | `~/.local/share/claude-api-cost` |

(To use another folder, set `CLAUDE_API_COST_HOME` or pass `--data-dir`.)

## Configure (`config.json` in the data folder)

```json
{
  "cycle_start_day": 15,
  "keep_cycles": 2,
  "refresh_seconds": 60,
  "timezone": "Europe/London",
  "claude_code_sources": [],
  "default_account": "work",
  "chat_default_model": "claude-sonnet-5-5",
  "enterprise": { "seats": 20, "usage_multiplier": 1.0 },
  "subscription": { "plan": "Claude Pro", "usd_per_month": 20 },
  "updates": "notify"
}
```

* `cycle_start_day`: the day of the month your billing cycle starts. In shorter
  months it falls back to the last day of the month.
* `timezone`: `"local"` or an IANA name. It decides which cycle a request near
  midnight belongs to.
* `claude_code_sources`: leave empty to auto-detect, or list folders with labels,
  e.g. `[{"path": "~/.claude/projects", "account": "work"}]`.
* `chat_default_model`: the model assumed for chats when the export doesn't name
  one. **Set this to the model you mostly chat with**; it affects both token counts
  and price.
* `enterprise.seats`: the seat count to estimate with (the 20-seat minimum is
  applied automatically). `enterprise.usage_multiplier` scales your measured usage
  (e.g. `25` = "25 people using Claude like me").
* `keep_cycles`: how many billing cycles to keep and show (the current one
  included). Older usage is deleted. Default `2`.
* `refresh_seconds`: how often an open report reloads itself. Default `60` (the
  background job updates the report every 60 seconds).
* `subscription`: what you pay, so the report can compare it with the API-price
  value of your usage. `init` fills in `plan` from the account Claude Code is
  logged in with; set `usd_per_month` yourself (e.g. `20` for Pro billed monthly,
  `17` for Pro billed annually). Leave it `null` to hide the comparison.
* `updates`: `"notify"` (default) shows new releases in the menu bar or tray and the
  report; `"auto"` has the background job install them; `"off"` never checks. See
  [Updates](#updates).

## Live report

```bash
claude-api-cost start      # --no-menubar (--no-tray) for just the report
claude-api-cost open
```

The background job runs `claude-api-cost refresh` every 60 seconds. Each run checks
whether any Claude Code transcript has changed and, if so, rescans and rewrites **one**
file, `report.html` in the data folder. An open tab reloads itself every
`refresh_seconds` (default 60), so the figures update while you work. The page covers
the whole of the last `keep_cycles` billing cycles (default 2): a headline figure for
the current cycle, its projection, the comparison with your plan, a daily chart, and
per-project and per-model tables for each cycle. Prices are checked against
Anthropic's pages once a day as part of the same job.

Nothing accumulates: the report is replaced in place, the job's output is
discarded, and only the most recent failure is kept, in `last_error.txt` (deleted again
after the next successful run).

`start` uses launchd on macOS and Task Scheduler on Windows (when installed with
Homebrew or Scoop). On Linux, run `claude-api-cost refresh` every minute from cron
(`* * * * * /full/path/to/claude-api-cost refresh`).

## Menu bar and tray icon: usage limits and cost

`claude-api-cost start` turns it on (and opens it at login); `claude-api-cost stop`
turns it off. On Windows the tray icon shows the 5-hour figure on its colour, with a
bar underneath for the weekly limit; hover for both, click for the menu below. The
macOS menu bar shows your plan's **5-hour** and **weekly** usage limits, each with a
coloured dot: green below 50%, yellow from 50%, orange from 75%, red from 90%. Its menu
gives the exact percentages, when each limit resets, when the figures were last
updated, this cycle's cost at API list prices and how that compares with your plan,
and a link to the live report. With no limit figures yet, the menu bar shows this
cycle's cost instead.

**Where the limit figures come from.** Claude Code passes them to its status line
command after each reply, so `start` sets Claude Code's status line to
`claude-api-cost statusline`. It refuses to replace a status line you already have
unless you add `--replace-statusline`. The status line itself shows the model, context
use, both limits (in the same colours) and this cycle's cost. No login cookie, token or
network request is involved. That also means:

* the figures update after Claude Code replies in a session that shows its status
  line (a terminal or IDE). Usage on claude.ai counts towards the same limits but only
  shows up after your next Claude Code reply. The menu shows when the figures were
  last updated.
* a limit that has reset drops off the menu bar until Claude Code reports again.

## Other commands

```bash
claude-api-cost run                 # update prices + scan Claude Code + report in the terminal
claude-api-cost scan                # Claude Code only
claude-api-cost import-chat ~/Downloads/data-export.zip --account personal
claude-api-cost report --cycles 6   # last 6 billing cycles
claude-api-cost report --by project # one line per project folder instead of per model
claude-api-cost report --account work --csv work.csv
claude-api-cost prices              # prices currently in effect
claude-api-cost update-prices
```

Example report:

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

Dated model ids (e.g. `claude-haiku-4-5-20251001`) are shown on their model's line.
With `--by project`, lines are named after the folder each Claude Code session was
started in.

### What is kept

The database (`usage.sqlite`) holds token counts only, never conversation text, and
only for the last `keep_cycles` billing cycles: anything older is deleted each time it
is updated. It exists because Claude Code can delete transcripts after 30 days
(`cleanupPeriodDays`), and a billing cycle can be longer than what is left on disk.
With the background job running, every request is recorded long before that.

### Several computers (work laptop, home machine)

Each computer only has its own Claude Code transcripts. Install the tool on
each, with `default_account` set to `work` or `personal`. To get one combined
report, copy one machine's `usage.sqlite` to the other and run
`claude-api-cost merge-db /path/to/other/usage.sqlite`. Records are de-duplicated,
so repeated merges are safe.

## Updates

Once a day the background job asks this tool's own repository whether there is a newer
release, using access your computer already has. No token or key is stored or read by
the tool:

* **macOS:** the Homebrew tap's own git remote, over SSH with your key (and Homebrew's
  SSH settings, `HOMEBREW_SSH_CONFIG_PATH`, if you set them).
* **Windows:** the GitHub CLI's sign-in, which it keeps in Windows Credential Manager.
* **Either,** once the repository is public: GitHub's public API, without signing in.

If there is one, the menu bar app or tray menu shows *Update available: X. Run:
claude-api-cost update*, and so does the report. `claude-api-cost update --check` asks
straight away.

`claude-api-cost update` installs it, touching this tool only:

* **macOS:** pulls this tap only (`HOMEBREW_NO_AUTO_UPDATE`), upgrades this formula only
  (no other formula is upgraded or cleaned up), then removes its previous version.
* **Windows:** downloads this release only and runs `scoop update claude-api-cost`, then
  removes its previous version and cached download. (Like any `scoop update <app>`, Scoop
  also refreshes its own bucket lists if they are more than three hours old; it installs
  nothing else.)

With `"updates": "auto"` in `config.json` the background job does this itself, at most
once a day per version. If that fails, the menu says so and you can run the command to
see why.

## Claude.ai chat usage (estimate)

1. Export your data: claude.ai → **Settings → Privacy → Export data**. A link arrives
   by email; it expires after 24 hours.
   * **Pro (personal):** available.
   * **Team (work):** only if an Owner has turned on *"Allow members to export their
     own data"*. Otherwise ask them to.
   * Exports can't be started from the iOS or Android apps, but they include chats
     you had there.
2. Make an Anthropic API key at <https://platform.claude.com> and set
   `ANTHROPIC_API_KEY`. Token counting is free, though rate-limited. Counts are
   cached, so re-importing a newer export only counts new messages.
3. `claude-api-cost import-chat data-export.zip --account personal`

Import a fresh export each cycle. Records are keyed by message id, so overlapping
exports are not double-counted.

### How the estimate is made

For every assistant reply: **output** = the reply's text (plus any exported thinking
text); **new input** = the message(s) you sent since the previous reply; **context**
= all earlier messages in that branch of the conversation (edits and regenerations
are followed via `parent_message_uuid` when the export has it). The report gives a
range:

* **low**: the context is a cache hit (charged at the cache-read price);
* **high**: no caching (the context is charged at full input price).

### Limits of the chat estimate

The export doesn't contain everything the model actually processed, so these are
**not counted**: claude.ai's own system prompt and tool definitions; web search,
research and tool traffic that isn't written into the export; reasoning that wasn't
exported; images and PDFs whose text wasn't extracted (the import says how many);
retries. The export's format isn't officially documented. If Anthropic changes it,
the import reports what it skipped rather than guessing. If the export doesn't name
the model, `chat_default_model` is used and the import says so. The true chat token
usage is therefore likely to be **higher** than the estimate.

## Estimating Enterprise cost

The report gives two figures per cycle:

* **per person**: one seat + your usage at API list prices. Compare this with your
  Pro, Max or Team price.
* **whole organisation**: `max(seats, minimum seats) × seat price + usage at API
  list prices × usage_multiplier`. The seat price and minimum come from claude.com/pricing (dated,
like token prices). Enterprise seats are billed **annually**; the report shows the
monthly equivalent.

For the usage part:

* **Claude Code: exact.**
* **Chat: estimated, as above.**
* **Assumption:** Enterprise usage is billed at exactly the published API list
  prices, with the same cache, fast-mode and long-prompt rules. That is what
  "usage at API rates" says, but negotiated contracts can differ.

For a firm quote, contact Anthropic sales.

## Privacy and security

* **Nothing secret is stored.** The tool never reads or keeps passwords, session
  cookies or API keys. The optional chat import uses `ANTHROPIC_API_KEY` from the
  environment and doesn't write it anywhere.
* **Only you can read its files.** The data folder is created `0700` and every file
  in it `0600` (on Windows it is in your own `AppData\Local`, which only you and
  administrators can open, and the sandboxed tray reader may read but not change it).
* **What leaves your computer:** a daily download of Anthropic's two public pricing
  pages over HTTPS, with no identifying details, and a daily question to GitHub for this
  tool's newest version (see [Updates](#updates); `"updates": "off"` stops it). Chat
  import sends the text of your exported chats to Anthropic's token-counting endpoint;
  nothing else is sent.
* **The report is inert.** It runs no JavaScript and loads nothing from the network
  (a Content-Security-Policy blocks both), and every name taken from your data
  (project folders, model ids) is escaped.
* **The menu bar app can't go online.** It runs in Apple's App Sandbox without the
  network entitlement and with read-only access to the data folder and nothing else,
  so macOS itself prevents it from making connections or reading other files. It only
  displays `limits.json` and `summary.json`. Check with
  `codesign -d --entitlements - "$(brew --prefix)/opt/claude-api-cost/libexec/Claude API Cost.app"`.
* **The Windows tray reads your data in a sandbox.** Windows won't let a sandboxed
  program show a tray icon, so it is two processes. The part that reads `limits.json`
  and `summary.json` runs in an AppContainer with no capabilities, so Windows stops it
  going online and reading anything outside the data folder (which it can't change),
  and in a job that stops it starting any program. It sends only the text to display
  to a small helper outside the sandbox, which checks every line, shows the icon and
  menu, and opens the report; the helper reads no data files and has no network code.
  `claude-api-cost check-sandbox` proves this on your PC: from inside the sandbox it
  tries to go online, list your user folder, Documents and `.claude`, change the data
  folder and start a program, and reports that Windows refused each one.
* **Only numbers are kept from Claude Code.** Of everything Claude Code passes to the
  status line, only the two limit percentages and reset times are saved.
* **The program runs isolated.** The `claude-api-cost` command runs Homebrew's Python in
  isolated mode (`-I`: no `PYTHONPATH`, user site-packages or current folder), from
  files compiled at install time, so running it never modifies the installed copy.
  The background jobs are per-user launchd agents that run the same command. On
  Windows the background job is a per-user scheduled task that stores no password and
  runs only while you are signed in.

## Licence

MIT; see [LICENSE](LICENSE).

## Development

```bash
python -m pip install -e ".[dev,chat]"
python -m pytest
```

### Releasing a new version

1. Bump `version` in `pyproject.toml` and `claude_api_cost/__init__.py`, commit,
   then tag and push: `git tag v0.3.0 && git push origin main v0.3.0`.
2. In `Formula/claude-api-cost.rb`, set `tag` to the new tag and `revision` to
   its commit (`git rev-parse v0.3.0^{commit}`), then commit and push.
3. `claude-api-cost update` on each computer (or wait for the daily check to say so).
4. Windows: the `release` workflow builds the zip for a pushed tag and attaches it to
   the GitHub release; copy the `hash` it prints into `bucket/claude-api-cost.json`
   (with the new `version` and `url`), then commit and push.
