$ErrorActionPreference = "Stop"

$root = Split-Path -Parent $PSScriptRoot
$startBat = Join-Path $root "START.bat"
$script:Failures = 0

function Assert-True {
    param(
        [bool]$Condition,
        [string]$Message
    )
    if ($Condition) {
        Write-Host "PASS: $Message"
    } else {
        Write-Host "FAIL: $Message"
        $script:Failures += 1
    }
}

function Invoke-BatchFile {
    param(
        [Parameter(Mandatory = $true)][string]$BatPath,
        [string]$ArgumentString = "",
        [string]$StdinText = "",
        [int]$TimeoutMs = 60000,
        [hashtable]$Environment = $null
    )

    $psi = New-Object System.Diagnostics.ProcessStartInfo
    $psi.FileName = $env:ComSpec
    $psi.UseShellExecute = $false
    $psi.RedirectStandardInput = $true
    $psi.RedirectStandardOutput = $true
    $psi.RedirectStandardError = $true
    $psi.CreateNoWindow = $true
    $commandLine = '"' + $BatPath + '"'
    if ($ArgumentString) {
        $commandLine += ' ' + $ArgumentString
    }
    $psi.Arguments = '/d /s /c "' + $commandLine + '"'
    $psi.WorkingDirectory = Split-Path -Parent $BatPath
    if ($Environment) {
        foreach ($key in $Environment.Keys) {
            $psi.EnvironmentVariables[[string]$key] = [string]$Environment[$key]
        }
    }

    $process = New-Object System.Diagnostics.Process
    $process.StartInfo = $psi
    [void]$process.Start()
    if ($StdinText) {
        $process.StandardInput.Write($StdinText)
    }
    $process.StandardInput.Close()
    $stdoutTask = $process.StandardOutput.ReadToEndAsync()
    $stderrTask = $process.StandardError.ReadToEndAsync()
    if (-not $process.WaitForExit($TimeoutMs)) {
        try { $process.Kill() } catch {}
        throw "Timeout khi chay $BatPath $ArgumentString"
    }
    return [pscustomobject]@{
        ExitCode = $process.ExitCode
        StdOut = $stdoutTask.Result
        StdErr = $stderrTask.Result
    }
}

Assert-True (Test-Path -LiteralPath $startBat) "START.bat ton tai o thu muc goc"

$help = Invoke-BatchFile -BatPath $startBat -ArgumentString "--help"
Assert-True ($help.ExitCode -eq 0) "START.bat --help tra ma 0"
Assert-True ($help.StdOut -match "Cach dung START\.bat") "START.bat --help in huong dan"

$fakeArg = '"C:\nonexistent\cn2yt_fake_file_xyz.txt"'
$fake = Invoke-BatchFile -BatPath $startBat -ArgumentString $fakeArg -StdinText "`r`n"
Assert-True ($fake.ExitCode -eq 2) "File gia khong ton tai tra ma 2"
Assert-True ($fake.StdOut -match "khong phai file ton tai") "File gia bao loi ro rang"
Assert-True ($fake.StdOut -notmatch "BUOC 1/3") "File gia khong tu dong chay batch"

$tempRoot = Join-Path ([System.IO.Path]::GetTempPath()) ("cn2yt_start_test_" + [guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Path $tempRoot | Out-Null
try {
    $copyNoVenv = Join-Path $tempRoot "no_venv"
    New-Item -ItemType Directory -Path $copyNoVenv | Out-Null
    Copy-Item -LiteralPath $startBat -Destination (Join-Path $copyNoVenv "START.bat")
    $noVenv = Invoke-BatchFile -BatPath (Join-Path $copyNoVenv "START.bat") -ArgumentString $fakeArg -StdinText "`r`n"
    Assert-True ($noVenv.ExitCode -eq 1) "Thieu .venv tra ma 1"
    Assert-True ($noVenv.StdOut -match "Khong tim thay Python") "Thieu .venv bao loi ro rang"

    $copyNoConfig = Join-Path $tempRoot "no_config"
    New-Item -ItemType Directory -Path $copyNoConfig | Out-Null
    Copy-Item -LiteralPath $startBat -Destination (Join-Path $copyNoConfig "START.bat")
    $junction = Join-Path $copyNoConfig ".venv"
    New-Item -ItemType Junction -Path $junction -Target (Join-Path $root ".venv") | Out-Null
    $noConfig = Invoke-BatchFile -BatPath (Join-Path $copyNoConfig "START.bat") -ArgumentString $fakeArg -StdinText "`r`n"
    Assert-True ($noConfig.ExitCode -eq 2) "Thieu config/config.yaml tra ma 2"
    Assert-True ($noConfig.StdOut -match "Khong tim thay config") "Thieu config bao loi ro rang"
    cmd /d /c "rmdir `"$junction`"" | Out-Null
} finally {
    if (Test-Path -LiteralPath $tempRoot) {
        Remove-Item -LiteralPath $tempRoot -Recurse -Force
    }
}

if ($script:Failures -gt 0) {
    Write-Host "Co $($script:Failures) test that bai."
    exit 1
}
Write-Host "Tat ca test START.bat deu pass."
exit 0
