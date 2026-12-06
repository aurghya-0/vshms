# PyInstaller one-folder build (task C3, docs/adr/0006). Built and smoke-tested on a Windows
# runner by .github/workflows/installer.yml; not yet tried on a real 4 GB PC.
# Build: pyinstaller packaging/vshms.spec --noconfirm   (see packaging/build.ps1)
import os

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

datas = (
    collect_data_files("vshms")  # templates, static, locale, masters samples
    + collect_data_files("sqladmin")  # its templates and static files
    + collect_data_files("babel")  # locale data used by the number and date formats
    # The migration scripts are read as files at start-up (vshms.dbupgrade), not imported.
    + [("../migrations", "migrations")]
)
hidden = (
    collect_submodules("vshms")
    + collect_submodules("uvicorn")
    # The migration scripts import alembic.op and friends; alembic's own test suite is left out.
    + collect_submodules("alembic", filter=lambda name: not name.startswith("alembic.testing"))
    + ["argon2", "sqladmin"]
)

# Development tools that the build machine has installed but the program never uses. Some
# libraries name them in optional plugins (SQLAlchemy and pydantic ship mypy plugins).
excludes = ["mypy", "pytest", "_pytest", "hypothesis", "ruff", "IPython", "tkinter"]

a = Analysis(["../desktop/launcher.py"], pathex=["../src", ".."], datas=datas,
             hiddenimports=hidden, excludes=excludes)
pyz = PYZ(a.pure)
# A windowed program (no console), as hospitals will run it: start-up problems go to a message
# box and to <data folder>/logs/launcher.log. VSHMS_CONSOLE=1 builds a console one for debugging.
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="VSHMS", icon="vshms.ico",
          console=bool(os.environ.get("VSHMS_CONSOLE")))
coll = COLLECT(exe, a.binaries, a.datas, name="VSHMS")
