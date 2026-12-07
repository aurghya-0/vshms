<#
.SYNOPSIS
    Makes the VSHMS installer (VSHMS-Setup-<version>.exe) to give to hospitals.

.DESCRIPTION
    1. Checks the code: by default it refuses changes that are not committed, so every
       installer can be traced to a commit. It warns when you are not on main.
    2. Checks the tools: uv (installed by scripts\setup.ps1 if missing) and Inno Setup
       (installed with winget if you agree).
    3. Optionally runs lint, types and the quick tests (-Check).
    4. Builds the program and the installer with packaging\build.ps1, the same build that
       GitHub runs (.github\workflows\installer.yml).
    5. Starts the built program once with "VSHMS.exe --check", in a throwaway data folder and
       with none of this computer's settings, to prove it sets up a database and answers.
       Your own VSHMS data and .env are never used or touched. Nothing is installed.
    6. Writes a .sha256 file next to the installer, so a hospital can check its copy.

    One installer serves every hospital: each one enters its own name, address and computer
    code at the first start. No .env, database or patient data goes into the installer.
    Full guide: packaging\README.md

.PARAMETER Check
    Run lint, format, types and the quick unit tests before building.

.PARAMETER AllowUncommitted
    Build even with changes that are not committed (for trying things out, never for a
    hospital). The installer's name then ends in "-uncommitted".

.PARAMETER SkipStartCheck
    Do not start the built program to check it.

.PARAMETER Yes
    Answer yes to installing missing tools.

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File scripts\make-installer.ps1
    powershell -ExecutionPolicy Bypass -File scripts\make-installer.ps1 -Check
#>
[CmdletBinding()]
param(
    [switch]$Check,
    [switch]$AllowUncommitted,
    [switch]$SkipStartCheck,
    [switch]$Yes
)

$ErrorActionPreference = 'Stop'
# Plain ASCII in this file: Windows PowerShell 5.1 reads scripts without a BOM as ANSI.

function Write-Step([string]$text) { Write-Host ''; Write-Host "== $text" -ForegroundColor Cyan }
function Stop-Build([string]$text) { Write-Host ''; Write-Host $text -ForegroundColor Red; exit 1 }
function Confirm-Step([string]$question) {
    if ($Yes) { return $true }
    $answer = Read-Host "$question [Y/n]"
    return ($answer -eq '' -or $answer -match '^[Yy]')
}

$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

# --- 1. The code -----------------------------------------------------------------------------
Write-Step 'Checking the code'
$git = Get-Command git -ErrorAction SilentlyContinue
$commit = 'unknown'
$suffix = ''
if ($git) {
    $commit = (git rev-parse --short HEAD).Trim()
    $branch = (git rev-parse --abbrev-ref HEAD).Trim()
    $changes = git status --porcelain
    if ($changes) {
        if (-not $AllowUncommitted) {
            git status --short
            Stop-Build 'There are changes that are not committed (listed above). Commit them first, so the installer can be traced to a commit, or run again with -AllowUncommitted to try things out.'
        }
        Write-Host 'Building with changes that are not committed: do not give this installer to a hospital.' -ForegroundColor Yellow
        $suffix = '-uncommitted'
    }
    if ($branch -ne 'main') {
        Write-Host "You are on branch '$branch', not main." -ForegroundColor Yellow
    }
    Write-Host "Commit $commit on $branch"
} else {
    Write-Host 'git is not installed: the installer cannot be traced to a commit.' -ForegroundColor Yellow
}

# --- 2. The tools ----------------------------------------------------------------------------
Write-Step 'Checking the tools'
$uvDir = Join-Path $env:USERPROFILE '.local\bin'
if ((Test-Path $uvDir) -and -not (Get-Command uv -ErrorAction SilentlyContinue)) { $env:Path = "$uvDir;$env:Path" }
if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Write-Host 'uv is not installed: running scripts\setup.ps1 (installs uv, Python and the packages).'
    if ($Yes) { & (Join-Path $PSScriptRoot 'setup.ps1') -Yes -SkipChecks } else { & (Join-Path $PSScriptRoot 'setup.ps1') -SkipChecks }
    if ($LASTEXITCODE -ne 0) { Stop-Build 'Setup did not finish. Read the messages above.' }
    if (Test-Path $uvDir) { $env:Path = "$uvDir;$env:Path" }
    if (-not (Get-Command uv -ErrorAction SilentlyContinue)) { Stop-Build 'uv is installed but not on PATH. Open a new window and run this script again.' }
}
Write-Host "uv: $((uv --version) -join ' ')"

