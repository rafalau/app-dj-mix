# djmix.spec — PyInstaller spec para DJ Mix Player
# Para buildar: pyinstaller djmix.spec

from PyQt6.QtCore import QLibraryInfo
from PyInstaller.utils.hooks import collect_all

block_cipher = None

_qt_translations = QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath)
av_datas, av_binaries, av_hiddenimports = collect_all('av')

a = Analysis(
    ['main.py'],
    pathex=[],
    binaries=[] + av_binaries,
    datas=[
        ('fonts',       'fonts'),
        ('assets',      'assets'),
        ('version.py',  '.'),
        ('updater.py',  '.'),
        (f'{_qt_translations}/qtbase_pt_BR.qm', 'translations'),
    ] + av_datas,
    hiddenimports=[
        'sounddevice',
        'soundfile',
        'cffi',
        'numpy',
        'pygame',
        'pygame.mixer',
        'pygame.sndarray',
        'mutagen',
        'mutagen.mp3',
        'mutagen.flac',
        'mutagen.mp4',
        'mutagen.ogg',
        'mutagen.wave',
        'urllib.request',
        'version',
        'updater',
    ] + av_hiddenimports,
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
    name='DJMixPlayer',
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
    icon='assets/icon.ico',
    version='assets/version_info.txt',
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='DJMixPlayer',
)
