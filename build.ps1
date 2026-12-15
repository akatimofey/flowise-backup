<#
.SYNOPSIS
  Builds dist\FlowiseBackup.exe: environment, icon, tests, PyInstaller, smoke test, SHA-256.
.EXAMPLE
  powershell -ExecutionPolicy Bypass -File .\build.ps1
.EXAMPLE
  .\build.ps1 -Python "C:\Python315\python.exe"
#>
param(
    [string]$Python = '',          # interpreter used to create .venv; default: py -3.15
    [switch]$SkipTests,
    [switch]$SkipSmokeTest
)
$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot

function Invoke-Step([string]$Name, [scriptblock]$Block) {
    Write-Host "`n==> $Name" -ForegroundColor Cyan
    & $Block
    if ($LASTEXITCODE -ne 0) { throw "$Name failed (exit $LASTEXITCODE)" }
}

$venvPython = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if (-not (Test-Path $venvPython)) {
    Invoke-Step 'Create virtual environment' {
        if ($Python) { & $Python -m venv .venv } else { & py -3.15 -m venv .venv }
    }
}
Invoke-Step 'Install pinned, hash-verified dependencies' {
    & $venvPython -m pip install --disable-pip-version-check --quiet --require-hashes -r requirements-dev.lock
}
Invoke-Step 'Generate application icon' { & $venvPython tools\make_icon.py }
if (-not $SkipTests) {
    Invoke-Step 'Run automated tests' { & $venvPython -m pytest -q -p no:cacheprovider }
}
Invoke-Step 'Build FlowiseBackup.exe with PyInstaller' {
    & $venvPython -m PyInstaller --noconfirm --clean --log-level WARN --distpath dist --workpath build\pyinstaller packaging\FlowiseBackup.spec
}
$exe = Join-Path $PSScriptRoot 'dist\FlowiseBackup.exe'
if (-not $SkipSmokeTest) {
    Invoke-Step 'Smoke-test the packaged executable' { & (Get-Process -Id $PID).Path -NoProfile -ExecutionPolicy Bypass -File tools\smoke_test.ps1 -Exe $exe }
}
$hash = (Get-FileHash -Algorithm SHA256 $exe).Hash.ToLowerInvariant()
Set-Content -Path "$exe.sha256" -Value "$hash  FlowiseBackup.exe" -Encoding ascii -NoNewline
$size = (Get-Item $exe).Length
Write-Host "`nBuilt $exe"
Write-Host ("Size:    {0:N0} bytes ({1:N1} MB)" -f $size, ($size / 1MB))
Write-Host "SHA-256: $hash"
