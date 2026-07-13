# djmix_windows.spec — PyInstaller spec para DJ Mix Player (Windows)
# Para buildar: pyinstaller djmix_windows.spec

from PyInstaller.utils.hooks import collect_all
from PyQt6.QtCore import QLibraryInfo

block_cipher = None

av_datas,      av_binaries,      av_hiddenimports      = collect_all('av')
spotdl_datas,  spotdl_binaries,  spotdl_hiddenimports  = collect_all('spotdl')
ytdlp_datas,   ytdlp_binaries,   ytdlp_hiddenimports   = collect_all('yt_dlp')
_qt_translations = QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath)

a = Analysis(
    ['main.py'],
    pathex=[],
    binaries=[] + av_binaries + spotdl_binaries + ytdlp_binaries,
    datas=[
        ('fonts',               'fonts'),
        ('assets',              'assets'),
        ('version.py',          '.'),
        ('updater.py',          '.'),
        ('spotify_download.py', '.'),
        (f'{_qt_translations}/qtbase_pt_BR.qm', 'translations'),
    ] + av_datas + spotdl_datas + ytdlp_datas,
    hiddenimports=[
        'sounddevice',
        'soundfile',
        'cffi',
        '_cffi_backend',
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
        'av',
        'av.audio',
        'av.audio.resampler',
        'urllib.request',
        'version',
        'updater',
        'spotify_download',
        'spotdl',
        'spotdl.utils.spotify',
        'spotdl.utils.config',
        'spotdl.utils.search',
        'spotdl.download.downloader',
        'yt_dlp',
        'yt_dlp.utils',
        'yt_dlp.extractor',
        'yt_dlp.postprocessor',
        'brotli',
        'certifi',
        'requests',
        'urllib3',
        'websockets',
    ] + av_hiddenimports + spotdl_hiddenimports + ytdlp_hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['pulsectl'],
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
    icon='assets\\icon_256.ico',
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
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
