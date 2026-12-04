# PyInstaller one-folder build (task C3). NOT RUN OR VERIFIED ON WINDOWS.
# Build: pyinstaller packaging/vshms.spec --noconfirm   (see packaging/build.ps1)
import os

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

datas = (
    collect_data_files("vshms")  # templates, static, locale, masters samples
    + collect_data_files("sqladmin")  # its templates and static files
    + collect_data_files("babel")  # locale data used by the number and date formats
    + [("../migrations", "migrations"), ("../alembic.ini", ".")]
)
hidden = collect_submodules("vshms") + collect_submodules("uvicorn") + ["argon2", "sqladmin"]

a = Analysis(["../desktop/launcher.py"], pathex=["../src", ".."], datas=datas,
             hiddenimports=hidden)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="VSHMS",
          console=bool(os.environ.get("VSHMS_CONSOLE")))  # CI sets it, to see start-up errors
coll = COLLECT(exe, a.binaries, a.datas, name="VSHMS")
