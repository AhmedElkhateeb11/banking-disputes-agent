# Prepare the workbench for one test participant. See docs/human_tests/README.md.
# With -Timed: the five cases for timing P5.
param([switch]$Timed)
Set-Location (Join-Path $PSScriptRoot '..\..')
$env:FAULTS_ENABLED = '1'
$env:FAULT_ADMIN_KEY = [guid]::NewGuid().ToString('N')  # only for this run
docker compose up --build --wait ui
if ($LASTEXITCODE) { Write-Host 'The workbench did not start. Is Docker Desktop running?'; exit 1 }
$command = if ($Timed) { 'python', '-m', 'scripts.human.session', 'timed' } else { @() }
docker compose --profile session run --build --rm session @command
exit $LASTEXITCODE
