param(
    [switch]$Install,
    [switch]$Cuda,
    [switch]$RoFormer
)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location -LiteralPath $root

function Invoke-Checked([string]$Program, [string[]]$Arguments) {
    & $Program @Arguments
    if ($LASTEXITCODE -ne 0) { throw "$Program failed with exit code $LASTEXITCODE." }
}

$app = Join-Path $root ".venv\Scripts\python.exe"
$separator = Join-Path $root ".separator-test\Scripts\python.exe"
if ($Install) {
    if (!(Test-Path -LiteralPath $app)) {
        Invoke-Checked "py" @("-3.10", "-m", "venv", ".venv")
    }
    $wheel = if ($Cuda) { "cu126" } else { "cpu" }
    Invoke-Checked $app @("-m", "pip", "install", "--index-url", "https://download.pytorch.org/whl/$wheel", "torch==2.6.0", "torchaudio==2.6.0")
    Invoke-Checked $app @("-m", "pip", "install", "-r", "requirements.txt")
    if ($RoFormer) {
        if (!(Test-Path -LiteralPath $separator)) {
            Invoke-Checked "py" @("-3.12", "-m", "venv", ".separator-test")
        }
        Invoke-Checked $separator @("-m", "pip", "install", "--extra-index-url", "https://download.pytorch.org/whl/cu128", "-r", "requirements-separator.lock")
        Write-Host "Place the RoFormer checkpoint and YAML under Models\roformer."
    }
    & .\install.ps1
}
if (!(Test-Path -LiteralPath $app)) {
    throw "Run .\setup.ps1 -Install to install the app first."
}
& $app .\verify_setup.py
exit $LASTEXITCODE
