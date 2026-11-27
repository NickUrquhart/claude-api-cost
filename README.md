# Claude Usage Tracker

Tracks your Claude token usage per **billing cycle** and costs it at **Anthropic's
official API prices**, using a dated price history so that a mid-cycle price change
is applied from the moment it took effect. It also estimates what the same usage
would cost on a **Claude Enterprise** plan (seat price + usage at API rates).

Runs on macOS, Windows and Linux. Needs Python 3.10+; no other dependencies,
except the Anthropic SDK for the optional Claude.ai chat estimate.

## What is tracked, and how accurately

| Source | How | Accuracy |
|---|---|---|
| **Claude Code** (CLI, VS Code / JetBrains extensions, Claude Code in the desktop app) | Reads the transcripts Claude Code saves locally (`~/.claude/projects/**/*.jsonl`). Every API response records its model and exact usage: input, 5-minute and 1-hour cache writes, cache reads, output (thinking included), web searches, fast mode, US-only inference. | **Exact** token counts, as reported by the API. |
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

```bash
# from this folder
python -m pip install .            # Claude Code tracking only
python -m pip install ".[chat]"    # plus the Claude.ai chat estimate
claude-usage init
```

On Windows use `py -m pip install .`. If `claude-usage` isn't on your PATH, use
`python -m claude_usage_tracker <command>` instead.

`init` prints where everything is kept:

| OS | Data folder |
|---|---|
| macOS | `~/Library/Application Support/claude-usage-tracker` |
| Windows | `%APPDATA%\claude-usage-tracker` |
| Linux | `~/.local/share/claude-usage-tracker` |

(To use another folder, set `CLAUDE_USAGE_TRACKER_HOME` or pass `--data-dir`.)

## Configure (`config.json` in the data folder)

```json
{
  "cycle_start_day": 15,
  "timezone": "Europe/London",
  "claude_code_sources": [],
  "default_account": "work",
  "chat_default_model": "claude-sonnet-5-5",
  "enterprise": { "seats": 20, "usage_multiplier": 1.0 }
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

## Use

```bash
claude-usage run                 # update prices + scan Claude Code + report (good for a schedule)
claude-usage scan                # Claude Code only
claude-usage import-chat ~/Downloads/data-export.zip --account personal
claude-usage report --cycles 6   # last 6 billing cycles
claude-usage report --account work --csv work.csv
claude-usage prices              # prices currently in effect
claude-usage update-prices
```

Example report:

```
=== Billing cycle 2026-11-01 to 2026-11-30 ===
Source      Account   Model                  Requests         Input   Cache write      Cache read       Output  Cost (API list price)
Code        default   claude-opus-5-5              29            59       162,477       4,963,688       41,979  $3.13

Claude Code (exact tokens):        $3.13
Total at API list prices:          $3.13
Projected full cycle (linear, 26.0 of 30 days so far): $3.61
Enterprise estimate for this cycle: 20 seats x $20.00 = $400.00 + usage $3.61 (x1) = $403.61
```

### Keep Claude Code history: important

Claude Code **deletes transcripts older than 30 days** by default
(`cleanupPeriodDays`). The tracker keeps everything it has already scanned in its own
database, so run it at least weekly (daily is better). You can also tell Claude Code
to keep transcripts longer in `~/.claude/settings.json`:

```json
{ "cleanupPeriodDays": 3650 }
```

### Run it daily

* **macOS / Linux (cron)**: `crontab -e`, then add
  `15 9 * * * /full/path/to/claude-usage run > /dev/null 2>&1`
  (use the path printed by `which claude-usage`).
* **Windows (Task Scheduler)**:
  `schtasks /Create /SC DAILY /ST 09:15 /TN "Claude usage" /TR "\"%LOCALAPPDATA%\Programs\Python\Python313\Scripts\claude-usage.exe\" run"`
  (adjust the path; `where claude-usage` shows it).

### Several computers (work laptop, home machine)

Each computer only has its own Claude Code transcripts. Install the tracker on
each, with `default_account` set to `work` or `personal`. To get one combined
report, copy one machine's `usage.sqlite` to the other and run
`claude-usage merge-db /path/to/other/usage.sqlite`. Records are de-duplicated,
so repeated merges are safe.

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
3. `claude-usage import-chat data-export.zip --account personal`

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

Per cycle: `max(seats, minimum seats) × seat price + usage at API list prices ×
usage_multiplier`. The seat price and minimum come from claude.com/pricing (dated,
like token prices). Enterprise seats are billed **annually**; the report shows the
monthly equivalent.

For the usage part:

* **Claude Code: exact.**
* **Chat: estimated, as above.**
* **Assumption:** Enterprise usage is billed at exactly the published API list
  prices, with the same cache, fast-mode and long-prompt rules. That is what
  "usage at API rates" says, but negotiated contracts can differ.

For a firm quote, contact Anthropic sales.

## Development

```bash
python -m pip install -e ".[dev,chat]"
python -m pytest
```
