#requires -Version 5.1
<#
Install Living Atlas for the current user on Windows.

    tools\install-windows.ps1                       install to %LOCALAPPDATA%\living-atlas
    tools\install-windows.ps1 -Prefix D:\apps\la    install somewhere else
    tools\install-windows.ps1 -NoShortcut           skip the Start Menu and desktop shortcuts

Nothing here needs admin rights. Files are written under your own profile (or
the -Prefix you give), never into Program Files. The engine is copied next to
the app as godot.exe, the import cache is built once (a copy without .godot
cannot resolve class_name globals), a launcher .cmd is written, and shortcuts
point at that launcher. Mirror of tools/install-linux.sh.
#>
[CmdletBinding()]
param(
    [string]$Prefix = '',
    [string]$Godot = $env:GODOT,
    [switch]$NoShortcut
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
if (-not $Prefix) {
    $Prefix = Join-Path $env:LOCALAPPDATA 'living-atlas'
}
$engine = Resolve-GodotBinary -Explicit $Godot -Root $root
if (-not $engine) {
    Write-Host "No Godot binary found. Run tools/fetch_engine.sh (Linux) or download Godot"
    Write-Host "4.7.2 for Windows, then set GODOT or put godot.exe in .tools\."
    exit 2
}

$appDir = Join-Path $Prefix 'app'
$excluded = @('.tools', '.godot', 'build', '.git', 'dist')

Write-Host "installing to $Prefix"
New-Item -ItemType Directory -Force -Path $Prefix | Out-Null
# The marker lets uninstall-windows.ps1 tell its own install from any folder.
Set-Content -LiteralPath (Join-Path $Prefix '.living-atlas-install') -Value 'living-atlas' -Encoding ASCII

if (Get-Command robocopy.exe -ErrorAction SilentlyContinue) {
    & robocopy $root $appDir /E /NFL /NDL /NJH /NJS /XD $excluded | Out-Null
    $copyCode = $LASTEXITCODE
    # robocopy uses 0-7 for success (0 means nothing to copy, 1 means copied).
    if ($copyCode -ge 8) {
        Write-Host "robocopy failed with exit $copyCode" -ForegroundColor Red
        exit 1
    }
}
else {
    New-Item -ItemType Directory -Force -Path $appDir | Out-Null
    Get-ChildItem -LiteralPath $root -Force | Where-Object { $excluded -notcontains $_.Name } | ForEach-Object {
        Copy-Item -LiteralPath $_.FullName -Destination $appDir -Recurse -Force
    }
}
# The unreviewed screenshot folder is local scratch, never installed.
$unreviewed = Join-Path $appDir 'docs\_unreviewed'
if (Test-Path -LiteralPath $unreviewed) {
    Remove-Item -LiteralPath $unreviewed -Recurse -Force
}

Copy-Item -LiteralPath $engine -Destination (Join-Path $Prefix 'godot.exe') -Force
Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'launch-windows.ps1') -Destination (Join-Path $Prefix 'launch.ps1') -Force

Write-Host 'building the import cache (about 10 seconds)'
& (Join-Path $Prefix 'godot.exe') --headless --path $appDir --import
if ($LASTEXITCODE -ne 0) {
    Write-Host "import failed; run $(Join-Path $Prefix 'godot.exe') --headless --path $appDir --import" -ForegroundColor Red
    exit 1
}

$cmdPath = Join-Path $Prefix 'living-atlas.cmd'
$launcher = @'
@echo off
setlocal
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0launch.ps1" -ProjectDir "%~dp0app" %*
exit /b %ERRORLEVEL%
'@
Set-Content -LiteralPath $cmdPath -Value $launcher -Encoding ASCII
Write-Host "launcher: $cmdPath"

if (-not $NoShortcut) {
    $shell = New-Object -ComObject WScript.Shell
    $shortcuts = [System.Collections.Generic.List[string]]::new()
    if ($env:APPDATA) {
        $menuDir = Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs'
        New-Item -ItemType Directory -Force -Path $menuDir | Out-Null
        $shortcuts.Add((Join-Path $menuDir 'Living Atlas.lnk'))
    }
    $desktopDir = [Environment]::GetFolderPath('Desktop')
    if ($desktopDir) {
        $shortcuts.Add((Join-Path $desktopDir 'Living Atlas.lnk'))
    }
    foreach ($shortcutPath in $shortcuts) {
        $shortcut = $shell.CreateShortcut($shortcutPath)
        $shortcut.TargetPath = $cmdPath
        $shortcut.WorkingDirectory = $Prefix
        $shortcut.Description = 'World atlas, museum gallery and cultural-evolution lab'
        $shortcut.WindowStyle = 7
        $shortcut.Save()
        Write-Host "shortcut: $shortcutPath"
    }
}

Write-Host "installed. start it with: $cmdPath"
