# Othex Mesh Bridge: install the per-user logon task and Start/Stop shortcuts.
# Run from the bridge folder:  powershell -NoProfile -ExecutionPolicy Bypass -File install.ps1
# Undo:                        powershell -NoProfile -ExecutionPolicy Bypass -File install.ps1 -Undo
param([switch]$Undo, [string]$Python = "")
$ErrorActionPreference = "Stop"
$dir = Split-Path -Parent $MyInvocation.MyCommand.Path
$task = "Othex Mesh Bridge"
$me = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
$menu = Join-Path $env:APPDATA "Microsoft\Windows\Start Menu\Programs\Othex Mesh Bridge"
if ($Undo) {
  Stop-ScheduledTask -TaskName $task -ErrorAction SilentlyContinue
  Unregister-ScheduledTask -TaskName $task -Confirm:$false -ErrorAction SilentlyContinue
  if (Test-Path $menu) { Remove-Item -Recurse -Force $menu }
  Remove-NetFirewallRule -DisplayName $task -ErrorAction SilentlyContinue
  Remove-Item (Join-Path $dir "install.json") -ErrorAction SilentlyContinue
  "removed task, shortcuts and firewall rule (files in $dir left in place)"
  exit 0
}
if (-not $Python) {
  $Python = Join-Path $env:LOCALAPPDATA "Programs\Python\Python313\pythonw.exe"
}
if (-not (Test-Path $Python)) { throw "pythonw.exe not found at $Python (pass -Python)" }
$Python = (Resolve-Path $Python).Path
$PythonConsole = Join-Path (Split-Path -Parent $Python) "python.exe"
if (-not (Test-Path $PythonConsole)) { throw "python.exe not found next to $Python (needed for pairing)" }
if (-not (Test-Path (Join-Path $dir "config.json"))) {
  Copy-Item (Join-Path $dir "config.example.json") (Join-Path $dir "config.json")
}
New-Item -ItemType Directory -Force -Path (Join-Path $dir "logs") | Out-Null
$script = Join-Path $dir "othex_radio_link.py"
$cfg = Join-Path $dir "config.json"
$action = New-ScheduledTaskAction -Execute $Python -Argument "`"$script`" --config `"$cfg`"" -WorkingDirectory $dir
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $me
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
  -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) `
  -MultipleInstances IgnoreNew
$principal = New-ScheduledTaskPrincipal -UserId $me -LogonType Interactive -RunLevel Limited
Register-ScheduledTask -TaskName $task -Action $action -Trigger $trigger -Settings $settings -Principal $principal -Force | Out-Null
# Record what was installed; pair.ps1 and stop.ps1 read it (never guess the interpreter)
@{ task = $task; python = $Python; python_console = $PythonConsole; script = $script; config = $cfg } |
  ConvertTo-Json | Set-Content -Encoding UTF8 (Join-Path $dir "install.json")

# Shortcuts: Start, Stop, Status (log)
New-Item -ItemType Directory -Force -Path $menu | Out-Null
$ws = New-Object -ComObject WScript.Shell
function Link($name, $target, $arguments) {
  $s = $ws.CreateShortcut((Join-Path $menu "$name.lnk"))
  $s.TargetPath = $target; $s.Arguments = $arguments; $s.WorkingDirectory = $dir; $s.WindowStyle = 7; $s.Save()
}
$ps = "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe"
$psArgs = "-NoProfile -ExecutionPolicy Bypass"
Link "Start Othex Mesh Bridge" $ps "$psArgs -WindowStyle Hidden -Command Start-ScheduledTask -TaskName '$task'"
Link "Stop Othex Mesh Bridge" $ps "$psArgs -WindowStyle Hidden -File `"$dir\stop.ps1`""
Link "Pair radio" $ps "$psArgs -File `"$dir\pair.ps1`""
$pl = $ws.CreateShortcut((Join-Path $menu "Pair radio.lnk")); $pl.WindowStyle = 1; $pl.Save()
Link "Othex Mesh Bridge log" "$env:SystemRoot\notepad.exe" "`"$dir\logs\link.log`""

# Firewall: allow only the server on the bridge port (needs an elevated shell; skipped otherwise)
try {
  $port = (Get-Content $cfg -Raw | ConvertFrom-Json).port
  $allow = (Get-Content $cfg -Raw | ConvertFrom-Json).allow
  Remove-NetFirewallRule -DisplayName $task -ErrorAction SilentlyContinue
  New-NetFirewallRule -DisplayName $task -Direction Inbound -Action Allow -Protocol TCP -LocalPort $port `
    -RemoteAddress $allow -Program $Python -Profile Any | Out-Null
  "firewall rule added (TCP $port from $($allow -join ','))"
} catch { "firewall rule NOT added (run elevated once): $_" }
"installed task '$task' and shortcuts in $menu"
