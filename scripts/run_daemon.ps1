$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$python = Join-Path $root ".venv\Scripts\python.exe"

if (-not (Test-Path -LiteralPath $python)) {
    throw "Khong tim thay $python. Tao venv va cai requirements truoc."
}

Set-Location -LiteralPath $root
& $python -m cn2yt run --daemon
exit $LASTEXITCODE
