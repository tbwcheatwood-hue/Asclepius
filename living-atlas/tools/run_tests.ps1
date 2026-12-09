#requires -Version 5.1
<#
Run the headless test suite on Windows.

    tools\run_tests.ps1
    tools\run_tests.ps1 -Godot "C:\Program Files\Godot\godot.exe"

The suite is a SceneTree script, so it needs no editor and no add-on.
Exit code 0 means every check passed. Mirror of tools/run_tests.sh.
#>
[CmdletBinding()]
param(
    [string]$Godot = $env:GODOT
)

$ErrorActionPreference = 'Stop'

function Resolve-GodotBinary {
    param([string]$Explicit, [string]$Root)

    if ($Explicit -and (Test-Path -LiteralPath $Explicit)) {
        return (Resolve-Path -LiteralPath $Explicit).Path
    }
    $candidates = [System.Collections.Generic.List[string]]::new()
    $candidates.Add((Join-Path $Root '.tools\godot.exe'))
    $candidates.Add((Join-Path $Root '.tools\Godot_v4.7.2-stable_win64.exe'))
    if ($env:ProgramFiles) {
        $candidates.Add((Join-Path $env:ProgramFiles 'Godot\godot.exe'))
    }
    if (${env:ProgramFiles(x86)}) {
        $candidates.Add((Join-Path ${env:ProgramFiles(x86)} 'Godot\godot.exe'))
    }
    if ($env:LOCALAPPDATA) {
        $candidates.Add((Join-Path $env:LOCALAPPDATA 'Programs\Godot\godot.exe'))
    }
    foreach ($candidate in $candidates) {
        if (Test-Path -LiteralPath $candidate) {
            return $candidate
        }
    }
    $found = Get-Command godot -ErrorAction SilentlyContinue
    if ($found) {
        return $found.Source
    }
    return ''
}

$root = Split-Path -Parent $PSScriptRoot
$engine = Resolve-GodotBinary -Explicit $Godot -Root $root
if (-not $engine) {
    Write-Host "No Godot binary found." -ForegroundColor Red
    Write-Host "Set GODOT, put godot.exe in .tools\, or download Godot 4.7.2 for Windows"
    Write-Host "from https://godotengine.org/download (tools/fetch_engine.sh fetches the Linux build)."
    exit 2
}

Write-Host "engine: $engine"
Push-Location $root
try {
    & $engine --headless --path . --script res://src/tests/test_runner.gd
    $code = $LASTEXITCODE
    Write-Host "test exit status: $code"
    exit $code
}
finally {
    Pop-Location
}
