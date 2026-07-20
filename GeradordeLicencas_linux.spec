# GeradordeLicencas_linux.spec — PyInstaller spec para o Gerador de Licenças (Linux / AppImage)
# Para buildar: pyinstaller GeradordeLicencas_linux.spec

a = Analysis(
    ['tools/gerador_licenca.pyw'],
    pathex=[],
    binaries=[],
    datas=[],
    hiddenimports=['cryptography.hazmat.primitives.asymmetric.ed25519', 'cryptography.hazmat.primitives.serialization', 'cryptography.exceptions'],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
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
    name='GeradordeLicencas',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
