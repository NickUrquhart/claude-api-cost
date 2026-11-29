# Checks shared by the CI steps that install and remove claude-api-cost for real.
$ErrorActionPreference = 'Stop'
$Data = Join-Path $env:LOCALAPPDATA 'claude-api-cost'
$Settings = Join-Path $env:USERPROFILE '.claude/settings.json'

function Wait-For([scriptblock]$Condition, [string]$What, [int]$Seconds = 90) {
    $deadline = (Get-Date).AddSeconds($Seconds)
    while ((Get-Date) -lt $deadline) {
        if (& $Condition) { Write-Host "ok: $What"; return }
        Start-Sleep 3
    }
    throw "timed out waiting for $What"
}

function Test-Task {
    schtasks /Query /TN 'claude-api-cost refresh' *> $null
    $found = $LASTEXITCODE -eq 0
    $global:LASTEXITCODE = 0   # "not found" is an answer here, not a failure of the step
    $found
}
function Get-RunEntry { (Get-ItemProperty 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run' -ErrorAction SilentlyContinue).'claude-api-cost' }
function Get-Tray { @(Get-Process claude-api-cost-tray -ErrorAction SilentlyContinue) }
function Test-OurStatusLine { (Test-Path $Settings) -and ((Get-Content $Settings -Raw) -match 'claude-api-cost') }
function Test-SandboxProfile { Test-Path (Join-Path $env:LOCALAPPDATA 'Packages/claude-api-cost.tray') }

function Assert-Installed {
    if (-not (Test-Task)) { throw 'no scheduled task' }
    if (-not (Get-RunEntry)) { throw 'no sign-in entry' }
    Wait-For { (Get-Tray).Count -eq 2 } 'the tray helper and its sandboxed reader'
    if (-not (Test-OurStatusLine)) { throw 'status line not set' }
    if (-not (Test-Path (Join-Path $Data 'launcher.py'))) { throw 'no launcher' }
    Write-Host 'installed: task, sign-in entry, tray (2 processes), status line, launcher'
}

function Assert-Removed {
    $left = @()
    if (Test-Task) { $left += 'scheduled task' }
    if (Get-RunEntry) { $left += 'sign-in entry' }
    if ((Get-Tray).Count) { $left += 'tray processes' }
    if (Test-OurStatusLine) { $left += 'status line setting' }
    if (Test-Path $Data) { $left += "data folder ($((Get-ChildItem -Force $Data).Name -join ', '))" }
    if (Test-SandboxProfile) { $left += 'sandbox profile' }
    if ($left) { throw "left behind: $($left -join '; ')" }
    Write-Host 'removed: task, sign-in entry, tray, status line, data folder, sandbox profile'
}
