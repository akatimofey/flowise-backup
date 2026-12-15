<#
.SYNOPSIS
  Smoke-tests the packaged FlowiseBackup.exe on Windows.
.DESCRIPTION
  1. Static checks: x64 PE, GUI subsystem (no console), version resource, asInvoker manifest, no UPX.
  2. Offline self-test: runs a full backup through the real GUI against synthetic data.
  3. Normal launch: the main window appears with no console, then closes cleanly.
  Nothing is sent over the network.
#>
param(
    [string]$Exe = (Join-Path $PSScriptRoot '..\dist\FlowiseBackup.exe'),
    [string]$ExpectedVersion = '1.0.0-alpha.1'
)
$ErrorActionPreference = 'Stop'
$exePath = (Resolve-Path $Exe).Path
$failures = @()
function Stop-Tree([int]$Id) { & taskkill.exe /T /F /PID $Id 2>&1 | Out-Null }
function Check([string]$Name, [bool]$Ok, [string]$Detail = '') {
    if ($Ok) { Write-Host "  [PASS] $Name $Detail" -ForegroundColor Green }
    else { Write-Host "  [FAIL] $Name $Detail" -ForegroundColor Red; $script:failures += $Name }
}

Write-Host "Smoke test: $exePath"
Write-Host 'Static checks'
$stream = [IO.File]::OpenRead($exePath)
$reader = New-Object IO.BinaryReader($stream)
try {
    $stream.Seek(0x3C, 'Begin') | Out-Null; $pe = $reader.ReadInt32()
    $stream.Seek($pe + 4, 'Begin') | Out-Null; $machine = $reader.ReadUInt16()
    $sectionCount = $reader.ReadUInt16()
    $stream.Seek($pe + 20, 'Begin') | Out-Null; $optionalSize = $reader.ReadUInt16()
    $stream.Seek($pe + 24 + 68, 'Begin') | Out-Null; $subsystem = $reader.ReadUInt16()
    $sections = @()
    for ($i = 0; $i -lt $sectionCount; $i++) {
        $stream.Seek($pe + 24 + $optionalSize + 40 * $i, 'Begin') | Out-Null
        $sections += [Text.Encoding]::ASCII.GetString($reader.ReadBytes(8)).TrimEnd([char]0)
    }
} finally { $reader.Close() }
Check 'x64 executable' ($machine -eq 0x8664) ('(machine 0x{0:X})' -f $machine)
Check 'windowed, no console subsystem' ($subsystem -eq 2) "(subsystem $subsystem)"
$info = (Get-Item $exePath).VersionInfo
Check 'version metadata' ($info.ProductVersion -eq $ExpectedVersion -and $info.FileVersion -eq $ExpectedVersion) "($($info.ProductName) $($info.ProductVersion))"
$text = [Text.Encoding]::ASCII.GetString([IO.File]::ReadAllBytes($exePath))
Check 'runs without administrator rights (asInvoker)' ($text.Contains('level="asInvoker"'))
Check 'no UPX compression' (-not ($sections | Where-Object { $_ -like 'UPX*' })) "(sections: $($sections -join ', '))"

Write-Host 'Offline GUI self-test'
$report = Join-Path ([IO.Path]::GetTempPath()) ("FlowiseBackup-smoke-{0}.json" -f [guid]::NewGuid().ToString('N'))
$proc = Start-Process -FilePath $exePath -ArgumentList @('--self-test', '--report', "`"$report`"") -PassThru
if (-not $proc.WaitForExit(120000)) { Stop-Tree $proc.Id; Check 'self-test finished' $false '(timeout)' }
else {
    Check 'self-test exit code 0' ($proc.ExitCode -eq 0) "(exit $($proc.ExitCode))"
    if (Test-Path $report) {
        $result = Get-Content $report -Raw | ConvertFrom-Json
        Remove-Item $report -Force
        Check 'self-test ran frozen executable' ($result.frozen -eq $true)
        foreach ($p in $result.checks.PSObject.Properties) { Check "self-test: $($p.Name)" ([bool]$p.Value) }
    } else { Check 'self-test report written' $false }
}

Write-Host 'Normal launch'
$parent = Start-Process -FilePath $exePath -PassThru
$window = $null
$deadline = (Get-Date).AddSeconds(30)
while ((Get-Date) -lt $deadline -and -not $window) {
    Start-Sleep -Milliseconds 500
    $ids = @($parent.Id) + @(Get-CimInstance Win32_Process -Filter "ParentProcessId=$($parent.Id)" | ForEach-Object ProcessId)
    $window = Get-Process -Id $ids -ErrorAction SilentlyContinue | Where-Object { $_.MainWindowTitle -eq 'Flowise Backup' } | Select-Object -First 1
}
Check 'main window "Flowise Backup" appears' ($null -ne $window)
if ($window) {
    $allIds = @($parent.Id) + @(Get-CimInstance Win32_Process -Filter "ParentProcessId=$($parent.Id)" | ForEach-Object ProcessId)
    $consoles = @(Get-CimInstance Win32_Process | Where-Object { $_.Name -eq 'conhost.exe' -and $allIds -contains $_.ParentProcessId })
    Check 'no console window' ($consoles.Count -eq 0)
    Start-Sleep -Seconds 2
    $window.Refresh()
    Check 'window responsive' ($window.Responding)
    $window.CloseMainWindow() | Out-Null
}
if (-not $parent.WaitForExit(20000)) { Stop-Tree $parent.Id; Check 'closes cleanly' $false '(had to be killed)' }
else { Check 'closes cleanly' ($parent.ExitCode -eq 0) "(exit $($parent.ExitCode))" }

if ($failures.Count) { Write-Host "Smoke test FAILED: $($failures -join ', ')" -ForegroundColor Red; exit 1 }
Write-Host 'Smoke test passed.' -ForegroundColor Green
exit 0
