# djmix_linux.spec — PyInstaller spec para DJ Mix Player (Linux / Flatpak)
# Para buildar: pyinstaller djmix_linux.spec

from PyInstaller.utils.hooks import collect_all, copy_metadata
from PyQt6.QtCore import QLibraryInfo

block_cipher = None

def _ca(pkg):
    try:
        return collect_all(pkg)
    except Exception:
        return [], [], []

av_datas,        av_binaries,        av_hiddenimports        = _ca('av')
zotify_datas,    zotify_binaries,    zotify_hiddenimports    = _ca('zotify')
librespot_datas, librespot_binaries, librespot_hiddenimports = _ca('librespot')
music_tag_datas, music_tag_binaries, music_tag_hiddenimports = _ca('music_tag')
pykakasi_datas,  pykakasi_binaries,  pykakasi_hiddenimports  = _ca('pykakasi')

# ffmpeg (via imageio-ffmpeg, copiado pra um nome padrão 'ffmpeg' — o zotify
# (ffmpy) só sabe chamar o binário pelo nome literal 'ffmpeg', e o arquivo
# que o imageio-ffmpeg traz vem com nome versionado)
from pathlib import Path as _Path
import shutil as _shutil, tempfile as _tempfile
_ffmpeg_datas = []
try:
    import imageio_ffmpeg as _imageio_ffmpeg
    _ffmpeg_src = _Path(_imageio_ffmpeg.get_ffmpeg_exe())
    _ffmpeg_stage = _Path(_tempfile.gettempdir()) / 'djmix_build_ffmpeg' / 'ffmpeg'
    _ffmpeg_stage.parent.mkdir(parents=True, exist_ok=True)
    if not _ffmpeg_stage.is_file() or _ffmpeg_stage.stat().st_size != _ffmpeg_src.stat().st_size:
        _shutil.copy2(_ffmpeg_src, _ffmpeg_stage)
        _ffmpeg_stage.chmod(_ffmpeg_stage.stat().st_mode | 0o111)
    _ffmpeg_datas.append((str(_ffmpeg_stage), '.'))
except Exception:
    pass

_qt_translations = QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath)

# copy_metadata garante que importlib.metadata consiga encontrar os pacotes no bundle
_meta = []
for _pkg in [
    'zotify', 'librespot', 'mutagen', 'music-tag',
    'requests', 'certifi', 'urllib3', 'tqdm', 'tabulate', 'ffmpy',
    'pwinput', 'protobuf', 'pycryptodomex', 'zeroconf', 'websocket-client',
    'pillow', 'pykakasi', 'imageio-ffmpeg',
]:
    try:
        _meta += copy_metadata(_pkg)
    except Exception:
        pass

a = Analysis(
    ['main.py'],
    pathex=[],
    binaries=(
        [
            ('/usr/lib/x86_64-linux-gnu/libportaudio.so.2.0.0', '.'),
            ('/usr/lib/x86_64-linux-gnu/libsndfile.so.1.0.37', '.'),
        ] +
        av_binaries + zotify_binaries + librespot_binaries +
        music_tag_binaries + pykakasi_binaries
    ),
    datas=[
        ('fonts',               'fonts'),
        ('assets',              'assets'),
        ('version.py',          '.'),
        ('updater.py',          '.'),
        ('spotify_download.py', '.'),
        (f'{_qt_translations}/qtbase_pt_BR.qm', 'translations'),
    ] + (
        av_datas + zotify_datas + librespot_datas +
        music_tag_datas + pykakasi_datas + _ffmpeg_datas + _meta
    ),
    hiddenimports=[
        # áudio principal
        'sounddevice', 'soundfile', 'cffi', '_cffi_backend',
        'numpy', 'pygame', 'pygame.mixer', 'pygame.sndarray',
        'mutagen', 'mutagen.mp3', 'mutagen.flac', 'mutagen.mp4',
        'mutagen.ogg', 'mutagen.wave',
        'av', 'av.audio', 'av.audio.resampler',
        # app
        'urllib.request', 'version', 'updater', 'spotify_download',
        'pulsectl',
        # zotify (Spotify, via login OAuth + librespot) core
        'zotify', 'zotify.app', 'zotify.zotify', 'zotify.config',
        'zotify.const', 'zotify.track', 'zotify.album', 'zotify.playlist',
        'zotify.podcast', 'zotify.utils', 'zotify.loader', 'zotify.termoutput',
        # librespot (protocolo Spotify usado pelo zotify)
        'librespot', 'librespot.core', 'librespot.audio',
        'librespot.audio.decoders', 'librespot.metadata',
        'librespot.proto', 'librespot.crypto',
        # dependências zotify — yt-dlp NÃO entra aqui: roda como binário
        # standalone baixado/atualizado sozinho (ver spotify_download.py),
        # não como pacote Python bundlado (que não teria como se
        # auto-atualizar dentro do executável já compilado)
        'ffmpy', 'music_tag', 'pwinput', 'tabulate', 'tqdm',
        'google.protobuf', 'Cryptodome', 'Cryptodome.Cipher',
        'zeroconf', 'websocket',
        'imageio_ffmpeg',
        'pykakasi',
        # rede
        'brotli', 'certifi', 'requests', 'urllib3',
    ] + (
        av_hiddenimports + zotify_hiddenimports + librespot_hiddenimports +
        music_tag_hiddenimports + pykakasi_hiddenimports
    ),
    hookspath=[],
    hooksconfig={},
    runtime_hooks=['rthook_sounddevice.py'],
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
