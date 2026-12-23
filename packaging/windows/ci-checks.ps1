# Checks shared by the CI steps that install and remove claude-api-cost for real.
$ErrorActionPreference = 'Stop'
$Data = Join-Path $env:LOCALAPPDATA 'claude-api-cost'
$Settings = Join-Path $env:USERPROFILE '.claude/settings.json'

# What a failed wait needs to explain itself: the job's last result and what is in the data folder.
function Show-Diagnostics {
    Write-Host '--- diagnostics ---'
    schtasks /Query /TN 'claude-api-cost refresh' /V /FO LIST 2>&1 | Out-Host
    $global:LASTEXITCODE = 0
    if (Test-Path $Data) { Get-ChildItem -Force $Data | Format-Table Mode, Length, LastWriteTime, Name | Out-Host } else { Write-Host "no $Data" }
    Get-Process claude-api-cost-tray, claude-api-cost-job, pythonw -ErrorAction SilentlyContinue | Format-Table Id, ProcessName | Out-Host
    if (Test-Path (Join-Path $Data 'last_error.txt')) { Get-Content (Join-Path $Data 'last_error.txt') }
    Write-Host '--- end of diagnostics ---'
}

function Wait-For([scriptblock]$Condition, [string]$What, [int]$Seconds = 90) {
    $deadline = (Get-Date).AddSeconds($Seconds)
    while ((Get-Date) -lt $deadline) {
        if (& $Condition) { Write-Host "ok: $What"; return }
        Start-Sleep 3
    }
    Show-Diagnostics
    throw "timed out waiting for $What"
}

# Before a step edits the job's scripts: a refresh started by `start` may still be running, and a
# refresh rewrites those scripts to the current version (that is how updates reach them), which
# would undo the edit. So pause the task and wait until nothing of the job is running.
function Suspend-Job {
    schtasks /Change /TN 'claude-api-cost refresh' /DISABLE | Out-Null
    Wait-For { -not @(Get-CimInstance Win32_Process -Filter "Name='pythonw.exe' OR Name='claude-api-cost-job.exe'" |
                     Where-Object { $_.CommandLine -like '*claude-api-cost*' }).Count } 'the running refresh to finish' 120
}
function Resume-Job { schtasks /Change /TN 'claude-api-cost refresh' /ENABLE | Out-Null }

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
    foreach ($f in 'claude-api-cost-job.exe', 'cleanup.ps1') { if (-not (Test-Path (Join-Path $Data $f))) { throw "no $f" } }
    if (Test-Path (Join-Path $Data 'launcher.vbs')) { throw 'the old VBScript launcher is still there' }
    $run = (Get-ScheduledTask 'claude-api-cost refresh').Actions[0].Execute
    if ($run -ne (Join-Path $Data 'claude-api-cost-job.exe')) { throw "the task runs $run" }
    Write-Host 'installed: task, sign-in entry, tray (2 processes), status line, launcher'
}

# -WithoutPython: Python was gone, so the PowerShell clean-up ran, which leaves Claude Code's settings.json alone.
function Assert-Removed([switch]$WithoutPython) {
    $left = @()
    if (Test-Task) { $left += 'scheduled task' }
    if (Get-RunEntry) { $left += 'sign-in entry' }
    if ((Get-Tray).Count) { $left += 'tray processes' }
    if (-not $WithoutPython -and (Test-OurStatusLine)) { $left += 'status line setting' }
    if (Test-Path $Data) { $left += "data folder ($((Get-ChildItem -Force $Data).Name -join ', '))" }
    if (Test-SandboxProfile) { $left += 'sandbox profile' }
    if ($left) { throw "left behind: $($left -join '; ')" }
    Write-Host 'removed: task, sign-in entry, tray, status line, data folder, sandbox profile'
}

# A control for the self-test's icon check: whether this computer lets another program (this PowerShell)
# add a notification-area icon, with the same Windows call. Tells a fault in the tray from a runner without one.
function Test-NotifyIcon {
    Add-Type -AssemblyName System.Windows.Forms, System.Drawing
    if (-not ('CiIcon' -as [type])) {
        Add-Type @"
using System; using System.Runtime.InteropServices;
public static class CiIcon {
  [StructLayout(LayoutKind.Sequential, CharSet=CharSet.Unicode)] public struct Data {
    public int Size; public IntPtr Window; public uint Id, Flags, Message; public IntPtr Icon;
    [MarshalAs(UnmanagedType.ByValTStr, SizeConst=128)] public string Tip; public uint State, StateMask;
    [MarshalAs(UnmanagedType.ByValTStr, SizeConst=256)] public string Info; public uint Version;
    [MarshalAs(UnmanagedType.ByValTStr, SizeConst=64)] public string InfoTitle; public uint InfoFlags; public Guid Item; public IntPtr BalloonIcon;
  }
  [DllImport("shell32.dll", CharSet=CharSet.Unicode)] static extern bool Shell_NotifyIconW(uint message, ref Data data);
  public static bool Try(IntPtr window, IntPtr icon) {
    var d = new Data { Window = window, Id = 98, Flags = 6, Icon = icon, Tip = "control" };
    d.Size = Marshal.SizeOf(typeof(Data));
    bool added = Shell_NotifyIconW(0, ref d);
    if (added) Shell_NotifyIconW(2, ref d);
    return added;
  }
}
"@
    }
    $form = New-Object System.Windows.Forms.Form
    try {
        foreach ($i in 1..5) {
            if ([CiIcon]::Try($form.Handle, [System.Drawing.SystemIcons]::Application.Handle)) { return $true }
            Start-Sleep 1
        }
        return $false
    } finally { $form.Dispose() }
}
