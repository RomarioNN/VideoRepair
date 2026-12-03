# -*- mode: python ; coding: utf-8 -*-
from pathlib import Path

block_cipher = None
project_dir = Path(SPECPATH)

datas = []
if (project_dir / "assets" / "app.ico").exists():
    datas.append((str(project_dir / "assets" / "app.ico"), "assets"))

binaries = []
for exe_name in ("ffmpeg.exe", "ffprobe.exe"):
    exe_path = project_dir / "bin" / exe_name
    if exe_path.exists():
        binaries.append((str(exe_path), "bin"))

icon_file = str(project_dir / "assets" / "app.ico") if (project_dir / "assets" / "app.ico").exists() else None

a = Analysis(
    ["main.py"],
    pathex=[str(project_dir)],
    binaries=binaries,
    datas=datas,
    hiddenimports=["PySide6.QtCore", "PySide6.QtGui", "PySide6.QtWidgets"],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)
pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="VideoRepairWin11",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=icon_file,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name="VideoRepairWin11",
)
