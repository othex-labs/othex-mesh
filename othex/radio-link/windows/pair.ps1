# Pair this computer with the radio (one time). Stops the bridge, pairs, and
# starts the bridge again only when pairing succeeded.
$dir = Split-Path -Parent $MyInvocation.MyCommand.Path
$task = "Othex Mesh Bridge"
function Finish($code) { Read-Host "Press Enter to close" | Out-Null; exit $code }

# Use the interpreter the installer recorded (console python.exe, so the PIN prompt works)
$py = $null
$installFile = Join-Path $dir "install.json"
if (Test-Path $installFile) {
  try { $py = (Get-Content $installFile -Raw | ConvertFrom-Json).python_console } catch { $py = $null }
}
if (-not $py) {
  $t = Get-ScheduledTask -TaskName $task -ErrorAction SilentlyContinue
  if ($t) { $py = Join-Path (Split-Path -Parent ($t.Actions[0].Execute.Trim('"'))) "python.exe" }
}
if (-not $py -or -not (Test-Path $py)) {
  Write-Host "Cannot find the Python the bridge was installed with. Run install.ps1 first."
  Finish 2
}

Write-Host "Othex Mesh Bridge - pair the radio"
Write-Host "Make sure no phone is connected to the radio. Its screen shows the PIN."
& (Join-Path $dir "stop.ps1")
Start-Sleep 2
& $py (Join-Path $dir "othex_radio_link.py") --config (Join-Path $dir "config.json") --pair
$code = $LASTEXITCODE
if ($code -eq 0) {
  Start-ScheduledTask -TaskName $task
  Write-Host "Paired. The bridge is running again."
} else {
  Write-Host "Pairing did not succeed (code $code). The bridge is stopped."
  Write-Host "Run Pair radio again, or Start Othex Mesh Bridge to run it as it was."
}
Finish $code
