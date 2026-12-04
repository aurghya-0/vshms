# Builds the Windows installer. NOT RUN OR VERIFIED ON WINDOWS.
# Needs: uv, and Inno Setup 6 (iscc on PATH). pywebview and pyinstaller are installed into the
# build environment only; neither is a project dependency yet (they need approval).
$ErrorActionPreference = "Stop"
uv sync
uv pip install pyinstaller pywebview
uv run pyinstaller packaging/vshms.spec --noconfirm --distpath dist --workpath build
iscc packaging/vshms.iss
