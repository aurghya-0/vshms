# Builds the Windows installer. NOT RUN OR VERIFIED ON WINDOWS.
# Needs: uv, and Inno Setup 6 (iscc on PATH). pywebview (extra "desktop") and pyinstaller (group "build") are
# approved dependencies.
$ErrorActionPreference = "Stop"
uv sync --locked --extra desktop --group build
uv run pyinstaller packaging/vshms.spec --noconfirm --distpath dist --workpath build
iscc packaging/vshms.iss
