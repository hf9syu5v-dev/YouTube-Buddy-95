$ErrorActionPreference = 'Stop'
$testPath  = Join-Path $PSScriptRoot 'test_yt_sub.py'
$buddyPath = Join-Path $PSScriptRoot 'yt_buddy.py'
Write-Host "Running v6.0 sandbox-verified test suite..." -ForegroundColor Cyan
python $testPath
if ($LASTEXITCODE -ne 0) { throw "Tests failed!" }
Write-Host "Launching YouTube Buddy 95 (Python v6.0)..." -ForegroundColor Green
$pyw = Get-Command pythonw -ErrorAction SilentlyContinue
if ($pyw) { Start-Process $pyw.Source -ArgumentList "`"$buddyPath`"" }
else { python $buddyPath }