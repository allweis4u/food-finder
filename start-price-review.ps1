$ErrorActionPreference = 'Stop'
$workerPython = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $workerPython)) {
    $workerPython = (Get-Command python.exe -ErrorAction Stop).Source
}
Start-Process -FilePath $workerPython -WorkingDirectory $PSScriptRoot -ArgumentList 'price_review_worker.py' -WindowStyle Hidden
