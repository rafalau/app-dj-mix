# djmix_windows.spec — PyInstaller spec para DJ Mix Player (Windows)
# Para buildar: pyinstaller djmix_windows.spec

from PyInstaller.utils.hooks import collect_all, copy_metadata
from PyQt6.QtCore import QLibraryInfo

block_cipher = None

def _ca(pkg):
    try:
        return collect_all(pkg)
    except Exception:
        return [], [], []

av_datas,        av_binaries,        av_hiddenimports        = _ca('av')
spotdl_datas,    spotdl_binaries,    spotdl_hiddenimports    = _ca('spotdl')
ytdlp_datas,     ytdlp_binaries,     ytdlp_hiddenimports     = _ca('yt_dlp')
spotipy_datas,   spotipy_binaries,   spotipy_hiddenimports   = _ca('spotipy')
ytmusic_datas,   ytmusic_binaries,   ytmusic_hiddenimports   = _ca('ytmusicapi')
rich_datas,      rich_binaries,      rich_hiddenimports      = _ca('rich')
pydantic_datas,  pydantic_binaries,  pydantic_hiddenimports  = _ca('pydantic')
fastapi_datas,   fastapi_binaries,   fastapi_hiddenimports   = _ca('fastapi')
uvicorn_datas,   uvicorn_binaries,   uvicorn_hiddenimports   = _ca('uvicorn')
pykakasi_datas,  pykakasi_binaries,  pykakasi_hiddenimports  = _ca('pykakasi')

# ffmpeg do spotdl (~/.spotdl/ffmpeg.exe) — necessário para conversão de áudio
from pathlib import Path as _Path
_spotdl_ffmpeg = _Path.home() / '.spotdl' / 'ffmpeg.exe'
_spotdl_ffprobe = _Path.home() / '.spotdl' / 'ffprobe.exe'
_ffmpeg_datas = []
if _spotdl_ffmpeg.is_file():
    _ffmpeg_datas.append((str(_spotdl_ffmpeg), '.'))
if _spotdl_ffprobe.is_file():
    _ffmpeg_datas.append((str(_spotdl_ffprobe), '.'))

_qt_translations = QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath)

# copy_metadata garante que importlib.metadata consiga encontrar os pacotes no bundle
_meta = []
for _pkg in [
    'spotdl', 'yt-dlp', 'spotipy', 'ytmusicapi', 'mutagen',
    'beautifulsoup4', 'pydantic', 'rapidfuzz', 'rich', 'requests',
    'certifi', 'urllib3', 'websockets', 'syncedlyrics', 'soundcloud-v2',
    'python-slugify', 'platformdirs', 'fastapi', 'uvicorn',
    'pykakasi', 'python-multipart', 'spotipyfree', 'datastar-py',
]:
    try:
        _meta += copy_metadata(_pkg)
    except Exception:
        pass

a = Analysis(
    ['main.py'],
    pathex=[],
    binaries=(
        av_binaries + spotdl_binaries + ytdlp_binaries +
        spotipy_binaries + ytmusic_binaries + rich_binaries +
        pydantic_binaries + fastapi_binaries + uvicorn_binaries +
        pykakasi_binaries
    ),
    datas=[
        ('fonts',               'fonts'),
        ('assets',              'assets'),
        ('version.py',          '.'),
        ('updater.py',          '.'),
        ('license.py',          '.'),
        ('spotify_download.py', '.'),
        (f'{_qt_translations}/qtbase_pt_BR.qm', 'translations'),
    ] + (
        av_datas + spotdl_datas + ytdlp_datas +
        spotipy_datas + ytmusic_datas + rich_datas +
        pydantic_datas + fastapi_datas + uvicorn_datas +
        pykakasi_datas + _ffmpeg_datas +
        _meta
    ),
    hiddenimports=[
        # áudio principal
        'sounddevice', 'soundfile', 'cffi', '_cffi_backend',
        'numpy', 'pygame', 'pygame.mixer', 'pygame.sndarray',
        'mutagen', 'mutagen.mp3', 'mutagen.flac', 'mutagen.mp4',
        'mutagen.ogg', 'mutagen.wave',
        'av', 'av.audio', 'av.audio.resampler',
        # app
        'urllib.request', 'version', 'updater', 'license', 'spotify_download',
        'cryptography', 'cryptography.hazmat.primitives.asymmetric.ed25519',
        'cryptography.hazmat.primitives.serialization',
        'cryptography.exceptions',
        # spotdl core
        'spotdl', 'spotdl.utils.spotify', 'spotdl.utils.config',
        'spotdl.utils.search', 'spotdl.download.downloader',
        'spotdl.types.song', 'spotdl.types.album', 'spotdl.types.playlist',
        'spotdl.utils.formatter', 'spotdl.utils.ffmpeg',
        'spotdl.utils.metadata', 'spotdl.utils.provider',
        # yt-dlp
        'yt_dlp', 'yt_dlp.utils', 'yt_dlp.extractor', 'yt_dlp.postprocessor',
        'yt_dlp.compat', 'yt_dlp.networking',
        # dependências spotdl
        'spotipy', 'spotipy.oauth2', 'spotipy.client',
        'ytmusicapi',
        'bs4', 'beautifulsoup4',
        'rapidfuzz', 'rapidfuzz.fuzz', 'rapidfuzz.process',
        'syncedlyrics',
        'platformdirs',
        'python_slugify', 'slugify',
        'soundcloud',
        'pydantic', 'pydantic.v1',
        'rich', 'rich.console', 'rich.progress',
        'fastapi', 'uvicorn', 'uvicorn.main',
        'starlette', 'anyio', 'sniffio',
        'pykakasi',
        'multipart',
        # rede
        'brotli', 'certifi', 'requests', 'urllib3',
        'websockets', 'websockets.legacy',
        'httpx', 'httpcore',
    ] + (
        av_hiddenimports + spotdl_hiddenimports + ytdlp_hiddenimports +
        spotipy_hiddenimports + ytmusic_hiddenimports + rich_hiddenimports +
        pydantic_hiddenimports + fastapi_hiddenimports + uvicorn_hiddenimports +
        pykakasi_hiddenimports
    ),
    hookspath=[],
    hooksconfig={},
    runtime_hooks=['rthook_no_console.py'],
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
