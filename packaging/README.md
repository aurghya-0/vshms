# Packaging (task C3)

`vshms.spec` (PyInstaller one-folder), `vshms.iss` (Inno Setup) and `build.ps1` drive the Windows installer. **None of it has been run on Windows.** The `installer` job in `.github/workflows/installer.yml` builds it on `windows-latest` and uploads the result, on manual trigger only; its first run is the first real test. Still to do, on a real 4 GB Windows machine: install size, cold start (target under 5 s), memory, antivirus warnings, then an ADR. `pyinstaller` and `pywebview` are installed only in the build and need approval before joining `pyproject.toml`.
