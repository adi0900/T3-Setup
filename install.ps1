# cswitch installer for Windows: automatic Claude account switching for T3 Code.
#   irm https://raw.githubusercontent.com/adi0900/T3-Setup/main/install.ps1 | iex
# Safe to run again at any time: finished steps are skipped.
$ErrorActionPreference = "Stop"

function B($m) { Write-Host ""; Write-Host $m -ForegroundColor White }
function Ok($m) { Write-Host "  OK $m" -ForegroundColor Green }
function Stop2($m) { Write-Host ""; Write-Host "  X $m" -ForegroundColor Red; exit 1 }

$APP = Join-Path $env:APPDATA "ClaudeSwitch"
$BIN = Join-Path $env:USERPROFILE ".local\bin"
$REPO_RAW = "https://raw.githubusercontent.com/adi0900/T3-Setup/main"

B "1/6  Checking this PC"
if (-not $IsWindows -and $env:OS -ne "Windows_NT") { Stop2 "cswitch only works on Windows from this installer (macOS: use install.sh)." }
$PY = (Get-Command python -ErrorAction SilentlyContinue).Source
if (-not $PY) { $PY = (Get-Command py -ErrorAction SilentlyContinue).Source }
if (-not $PY) { Stop2 "Python 3 is missing. Install it from https://www.python.org/downloads/ (check 'Add to PATH'), then run this installer again." }
& $PY -c 1 2>$null
if (-not (Test-Path "$env:USERPROFILE\.t3\userdata\settings.json")) { Stop2 "T3 Code isn't set up yet. Download it from https://t3.codes, open it once, then run this installer again." }
Ok "Windows, Python 3 and T3 Code found"

B "2/6  Claude Code"
if (-not (Get-Command claude -ErrorAction SilentlyContinue) -and -not (Test-Path "$env:USERPROFILE\.local\bin\claude.exe")) {
  Write-Host "  Installing Claude Code (Anthropic's official installer)..."
  irm https://claude.ai/install.ps1 | iex
}
Ok "Claude Code installed"

B "3/6  Installing cswitch"
New-Item -ItemType Directory -Force -Path $APP, $BIN | Out-Null
Invoke-WebRequest "$REPO_RAW/cswitch.py" -OutFile "$APP\cswitch.py"
$PYQ = $PY.Replace('"', '\"')
@"
@echo off
"$PYQ" "%APPDATA%\ClaudeSwitch\cswitch.py" %*
"@ | Set-Content -Path "$BIN\cswitch.cmd" -Encoding ASCII
$env:Path = "$BIN;$env:Path"
if (-not ( Get-Command cswitch -ErrorAction SilentlyContinue)) {
  $userPath = [Environment]::GetEnvironmentVariable("Path", "User")
  if ($userPath -notlike "*$BIN*") { [Environment]::SetEnvironmentVariable("Path", "$userPath;$BIN", "User") }
}
Ok "cswitch command installed"

B "4/6  Your Claude accounts"
if (& $PY "$APP\cswitch.py" init) { }
else {
  Write-Host "  Sign in with your FIRST Claude account (a browser window will open)."
  & claude auth login
  & $PY "$APP\cswitch.py" init
}
$n = 0
try { $n = (Get-Content "$APP\state.json" -Raw | ConvertFrom-Json).accounts.PSObject.Properties.Count } catch {}
if ($n -lt 2) {
  $a = Read-Host "  Add your SECOND Claude account now? [Y/n]"
  if ($a -notmatch "^[Nn]?$" -or $a -eq "") { & $PY "$APP\cswitch.py" login "acct2" }
}
try { $n = (Get-Content "$APP\state.json" -Raw | ConvertFrom-Json).accounts.PSObject.Properties.Count } catch {}
if ($n -ge 2) { Ok "$n accounts ready" } else { Write-Host "  ! Only 1 account so far. Add one later with:  cswitch login acct2" }

B "5/6  Background job (starts at logon, idles while T3 is closed)"
$action = New-ScheduledTaskAction -Execute $PY -Argument "`"$APP\cswitch.py`" watch"
$trigger = New-ScheduledTaskTrigger -AtLogOn
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 3
if (Get-ScheduledTask -TaskName "cswitch" -ErrorAction SilentlyContinue) { Unregister-ScheduledTask -TaskName "cswitch" -Confirm:$false }
Register-ScheduledTask -TaskName "cswitch" -Action $action -Trigger $trigger -Settings $settings -Description "cswitch: Claude account rotation for T3 Code" | Out-Null
Start-ScheduledTask -TaskName "cswitch"
Ok "scheduled task 'cswitch' running"

B "6/6  Let cswitch move threads that are already open"
if (Test-Path "$APP\t3token.json") { Ok "already approved" }
else {
  Write-Host "  A T3 page will open in your browser: click Approve and choose Full access."
  & $PY "$APP\cswitch.py" connect
}

B "Done"
& $PY "$APP\cswitch.py" status 2>$null | Select-Object -First 8
Write-Host @"

  You don't need to do anything else. While T3 is open, cswitch checks every 2 minutes and
  moves your work to another account before one runs out.

  Useful commands (open a NEW terminal first):
    cswitch status            see every account's usage
    cswitch login acct3       add another account
    cswitch uninstall         remove cswitch
"@
