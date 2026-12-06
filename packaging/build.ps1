# Builds the Windows installer into dist\installer (task C3, docs/adr/0006).
# Needs: uv, and Inno Setup 6 or 7 (on PATH, or in its usual Program Files folder).
# pywebview (extra "desktop") and pyinstaller (group
# "build") are approved dependencies. Set VSHMS_CONSOLE=1 for a console build that shows errors.
$ErrorActionPreference = "Stop"
$version = (Select-String -Path pyproject.toml -Pattern '^version = "(.+)"').Matches[0].Groups[1].Value
uv sync --locked --extra desktop --group build
if ($LASTEXITCODE -ne 0) { throw "uv sync failed" }
uv run pyinstaller packaging/vshms.spec --noconfirm --distpath dist --workpath build
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed" }
$iscc = (Get-Command iscc -ErrorAction SilentlyContinue).Source
if (-not $iscc) {
    $iscc = Get-ChildItem "$env:ProgramFiles\Inno Setup *\ISCC.exe", "${env:ProgramFiles(x86)}\Inno Setup *\ISCC.exe", "$env:LOCALAPPDATA\Programs\Inno Setup *\ISCC.exe" -ErrorAction SilentlyContinue |
        Sort-Object FullName -Descending | Select-Object -First 1 -ExpandProperty FullName
}
if (-not $iscc) { throw "Inno Setup (ISCC.exe) was not found: install it, or put it on PATH" }
& $iscc "/DAppVersion=$version" packaging/vshms.iss
if ($LASTEXITCODE -ne 0) { throw "Inno Setup failed" }
Write-Output "Built dist\installer\VSHMS-Setup-$version.exe"
