#requires -Version 5.1
<#
Remove a user-level install made by tools/install-windows.ps1.

    tools\uninstall-windows.ps1                 remove the default install
    tools\uninstall-windows.ps1 -Prefix D:\apps\la
    tools\uninstall-windows.ps1 -Force          remove a prefix without an install marker
    tools\uninstall-windows.ps1 -Purge          also delete learner data

Learner data (settings, saved state, exports) lives in
%APPDATA%\Godot\app_userdata\Living Atlas, outside the install prefix, and is
kept by default. Mirror of tools/uninstall-linux.sh.
#>
[CmdletBinding()]
param(
    [string]$Prefix = '',
    [switch]$Force,
    [switch]$Purge
)

$ErrorActionPreference = 'Stop'

if (-not $Prefix) {
    $Prefix = Join-Path $env:LOCALAPPDATA 'living-atlas'
}
$Prefix = [System.IO.Path]::GetFullPath($Prefix)
$marker = Join-Path $Prefix '.living-atlas-install'

# A prefix that is already gone is not an error: -Purge after an uninstall must
# still be able to remove the learner data.
if ((Test-Path -LiteralPath $Prefix) -and -not (Test-Path -LiteralPath $marker) -and -not $Force) {
    Write-Host "refusing to remove $Prefix : no .living-atlas-install file." -ForegroundColor Red
    Write-Host 'That path was not made by tools/install-windows.ps1. Use -Force if you are sure.'
    exit 2
}

# Remove only the entries this installer writes, never an arbitrary tree.
foreach ($name in @('app', 'godot.exe', 'launch.ps1', 'living-atlas.cmd', '.living-atlas-install')) {
    $path = Join-Path $Prefix $name
    if (Test-Path -LiteralPath $path) {
        Remove-Item -LiteralPath $path -Recurse -Force
    }
}

# Shortcuts are removed only when they point at this prefix, so uninstalling a
# second copy does not take the first copy's entries with it.
$shell = New-Object -ComObject WScript.Shell
$shortcuts = [System.Collections.Generic.List[string]]::new()
if ($env:APPDATA) {
    $shortcuts.Add((Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs\Living Atlas.lnk'))
}
$desktopDir = [Environment]::GetFolderPath('Desktop')
if ($desktopDir) {
    $shortcuts.Add((Join-Path $desktopDir 'Living Atlas.lnk'))
}
foreach ($shortcutPath in $shortcuts) {
    if (-not (Test-Path -LiteralPath $shortcutPath)) {
        continue
    }
    try {
        $target = $shell.CreateShortcut($shortcutPath).TargetPath
        if ($target -and $target.StartsWith($Prefix, [System.StringComparison]::OrdinalIgnoreCase)) {
            Remove-Item -LiteralPath $shortcutPath -Force
            Write-Host "removed $shortcutPath"
        }
    }
    catch {
        Write-Host "could not inspect $shortcutPath ; left it in place"
    }
}

$dataDir = Join-Path $env:APPDATA 'Godot\app_userdata\Living Atlas'
if ($Purge) {
    if (Test-Path -LiteralPath $dataDir) {
        Remove-Item -LiteralPath $dataDir -Recurse -Force
        Write-Host "removed the install and the learner data in $dataDir"
    }
    else {
        Write-Host "removed $Prefix (no learner data found)"
    }
}
else {
    Write-Host "removed $Prefix"
    if (Test-Path -LiteralPath $dataDir) {
        Write-Host "kept learner data in $dataDir (use -Purge to delete it)"
    }
}
