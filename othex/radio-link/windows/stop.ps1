# Stop the Othex Mesh Bridge task, then any bridge process it left behind.
# Only a process running the installed interpreter on this folder's
# othex_radio_link.py is stopped; other Python programs and bridges are left alone.
$dir = Split-Path -Parent $MyInvocation.MyCommand.Path
$task = "Othex Mesh Bridge"
$python = $null
$script = Join-Path $dir "othex_radio_link.py"
$installFile = Join-Path $dir "install.json"
if (Test-Path $installFile) {
  try {
    $inst = Get-Content $installFile -Raw | ConvertFrom-Json
    $python = $inst.python
    if ($inst.script) { $script = $inst.script }
  } catch { $python = $null }
}
$t = Get-ScheduledTask -TaskName $task -ErrorAction SilentlyContinue
if (-not $python -and $t) { $python = $t.Actions[0].Execute }
Stop-ScheduledTask -TaskName $task -ErrorAction SilentlyContinue
if (-not $python) {
  Write-Host "Installed interpreter not known (run install.ps1); only the task was stopped."
  exit 0
}
$python = $python.Trim('"')
$quotedScript = '"' + $script + '"'
Start-Sleep -Milliseconds 500
$exeName = Split-Path -Leaf $python
Get-CimInstance Win32_Process -Filter "Name = '$exeName'" -ErrorAction SilentlyContinue |
  Where-Object {
    $_.ExecutablePath -and $_.CommandLine -and
    [string]::Equals($_.ExecutablePath, $python, [StringComparison]::OrdinalIgnoreCase) -and
    $_.CommandLine.IndexOf($quotedScript, [StringComparison]::OrdinalIgnoreCase) -ge 0
  } |
  ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
exit 0
