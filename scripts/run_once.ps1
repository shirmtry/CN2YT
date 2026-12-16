param(
    [int]$Limit = 0
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$python = Join-Path $root ".venv\Scripts\python.exe"

if (-not (Test-Path -LiteralPath $python)) {
    throw "Khong tim thay $python. Tao venv va cai requirements truoc."
}

Set-Location -LiteralPath $root
$arguments = @("-m", "cn2yt", "run", "--once")
if ($Limit -gt 0) {
    $arguments += @("--limit", "$Limit")
}

& $python @arguments
exit $LASTEXITCODE
