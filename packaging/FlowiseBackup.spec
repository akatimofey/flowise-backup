# -*- mode: python ; coding: utf-8 -*-
# PyInstaller specification for FlowiseBackup.exe
# Single-file, windowed (no console), no UPX, embedded icon and version resource.
# Build with build.ps1, or: python -m PyInstaller --noconfirm --clean packaging/FlowiseBackup.spec
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files

ROOT = Path(SPECPATH).resolve().parent
SRC = ROOT / 'src'

datas = collect_data_files('customtkinter', excludes=['**/.DS_Store', '**/__pycache__/**'])
datas += [(str(SRC / 'flowise_backup' / 'assets' / 'app.ico'), 'flowise_backup/assets')]

a = Analysis(
    [str(ROOT / 'packaging' / 'launcher.py')],
    pathex=[str(SRC)],
    binaries=[],
    datas=datas,
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['pytest', '_pytest', 'pip', 'setuptools', 'pydoc', 'lib2to3', 'idlelib', 'tkinter.test',
              'unittest', 'xmlrpc', 'pydoc_data'],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name='FlowiseBackup',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(ROOT / 'assets' / 'app.ico'),
    version=str(ROOT / 'packaging' / 'version_info.txt'),
    uac_admin=False,
)
