$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$taskPython = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $taskPython)) {
    throw 'Please follow README.md to create .venv and install requirements.txt first.'
}
& (Join-Path $PSScriptRoot 'start-price-review.ps1')
& $taskPython -m uvicorn app.main:app --host 127.0.0.1 --port 8002
