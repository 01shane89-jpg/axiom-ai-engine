# Sets Sam up on this Windows computer, with a chat model that runs here. No administrator needed.
# Paste into PowerShell:
#   irm https://raw.githubusercontent.com/01shane89-jpg/axiom-ai-engine/main/team/install-windows.ps1 | iex
# Run it again to update. Chats and settings stay. To remove Sam, see team/README.md.
& {
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'  # the progress bar makes downloads many times slower
[Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
$ref = if ($env:AXIOM_SAM_REF) { $env:AXIOM_SAM_REF } else { 'main' }  # another version, for tests
$root = Join-Path $env:LOCALAPPDATA 'Programs\Sam'
$uv = Join-Path $root 'uv\uv.exe'
$python = Join-Path $root 'app\Scripts\python.exe'

function Step($text) { Write-Host "`n$text" -ForegroundColor Cyan }
function Must($what) { if ($LASTEXITCODE -ne 0) { throw "$what did not work (code $LASTEXITCODE)." } }

try {
    if (-not [Environment]::Is64BitProcess) { throw 'Open the normal PowerShell, not the one marked (x86), and paste the line again.' }
    if (Get-Process pythonw, python -ErrorAction SilentlyContinue | Where-Object { $_.Path -like "$root\*" }) {
        throw 'Sam is open. Close Sam and paste the line again.'
    }
    New-Item -ItemType Directory -Force $root | Out-Null

    # The chat engine and the voice need Microsoft's C++ runtime. Most computers have it.
    if (-not ((Test-Path "$env:SystemRoot\System32\msvcp140.dll") -and (Test-Path "$env:SystemRoot\System32\vcruntime140_1.dll"))) {
        Step 'Installing the Microsoft C++ runtime. Windows asks for your permission.'
        winget install --exact --id Microsoft.VCRedist.2015+.x64 --accept-source-agreements --accept-package-agreements
        Must 'Installing the Microsoft C++ runtime'
    }

    Step 'Step 1 of 3: Python and the app'
    # Everything stays in Sam's own folder. Nothing is added to PATH.
    $env:UV_INSTALL_DIR = Join-Path $root 'uv'
    $env:UV_NO_MODIFY_PATH = '1'
    $env:UV_CACHE_DIR = Join-Path $root 'cache'
    $env:UV_PYTHON_INSTALL_DIR = Join-Path $root 'python'
    if (-not (Test-Path $uv)) {
        powershell -NoProfile -ExecutionPolicy Bypass -Command 'irm https://astral.sh/uv/0.11.32/install.ps1 | iex'
        Must 'Installing uv'
    }
    if (-not (Test-Path $python)) {
        & $uv python install --quiet --no-bin 3.12
        Must 'Installing Python'
        $base = & $uv python find --managed-python --no-project 3.12
        Must 'Finding Python'
        # Python's own venv, not uv's: with uv's, a black console window opens behind Sam.
        & $base -m venv --without-pip (Join-Path $root 'app')
        Must 'Preparing Python'
    }
    $code = "https://github.com/01shane89-jpg/axiom-ai-engine/archive/$ref.zip"
    & $uv pip install --quiet --python $python --refresh-package axiom-ai-engine --reinstall-package axiom-ai-engine "axiom-ai-engine[window,assist,voice,documents] @ $code"
    Must 'Installing the app'

    Step 'Step 2 of 3: the chat model, the voice and a test'
    & $python -m axiom_ai_engine.team_setup --parts (Join-Path $root 'parts')
    if ($LASTEXITCODE -ne 0) { throw 'Read the message above, then paste the line again.' }

    Step 'Step 3 of 3: a shortcut'
    $icon = & $python -c 'import axiom_ai_engine.app as a; print(a.OWN_ICON)'
    $shell = New-Object -ComObject WScript.Shell
    foreach ($place in [Environment]::GetFolderPath('Desktop'), [Environment]::GetFolderPath('Programs')) {
        $link = $shell.CreateShortcut((Join-Path $place 'Sam.lnk'))
        $link.TargetPath = Join-Path $root 'app\Scripts\pythonw.exe'
        $link.Arguments = '-m axiom_ai_engine'
        $link.WorkingDirectory = $root
        $link.IconLocation = $icon
        $link.Save()
    }
    Remove-Item -Recurse -Force $env:UV_CACHE_DIR -ErrorAction SilentlyContinue
    Write-Host "`nDone. Double-click Sam on your desktop." -ForegroundColor Green
    $global:LASTEXITCODE = 0
} catch {
    Write-Host "`nSam is not ready yet. $($_.Exception.Message)" -ForegroundColor Red
    if ($env:CI) { exit 1 }
}
}
