<#
  (Re)start the development copy: `python run_dev.py` from <DevHome>\app
  with <DevHome>\venv, in the background, logging to <DevHome>\logs. The
  port comes from app\.env (PORT).

  deploy_dev.ps1 runs this after each deploy; Jenkins' start script runs it
  at logon (-OnlyIfStopped) so the copy comes back after a reboot.
#>
param(
  [string] $DevHome = $env:HRZEST_DEV_HOME,
  [switch] $OnlyIfStopped
)
$ErrorActionPreference = 'Stop'

$app = Join-Path $DevHome 'app'
$python = Join-Path $DevHome 'venv\Scripts\python.exe'
$pidFile = Join-Path $DevHome 'server.pid'
$logs = Join-Path $DevHome 'logs'

if (-not (Test-Path "$app\run_dev.py") -or -not (Test-Path $python) -or -not (Test-Path "$app\.env")) {
  Write-Host "Nothing deployed to $DevHome yet."
  exit 0
}
$port = (Select-String -Path "$app\.env" -Pattern '^\s*PORT\s*=\s*(\d+)' | Select-Object -Last 1).Matches.Groups[1].Value

# What listens on the port: $null when nothing does, else the run_dev.py
# process (ours). A server that was just stopped can hold the port for a
# moment after its process is gone -- that PID no longer resolves, and it
# counts as ours, still shutting down (Exiting). Anything else is another
# program, which this never kills.
function Get-PortServer {
  $owner = Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
  if (-not $owner) { return $null }
  $proc = Get-CimInstance Win32_Process -Filter "ProcessId=$($owner.OwningProcess)"
  if (-not $proc) { return [pscustomobject]@{ ProcessId = $owner.OwningProcess; Exiting = $true } }
  if ($proc.CommandLine -like '*run_dev.py*') { return [pscustomobject]@{ ProcessId = $proc.ProcessId; Exiting = $false } }
  throw "Port $port is taken by another program ($($proc.Name), PID $($owner.OwningProcess))."
}

$listening = Get-PortServer
if ($listening -and $OnlyIfStopped) { Write-Host "Development copy already running on port $port."; exit 0 }

# The server runs as cmd.exe -> venv python.exe (a launcher) -> the real
# python.exe, so stop the whole tree from the cmd.exe we started.
if (Test-Path $pidFile) {
  $wrapper = Get-CimInstance Win32_Process -Filter "ProcessId=$([int](Get-Content $pidFile -Raw))"
  if ($wrapper -and $wrapper.CommandLine -like '*run_dev.py*') {
    Write-Host "Stopping the development copy (PID $($wrapper.ProcessId))"
    & taskkill.exe /T /F /PID $wrapper.ProcessId | Out-Null
  }
}
# Anything of ours still holding the port (e.g. started by hand) goes too;
# one that is already exiting just needs a moment.
for ($i = 0; $i -lt 30; $i++) {
  $listening = Get-PortServer
  if (-not $listening) { break }
  if (-not $listening.Exiting) { & taskkill.exe /T /F /PID $listening.ProcessId | Out-Null }
  Start-Sleep -Milliseconds 500
}
if (Get-PortServer) { throw "Could not stop the development copy on port $port." }

New-Item -ItemType Directory -Force $logs | Out-Null
foreach ($log in 'server.out.log', 'server.err.log') {
  if (Test-Path "$logs\$log") { Move-Item "$logs\$log" "$logs\$log.previous" -Force }
}

# Started by Task Scheduler, not Start-Process: the server must outlive the
# Jenkins build that deploys it (Jenkins kills what a build leaves behind)
# and must not inherit the build's output handles, which would keep the
# build's log stream open. A task's process belongs to neither.
# It used to be started through WMI (Win32_Process.Create), but on this PC
# a WMI-started server was killed silently 5-240 s after starting, from
# 2026-12-03 on (log ending in "^C" or nothing; the same command by hand or
# as a task stays up; the antivirus is the likely cause).
# conhost --headless gives cmd.exe a console without a window. No time
# limit: the copy runs until the next deploy stops it.
$taskName = 'HRZEST development copy'
Stop-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
$cmdArgs = "/d /c `"set PYTHONUTF8=1&& `"$python`" run_dev.py 1>`"$logs\server.out.log`" 2>`"$logs\server.err.log`"`""
$action = New-ScheduledTaskAction -Execute "$env:SystemRoot\System32\conhost.exe" -Argument "--headless cmd.exe $cmdArgs" -WorkingDirectory $app
$settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew
Register-ScheduledTask -TaskName $taskName -Action $action -Settings $settings -Description 'Runs the HRZEST development copy (ci/jenkins/start_dev_server.ps1).' -Force | Out-Null
Start-ScheduledTask -TaskName $taskName
# The pid file names the cmd.exe, as before: stopping its tree stops the server.
$wrapper = $null
for ($i = 0; $i -lt 40 -and -not $wrapper; $i++) {
  Start-Sleep -Milliseconds 250
  $wrapper = Get-CimInstance Win32_Process -Filter "Name='cmd.exe'" |
    Where-Object { $_.CommandLine -like '*run_dev.py*' -and $_.CommandLine -like "*$logs\server.out.log*" } |
    Sort-Object CreationDate -Descending | Select-Object -First 1
}
if (-not $wrapper) { throw "Could not start the development copy (the scheduled task '$taskName' started no server)." }
Set-Content $pidFile $wrapper.ProcessId -NoNewline
Write-Host "Started the development copy on port $port (PID $($wrapper.ProcessId)); logs in $logs"
