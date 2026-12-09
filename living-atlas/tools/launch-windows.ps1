#requires -Version 5.1
<#
Start Living Atlas in a native window on Windows.

    tools\launch-windows.ps1                  normal start (Forward+)
    tools\launch-windows.ps1 -Compatibility   start straight in Compatibility
    tools\launch-windows.ps1 -- --shot=C:\tmp\a.png --shot-view=globe

Forward+ is tried first. If the process exits with an error during its first
six seconds, the failure is logged and the app starts again with the
Compatibility renderer, which the app detects and switches to the reduced
profile by itself. Mirror of tools/launch.sh. No admin rights are needed.

-ProjectDir points at a project copy other than this checkout. The installed
launcher (tools/install-windows.ps1) uses it.
#>
[CmdletBinding()]
param(
    [string]$ProjectDir = '',
    [string]$Godot = $env:GODOT,
    [switch]$Compatibility,
    [Parameter(ValueFromRemainingArguments = $true)][string[]]$AppArgs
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

if (-not $ProjectDir) {
    $ProjectDir = Split-Path -Parent $PSScriptRoot
}
if (-not (Test-Path -LiteralPath (Join-Path $ProjectDir 'project.godot'))) {
    Write-Host "No project.godot in $ProjectDir." -ForegroundColor Red
    exit 2
}

$engine = Resolve-GodotBinary -Explicit $Godot -Root $ProjectDir
if (-not $engine) {
    Write-Host "No Godot binary found." -ForegroundColor Red
    Write-Host "Set GODOT, put godot.exe in .tools\, or download Godot 4.7.2 for Windows"
    Write-Host "from https://godotengine.org/download (tools/fetch_engine.sh fetches the Linux build)."
    exit 2
}

$logDir = Join-Path $env:LOCALAPPDATA 'living-atlas'
New-Item -ItemType Directory -Force -Path $logDir | Out-Null
$logPath = Join-Path $logDir 'launch.log'

function Write-LaunchLog {
    param([string]$Message)
    $line = '{0} {1}' -f (Get-Date).ToString('s'), $Message
    Add-Content -LiteralPath $logPath -Value $line
    Write-Host $Message
}

$extra = @()
if ($AppArgs) {
    $extra = @($AppArgs)
}

if ($Compatibility) {
    Write-LaunchLog 'start: compatibility renderer'
    $compatArgs = @('--path', $ProjectDir, '--rendering-method', 'gl_compatibility') + $extra
    $process = Start-Process -FilePath $engine -ArgumentList $compatArgs -WorkingDirectory $ProjectDir -PassThru
    $process.WaitForExit()
    exit $process.ExitCode
}

Write-LaunchLog 'start: forward_plus'
$forwardArgs = @('--path', $ProjectDir, '--rendering-method', 'forward_plus') + $extra
$process = Start-Process -FilePath $engine -ArgumentList $forwardArgs -WorkingDirectory $ProjectDir -PassThru
Start-Sleep -Seconds 6
$process.Refresh()

if (-not $process.HasExited) {
    $process.WaitForExit()
    exit $process.ExitCode
}

if ($process.ExitCode -eq 0) {
    # The window opened and was closed normally within the first seconds.
    exit 0
}

Write-LaunchLog ('Forward+ start failed with exit {0}. Retrying with Compatibility.' -f $process.ExitCode)
$fallbackArgs = @('--path', $ProjectDir, '--rendering-method', 'gl_compatibility') + $extra
$fallback = Start-Process -FilePath $engine -ArgumentList $fallbackArgs -WorkingDirectory $ProjectDir -PassThru
$fallback.WaitForExit()
exit $fallback.ExitCode
