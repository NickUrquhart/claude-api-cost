# Install claude-api-cost on Windows (for an AI assistant)

Read [INSTALL-WITH-AI.md](../../INSTALL-WITH-AI.md) first: its rules apply throughout.
Do the parts in order, in PowerShell.

## 1. Before you start

- **The person's own desktop session.** The tray icon, the sign-in entry and the
  scheduled task belong to the account that is signed in at the screen and uses Claude
  Code. `$env:SESSIONNAME` should be `Console` (or `RDP-Tcp#…`). If it is empty, you are
  running over SSH or as a service account: stop and tell the person.
- **Not elevated.** The window must not be "Run as administrator". Scoop refuses elevated
  installs, and the tool belongs to the person's account. An administrator account in a
  normal window is fine.

## 2. Scoop and the GitHub CLI

```powershell
Get-Command scoop, gh -ErrorAction SilentlyContinue
```

- **No Scoop:** Scoop is made of PowerShell scripts, so it needs a script policy that
  allows local scripts. First look, and change nothing:
  ```powershell
  Get-ExecutionPolicy -List
  Get-ExecutionPolicy
  ```
  If the effective policy (the second command) is `RemoteSigned`, `Unrestricted` or
  `Bypass`, go on. If it is `Restricted`, `AllSigned` or `Undefined`, **ask the person
  first**: say that Scoop needs `RemoteSigned` (local scripts run, downloaded ones must be
  signed) for their own account only. Only if they agree, run
  `Set-ExecutionPolicy RemoteSigned -Scope CurrentUser`. Never use `-Scope LocalMachine`,
  never choose `Bypass` or `Unrestricted`, and don't change it if they decline. If the
  policy comes from `MachinePolicy` or `UserPolicy` (a group policy), you can't change it:
  stop and tell the person. Then run `irm get.scoop.sh | iex` (Scoop's official installer;
  it needs no administrator rights). Then refresh this session's PATH:
  ```powershell
  $env:Path = [Environment]::GetEnvironmentVariable('Path','User') + ';' + [Environment]::GetEnvironmentVariable('Path','Machine')
  ```
- **No gh:** `scoop install gh`.
- **gh not signed in to github.com** (`gh auth status`): signing in is interactive. Ask
  the person to run `gh auth login --web --git-protocol https` in a separate PowerShell
  window.

`gh auth status` must then say **`(keyring)`**, which means the token is in Windows
Credential Manager. If it names a `hosts.yml` file, the token is in plain text: run
`gh auth logout`, ask the person to sign in again, and don't go on until it says keyring.

gh is how the private repository's releases are downloaded, and how the tool later
checks for new versions.

## 3. Already installed?

```powershell
claude-api-cost --version
$s = "$env:USERPROFILE\.claude\settings.json"
if (Test-Path $s) { ((Get-Content $s -Raw | ConvertFrom-Json).statusLine.command) -replace '[A-Za-z0-9_-]{24,}', '…' }
```

Never print the whole `settings.json`, because it can hold API keys.

- **0.7.0 or later is installed:** run `claude-api-cost update`, then go to part 5.
- **An older version is installed:** part 4 updates it in place and keeps its data.
  Don't uninstall it first.
- **There is a `statusLine` from another tool:** note it for part 5.

## 4. Download and install the latest release

Scoop can't download from a private repository itself. Download the release with gh,
then let Scoop install from the files on disk; it checks the zip against the manifest's
SHA-256 first. Always use the same folder: Scoop remembers where the manifest was. The
folder is deleted afterwards.

```powershell
$d = Join-Path $env:TEMP 'claude-api-cost-release'
Remove-Item -Recurse -Force $d -ErrorAction SilentlyContinue
New-Item -ItemType Directory $d | Out-Null
gh release download -R NickUrquhart/claude-api-cost -p 'claude-api-cost-*-windows.zip' -p 'claude-api-cost.json' -D $d
$zip = Get-Item (Join-Path $d 'claude-api-cost-*-windows.zip')
$manifest = Join-Path $d 'claude-api-cost.json'   # keep this name: Scoop names the app after it
$m = Get-Content $manifest -Raw | ConvertFrom-Json
if ($zip.Name -ne "claude-api-cost-$($m.version)-windows.zip") { throw "zip and manifest versions differ" }
$m.url = ([Uri]$zip.FullName).AbsoluteUri
$m | ConvertTo-Json -Depth 5 | Set-Content -Encoding ascii $manifest
if (Get-Command claude-api-cost -ErrorAction SilentlyContinue) { scoop update claude-api-cost } else { scoop install $manifest }
Remove-Item -Recurse -Force $d
```

Scoop also installs its own Python (`main/python`).

## 5. Set up and start

```powershell
claude-api-cost init
```

`init` prints the plan Claude Code is logged in with. Set what the person told you in
`$env:LOCALAPPDATA\claude-api-cost\config.json`, keeping the other keys. Write it as
UTF-8 without a BOM.
- `"default_account": "work"` or `"personal"`
- `"subscription": {"plan": "<plan>", "usd_per_month": <price>}`
- `"cycle_start_day": <day>`
- `"updates": "notify"` or `"auto"`. `auto` installs new code unattended; use it only
  if the person chose it knowingly (see INSTALL-WITH-AI.md).

Running `init` again never overwrites this file, so the person can edit it later.

```powershell
claude-api-cost start
claude-api-cost check-sandbox
```

If `start` says Claude Code already has a different status line, it kept it. Tell the
person the tray has no limit figures until this tool's is used, and use
`claude-api-cost start --replace-statusline` only if they agree.

## 6. Check

- `check-sandbox` ends with **All checks passed.** It proves that the part reading the
  data runs in an AppContainer with no network, can't see the person's folders, can't
  change its data and can't start programs.
- `schtasks /Query /TN "claude-api-cost refresh" /V /FO LIST` shows the task.
- A refresh runs, and nothing failed. Run `claude-api-cost refresh --force --verbose`: it
  prints `Report updated: ...`. Then `report.html` and `status\summary.json` exist in
  `$env:LOCALAPPDATA\claude-api-cost` (`generated_at` in the latter is the time of that
  refresh, in Unix seconds), and there is no `last_error.txt`. The task runs every minute,
  but the report is only rewritten when something has changed or after 10 minutes, so
  don't expect the files to change every minute.
- The status line is this tool's. Print only `statusLine.command` from
  `~/.claude/settings.json` (as in part 3, never the whole file). It should be the
  Scoop `python.exe -I ...\claude-api-cost\...\run.py statusline` form. If `start`
  said it kept another status line, tell the person: the tray has no limit figures until
  `--replace-statusline` is used.
- `Get-Process claude-api-cost-tray` shows two processes: the helper and the sandboxed
  reader.
- `claude-api-cost update --check` answers.
- Ask the person to turn the icon on under **Settings › Personalisation › Taskbar ›
  Other system tray icons › claude-api-cost-tray.exe**, and to say whether they see it.
- `claude-api-cost open` shows the report.
- The download folder is gone.

Then tell the person what INSTALL-WITH-AI.md asks you to.