function Find-Iscc {
    $found = (Get-Command iscc -ErrorAction SilentlyContinue)
    if ($found) { return $found.Source }
    $paths = @("$env:ProgramFiles\Inno Setup *\ISCC.exe", "${env:ProgramFiles(x86)}\Inno Setup *\ISCC.exe", "$env:LOCALAPPDATA\Programs\Inno Setup *\ISCC.exe")
    return (Get-ChildItem $paths -ErrorAction SilentlyContinue | Sort-Object FullName -Descending | Select-Object -First 1 -ExpandProperty FullName)
}
$iscc = Find-Iscc
if (-not $iscc) {
    Write-Host 'Inno Setup (which makes the installer) is not installed.'
    if (-not (Get-Command winget -ErrorAction SilentlyContinue)) {
        Stop-Build 'Install Inno Setup from https://jrsoftware.org/isdl.php, then run this script again.'
    }
    if (-not (Confirm-Step 'Install Inno Setup now with winget?')) {
        Stop-Build 'Inno Setup is needed. Install it from https://jrsoftware.org/isdl.php, then run this script again.'
    }
    winget install --id JRSoftware.InnoSetup --exact --silent --accept-package-agreements --accept-source-agreements
    $iscc = Find-Iscc
    if (-not $iscc) { Stop-Build 'Inno Setup was installed but ISCC.exe was not found. Open a new window and run this script again.' }
}
Write-Host "Inno Setup: $iscc"

# --- 3. Optional checks ----------------------------------------------------------------------
if ($Check) {
    Write-Step 'Lint, format, types and the quick tests'
    uv run ruff check .
    if ($LASTEXITCODE -ne 0) { Stop-Build 'Lint found problems.' }
    uv run ruff format --check .
    if ($LASTEXITCODE -ne 0) { Stop-Build 'Some files are not formatted (uv run ruff format .).' }
    uv run mypy
    if ($LASTEXITCODE -ne 0) { Stop-Build 'Type check found problems.' }
    uv run pytest -m "not integration and not slow" -q
    if ($LASTEXITCODE -ne 0) { Stop-Build 'Tests failed.' }
}

# --- 4. Build --------------------------------------------------------------------------------
Write-Step 'Building the program and the installer (a few minutes)'
$version = (Select-String -Path pyproject.toml -Pattern '^version = "(.+)"').Matches[0].Groups[1].Value
$installerDir = Join-Path $root 'dist\installer'
$built = Join-Path $installerDir "VSHMS-Setup-$version.exe"
if (Test-Path $built) { Remove-Item $built -Force }
& (Join-Path $root 'packaging\build.ps1')
if (-not $? -or -not (Test-Path $built)) { Stop-Build 'The build failed. Read the messages above.' }

# --- 5. Start the built program once ---------------------------------------------------------
if (-not $SkipStartCheck) {
    Write-Step 'Starting the built program once (throwaway data, none of your settings)'
    $scratch = Join-Path ([IO.Path]::GetTempPath()) ("vshms-installer-check-" + [Guid]::NewGuid().ToString('N'))
    New-Item -ItemType Directory -Path $scratch | Out-Null
    # The program reads .env from its working folder and VSHMS_* variables from the
    # environment: start it in an empty folder with only the throwaway data folder set.
    $saved = @{}
    Get-ChildItem env: | Where-Object { $_.Name -like 'VSHMS_*' } | ForEach-Object {
        $saved[$_.Name] = $_.Value
        Remove-Item "env:$($_.Name)"
    }
    $env:VSHMS_DATA_DIR = Join-Path $scratch 'data'
    try {
        $result = Join-Path $scratch 'check.txt'
        $exe = Join-Path $root 'dist\VSHMS\VSHMS.exe'
        $p = Start-Process $exe -ArgumentList '--check', "`"$result`"" -WorkingDirectory $scratch -PassThru
        if (-not $p.WaitForExit(180000)) { $p.Kill(); Stop-Build 'The built program did not finish its check in 3 minutes.' }
        $said = Get-Content $result -ErrorAction SilentlyContinue
        Write-Host "Check: $said"
        if ($p.ExitCode -ne 0) {
            Get-Content (Join-Path $env:VSHMS_DATA_DIR 'logs\launcher.log') -ErrorAction SilentlyContinue
            Stop-Build 'The built program did not start properly (see above). Do not give out this installer.'
        }
    } finally {
        Remove-Item env:VSHMS_DATA_DIR -ErrorAction SilentlyContinue
        foreach ($name in $saved.Keys) { Set-Item "env:$name" $saved[$name] }
        Remove-Item $scratch -Recurse -Force -ErrorAction SilentlyContinue
    }
}

# --- 6. Name it and write its checksum -------------------------------------------------------
Write-Step 'Done'
$final = Join-Path $installerDir "VSHMS-Setup-$version-$commit$suffix.exe"
Move-Item $built $final -Force
$hash = (Get-FileHash $final -Algorithm SHA256).Hash.ToLower()
"$hash  $(Split-Path -Leaf $final)" | Set-Content -Path "$final.sha256" -Encoding ascii
$size = [math]::Round((Get-Item $final).Length / 1MB, 1)
Write-Host "Installer: $final ($size MB)" -ForegroundColor Green
Write-Host "SHA-256:   $hash"
Write-Host 'Give the hospital the .exe (and the .sha256 file if they want to check it). It installs for the'
Write-Host 'signed-in Windows user, needs no administrator, and asks the hospital details at first start.'
