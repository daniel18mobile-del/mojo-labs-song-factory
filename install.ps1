$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$shell = New-Object -ComObject WScript.Shell
$desktop = [Environment]::GetFolderPath("DesktopDirectory")
$path = Join-Path $desktop "Mojo Labs Song Factory.lnk"
if (!(Test-Path -LiteralPath $path)) {
    $shortcut = $shell.CreateShortcut($path)
    $shortcut.TargetPath = Join-Path $root ".venv\Scripts\pythonw.exe"
    $shortcut.Arguments = '"' + (Join-Path $root "gui.py") + '"'
    $shortcut.WorkingDirectory = $root
    $shortcut.Description = "Prepare backing tracks, timed lyrics, chords and drummer click"
    $shortcut.Save()
}
Write-Output $path
