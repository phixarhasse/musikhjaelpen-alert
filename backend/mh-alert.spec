# PyInstaller spec: builds a single portable mh-alert executable.
# Build with: scripts/build.ps1 (Windows) or scripts/build.sh
from PyInstaller.utils.hooks import collect_submodules

hiddenimports = (
    collect_submodules("uvicorn")
    + collect_submodules("mh_alert")
    + ["multipart", "python_multipart"]
)

a = Analysis(
    ["launcher.py"],
    pathex=["."],
    datas=[
        ("mh_alert/static", "mh_alert/static"),
        ("mh_alert/defaults", "mh_alert/defaults"),
    ],
    hiddenimports=hiddenimports,
    excludes=["tkinter", "matplotlib", "numpy", "PIL"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="mh-alert",
    console=True,
    upx=False,
    icon="mh_alert/static/favicon.ico",
)
