# PyInstaller one-folder build (task C3). NOT RUN OR VERIFIED ON WINDOWS.
# Build: pyinstaller packaging/vshms.spec --noconfirm   (see packaging/build.ps1)
from PyInstaller.utils.hooks import collect_data_files, collect_submodules

datas = (
    collect_data_files("vshms")  # templates, static, locale, masters samples
    + [("../migrations", "migrations"), ("../alembic.ini", ".")]
)
hidden = collect_submodules("vshms") + collect_submodules("uvicorn") + ["argon2", "sqladmin"]

a = Analysis(["../desktop/launcher.py"], pathex=["../src", ".."], datas=datas,
             hiddenimports=hidden)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="VSHMS", console=False)
coll = COLLECT(exe, a.binaries, a.datas, name="VSHMS")
