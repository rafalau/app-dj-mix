#!/usr/bin/env python3
"""
DJ Mix Player
pip install PyQt6 pygame mutagen sounddevice soundfile
"""
import sys
import os
import io
import json
import base64
import math
import time
import random
import hashlib
import tempfile
import threading
import unicodedata
import re
import itertools
import shutil
import subprocess
from html import unescape
import urllib.request
import sqlite3
import logging
import traceback
from pathlib import Path
from collections import Counter, OrderedDict
from contextlib import contextmanager
from bisect import bisect_right

try:
    from version import APP_VERSION, APP_NAME, APP_AUTHOR
    from updater import check_for_update
    HAS_UPDATER = True
except Exception:
    APP_VERSION = '1.0.0'
    APP_NAME    = 'DJ Mix Player'
    APP_AUTHOR  = 'Rafael Lauriano'
    HAS_UPDATER = False

_PROFILE_DEFAULT = 'PADRÃO'

from PyQt6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QGridLayout, QLabel, QPushButton, QListWidget, QListWidgetItem,
    QLineEdit, QComboBox, QFileDialog, QMessageBox, QMenu,
    QTabWidget, QSizePolicy, QFrame, QScrollArea, QDialog, QSplashScreen, QProgressBar,
    QListView, QAbstractButton, QStackedWidget, QSlider, QCheckBox,
)
from PyQt6.QtCore import Qt, QTime, QTimer, QThread, pyqtSignal, QObject, QMimeData, QUrl, QPointF, QRectF, QSize, QPoint, QAbstractListModel, QModelIndex, QBuffer, QIODevice, QLockFile
from PyQt6.QtGui import (QPainter, QColor, QLinearGradient, QRadialGradient, QFont,
                         QDragEnterEvent, QDropEvent, QPolygonF, QFontDatabase,
                         QPixmap, QIcon, QPen, QShortcut, QKeySequence, QCursor, QImage, QImageReader)

# ── Optional backends ─────────────────────────────────────────────────────────
try:
    import pygame as _pygame_mod
    _pygame_mod.mixer.pre_init(44100, -16, 2, 2048)
    HAS_PYGAME = True
    pygame = _pygame_mod
    _PYGAME_MIXER_READY = False
except Exception:
    HAS_PYGAME = False
    _PYGAME_MIXER_READY = False

def _ensure_pygame_mixer():
    """Inicializa pygame.mixer na primeira vez que for necessário."""
    global _PYGAME_MIXER_READY
    if not _PYGAME_MIXER_READY and HAS_PYGAME:
        try:
            pygame.mixer.init()
            _PYGAME_MIXER_READY = True
        except Exception:
            pass

# Valores iniciais — preenchidos pelo thread de import em background
sd            = None
sf            = None
MutagenFile   = None
HAS_SD        = False
HAS_SF        = False
HAS_MUTAGEN   = False
HAS_FFMPEG    = False
HAS_AV        = False
_av           = None

# Evento que sinaliza quando os backends pesados estão prontos
_backends_ready = threading.Event()

def _load_backends():
    """Carrega sounddevice, soundfile e mutagen em background para não travar a abertura."""
    global sd, sf, MutagenFile, HAS_SD, HAS_SF, HAS_MUTAGEN, HAS_FFMPEG, HAS_AV, _av, _pa_sinks_early
    # Coleta sinks PulseAudio ANTES de inicializar o PortAudio — pulsectl funciona
    # mesmo no Flatpak pois usa o socket PulseAudio, mas pode falhar depois que o
    # PortAudio abre sua própria conexão PA.
    if sys.platform != 'win32':
        try:
            import pulsectl as _pulsectl
            from collections import Counter as _Counter
            with _pulsectl.Pulse('djmix-early') as _pulse:
                _sinks = _pulse.sink_list()
                # Uma entrada por PORTA (igual ao pw-dump), não por sink
                _entries: list[tuple[str, str, str, str]] = []  # (port_desc, sink_word, sink_name, port_name)
                for _sink in _sinks:
                    _sword = _sink.description.split()[0] if _sink.description else '?'
                    _ports = _sink.port_list
                    if _ports:
                        for _port in _ports:
                            _entries.append((_port.description, _sword, _sink.name, _port.name))
                    else:
                        _entries.append((_sink.description, _sword, _sink.name, ''))
                _desc_count = _Counter(e[0] for e in _entries)
                _multi = {e[2] for e in _entries
                          if sum(1 for x in _entries if x[2] == e[2]) > 1}
                for _pdesc, _sword, _sname, _pname in _entries:
                    _display = (f'{_pdesc} – {_sword}'
                                if _desc_count[_pdesc] > 1 or _sname in _multi
                                else _pdesc)
                    _pa_sinks_early.append((_display, _sname))
                    _PW_NODE_MAP[_display] = _sname
                    _PA_PORT_MAP[_display] = _pname
        except Exception:
            pass
    try:
        import sounddevice as _sd
        sd    = _sd
        HAS_SD = True
    except Exception:
        pass
    try:
        import soundfile as _sf
        sf    = _sf
        HAS_SF = True
    except Exception:
        pass
    try:
        from mutagen import File as _mf
        MutagenFile = _mf
        HAS_MUTAGEN = True
    except Exception:
        pass
    try:
        import av as _av_mod
        _av = _av_mod
        HAS_AV = True
    except Exception:
        pass
    import shutil as _sh
    HAS_FFMPEG = _sh.which('ffmpeg') is not None
    _backends_ready.set()
    # avisos de pacotes faltando — impressos aqui para não bloquear a abertura
    if not HAS_MUTAGEN:
        print("AVISO: mutagen não encontrado. Execute: pip install mutagen")
    if not HAS_SD:
        print("AVISO: sounddevice não encontrado. Execute: pip install sounddevice")
    if not HAS_SF:
        print("AVISO: soundfile não encontrado (necessário para CUE). Execute: pip install soundfile")

threading.Thread(target=_load_backends, daemon=True, name='BackendLoader').start()

# ── Constants ─────────────────────────────────────────────────────────────────
AUDIO_EXTENSIONS = {'.mp3', '.mpa', '.wav', '.flac', '.ogg', '.aac', '.m4a', '.wma', '.opus', '.mp2', '.mp4'}
FORMATS_FILTER = (
    "Áudio ("
    "*.mp3 *.MP3 *.mpa *.MPA *.wav *.WAV *.flac *.FLAC "
    "*.ogg *.OGG *.aac *.AAC *.m4a *.M4A *.wma *.WMA "
    "*.opus *.OPUS *.mp2 *.MP2 *.mp4 *.MP4"
    ");;Todos (*.*)"
)


def _flat_icon(kind: str, size: int = 16, color: str = '#ffffff') -> QIcon:
    """Gera ícone flat via QPainter. kind: 'lupa' | 'x'"""
    px = QPixmap(size, size)
    px.fill(Qt.GlobalColor.transparent)
    p = QPainter(px)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    pen = QPen(QColor(color))
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)

    if kind == 'lupa':
        pen.setWidthF(size * 0.12)
        p.setPen(pen)
        r = int(size * 0.38)
        cx, cy = int(size * 0.38), int(size * 0.38)
        p.drawEllipse(cx - r, cy - r, r * 2, r * 2)
        hx = int(cx + r * 0.72)
        hy = int(cy + r * 0.72)
        p.drawLine(hx, hy, size - 1, size - 1)

    elif kind == 'x':
        pen.setWidthF(size * 0.14)
        p.setPen(pen)
        m = int(size * 0.18)
        p.drawLine(m, m, size - m, size - m)
        p.drawLine(size - m, m, m, size - m)

    elif kind == 'stop':
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(color))
        m = int(size * 0.22)
        p.drawRect(m, m, size - m * 2, size - m * 2)

    elif kind == 'sliders':
        pen.setWidthF(size * 0.14)
        p.setPen(pen)
        for i, kx_f, ky_f in ((0, 0.28, 0.62), (1, 0.72, 0.38)):
            x = size * kx_f
            p.drawLine(int(x), int(size * 0.08), int(x), int(size * 0.92))
            p.setBrush(QColor(color))
            p.drawEllipse(int(x - size * 0.12), int(size * ky_f - size * 0.12),
                           int(size * 0.24), int(size * 0.24))

    elif kind == 'reset':
        # seta circular (arco quase completo + ponta de flecha no topo)
        stroke = QPen(QColor(color), max(1.5, size * 0.14))
        stroke.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(stroke)
        p.setBrush(Qt.BrushStyle.NoBrush)
        m = size * 0.14
        d = size - 2 * m
        p.drawArc(int(m), int(m), int(d), int(d), 90 * 16, -300 * 16)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(color))
        ax = size * 0.5
        p.drawPolygon(QPoint(int(ax), int(m - size * 0.08)),
                       QPoint(int(ax - size * 0.20), int(m + size * 0.16)),
                       QPoint(int(ax + size * 0.20), int(m + size * 0.16)))

    elif kind == 'image':
        # moldura com montanha e sol
        pen.setWidthF(max(1.3, size * 0.10))
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        m = size * 0.10
        p.drawRoundedRect(QRectF(m, m * 1.6, size - 2 * m, size - 3.2 * m), size * 0.12, size * 0.12)
        p.drawPolyline(QPolygonF([QPointF(size * 0.20, size * 0.74), QPointF(size * 0.42, size * 0.48),
                                  QPointF(size * 0.58, size * 0.64), QPointF(size * 0.68, size * 0.54),
                                  QPointF(size * 0.82, size * 0.70)]))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(color))
        p.drawEllipse(QPointF(size * 0.68, size * 0.36), size * 0.08, size * 0.08)

    elif kind == 'trash':
        pen.setWidthF(max(1.3, size * 0.10))
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        p.drawLine(QPointF(size * 0.16, size * 0.26), QPointF(size * 0.84, size * 0.26))
        p.drawLine(QPointF(size * 0.40, size * 0.14), QPointF(size * 0.60, size * 0.14))
        p.drawPolyline(QPolygonF([QPointF(size * 0.26, size * 0.26), QPointF(size * 0.32, size * 0.88),
                                  QPointF(size * 0.68, size * 0.88), QPointF(size * 0.74, size * 0.26)]))
        p.drawLine(QPointF(size * 0.44, size * 0.42), QPointF(size * 0.44, size * 0.72))
        p.drawLine(QPointF(size * 0.56, size * 0.42), QPointF(size * 0.56, size * 0.72))

    elif kind == 'user':
        # silhueta de pessoa: cabeça (círculo) + ombros (arco)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(color))
        head_r = size * 0.22
        head_cx = size * 0.50
        head_cy = size * 0.30
        p.drawEllipse(QPointF(head_cx, head_cy), head_r, head_r)
        body_rect = QRectF(size * 0.08, size * 0.54, size * 0.84, size * 0.60)
        p.drawChord(body_rect, 0, 180 * 16)

    p.end()
    return QIcon(px)


def _shuffle_icon(size: int = 14, color: str = '#ffffff') -> QIcon:
    """Ícone de embaralhar: duas setas cruzadas (⇄)."""
    px = QPixmap(size, size)
    px.fill(Qt.GlobalColor.transparent)
    p = QPainter(px)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    pen = QPen(QColor(color))
    pen.setWidthF(size * 0.13)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    s = size - 1
    # seta superior: esquerda-baixo → direita-cima
    p.drawLine(int(s * 0.05), int(s * 0.72), int(s * 0.95), int(s * 0.28))
    # ponta da seta superior (direita-cima)
    p.drawLine(int(s * 0.95), int(s * 0.28), int(s * 0.70), int(s * 0.28))
    p.drawLine(int(s * 0.95), int(s * 0.28), int(s * 0.95), int(s * 0.52))
    # seta inferior: esquerda-cima → direita-baixo
    p.drawLine(int(s * 0.05), int(s * 0.28), int(s * 0.95), int(s * 0.72))
    # ponta da seta inferior (direita-baixo)
    p.drawLine(int(s * 0.95), int(s * 0.72), int(s * 0.70), int(s * 0.72))
    p.drawLine(int(s * 0.95), int(s * 0.72), int(s * 0.95), int(s * 0.48))
    p.end()
    return QIcon(px)


CUE_POINTS:   dict[str, list] = {}  # path → [frac_or_None] × 5
CUE_FADEIN:   dict[str, list] = {}  # path → [bool] × 5, True = fade-in ativo
CUE_DEFAULT_START: dict[str, int] = {}  # path → slot (0-4) de onde tocar por padrão; ausente = do início
PLAYED_PATHS: set[str]        = set()  # paths que já foram tocados
_PANEL_REGISTRY: dict[int, 'PlaylistPanel'] = {}  # id(panel) → panel, para drag entre playlists

# path → {'in':0-1, 'out':0-1, 'fade_in':segundos, 'fade_out':segundos} — recorte
# e fade do trecho de sonoplastia tocado para esse arquivo (ver SFXEngine)
SFX_TRIM: dict[str, dict] = {}
SFX_FADE_DEFAULT = 0.25   # fade in/out ligado por padrão; usuário desliga se quiser

PLAY_DECK_LABELS: dict[int, str] = {}  # abs_idx → etiqueta personalizada
PLAY_DECK_COLORS: dict[int, str] = {}  # abs_idx → cor hex do botão
SFX_LABELS:       dict[int, str] = {}  # abs_idx → etiqueta personalizada
SFX_COLORS:       dict[int, str] = {}  # abs_idx → cor hex do botão
DEFAULT_SFX_TRIM = {'in': 0.0, 'out': 1.0, 'fade_in': SFX_FADE_DEFAULT, 'fade_out': SFX_FADE_DEFAULT}

def get_sfx_trim(path: str) -> dict:
    if path not in SFX_TRIM:
        SFX_TRIM[path] = dict(DEFAULT_SFX_TRIM)
    return SFX_TRIM[path]

def _sfx_trim_is_default(t: dict) -> bool:
    """Não foi customizado pelo usuário — não precisa persistir no banco."""
    return (t['in'] <= 0.0 and t['out'] >= 1.0
            and t['fade_in'] == SFX_FADE_DEFAULT and t['fade_out'] == SFX_FADE_DEFAULT)

def _sfx_trim_needs_processing(t: dict) -> bool:
    """Precisa gerar áudio recortado/com fade — só falso quando não há recorte
    nenhum e os dois fades estão desligados de propósito."""
    return not (t['in'] <= 0.0 and t['out'] >= 1.0
                and t['fade_in'] <= 0.0 and t['fade_out'] <= 0.0)
_MUSIC_FOLDER: str            = ''   # pasta padrão para diálogos de arquivo


# display_name → PipeWire node.name (para roteamento via PIPEWIRE_NODE)
_PW_NODE_MAP: dict[str, str] = {}

# Cache de sinks PulseAudio coletados ANTES do sounddevice/PortAudio inicializar
# [(display_name, sink_name), ...]
_pa_sinks_early: list[tuple[str, str]] = []
# display_name → PulseAudio port.name (para troca de porta ativa antes de tocar)
_PA_PORT_MAP: dict[str, str] = {}


def _linux_pw_output_devices() -> list[tuple[str, int]]:
    """No Linux, usa EnumRoute do PipeWire com device 'pipewire' para roteamento correto.
    Usa PIPEWIRE_NODE env var para selecionar o sink específico — isso preserva
    volume do sistema e resampling automático via PipeWire."""
    global _PW_NODE_MAP
    try:
        import subprocess, re
        from collections import Counter
        pw_dump_cmd = 'pw-dump'
        if hasattr(sys, '_MEIPASS'):
            _bundled = os.path.join(sys._MEIPASS, 'pw-dump')
            if os.path.isfile(_bundled):
                pw_dump_cmd = _bundled
        data = json.loads(subprocess.check_output([pw_dump_cmd], stderr=subprocess.DEVNULL, timeout=3))

        # Device preferido: 'pipewire' (nativo) → 'pulse' → 'default' (Flatpak)
        _sd_devs = list(enumerate(sd.query_devices()))
        pipewire_idx = None
        for _hint in ('pipewire', 'pulse', 'default'):
            pipewire_idx = next(
                (i for i, d in _sd_devs
                 if d['name'] == _hint and d['max_output_channels'] > 0),
                None
            )
            if pipewire_idx is not None:
                break
        if pipewire_idx is None:
            return []

        # card_num → node.name do PipeWire (para PIPEWIRE_NODE)
        card_node: dict[int, str] = {}
        for obj in data:
            if obj.get('type') == 'PipeWire:Interface:Node':
                props = obj.get('info', {}).get('props', {})
                if props.get('media.class', '') in ('Audio/Sink', 'Audio/Duplex'):
                    card_num  = props.get('alsa.card')
                    node_name = props.get('node.name', '')
                    if card_num is not None and node_name:
                        card_node[int(card_num)] = node_name

        # EnumRoute por Device
        card_routes: dict[int, list[tuple[str, str, str]]] = {}
        for obj in data:
            if obj.get('type') != 'PipeWire:Interface:Device':
                continue
            props = obj.get('info', {}).get('props', {})
            card_num = props.get('alsa.card')
            if card_num is None:
                continue
            card_num  = int(card_num)
            card_name = props.get('alsa.card_name', '')
            params    = obj.get('info', {}).get('params', {})
            enum_routes = params.get('EnumRoute', [])
            if not isinstance(enum_routes, list):
                enum_routes = [enum_routes] if enum_routes else []
            for r in enum_routes:
                if r.get('direction') != 'Output' or r.get('available') == 'no':
                    continue
                desc = r.get('description', '')
                if desc:
                    card_routes.setdefault(card_num, []).append((desc, card_name))
        if not card_routes:
            return []

        all_descs = [desc for routes in card_routes.values() for desc, _ in routes]
        desc_count = Counter(all_descs)
        cards_with_multi = {c for c, r in card_routes.items() if len(r) > 1}

        _PW_NODE_MAP = {}
        result = []
        for card in sorted(card_routes):
            node_name = card_node.get(card, '')
            for desc, card_name in card_routes[card]:
                display = desc
                if card in cards_with_multi or desc_count[desc] > 1:
                    display = f'{desc} – {card_name}'
                _PW_NODE_MAP[display] = node_name
                result.append((display, pipewire_idx))
        return result
    except Exception:
        return []


def _linux_pactl_output_devices() -> list[tuple[str, int]]:
    """Fallback via pulsectl.
    Usa o cache _pa_sinks_early coletado antes do PortAudio inicializar (mais confiável).
    Se o cache estiver vazio, tenta pulsectl ao vivo."""
    global _PW_NODE_MAP
    try:
        # sounddevice index para 'pulse' ou 'default'
        devs_enum = list(enumerate(sd.query_devices()))
        pa_idx = None
        for _hint in ('pipewire', 'pulse', 'default'):
            pa_idx = next(
                (i for i, d in devs_enum
                 if d['name'] == _hint and d['max_output_channels'] > 0),
                None
            )
            if pa_idx is not None:
                break
        # Cache coletado antes do PortAudio init — é a fonte mais confiável no Flatpak
        if _pa_sinks_early and pa_idx is not None:
            return [(name, pa_idx) for name, _ in _pa_sinks_early]
        if pa_idx is None:
            return []
        import pulsectl
        from collections import Counter as _Counter
        _PW_NODE_MAP = {}
        result = []
        with pulsectl.Pulse('djmix-enum') as pulse:
            sinks = pulse.sink_list()
            raw = []
            for sink in sinks:
                avail = [p for p in sink.port_list if str(p.available) != 'no']
                raw.append(avail[0].description if len(avail) == 1 else sink.description)
            count = _Counter(raw)
            for sink, desc in zip(sinks, raw):
                display = f'{desc} – {sink.description.split()[0]}' if count[desc] > 1 else desc
                _PW_NODE_MAP[display] = sink.name
                result.append((display, pa_idx))
        return result
    except Exception:
        return []


def _sd_output_devices() -> list[tuple[str, int]]:
    """Retorna (nome, índice_sd) de dispositivos de saída.
    Usa DirectSound no Windows (faz resampling automático, sem conflito de taxa).
    Fallback para WASAPI, depois qualquer output."""
    _backends_ready.wait(timeout=5.0)
    if not HAS_SD:
        return []
    try:
        apis = sd.query_hostapis()
        # DirectSound: resampling automático, sem modo exclusivo, ideal para DJ
        ds_idx     = next((i for i, a in enumerate(apis) if 'DirectSound' in a['name']), None)
        wasapi_idx = next((i for i, a in enumerate(apis) if 'WASAPI'      in a['name']), None)
        target_api = ds_idx if ds_idx is not None else wasapi_idx
        if target_api is None and sys.platform != 'win32':
            pw_devs = _linux_pw_output_devices() or _linux_pactl_output_devices()
            if pw_devs:
                if _CABLE_ENABLED:
                    # "Nenhuma": toca no sink mudo DJMIX Sem saída — nada sai
                    # nos alto-falantes, mas a master segue indo pro cabo.
                    _PW_NODE_MAP[_NO_OUTPUT] = _SILENT_NODE
                    pw_devs = [*pw_devs, (_NO_OUTPUT, pw_devs[0][1])]
                return pw_devs
        devs = sd.query_devices()
        result = []
        for i, d in enumerate(devs):
            if d['max_output_channels'] > 0:
                if target_api is None or d['hostapi'] == target_api:
                    result.append((d['name'], i))
        return result
    except Exception:
        return []


def _cue_slots(path: str) -> list:
    if path not in CUE_POINTS:
        CUE_POINTS[path] = [None] * 6
    elif len(CUE_POINTS[path]) < 6:
        CUE_POINTS[path] = (CUE_POINTS[path] + [None] * 6)[:6]
    return CUE_POINTS[path]


def _cue_fadein(path: str) -> list:
    if path not in CUE_FADEIN:
        CUE_FADEIN[path] = [True] * 6
    elif len(CUE_FADEIN[path]) < 6:
        CUE_FADEIN[path] = (CUE_FADEIN[path] + [True] * 6)[:6]
    return CUE_FADEIN[path]

# ── Playlist color theme ───────────────────────────────────────────────────────
def _hex_lighten(h: str, f: float) -> str:
    h = h.lstrip('#')
    r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    return f'#{min(255,int(r+(255-r)*f)):02x}{min(255,int(g+(255-g)*f)):02x}{min(255,int(b+(255-b)*f)):02x}'

def _hex_darken(h: str, f: float) -> str:
    h = h.lstrip('#')
    r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    return f'#{max(0,int(r*(1-f))):02x}{max(0,int(g*(1-f))):02x}{max(0,int(b*(1-f))):02x}'

def _hex_emphasize(h: str, f: float) -> str:
    """Destaca uma cor (hover/ativo/foco): clareia em temas escuros, escurece em claros —
    clarear uma cor que já é clara lava pra branco e perde contraste."""
    return _hex_darken(h, f) if THEME_IS_LIGHT else _hex_lighten(h, f)

# ── Temas (presets de layout) ───────────────────────────────────────────────────
# Cada tema define dois grupos de tokens:
#   'ui'       → equivalente ao antigo dict C (chrome geral do app)
#   'playlist' → equivalente ao antigo PLAYLIST_COLORS (cores das playlists)
# 'header' significa coisas diferentes em cada grupo (chrome vs. cabeçalho da
# playlist) — por isso ficam em sub-dicionários separados, não um único dict achatado.
THEMES: dict[str, dict] = {
    'dark': {
        'ui': {
            'bg':          '#111111',
            'panel':       '#1a1a1a',
            'panel2':      '#202020',
            'header':      '#0d0d0d',
            'border':      '#2a2a2a',
            'border2':     '#383838',
            'accent':      '#1464b4',
            'accent2':     '#0d4f9e',
            'accent_lt':   '#1878d4',
            'text':        '#ffffff',
            'text_dim':    '#888888',
            'playing':     '#00dd55',
            'hover':       '#1a2a3a',
            'sel':         '#1464b4',
            'vu_green':    '#00bb44',
            'vu_yellow':   '#ddaa00',
            'vu_red':      '#dd2222',
            'waveform_bg':   '#0a0e14',
            'tooltip_bg':    '#0d1e3a',
            'tooltip_text':  '#ffffff',
        },
        'playlist': {
            'header':        '#002d6b',
            'header_text':   '#ffffff',
            'body_normal':   '#111827',
            'body_selecting':'#0d2a4a',
            'body_active':   '#0d3a7a',
            'item_sel':      '#1e6ed8',
            'item_text':     '#ffffff',
            'item_hover':    '#1a60c0',
            'played_bg':     '#1a1a2a',
            'played_text':   '#5a6a8a',
            'playing_bg':    '#0d3d18',
            'playing_text':  '#00dd55',
        },
    },
    'claro': {
        'is_light': True,
        'ui': {
            'bg':          '#eef1f5',
            'panel':       '#ffffff',
            'panel2':      '#f3f5f8',
            'header':      '#dbe1ea',
            'border':      '#c7cdd6',
            'border2':     '#aeb6c2',
            'accent':      '#1464b4',
            'accent2':     '#0d4f9e',
            'accent_lt':   '#1878d4',
            'text':        '#1b1f24',
            'text_dim':    '#5b6472',
            'playing':     '#0a9a46',
            'hover':       '#dceaff',
            'sel':         '#1464b4',
            'vu_green':    '#009944',
            'vu_yellow':   '#cc9900',
            'vu_red':      '#cc2222',
            'waveform_bg':   '#e2e6ec',
            'tooltip_bg':    '#e8eef8',
            'tooltip_text':  '#1b1f24',
        },
        'playlist': {
            'header':        '#c7dcff',
            'header_text':   '#0a2a55',
            'body_normal':   '#f7f9fc',
            'body_selecting':'#dcebfa',
            'body_active':   '#d6e8ff',
            'item_sel':      '#6aacf0',
            'item_text':     '#1c232c',
            'item_hover':    '#9ecaf8',
            'played_bg':     '#eef0f6',
            'played_text':   '#8f97a8',
            'playing_bg':    '#dcf5e2',
            'playing_text':  '#0a7a35',
            # cor do header quando a playlist está tocando/selecionada — fixas
            # (não derivadas de body_active/body_selecting por math de clarear/
            # escurecer, porque isso dá um azul acinzentado sem graça)
            'header_active':  '#6fa0d8',
            'header_focused': '#a9c9ec',
        },
    },
    'contraste': {
        'is_light': False,   # chrome escuro → widgets usam estilo dark
        'ui': {
            'bg':          '#0c1117',
            'panel':       '#131b26',
            'panel2':      '#1a2435',
            'header':      '#080d14',
            'border':      '#1e2d42',
            'border2':     '#2a3d58',
            'accent':      '#2d7dd2',
            'accent2':     '#1f5fa0',
            'accent_lt':   '#5599e8',
            'text':        '#e2e8f4',
            'text_dim':    '#6b7fa0',
            'playing':     '#22c55e',
            'hover':       '#1a2d47',
            'sel':         '#2d7dd2',
            'vu_green':    '#16a34a',
            'vu_yellow':   '#ca8a04',
            'vu_red':      '#dc2626',
            'waveform_bg':   '#060a10',
            'tooltip_bg':    '#1a2d4a',
            'tooltip_text':  '#e2e8f4',
        },
        'playlist': {
            'header':        '#2d6fbe',
            'header_text':   '#ffffff',
            'body_normal':   '#ffffff',
            'body_selecting':'#dbeafe',
            'body_active':   '#c7deff',
            'item_sel':      '#6aaaf5',
            'item_text':     '#1a2540',
            'item_hover':    '#9ec8ff',
            'played_bg':     '#f2f4f8',
            'played_text':   '#8090b0',
            'playing_bg':    '#dcfce7',
            'playing_text':  '#0d6e30',
            'header_active':  '#1e5fa8',
            'header_focused': '#4888cc',
        },
    },
    'verde': {
        'ui': {
            'bg':          '#111111',
            'panel':       '#1a1a1a',
            'panel2':      '#202020',
            'header':      '#0d0d0d',
            'border':      '#2a2a2a',
            'border2':     '#383838',
            'accent':      '#16a34a',
            'accent2':     '#15803d',
            'accent_lt':   '#22c55e',
            'text':        '#ffffff',
            'text_dim':    '#888888',
            'playing':     '#22c55e',
            'hover':       '#0d2218',
            'sel':         '#16a34a',
            'vu_green':    '#00bb44',
            'vu_yellow':   '#ddaa00',
            'vu_red':      '#dd2222',
            'waveform_bg':   '#0a0e14',
            'tooltip_bg':    '#0d2218',
            'tooltip_text':  '#ffffff',
        },
        'playlist': {
            'header':        '#064e2a',
            'header_text':   '#ffffff',
            'body_normal':   '#111827',
            'body_selecting':'#0e3824',
            'body_active':   '#0e4e30',
            'item_sel':      '#1a9858',
            'item_text':     '#ffffff',
            'item_hover':    '#1a8248',
            'played_bg':     '#1a1a2a',
            'played_text':   '#5a6a8a',
            'playing_bg':    '#0a2e14',
            'playing_text':  '#22c55e',
        },
    },
    'laranja': {
        'pre_accent': ('#007a8a', '#00a0b8', '#005060'),
        'ui': {
            'bg':          '#111111',
            'panel':       '#1a1a1a',
            'panel2':      '#202020',
            'header':      '#0d0d0d',
            'border':      '#2a2a2a',
            'border2':     '#383838',
            'accent':      '#c87000',
            'accent2':     '#a05800',
            'accent_lt':   '#e88c00',
            'text':        '#ffffff',
            'text_dim':    '#888888',
            'playing':     '#00dd55',
            'hover':       '#2a1c08',
            'sel':         '#c87000',
            'vu_green':    '#00bb44',
            'vu_yellow':   '#ddaa00',
            'vu_red':      '#dd2222',
            'waveform_bg':   '#0a0e14',
            'tooltip_bg':    '#2a1c08',
            'tooltip_text':  '#ffffff',
        },
        'playlist': {
            'header':        '#7c3500',
            'header_text':   '#ffffff',
            'body_normal':   '#111827',
            'body_selecting':'#3e2505',
            'body_active':   '#522e00',
            'item_sel':      '#b06200',
            'item_text':     '#ffffff',
            'item_hover':    '#985200',
            'played_bg':     '#1a1a2a',
            'played_text':   '#5a6a8a',
            'playing_bg':    '#0d3d18',
            'playing_text':  '#00dd55',
        },
    },
    'roxo': {
        'ui': {
            'bg':          '#111111',
            'panel':       '#1a1a1a',
            'panel2':      '#202020',
            'header':      '#0d0d0d',
            'border':      '#2a2a2a',
            'border2':     '#383838',
            'accent':      '#7c3aed',
            'accent2':     '#6d28d9',
            'accent_lt':   '#9b68f5',
            'text':        '#ffffff',
            'text_dim':    '#888888',
            'playing':     '#00dd55',
            'hover':       '#1e1038',
            'sel':         '#7c3aed',
            'vu_green':    '#00bb44',
            'vu_yellow':   '#ddaa00',
            'vu_red':      '#dd2222',
            'waveform_bg':   '#0a0e14',
            'tooltip_bg':    '#1e1038',
            'tooltip_text':  '#ffffff',
        },
        'playlist': {
            'header':        '#3b0764',
            'header_text':   '#ffffff',
            'body_normal':   '#111827',
            'body_selecting':'#261260',
            'body_active':   '#321878',
            'item_sel':      '#7038d8',
            'item_text':     '#ffffff',
            'item_hover':    '#5c28c0',
            'played_bg':     '#1a1a2a',
            'played_text':   '#5a6a8a',
            'playing_bg':    '#0d3d18',
            'playing_text':  '#00dd55',
        },
    },
    'bpm': {
        'ui': {
            'bg':          '#2a2a2a',
            'panel':       '#383838',
            'panel2':      '#424242',
            'header':      '#1a1a1a',
            'border':      '#555555',
            'border2':     '#686868',
            'accent':      '#00aacc',
            'accent2':     '#008899',
            'accent_lt':   '#00ccdd',
            'text':        '#e8e8e8',
            'text_dim':    '#909090',
            'playing':     '#00ff88',
            'hover':       '#484848',
            'sel':         '#0044cc',
            'vu_green':    '#00bb44',
            'vu_yellow':   '#ddaa00',
            'vu_red':      '#dd2222',
            'waveform_bg':   '#000810',
            'tooltip_bg':    '#1a1a1a',
            'tooltip_text':  '#00ccdd',
        },
        'playlist': {
            'header':        '#484848',
            'header_text':   '#e8e8e8',
            'body_normal':   '#111111',
            'body_selecting':'#161616',
            'body_active':   '#1a1a1a',
            'item_sel':      '#0044cc',
            'item_text':     '#00ccdd',
            'item_hover':    '#2a2a2a',
            'played_bg':     '#0a0a0a',
            'played_text':   '#505050',
            'playing_bg':    '#0d1a10',
            'playing_text':  '#00ff88',
            'scrollbar_bg':  '#5a5a5a',
            'scrollbar_handle': '#00ccdd',
        },
    },
}
THEME_LABELS: dict[str, str] = {
    'dark':      'Dark Blue',
    'verde':     'Dark Green',
    'laranja':   'Dark Orange',
    'roxo':      'Dark Purple',
    'bpm':       'BPM Studio',
    'contraste': 'Contraste',
    'claro':     'Light',
}

# Paleta dos 5 slots de CUE — identificadores de slot, não cor de superfície,
# então não variam por tema. Usada nos botões CUE 1-5 (janela principal e editor).
CUE_SLOT_HUES     = ['#ffcc00', '#ff6600', '#00dd88', '#cc44ff', '#ff4466', '#00bbff']   # vivo
CUE_SLOT_HUES_DIM  = ['#b8860b', '#b85000', '#007744', '#6600aa', '#aa0033', '#006699']  # opaco

C: dict[str, str] = {}
PLAYLIST_COLORS: dict[str, str] = {}
THEME_IS_LIGHT: bool = False
CURRENT_THEME:  str  = 'dark'
PRE_AC: tuple = ('#c05800', '#e06a00', '#8a3a00')   # accent do pré-escuta

def _apply_theme(name: str) -> None:
    global C, PLAYLIST_COLORS, THEME_IS_LIGHT, CURRENT_THEME, PRE_AC
    t = THEMES.get(name, THEMES['dark'])
    C = t['ui']
    PLAYLIST_COLORS = dict(t['playlist'])
    THEME_IS_LIGHT  = t.get('is_light', False)
    CURRENT_THEME   = name
    PRE_AC = t.get('pre_accent', ('#c05800', '#e06a00', '#8a3a00'))
    # cor derivada: playing item quando o mouse passa por cima
    PLAYLIST_COLORS['playing_hover_bg'] = _hex_lighten(PLAYLIST_COLORS['playing_bg'], 0.35)
    _rebuild_panel_ss()

_SS_PANEL: dict[str, str] = {}

def _rebuild_panel_ss() -> None:
    pc  = PLAYLIST_COLORS
    h   = pc['header'];        ht  = pc['header_text']
    bn  = pc['body_normal'];   bs  = pc['body_selecting'];  ba  = pc['body_active']
    sel = pc['item_sel'];      txt = pc['item_text'];       hov = pc['item_hover']
    h_act = pc.get('header_active')  or _hex_emphasize(ba, 0.35)
    h_foc = pc.get('header_focused') or _hex_emphasize(bs, 0.28)
    sb_bg = pc.get('scrollbar_bg')
    sb_h  = pc.get('scrollbar_handle')
    # Nos temas escuros a borda da playlist acompanha a cor do header (sempre
    # iguais, inclusive se o header mudar de cor); no tema claro mantém o
    # contorno de seleção de antes.
    border_inactive = h if not THEME_IS_LIGHT else sel
    _fw   = "normal" if CURRENT_THEME == 'bpm' else "bold"
    _fam  = (f"font-family:'Roboto','DejaVu Sans','Arial',sans-serif;"
             f"font-size:15px;font-weight:{_fw};outline:none;")
    _item_base = (f"height:22px;padding-left:4px;font-weight:{_fw};"
                  f"font-family:'Roboto','DejaVu Sans','Arial',sans-serif;font-size:15px;")
    def _sc(sbg: str, sh: str) -> str:
        return (f"QScrollBar:vertical{{background:{sbg};width:12px;border-radius:4px;margin:2px;}}"
                f"QScrollBar::handle:vertical{{background:{sh};border-radius:4px;min-height:24px;}}"
                f"QScrollBar::handle:vertical:hover{{background:{_hex_emphasize(sh,.3)};}}"
                f"QScrollBar::sub-page:vertical,QScrollBar::add-page:vertical{{background:{sbg};}}"
                "QScrollBar::add-line:vertical,QScrollBar::sub-line:vertical{height:0;}")
    _SS_PANEL['inactive'] = (
        f"QListView{{background:{bn};border:1px solid {border_inactive};border-top:none;"
        f"border-radius:0 0 3px 3px;color:{txt};{_fam}}}"
        f"QListView::item{{{_item_base}border-bottom:1px solid rgba(255,255,255,.06);}}"
        f"QListView::item:selected{{background:{sel};color:{txt};font-weight:{_fw};}}"
        f"QListView::item:selected:active{{background:{sel};color:{txt};font-weight:{_fw};}}"
        f"QListView::item:hover{{background:{hov};font-weight:{_fw};}}"
        "QListView::item:focus{outline:none;}"
        + _sc(sb_bg or _hex_darken(bn, .3), sb_h or h))
    _SS_PANEL['active'] = (
        f"QListView{{background:{ba};border:1px solid {h_act};border-top:none;"
        f"border-radius:0 0 3px 3px;color:{txt};{_fam}}}"
        f"QListView::item{{{_item_base}border-bottom:1px solid rgba(255,255,255,.12);}}"
        f"QListView::item:selected{{background:{sel};color:{txt};font-weight:{_fw};}}"
        f"QListView::item:selected:active{{background:{sel};color:{txt};font-weight:{_fw};}}"
        f"QListView::item:hover{{background:{hov};font-weight:{_fw};}}"
        "QListView::item:focus{outline:none;}"
        + _sc(sb_bg or _hex_darken(ba, .3), sb_h or h_act))
    _SS_PANEL['focused'] = (
        f"QListView{{background:{bs};border:1px solid {h_foc};border-top:none;"
        f"border-radius:0 0 3px 3px;color:{txt};{_fam}}}"
        f"QListView::item{{{_item_base}border-bottom:1px solid rgba(255,255,255,.08);}}"
        f"QListView::item:selected{{background:{sel};color:{txt};font-weight:{_fw};}}"
        f"QListView::item:selected:active{{background:{sel};color:{txt};font-weight:{_fw};}}"
        f"QListView::item:hover{{background:{hov};font-weight:{_fw};}}"
        "QListView::item:focus{outline:none;}"
        + _sc(sb_bg or _hex_darken(bs, .3), sb_h or h_foc))
    _SS_PANEL['hdr_active']  = f"background:{h_act};border-radius:3px 3px 0 0;"
    _SS_PANEL['hdr_focused'] = f"background:{h_foc};border-radius:3px 3px 0 0;"

_apply_theme('bpm')

PANEL_HEADERS = [
    '#002d6b', '#002d6b', '#002d6b',
    '#002d6b', '#002d6b', '#002d6b',
    '#002d6b', '#002d6b', '#002d6b',
]

DATA_FILE = Path.home() / '.djmixplayer' / 'playlists.json'
DB_FILE   = Path.home() / '.djmixplayer' / 'library.db'
SFX_CACHE_DIR = Path.home() / '.djmixplayer' / 'sfx_cache'
LOG_FILE  = Path.home() / '.djmixplayer' / 'djmixplayer.log'

# ── Logging ───────────────────────────────────────────────────────────────────
def _setup_logging() -> logging.Logger:
    LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    from logging.handlers import RotatingFileHandler
    _logger = logging.getLogger('djmixplayer')
    _logger.setLevel(logging.DEBUG)
    if not _logger.handlers:
        _fh = RotatingFileHandler(
            str(LOG_FILE), maxBytes=1_000_000, backupCount=3, encoding='utf-8'
        )
        _fh.setFormatter(logging.Formatter(
            '%(asctime)s [%(levelname)s] %(message)s', datefmt='%Y-%m-%d %H:%M:%S'
        ))
        _logger.addHandler(_fh)
    return _logger

log = _setup_logging()


def _database_is_busy(error: Exception) -> bool:
    if not isinstance(error, sqlite3.OperationalError):
        return False
    code = getattr(error, 'sqlite_errorcode', None)
    if code is not None:
        return (code & 0xff) in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)
    return 'locked' in str(error).lower() or 'busy' in str(error).lower()


class Database:
    """SQLite persistence layer. WAL mode for fast concurrent reads."""

    _SCHEMA = """
    CREATE TABLE IF NOT EXISTS tracks (
        id           INTEGER PRIMARY KEY,
        path         TEXT    UNIQUE NOT NULL,
        display_name TEXT    NOT NULL DEFAULT '',
        custom_name  INTEGER NOT NULL DEFAULT 0,
        mtime        REAL    DEFAULT 0,
        missing      INTEGER DEFAULT 0
    );
    CREATE TABLE IF NOT EXISTS playlists (
        id     INTEGER PRIMARY KEY,
        page   INTEGER NOT NULL,
        panel  INTEGER NOT NULL,
        name   TEXT    NOT NULL DEFAULT '',
        repeat INTEGER DEFAULT 0,
        sequential INTEGER NOT NULL DEFAULT 1,
        overlay INTEGER NOT NULL DEFAULT 0,
        artist_column_fraction REAL,
        UNIQUE(page, panel)
    );
    CREATE TABLE IF NOT EXISTS playlist_tracks (
        playlist_id INTEGER NOT NULL REFERENCES playlists(id) ON DELETE CASCADE,
        track_id    INTEGER NOT NULL REFERENCES tracks(id),
        position    INTEGER NOT NULL,
        PRIMARY KEY (playlist_id, position)
    );
    CREATE TABLE IF NOT EXISTS cue_points (
        track_id INTEGER NOT NULL REFERENCES tracks(id) ON DELETE CASCADE,
        slot     INTEGER NOT NULL CHECK(slot BETWEEN 0 AND 5),
        position REAL    NOT NULL,
        fade_in  INTEGER DEFAULT 1,
        PRIMARY KEY (track_id, slot)
    );
    CREATE TABLE IF NOT EXISTS sfx_slots (
        slot     INTEGER PRIMARY KEY CHECK(slot BETWEEN 0 AND 49),
        track_id INTEGER REFERENCES tracks(id)
    );
    CREATE TABLE IF NOT EXISTS play_deck_slots (
        slot     INTEGER PRIMARY KEY CHECK(slot BETWEEN 0 AND 127),
        track_id INTEGER REFERENCES tracks(id)
    );
    CREATE TABLE IF NOT EXISTS sfx_trim (
        track_id INTEGER PRIMARY KEY REFERENCES tracks(id) ON DELETE CASCADE,
        in_frac  REAL DEFAULT 0,
        out_frac REAL DEFAULT 1,
        fade_in  REAL DEFAULT 0,
        fade_out REAL DEFAULT 0
    );
    CREATE TABLE IF NOT EXISTS played_history (
        track_id INTEGER PRIMARY KEY REFERENCES tracks(id) ON DELETE CASCADE
    );
    CREATE TABLE IF NOT EXISTS settings (
        key   TEXT PRIMARY KEY,
        value TEXT
    );
    CREATE TABLE IF NOT EXISTS artist_cache (
        path   TEXT PRIMARY KEY,
        artist TEXT NOT NULL DEFAULT '',
        mtime  REAL DEFAULT 0
    );
    CREATE TABLE IF NOT EXISTS slot_labels (
        context TEXT    NOT NULL CHECK(context IN ('sfx','deck')),
        slot    INTEGER NOT NULL,
        label   TEXT    NOT NULL DEFAULT '',
        color   TEXT    NOT NULL DEFAULT '',
        PRIMARY KEY (context, slot)
    );
    CREATE TABLE IF NOT EXISTS profiles (
        id         INTEGER PRIMARY KEY,
        name       TEXT    UNIQUE NOT NULL,
        data       TEXT    NOT NULL DEFAULT '{}',
        created_at TEXT    DEFAULT (datetime('now')),
        updated_at TEXT    DEFAULT (datetime('now'))
    );
    """

    def __init__(self):
        self._conn: sqlite3.Connection | None = None

    def open(self) -> None:
        if self._conn is not None:
            return
        DB_FILE.parent.mkdir(parents=True, exist_ok=True)
        for attempt in range(2):
            conn = sqlite3.connect(str(DB_FILE), timeout=3.0, check_same_thread=False)
            self._conn = conn
            try:
                if conn.execute("PRAGMA journal_mode").fetchone()[0] != 'wal':
                    conn.execute("PRAGMA journal_mode=WAL").fetchone()
                conn.execute("PRAGMA synchronous=NORMAL")
                conn.execute("PRAGMA foreign_keys=ON")
                self._initialize_schema()
                return
            except Exception as error:
                self.close()
                if attempt or not _database_is_busy(error):
                    raise
                log.info('Banco em uso durante a abertura; tentando novamente')
                time.sleep(0.25)

    def _initialize_schema(self):
        # Mantém a leitura das colunas e as alterações na mesma transação.
        self._conn.executescript("BEGIN IMMEDIATE;\n" + self._SCHEMA)
        for table, columns in (
            ('tracks', {'custom_name': 'INTEGER NOT NULL DEFAULT 0',
                        'default_cue': 'INTEGER DEFAULT -1'}),
            ('playlists', {'automix': 'INTEGER DEFAULT 0',
                           'automix_fade_secs': 'INTEGER DEFAULT 5',
                           'sequential': 'INTEGER NOT NULL DEFAULT 1',
                           'overlay': 'INTEGER NOT NULL DEFAULT 0',
                           'artist_column_fraction': 'REAL'}),
        ):
            existing = {row[1] for row in self._conn.execute(f"PRAGMA table_info({table})")}
            for column, definition in columns.items():
                if column not in existing:
                    self._conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
        # Migra cue_points para suportar slot 0-5 (era 0-4)
        row = self._conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='cue_points'"
        ).fetchone()
        if row and 'AND 4' in row[0]:
            self._conn.execute("""
                CREATE TABLE cue_points_new (
                    track_id INTEGER NOT NULL REFERENCES tracks(id) ON DELETE CASCADE,
                    slot     INTEGER NOT NULL CHECK(slot BETWEEN 0 AND 5),
                    position REAL    NOT NULL,
                    fade_in  INTEGER DEFAULT 1,
                    PRIMARY KEY (track_id, slot)
                )
            """)
            self._conn.execute("INSERT INTO cue_points_new SELECT * FROM cue_points")
            self._conn.execute("DROP TABLE cue_points")
            self._conn.execute("ALTER TABLE cue_points_new RENAME TO cue_points")
        # Migra play_deck_slots de 64 para 128 slots
        pd_row = self._conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='play_deck_slots'"
        ).fetchone()
        if pd_row and 'AND 63' in pd_row[0]:
            self._conn.execute("""
                CREATE TABLE play_deck_slots_new (
                    slot     INTEGER PRIMARY KEY CHECK(slot BETWEEN 0 AND 127),
                    track_id INTEGER REFERENCES tracks(id)
                )
            """)
            self._conn.execute("INSERT INTO play_deck_slots_new SELECT * FROM play_deck_slots")
            self._conn.execute("DROP TABLE play_deck_slots")
            self._conn.execute("ALTER TABLE play_deck_slots_new RENAME TO play_deck_slots")
        self.ensure_default_profile()
        self._conn.commit()

    def close(self) -> None:
        if self._conn:
            self._conn.close()
            self._conn = None

    # ── track helpers ──────────────────────────────────────────────────────
    def ensure_track(self, path: str, display_name: str = '', mtime: float = 0) -> int:
        """Insert or update a track; return its id."""
        cur = self._conn.execute(
            "INSERT INTO tracks(path, display_name, mtime) VALUES(?,?,?) "
            "ON CONFLICT(path) DO UPDATE SET "
            "display_name=CASE WHEN tracks.custom_name THEN tracks.display_name ELSE excluded.display_name END, "
            "mtime=excluded.mtime "
            "RETURNING id", (path, display_name, mtime))
        row = cur.fetchone()
        if row:
            return row[0]
        return self._conn.execute("SELECT id FROM tracks WHERE path=?", (path,)).fetchone()[0]

    def get_track_names(self) -> dict[str, str]:
        """Return {path: display_name} for all tracks."""
        rows = self._conn.execute("SELECT path, display_name FROM tracks").fetchall()
        return {r[0]: r[1] for r in rows}

    def get_missing_flags(self) -> dict[str, int]:
        """Return {path: missing} for all tracks."""
        rows = self._conn.execute("SELECT path, missing FROM tracks").fetchall()
        return {r[0]: r[1] for r in rows}

    def update_missing_flags(self, flags: dict[str, int]) -> None:
        """Batch-update missing column."""
        self._conn.executemany(
            "UPDATE tracks SET missing=? WHERE path=?",
            [(v, k) for k, v in flags.items()])
        self._conn.commit()

    def get_track_name(self, path: str) -> str:
        row = self._conn.execute("SELECT display_name FROM tracks WHERE path=?", (path,)).fetchone()
        return row[0] if row else ''

    def set_track_name(self, path: str, name: str, mtime: float, *, custom: bool) -> None:
        with self._conn:
            self._conn.execute(
                "INSERT INTO tracks(path, display_name, mtime, custom_name) VALUES(?,?,?,?) "
                "ON CONFLICT(path) DO UPDATE SET display_name=excluded.display_name, "
                "mtime=excluded.mtime, custom_name=excluded.custom_name",
                (path, name, mtime, int(custom)))

    def get_all_paths(self) -> list[str]:
        rows = self._conn.execute("SELECT path FROM tracks").fetchall()
        return [r[0] for r in rows]

    # ── cache de artista (metadados) ────────────────────────────────────────
    def get_artist_cache(self) -> dict[str, tuple[str, float]]:
        """Return {path: (artist, mtime)} — usado pra não reler os arquivos
        do zero a cada execução do app."""
        rows = self._conn.execute("SELECT path, artist, mtime FROM artist_cache").fetchall()
        return {r[0]: (r[1], r[2]) for r in rows}

    def save_artist_cache(self, entries: list[tuple[str, str, float]]) -> None:
        """entries: lista de (path, artist, mtime). Upsert em lote."""
        if not entries:
            return
        self._conn.executemany(
            "INSERT INTO artist_cache(path, artist, mtime) VALUES(?,?,?) "
            "ON CONFLICT(path) DO UPDATE SET artist=excluded.artist, mtime=excluded.mtime",
            entries)
        self._conn.commit()

    # ── settings ───────────────────────────────────────────────────────────
    def get_settings(self) -> dict[str, str]:
        rows = self._conn.execute("SELECT key, value FROM settings").fetchall()
        return {r[0]: r[1] for r in rows}

    def set_setting(self, key: str, value: str) -> None:
        self._conn.execute(
            "INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value))
        self._conn.commit()

    def set_settings(self, d: dict) -> None:
        self._conn.executemany(
            "INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            [(k, str(v)) for k, v in d.items()])
        self._conn.commit()

    # ── playlists ──────────────────────────────────────────────────────────
    @staticmethod
    def normalize_column_fraction(value) -> float | None:
        try:
            fraction = float(value)
        except (TypeError, ValueError, OverflowError):
            return None
        if not -float('inf') < fraction < float('inf'):
            return None
        return max(0.18, min(0.82, fraction))

    def load_playlists(self) -> list[list[dict]]:
        """Return the playlists and their settings grouped by page."""
        pages: list[list[dict]] = [[] for _ in range(8)]
        pls = self._conn.execute(
            "SELECT id, page, panel, name, repeat, automix, automix_fade_secs, sequential, overlay, "
            "artist_column_fraction "
            "FROM playlists ORDER BY page, panel"
        ).fetchall()
        if not pls:
            return pages
        # Uma única query para todas as faixas de todas as playlists — elimina N+1
        all_tracks = self._conn.execute(
            "SELECT pt.playlist_id, t.path "
            "FROM playlist_tracks pt JOIN tracks t ON t.id = pt.track_id "
            "ORDER BY pt.playlist_id, pt.position"
        ).fetchall()
        tracks_by_pl: dict[int, list[str]] = {}
        for pl_id, path in all_tracks:
            tracks_by_pl.setdefault(pl_id, []).append(path)
        for (pl_id, page, panel, name, repeat, automix, automix_fade_secs, sequential, overlay,
             artist_column_fraction) in pls:
            if 0 <= page < 8 and panel >= 0:
                while len(pages[page]) <= panel:
                    pages[page].append({'name': '', 'repeat': 0, 'songs': []})
                pages[page][panel] = {
                    'name': name,
                    'repeat': repeat,
                    'sequential': bool(sequential),
                    'overlay': bool(overlay),
                    'artist_column_fraction': self.normalize_column_fraction(artist_column_fraction),
                    'automix': bool(automix),
                    'automix_fade_secs': automix_fade_secs or 5,
                    'songs': tracks_by_pl.get(pl_id, []),
                }
        return pages

    def save_playlists(self, pages_data: list) -> None:
        """Save all playlists from pages_data (list of pages, each a list of panel dicts)."""
        with self._conn:
            for page_idx, page in enumerate(pages_data):
                for panel_idx, panel in enumerate(page):
                    name             = panel.get('name', '')
                    repeat           = int(panel.get('repeat', 0))
                    sequential       = int(bool(panel.get('sequential', True)))
                    overlay          = int(bool(panel.get('overlay', False)))
                    automix          = int(bool(panel.get('automix', False)))
                    automix_fade_secs = int(panel.get('automix_fade_secs', 5))
                    column_fraction   = self.normalize_column_fraction(panel.get('artist_column_fraction'))
                    songs            = panel.get('songs', [])
                    # upsert playlist
                    self._conn.execute(
                        "INSERT INTO playlists(page,panel,name,repeat,automix,automix_fade_secs,sequential,overlay,"
                        "artist_column_fraction) VALUES(?,?,?,?,?,?,?,?,?) "
                        "ON CONFLICT(page,panel) DO UPDATE SET name=excluded.name, repeat=excluded.repeat,"
                        " automix=excluded.automix, automix_fade_secs=excluded.automix_fade_secs,"
                        " sequential=excluded.sequential, overlay=excluded.overlay,"
                        " artist_column_fraction=excluded.artist_column_fraction",
                        (page_idx, panel_idx, name, repeat, automix, automix_fade_secs, sequential,
                         overlay, column_fraction))
                    pl_id = self._conn.execute(
                        "SELECT id FROM playlists WHERE page=? AND panel=?",
                        (page_idx, panel_idx)).fetchone()[0]
                    # replace tracks
                    self._conn.execute("DELETE FROM playlist_tracks WHERE playlist_id=?", (pl_id,))
                    if songs:
                        placeholders = ','.join('?' * len(songs))
                        rows = self._conn.execute(
                            f"SELECT path, id FROM tracks WHERE path IN ({placeholders})",
                            songs).fetchall()
                        path_to_id = {r[0]: r[1] for r in rows}
                        self._conn.executemany(
                            "INSERT OR IGNORE INTO playlist_tracks(playlist_id,track_id,position) VALUES(?,?,?)",
                            [(pl_id, path_to_id[p], pos)
                             for pos, p in enumerate(songs) if p in path_to_id])

    def clear_playlists(self) -> None:
        """Remove todas as playlists do banco (usado antes de import)."""
        with self._conn:
            self._conn.execute("DELETE FROM playlists")
            # playlist_tracks é deletado em cascade (PRAGMA foreign_keys=ON)

    # ── profiles ───────────────────────────────────────────────────────────
    def ensure_default_profile(self) -> None:
        """Garante que o perfil PADRÃO existe (dados vazios se não existir)."""
        import json as _json
        empty = _json.dumps({'playlists': [], 'sfx_slots': [], 'play_deck_slots': []})
        self._conn.execute(
            "INSERT OR IGNORE INTO profiles(name, data) VALUES(?, ?)",
            (_PROFILE_DEFAULT, empty))

    def list_profiles(self) -> list[str]:
        rows = self._conn.execute(
            "SELECT name FROM profiles ORDER BY name COLLATE NOCASE"
        ).fetchall()
        names = [r[0] for r in rows]
        if _PROFILE_DEFAULT in names:
            names.remove(_PROFILE_DEFAULT)
            names.insert(0, _PROFILE_DEFAULT)
        return names

    def save_profile(self, name: str, data: dict) -> None:
        import json as _json
        blob = _json.dumps(data, ensure_ascii=False)
        with self._conn:
            self._conn.execute(
                "INSERT INTO profiles(name,data) VALUES(?,?) "
                "ON CONFLICT(name) DO UPDATE SET data=excluded.data,"
                " updated_at=datetime('now')",
                (name, blob))

    def load_profile(self, name: str) -> dict | None:
        import json as _json
        row = self._conn.execute(
            "SELECT data FROM profiles WHERE name=?", (name,)
        ).fetchone()
        return _json.loads(row[0]) if row else None

    def delete_profile(self, name: str) -> None:
        with self._conn:
            self._conn.execute("DELETE FROM profiles WHERE name=?", (name,))

    def rename_profile(self, old: str, new: str) -> None:
        with self._conn:
            self._conn.execute(
                "UPDATE profiles SET name=? WHERE name=?", (new, old))

    def export_all_profiles(self) -> dict[str, dict]:
        import json as _json
        rows = self._conn.execute("SELECT name, data FROM profiles").fetchall()
        return {r[0]: _json.loads(r[1]) for r in rows}

    def import_profiles(self, profiles: dict[str, dict]) -> None:
        import json as _json
        with self._conn:
            for name, data in profiles.items():
                if name == _PROFILE_DEFAULT:
                    continue
                blob = _json.dumps(data, ensure_ascii=False)
                self._conn.execute(
                    "INSERT INTO profiles(name,data) VALUES(?,?) "
                    "ON CONFLICT(name) DO UPDATE SET data=excluded.data",
                    (name, blob))

    # ── cue points ─────────────────────────────────────────────────────────
    def load_cue_points(self) -> tuple[dict, dict]:
        """Return (CUE_POINTS, CUE_FADEIN) dicts."""
        cue_points: dict[str, list] = {}
        cue_fadein: dict[str, list] = {}
        rows = self._conn.execute(
            "SELECT t.path, cp.slot, cp.position, cp.fade_in "
            "FROM cue_points cp JOIN tracks t ON t.id=cp.track_id").fetchall()
        for path, slot, pos, fi in rows:
            if path not in cue_points:
                cue_points[path] = [None] * 6
                cue_fadein[path] = [True] * 6
            cue_points[path][slot] = pos
            cue_fadein[path][slot] = bool(fi)
        return cue_points, cue_fadein

    def save_cue_points(self, cue_points: dict, cue_fadein: dict) -> None:
        with self._conn:
            for path, slots in cue_points.items():
                if not any(v is not None for v in slots):
                    continue
                track_id = self._conn.execute(
                    "SELECT id FROM tracks WHERE path=?", (path,)).fetchone()
                if not track_id:
                    continue
                tid = track_id[0]
                self._conn.execute("DELETE FROM cue_points WHERE track_id=?", (tid,))
                fi_list = cue_fadein.get(path, [True]*6)
                for slot, pos in enumerate(slots):
                    if pos is not None:
                        self._conn.execute(
                            "INSERT INTO cue_points(track_id,slot,position,fade_in) VALUES(?,?,?,?)",
                            (tid, slot, pos, int(fi_list[slot])))

    # ── cue de início padrão ─────────────────────────────────────────────
    def load_default_cues(self) -> dict[str, int]:
        rows = self._conn.execute(
            "SELECT path, default_cue FROM tracks WHERE default_cue >= 0").fetchall()
        return {r[0]: r[1] for r in rows}

    def save_default_cues(self, defaults: dict[str, int]) -> None:
        with self._conn:
            self._conn.execute("UPDATE tracks SET default_cue=-1 WHERE default_cue>=0")
            for path, idx in defaults.items():
                self._conn.execute(
                    "UPDATE tracks SET default_cue=? WHERE path=?", (idx, path))

    # ── sfx in/out + fade ────────────────────────────────────────────────
    def load_sfx_trim(self) -> dict[str, dict]:
        rows = self._conn.execute(
            "SELECT t.path, st.in_frac, st.out_frac, st.fade_in, st.fade_out "
            "FROM sfx_trim st JOIN tracks t ON t.id=st.track_id").fetchall()
        return {path: {'in': i, 'out': o, 'fade_in': fi, 'fade_out': fo}
                for path, i, o, fi, fo in rows}

    def save_sfx_trim(self, trims: dict[str, dict]) -> None:
        with self._conn:
            for path, t in trims.items():
                if _sfx_trim_is_default(t):
                    continue
                track_id = self._conn.execute(
                    "SELECT id FROM tracks WHERE path=?", (path,)).fetchone()
                if not track_id:
                    continue
                self._conn.execute(
                    "INSERT INTO sfx_trim(track_id,in_frac,out_frac,fade_in,fade_out) "
                    "VALUES(?,?,?,?,?) ON CONFLICT(track_id) DO UPDATE SET "
                    "in_frac=excluded.in_frac, out_frac=excluded.out_frac, "
                    "fade_in=excluded.fade_in, fade_out=excluded.fade_out",
                    (track_id[0], t['in'], t['out'], t['fade_in'], t['fade_out']))

    # ── sfx slots ──────────────────────────────────────────────────────────
    def load_sfx_slots(self) -> list[str | None]:
        slots: list[str | None] = [None] * 50
        rows = self._conn.execute(
            "SELECT ss.slot, t.path FROM sfx_slots ss JOIN tracks t ON t.id=ss.track_id").fetchall()
        for slot, path in rows:
            if 0 <= slot < 50:
                slots[slot] = path
        return slots

    def save_sfx_slots(self, slots: list) -> None:
        with self._conn:
            self._conn.execute("DELETE FROM sfx_slots")
            for i, path in enumerate(slots[:50]):
                if path:
                    track_id = self._conn.execute(
                        "SELECT id FROM tracks WHERE path=?", (path,)).fetchone()
                    if not track_id:
                        dn = display_name(path)
                        mt = _file_mtime(path)
                        self.ensure_track(path, dn, mt)
                        track_id = self._conn.execute(
                            "SELECT id FROM tracks WHERE path=?", (path,)).fetchone()
                    if track_id:
                        self._conn.execute(
                            "INSERT OR REPLACE INTO sfx_slots(slot,track_id) VALUES(?,?)",
                            (i, track_id[0]))

    # ── play deck slots ────────────────────────────────────────────────────
    def load_play_deck_slots(self) -> list[str | None]:
        slots: list[str | None] = [None] * 128
        rows = self._conn.execute(
            "SELECT pd.slot, t.path FROM play_deck_slots pd JOIN tracks t ON t.id=pd.track_id"
        ).fetchall()
        for slot, path in rows:
            if 0 <= slot < 128:
                slots[slot] = path
        return slots

    def save_play_deck_slots(self, slots: list) -> None:
        with self._conn:
            self._conn.execute("DELETE FROM play_deck_slots")
            for i, path in enumerate(slots[:128]):
                if path:
                    track_id = self._conn.execute(
                        "SELECT id FROM tracks WHERE path=?", (path,)).fetchone()
                    if not track_id:
                        dn = display_name(path)
                        mt = _file_mtime(path)
                        self.ensure_track(path, dn, mt)
                        track_id = self._conn.execute(
                            "SELECT id FROM tracks WHERE path=?", (path,)).fetchone()
                    if track_id:
                        self._conn.execute(
                            "INSERT OR REPLACE INTO play_deck_slots(slot,track_id) VALUES(?,?)",
                            (i, track_id[0]))

    # ── slot labels / colors ───────────────────────────────────────────────
    def load_slot_labels(self, context: str) -> tuple[dict, dict]:
        labels: dict[int, str] = {}
        colors: dict[int, str] = {}
        rows = self._conn.execute(
            "SELECT slot, label, color FROM slot_labels WHERE context=?", (context,)).fetchall()
        for slot, label, color in rows:
            if label: labels[slot] = label
            if color: colors[slot] = color
        return labels, colors

    def save_slot_labels(self, context: str, labels: dict, colors: dict) -> None:
        all_slots = set(labels) | set(colors)
        with self._conn:
            self._conn.execute("DELETE FROM slot_labels WHERE context=?", (context,))
            for slot in all_slots:
                label = labels.get(slot, '')
                color = colors.get(slot, '')
                if label or color:
                    self._conn.execute(
                        "INSERT INTO slot_labels(context,slot,label,color) VALUES(?,?,?,?)",
                        (context, slot, label, color))

    # ── played history ─────────────────────────────────────────────────────
    def load_played_history(self) -> set[str]:
        rows = self._conn.execute(
            "SELECT t.path FROM played_history ph JOIN tracks t ON t.id=ph.track_id").fetchall()
        return {r[0] for r in rows}

    def save_played_history(self, played: set[str]) -> None:
        with self._conn:
            self._conn.execute("DELETE FROM played_history")
            for path in played:
                track_id = self._conn.execute(
                    "SELECT id FROM tracks WHERE path=?", (path,)).fetchone()
                if track_id:
                    self._conn.execute(
                        "INSERT OR IGNORE INTO played_history(track_id) VALUES(?)", (track_id[0],))

    # ── export / import (JSON interchange) ────────────────────────────────
    def export_to_json(self) -> dict:
        """Serialize full DB state to the same JSON format as old playlists.json."""
        pages = self.load_playlists()
        cue_points, cue_fadein = self.load_cue_points()
        sfx_slots = self.load_sfx_slots()
        played = self.load_played_history()
        settings = self.get_settings()

        cue_to_save = {p: s for p, s in cue_points.items() if any(v is not None for v in s)}
        fadein_to_save = {p: f for p, f in cue_fadein.items() if p in cue_to_save and not all(f)}

        pd_slots = self.load_play_deck_slots()

        return {
            'playlists': pages,
            'settings': settings,
            'cue_points': cue_to_save,
            'cue_fadein': fadein_to_save,
            'sfx_slots': sfx_slots,
            'play_deck_slots': pd_slots,
            'played_paths': list(played),
            'profiles': self.export_all_profiles(),
        }

    def import_from_json(self, data: dict, splash=None) -> None:
        """Populate DB from JSON dict (same format as old playlists.json). One-time cost."""
        if isinstance(data, list):
            playlists, settings = data, {}
        else:
            playlists = data.get('playlists', [])
            settings  = data.get('settings', {})

        # Collect all unique paths
        all_paths: list[str] = []
        for page in playlists:
            for panel in (page if isinstance(page, list) else []):
                songs = panel.get('songs', []) if isinstance(panel, dict) else panel
                all_paths.extend(songs)
        for path in data.get('sfx_slots', []):
            if path:
                all_paths.append(path)
        for path in data.get('play_deck_slots', []):
            if path:
                all_paths.append(path)

        all_paths = list(dict.fromkeys(all_paths))  # deduplicate, preserve order
        total = len(all_paths)

        with self._conn:
            for i, path in enumerate(all_paths):
                if splash and total > 0 and i % 50 == 0:
                    pct = 60 + int(30 * i / total)
                    splash.set_status(f'Migrando biblioteca... {i}/{total}', pct)
                dn = display_name(path)
                mt = _file_mtime(path)
                self.ensure_track(path, dn, mt)

        if settings:
            self.set_settings({k: str(v) for k, v in settings.items()})

        # Build pages_data in the expected format
        pages_data = []
        for page in playlists:
            panels = []
            for panel in (page if isinstance(page, list) else [page]):
                if isinstance(panel, dict):
                    panels.append(panel)
                else:
                    panels.append({'name': '', 'repeat': 0, 'songs': []})
            pages_data.append(panels)
        self.clear_playlists()
        self.save_playlists(pages_data)

        cue_data = data.get('cue_points', {})
        fadein_data = data.get('cue_fadein', {})
        cue_points: dict[str, list] = {}
        cue_fadein: dict[str, list] = {}
        for path, slots in cue_data.items():
            if isinstance(slots, list):
                cue_points[path] = ([(float(v) if v is not None else None) for v in slots] + [None]*6)[:6]
        for path, flags in fadein_data.items():
            if isinstance(flags, list):
                cue_fadein[path] = ([bool(v) for v in flags] + [True]*6)[:6]
        self.save_cue_points(cue_points, cue_fadein)

        sfx_raw = data.get('sfx_slots', [])
        self.save_sfx_slots(sfx_raw)

        pd_raw = data.get('play_deck_slots', [])
        self.save_play_deck_slots(pd_raw)

        played_list = data.get('played_paths', [])
        self.save_played_history(set(played_list))
        if 'profiles' in data:
            self.import_profiles(data['profiles'])

    def migrate_from_json(self, json_file: Path, splash=None) -> None:
        """One-time migration from playlists.json to SQLite."""
        with open(json_file, 'r', encoding='utf-8') as f:
            data = json.load(f)
        self.import_from_json(data, splash=splash)


DB = Database()


def _reset_database() -> bool:
    """Move o banco e seus arquivos de diário para um backup no mesmo diretório."""
    import datetime
    stamp = datetime.datetime.now().strftime('%Y%m%d_%H%M%S_%f')
    DB.close()
    backup = DB_FILE.with_name(f'{DB_FILE.name}.bak_{stamp}')
    files = [(DB_FILE, backup)]
    for suffix in ('-wal', '-shm'):
        files.append((DB_FILE.with_name(DB_FILE.name + suffix), backup.with_name(backup.name + suffix)))
    files.append((DATA_FILE, DATA_FILE.with_name(f'{DATA_FILE.name}.bak_{stamp}')))
    moved = []
    log.info(f'Iniciando reset do banco (stamp={stamp})')
    try:
        for path, destination in files:
            if path.exists():
                path.rename(destination)
                moved.append((path, destination))
                log.info('Backup: %s → %s', path, destination)
    except OSError:
        log.exception('Reset cancelado durante o backup')
        for path, destination in reversed(moved):
            if not path.exists():
                try:
                    destination.rename(path)
                except OSError:
                    log.exception('Backup permanece em %s', destination)
        return False
    return True


# ── Helpers ───────────────────────────────────────────────────────────────────
def get_duration(path: str) -> str:
    try:
        if HAS_MUTAGEN:
            f = MutagenFile(path)
            if f and hasattr(f, 'info') and hasattr(f.info, 'length'):
                s = int(f.info.length)
                return f"{s // 60:02d}:{s % 60:02d}"
    except Exception:
        pass
    return '--:--'


def _fmt_mmssms(secs: float) -> str:
    """'mm:ss.mmm' — usado no tempo decorrido/restante do player."""
    total_ms = max(0, int(round(secs * 1000)))
    ms = total_ms % 1000
    total_s = total_ms // 1000
    m, s = divmod(total_s, 60)
    return f"{m:02d}:{s:02d}.{ms:03d}"


def _extract_cover_image(path: str, size: int = 78) -> 'QImage | None':
    """Extrai a capa embutida nos metadados do arquivo (ID3 APIC, FLAC picture,
    MP4 covr, Vorbis metadata_block_picture), já redimensionada. None se não achar.
    Devolve QImage (não QPixmap) porque QImage é seguro de decodificar fora da
    thread principal — usado tanto pelo caminho síncrono (get_cover_pixmap)
    quanto pelo _CoverLoadThread em background."""
    if not HAS_MUTAGEN:
        return None
    data = None
    ext = Path(path).suffix.lower()
    try:
        if ext in ('.mp3', '.wav', '.mp2'):
            from mutagen.id3 import ID3
            apics = ID3(path).getall('APIC')
            if apics:
                data = apics[0].data
        elif ext == '.flac':
            from mutagen.flac import FLAC
            pics = FLAC(path).pictures
            if pics:
                data = pics[0].data
        elif ext in ('.m4a', '.mp4', '.aac'):
            from mutagen.mp4 import MP4
            tags = MP4(path).tags
            covr = tags.get('covr') if tags else None
            if covr:
                data = bytes(covr[0])
        elif ext in ('.ogg', '.opus'):
            import base64
            from mutagen.flac import Picture
            f = MutagenFile(path)
            b64 = f.get('metadata_block_picture', [None])[0] if f else None
            if b64:
                data = Picture(base64.b64decode(b64)).data
    except Exception:
        return None

    if not data:
        return None
    try:
        img = QImage()
        if not img.loadFromData(data):
            return None
        img = img.scaled(size, size, Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                          Qt.TransformationMode.SmoothTransformation)
        # KeepAspectRatioByExpanding cobre o quadrado mas não corta o excesso —
        # uma thumbnail 16:9 do YouTube vira algo tipo 138x78, não 78x78. Sem
        # cortar pro quadrado exato, o QLabel (setScaledContents) estica a
        # imagem pra caber, distorcendo.
        if img.width() != size or img.height() != size:
            x = max(0, (img.width() - size) // 2)
            y = max(0, (img.height() - size) // 2)
            img = img.copy(x, y, size, size)
        return img
    except Exception:
        return None


def get_cover_pixmap(path: str, size: int = 78) -> 'QPixmap | None':
    """Versão síncrona (thread principal) de _extract_cover_image. Abre o
    arquivo, faz parsing de tags e decodifica/escala a imagem — pode levar
    dezenas de ms, então trocas de faixa devem preferir _CoverLoadThread via
    MainWindow._request_cover() em vez de chamar isso direto."""
    img = _extract_cover_image(path, size)
    return QPixmap.fromImage(img) if img is not None else None


class _CoverLoadThread(QThread):
    """Decodifica a capa embutida em background pra não travar a UI a cada
    troca de faixa (abrir arquivo + parsing de tags + decode de imagem
    embutida, às vezes grande, era feito síncrono na UI thread antes)."""
    sig_done = pyqtSignal(str, int, object)   # path, size, QImage | None

    def __init__(self, path: str, size: int = 78):
        super().__init__()
        self._path = path
        self._size = size

    def run(self):
        img = _extract_cover_image(self._path, self._size)
        self.sig_done.emit(self._path, self._size, img)


_COVER_CACHE: 'OrderedDict[tuple, QPixmap | None]' = OrderedDict()
_COVER_CACHE_MAX = 300


_COVER_PLACEHOLDER_CACHE: dict[int, QPixmap] = {}


def get_cover_placeholder(size: int) -> QPixmap:
    """Ícone do app em transparência, usado quando a música não tem capa embutida."""
    cached = _COVER_PLACEHOLDER_CACHE.get(size)
    if cached is not None:
        return cached

    canvas = QPixmap(size, size)
    canvas.fill(Qt.GlobalColor.transparent)

    _base_path = Path(sys._MEIPASS) if hasattr(sys, '_MEIPASS') else Path(__file__).parent
    icon_path = None
    for _name in ('icon_256.png', 'icon_256.ico', 'icon.png', 'icon.ico'):
        _p = _base_path / 'assets' / _name
        if _p.exists():
            icon_path = _p
            break

    if icon_path is not None:
        src = QPixmap(str(icon_path)).scaled(
            int(size * 0.7), int(size * 0.7),
            Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)

        # tons de cinza preservando a transparência: desatura numa cópia opaca
        # e depois recorta pelo alpha original via composição DestinationIn
        src_img = src.toImage().convertToFormat(QImage.Format.Format_ARGB32)
        gray_img = src_img.convertToFormat(QImage.Format.Format_Grayscale8) \
                           .convertToFormat(QImage.Format.Format_ARGB32)
        gp = QPainter(gray_img)
        gp.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationIn)
        gp.drawImage(0, 0, src_img)
        gp.end()
        src = QPixmap.fromImage(gray_img)

        p = QPainter(canvas)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setOpacity(0.16)
        p.drawPixmap((size - src.width()) // 2, (size - src.height()) // 2, src)
        p.end()

    _COVER_PLACEHOLDER_CACHE[size] = canvas
    return canvas


def display_name(path: str) -> str:
    import re as _re
    _GENERIC = {
        'unknown artist', 'artista desconhecido', 'unknown', 'desconhecido',
        'various artists', 'vários artistas', 'no artist', 'sem artista',
    }
    def _is_generic(s: str) -> bool:
        if not s:
            return True
        sl = s.strip().lower()
        if sl in _GENERIC:
            return True
        if _re.fullmatch(r'(track|faixa|pista|titre)\s*\d+', sl):
            return True
        return False

    name = ''
    if HAS_MUTAGEN:
        try:
            f = MutagenFile(path, easy=True)
            if f:
                title  = (f.get('title',  [''])[0] or '').strip()
                artist = (f.get('artist', [''])[0] or '').strip()
                good_title  = title  and not _is_generic(title)
                good_artist = artist and not _is_generic(artist)
                if good_title and good_artist:
                    name = f"{artist} — {title}"
                elif good_title:
                    name = title
                elif good_artist:
                    name = artist
        except Exception:
            pass
    if not name:
        name = Path(path).stem
    return name.upper()


_ARTIST_CACHE: dict[str, str] = {}
_ARTIST_CACHE_PRIMED = False


def _prime_artist_cache() -> None:
    """Carrega o cache de artistas salvo no banco (uma vez por execução), pra
    não precisar reler os arquivos do zero a cada vez que o app abre."""
    global _ARTIST_CACHE_PRIMED
    if _ARTIST_CACHE_PRIMED:
        return
    _ARTIST_CACHE_PRIMED = True
    try:
        for path, (artist, mtime) in DB.get_artist_cache().items():
            if _file_mtime(path) == mtime:
                _ARTIST_CACHE[path] = artist
    except Exception:
        pass


_ARTIST_UNSAVED: dict[str, str] = {}   # lidos via get_artist() ainda não persistidos

def get_artist(path: str) -> str:
    """Artista dos metadados (cacheado em memória + banco — filtro/busca
    chamam isso a cada tecla digitada / arquivo escaneado, então não dá pra
    reler o arquivo toda vez nem repetir isso a cada execução do app)."""
    _prime_artist_cache()
    cached = _ARTIST_CACHE.get(path)
    if cached is not None:
        return cached
    artist = ''
    if HAS_MUTAGEN:
        try:
            f = MutagenFile(path, easy=True)
            if f:
                artist = (f.get('artist', [''])[0] or '').strip()
        except Exception:
            pass
    _ARTIST_CACHE[path] = artist
    # Acumula para persistir no banco em lote (evita 1 write por chamada)
    _ARTIST_UNSAVED[path] = artist
    if len(_ARTIST_UNSAVED) >= 50:
        _flush_artist_cache()
    return artist


def _flush_artist_cache() -> None:
    """Persiste metadados de artista lidos on-demand no banco."""
    if not _ARTIST_UNSAVED:
        return
    try:
        entries = [(p, a, _file_mtime(p)) for p, a in _ARTIST_UNSAVED.items()]
        DB.save_artist_cache(entries)
        _ARTIST_UNSAVED.clear()
    except Exception:
        pass


def _file_mtime(path: str) -> float:
    try:
        return os.path.getmtime(path)
    except OSError:
        return 0.0


def _sfx_cache_key(path: str, mtime: float, in_frac: float, out_frac: float,
                    fade_in: float, fade_out: float) -> str:
    raw = f"{path}|{mtime:.3f}|{in_frac:.6f}|{out_frac:.6f}|{fade_in:.4f}|{fade_out:.4f}"
    return hashlib.sha1(raw.encode('utf-8')).hexdigest()


def _render_sfx_segment(path: str, in_frac: float, out_frac: float,
                         fade_in: float, fade_out: float) -> bytes:
    """Lê o arquivo (soundfile → pyav → ffmpeg), recorta e aplica fade.
    Devolve bytes de WAV PCM_16. Suporta WMA, AAC, M4A e qualquer formato
    que um dos backends conseguir decodificar."""
    import numpy as np
    data: 'np.ndarray | None' = None
    sr: float = 44100.0

    if HAS_SF:
        try:
            data, _sr = sf.read(path, dtype='float32', always_2d=True)
            sr = float(_sr)
        except Exception:
            pass

    if data is None and HAS_AV:
        try:
            container = _av.open(path)
            ast = next((s for s in container.streams if s.type == 'audio'), None)
            if ast:
                native_sr = ast.sample_rate or 44100
                rs = _av.AudioResampler(format='fltp', layout='stereo', rate=native_sr)
                frs: list = []
                for frame in container.decode(audio=0):
                    for rf in rs.resample(frame):
                        frs.append(rf.to_ndarray().T.astype('float32'))
                container.close()
                if frs:
                    data = np.concatenate(frs, axis=0)
                    sr = float(native_sr)
        except Exception:
            pass

    if data is None and HAS_FFMPEG:
        try:
            import subprocess
            proc = subprocess.run(
                ['ffmpeg', '-i', path, '-f', 'f32le', '-ar', '44100', '-ac', '2', 'pipe:1'],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            )
            if proc.returncode == 0 and proc.stdout:
                data = np.frombuffer(proc.stdout, dtype='float32').reshape(-1, 2)
                sr = 44100.0
        except Exception:
            pass

    if data is None:
        raise RuntimeError(f"Nenhum backend conseguiu decodificar: {path}")

    n = len(data)
    i0 = int(max(0.0, min(1.0, in_frac)) * n)
    i1 = int(max(0.0, min(1.0, out_frac)) * n)
    if i1 <= i0:
        i0, i1 = 0, n   # intervalo inválido -> toca o arquivo inteiro
    seg = data[i0:i1].copy()
    if fade_in > 0:
        n_fi = min(len(seg), max(1, int(fade_in * sr)))
        seg[:n_fi] *= np.linspace(0.0, 1.0, n_fi, dtype='float32').reshape(-1, 1)
    if fade_out > 0:
        n_fo = min(len(seg), max(1, int(fade_out * sr)))
        seg[-n_fo:] *= np.linspace(1.0, 0.0, n_fo, dtype='float32').reshape(-1, 1)
    buf = io.BytesIO()
    if HAS_SF:
        sf.write(buf, seg, int(sr), format='WAV', subtype='PCM_16')
    else:
        import wave
        pcm = (seg * 32767.0).clip(-32768, 32767).astype('int16')
        with wave.open(buf, 'wb') as wf:
            wf.setnchannels(seg.shape[1])
            wf.setsampwidth(2)
            wf.setframerate(int(sr))
            wf.writeframes(pcm.tobytes())
    return buf.getvalue()


def _prune_sfx_cache() -> None:
    """Remove do cache de sonoplastia arquivos que não correspondem a nenhuma
    combinação atual de trim, e restos de escrita interrompida (.tmp-*)."""
    if not SFX_CACHE_DIR.is_dir():
        return
    valid_keys = set()
    for path, trim in SFX_TRIM.items():
        if _sfx_trim_is_default(trim):
            continue
        mtime = _file_mtime(path)
        valid_keys.add(_sfx_cache_key(path, mtime, trim['in'], trim['out'],
                                       trim['fade_in'], trim['fade_out']))
    try:
        for f in SFX_CACHE_DIR.iterdir():
            if f.name.endswith('.tmp') or '.tmp-' in f.name:
                f.unlink(missing_ok=True)
            elif f.suffix == '.wav' and f.stem not in valid_keys:
                f.unlink(missing_ok=True)
    except OSError:
        pass


_APOSTROPHES = str.maketrans('', '', "'’‘`´ʼʻ＇‛")
_SEARCH_BRACKETS = str.maketrans('()[]{}', '      ')
_SEARCH_WORD = re.compile(r'[a-z0-9]+')
_DONT_YOU = re.compile(r'\bdont you\b')


def _normalize(s: str) -> str:
    """Gera a chave de busca sem acentos, apóstrofos ou espaços repetidos."""
    text = unescape(s).translate(_APOSTROPHES).translate(_SEARCH_BRACKETS)
    text = ' '.join(text.split())
    if text.endswith('...'):
        text = text.rstrip('.').rstrip()
    return unicodedata.normalize('NFD', text).encode('ascii', 'ignore').decode('ascii').lower()


def _matches_search_words(key: str, required: Counter[str], prefix: str) -> bool:
    """Encontra as palavras em qualquer ordem, com a última ainda incompleta."""
    remaining = required.copy()
    prefix_found = False
    for match in _SEARCH_WORD.finditer(key):
        word = match.group()
        count = remaining.get(word, 0)
        if count > 1:
            remaining[word] = count - 1
        elif count == 1:
            del remaining[word]
        elif word.startswith(prefix):
            prefix_found = True
        if not remaining and prefix_found:
            return True
    return False


def _search_matcher(query: str):
    term = _normalize(query)
    words = _SEARCH_WORD.findall(term)
    if len(words) < 2:
        return lambda key: term in key
    required = Counter(words[:-1])
    prefix = words[-1]

    # Alguns títulos abreviam "Don't You (Forget About Me)" sem o "You".
    parts = _DONT_YOU.split(term)
    shortened_title = None
    if len(parts) > 1:
        shortened_title = re.compile(r'\bdont\b(?: you\b)?'.join(map(re.escape, parts)))

    def matches(key: str) -> bool:
        return (term in key or _matches_search_words(key, required, prefix)
                or (shortened_title is not None and shortened_title.search(key) is not None))

    return matches


# ── Auto-Cue ─────────────────────────────────────────────────────────────────
_AUTOCUE_THRESHOLD = 0.01   # -40 dB: limiar para considerar "início do áudio"
_AUTOCUE_MARGIN_S  = 0.01   # pré-roll para o fade de entrada

def _find_audio_onset(data) -> int | None:
    """Localiza a primeira amostra audível em blocos, com saída antecipada."""
    import numpy as np
    chunk = 4096
    for i in range(0, len(data), chunk):
        hits = np.flatnonzero(np.any(np.abs(data[i:i + chunk]) >= _AUTOCUE_THRESHOLD, axis=1))
        if hits.size:
            return i + int(hits[0])
    return None


def _auto_cue_cursor(onset: int | None, rate: float) -> int:
    return max(0, (onset or 0) - int(rate * _AUTOCUE_MARGIN_S))


# ── Loader Thread ────────────────────────────────────────────────────────────
class _PlaybackResampler:
    """Converte PCM de uma faixa para o formato estável da saída."""

    def __init__(self, source_rate: float, output_rate: int):
        self._source_rate = int(source_rate)
        self._resampler = (_av.AudioResampler(format='fltp', layout='stereo', rate=output_rate)
                           if source_rate != output_rate else None)

    def convert(self, data):
        import numpy as np
        if data.shape[1] == 1:
            data = np.repeat(data, 2, axis=1)
        if self._resampler is None:
            return data
        frame = _av.AudioFrame.from_ndarray(
            np.ascontiguousarray(data.T), format='fltp', layout='stereo')
        frame.sample_rate = self._source_rate
        return self._join(self._resampler.resample(frame))

    def finish(self):
        if self._resampler is not None:
            return self._join(self._resampler.resample(None))
        return None

    @staticmethod
    def _join(frames):
        import numpy as np
        if not frames:
            return np.empty((0, 2), dtype='float32')
        return np.concatenate([frame.to_ndarray().T for frame in frames], axis=0)


class _PCMBuffer:
    """Blocos já decodificados, sem copiar a faixa inteira ao acrescentar dados."""

    def __init__(self, head):
        self._chunks = [head]
        self._ends = [len(head)]
        self._empty = head[:0]

    def __len__(self):
        return self._ends[-1]

    def append(self, chunk):
        if len(chunk):
            self._chunks.append(chunk)
            self._ends.append(self._ends[-1] + len(chunk))

    def read(self, start: int, frames: int):
        end = min(len(self), start + frames)
        if end <= start:
            return self._empty
        index = bisect_right(self._ends, start)
        offset = self._ends[index - 1] if index else 0
        if end <= self._ends[index]:
            return self._chunks[index][start - offset:end - offset]
        parts = []
        while start < end:
            stop = min(end, self._ends[index])
            parts.append(self._chunks[index][start - offset:stop - offset])
            start = offset = stop
            index += 1
        import numpy as np
        return np.concatenate(parts, axis=0)


class _LoadThread(QThread):
    """Decodifica a faixa e calcula o ponto inicial fora da interface."""
    sig_partial = pyqtSignal(object, float, int, int)  # PCM, taxa, total e posição inicial
    sig_chunk   = pyqtSignal(object)                  # bloco pronto para a saída progressiva
    sig_done    = pyqtSignal(object, float, int)       # PCM completo ou None após os blocos
    sig_failed  = pyqtSignal()

    _HEAD_SECONDS = 8.0   # decodifica só isso primeiro pra poder tocar quase na hora

    def __init__(self, path: str, output_rate: int | None = None, *,
                 auto_cue: bool = True, incremental: bool = False):
        super().__init__()
        self._path = path
        self._output_rate = output_rate
        self._auto_cue = auto_cue
        self._incremental = incremental

    def _run_progressive_sf(self) -> bool:
        """Decodifica via soundfile em 2 etapas: um trecho inicial curto (emite
        sig_partial — o suficiente pra AudioEngine já começar a tocar) e depois
        os blocos seguintes, entregues assim que são decodificados.
        Antes disso, sf.read() decodificava o arquivo INTEIRO de uma vez —
        centenas de ms numa faixa longa, com a faixa antiga tocando esse tempo
        todo (ou nada tocando, se cortada na hora). Retorna False se soundfile
        nem conseguiu abrir/ler o arquivo, pra cair nos fallbacks de sempre
        (AV/ffmpeg/pygame) — esses continuam decodificando tudo de uma vez."""
        try:
            f = sf.SoundFile(self._path)
        except Exception:
            return False
        import numpy as np
        try:
            sr           = float(f.samplerate)
            total_frames = int(f.frames)
            head_seconds = 1.0 if self._output_rate else self._HEAD_SECONDS
            head_frames  = min(total_frames, max(1, int(sr * head_seconds)))
            head = f.read(frames=head_frames, dtype='float32', always_2d=True)
        except Exception:
            try: f.close()
            except Exception: pass
            return False
        if head is None or len(head) == 0:
            try: f.close()
            except Exception: pass
            return False

        output_sr = sr
        output_frames = total_frames
        resampler = None
        read_so_far = len(head)
        if self._output_rate and head.shape[1] <= 2:
            try:
                resampler = _PlaybackResampler(sr, self._output_rate)
                converted = resampler.convert(head)
                if len(converted):
                    head = converted
                    output_sr = float(self._output_rate)
                    output_frames = round(total_frames * output_sr / sr)
                else:
                    resampler = None
            except Exception as exc:
                resampler = None
                log.warning('Conversão de áudio para a saída falhou: %s', exc)

        chunks = [head]
        buffered_frames = len(head)
        onset = _find_audio_onset(head) if self._auto_cue else 0
        sent_partial = False
        minimum_audio = max(1, int(output_sr * 0.10))
        rest_frames = max(1, int(sr * (0.75 if self._incremental else 5.0)))
        try:
            while read_so_far < total_frames:
                if self.isInterruptionRequested():
                    return True
                if not sent_partial and onset is not None and buffered_frames - onset >= minimum_audio:
                    prefix = np.concatenate(chunks, axis=0) if len(chunks) > 1 else head
                    chunks = [prefix]
                    self.sig_partial.emit(
                        prefix, output_sr, output_frames, _auto_cue_cursor(onset, output_sr))
                    sent_partial = True
                # Só lê além da janela inicial antes de tocar se ainda estiver
                # procurando o início ou se precisar completar o primeiro buffer.
                want = min(rest_frames if sent_partial else head_frames, total_frames - read_so_far)
                try:
                    chunk = f.read(frames=want, dtype='float32', always_2d=True)
                except Exception as e:
                    print(f"_LoadThread: parou de estender em {read_so_far/sr:.1f}s "
                          f"({e}) — resto do arquivo pode estar corrompido")
                    break
                if chunk is None or len(chunk) == 0:
                    break
                read_so_far += len(chunk)
                decoded = resampler.convert(chunk) if resampler is not None else chunk
                if onset is None:
                    local_onset = _find_audio_onset(decoded)
                    if local_onset is not None:
                        onset = buffered_frames + local_onset
                if sent_partial and self._incremental:
                    self.sig_chunk.emit(decoded)
                else:
                    chunks.append(decoded)
                buffered_frames += len(decoded)
        finally:
            try: f.close()
            except Exception: pass
        if resampler is not None:
            tail = resampler.finish()
            if tail is not None and len(tail):
                if onset is None:
                    local_onset = _find_audio_onset(tail)
                    if local_onset is not None:
                        onset = buffered_frames + local_onset
                if sent_partial and self._incremental:
                    self.sig_chunk.emit(tail)
                else:
                    chunks.append(tail)
        if sent_partial and self._incremental:
            full = None
        else:
            full = np.concatenate(chunks, axis=0) if len(chunks) > 1 else chunks[0]
        self.sig_done.emit(full, output_sr, _auto_cue_cursor(onset, output_sr))
        return True

    def run(self):
        _backends_ready.wait(timeout=10.0)  # aguarda backends pesados carregarem
        if HAS_SF:
            try:
                if self._run_progressive_sf():
                    return
            except Exception as e:
                print(f"_LoadThread progressive sf error: {e}")
        data, sr = None, 44100.0
        sf_failed = HAS_SF   # chegou aqui com HAS_SF ⇒ soundfile não conseguiu
        # PyAV shares libav internals with soundfile/libmpg123 and fails on the
        # same corrupted MP3/AAC headers — skip it when soundfile already failed
        # for those formats so we don't waste 2–4 s on a guaranteed second failure.
        _lossy_exts = {'.mp3', '.m4a', '.aac', '.wma'}
        sf_failed_lossy = sf_failed and Path(self._path).suffix.lower() in _lossy_exts
        if data is None and HAS_AV and not sf_failed_lossy:
            try:
                import numpy as np
                container  = _av.open(self._path)
                audio_stream = next((s for s in container.streams if s.type == 'audio'), None)
                if audio_stream:
                    native_sr  = audio_stream.sample_rate or 44100
                    resampler  = _av.AudioResampler(format='fltp', layout='stereo', rate=native_sr)
                    frames: list = []
                    for frame in container.decode(audio=0):
                        for rf in resampler.resample(frame):
                            frames.append(rf.to_ndarray().T.astype('float32'))
                    container.close()
                    if frames:
                        data = np.concatenate(frames, axis=0)
                        sr   = float(native_sr)
            except Exception as e:
                print(f"_LoadThread av fallback error: {e}")
        # For corrupted lossy files: try ffmpeg before pygame — ffmpeg has much
        # better error recovery and avoids pygame's resampling overhead.
        if data is None and HAS_FFMPEG and sf_failed_lossy:
            try:
                import subprocess, numpy as np
                proc = subprocess.run(
                    ['ffmpeg', '-i', self._path,
                     '-f', 'f32le', '-ar', '44100', '-ac', '2', 'pipe:1'],
                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
                )
                if proc.returncode == 0 and proc.stdout:
                    arr  = np.frombuffer(proc.stdout, dtype='float32').reshape(-1, 2)
                    data = arr
                    sr   = 44100.0
            except Exception as e:
                print(f"_LoadThread ffmpeg fallback error: {e}")
        if data is None and HAS_PYGAME:
            try:
                import numpy as np
                _ensure_pygame_mixer()
                sound = pygame.mixer.Sound(self._path)
                arr   = pygame.sndarray.array(sound)
                arr   = arr.astype('float32') / 32768.0
                if arr.ndim == 1:
                    arr = arr.reshape(-1, 1)
                data = arr
                sr   = float(pygame.mixer.get_init()[0] or 44100)
            except Exception:
                pass
        if data is None and HAS_FFMPEG and not sf_failed_lossy:
            try:
                import subprocess, numpy as np
                proc = subprocess.run(
                    ['ffmpeg', '-i', self._path,
                     '-f', 'f32le', '-ar', '44100', '-ac', '2', 'pipe:1'],
                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
                )
                if proc.returncode == 0 and proc.stdout:
                    arr  = np.frombuffer(proc.stdout, dtype='float32').reshape(-1, 2)
                    data = arr
                    sr   = 44100.0
            except Exception as e:
                print(f"_LoadThread ffmpeg fallback error: {e}")
        if data is None:
            self.sig_failed.emit()
            return
        if self._output_rate and data.shape[1] <= 2:
            try:
                resampler = _PlaybackResampler(sr, self._output_rate)
                converted = resampler.convert(data)
                tail = resampler.finish()
                if tail is not None and len(tail):
                    converted = np.concatenate((converted, tail), axis=0)
                if len(converted):
                    data, sr = converted, self._output_rate
            except Exception as exc:
                log.warning('Conversão de áudio para a saída falhou: %s', exc)
        if not self.isInterruptionRequested():
            onset = _find_audio_onset(data) if self._auto_cue else None
            self.sig_done.emit(data, float(sr), _auto_cue_cursor(onset, sr))


_SD_STREAM_LOCK = threading.Lock()


@contextmanager
def _audio_com():
    """O WASAPI precisa de COM também nas threads que abrem ou fecham a saída."""
    initialized = False
    if sys.platform == 'win32':
        import ctypes
        ole32 = ctypes.windll.ole32
        initialized = ole32.CoInitializeEx(None, 0) >= 0
    try:
        yield
    finally:
        if initialized:
            ole32.CoUninitialize()


# ── DJMIX VIRTUAL CABLE (só Linux/PipeWire) ──────────────────────────────────
# Entrada virtual que outros apps (OBS etc.) enxergam como microfone. Cada
# stream da saída MASTER (música, overlay, crossfade, sonoplastia e play deck —
# nunca CUE/pré-escuta) recebe um node.name único via PIPEWIRE_PROPS e, depois
# de aberto, tem suas portas ligadas TAMBÉM às entradas do cabo (pw-link). O
# PipeWire faz o fan-out: o som continua indo pro dispositivo escolhido e chega
# idêntico no cabo, sem mexer nos callbacks de áudio.
_CABLE_NODE = 'djmix_virtual_cable'
_CABLE_DESC = 'DJMIX VIRTUAL CABLE'
# Sink mudo usado pela opção "Nenhuma" (saída principal / pré-escuta): o
# stream precisa de um destino que dê o clock, senão o PipeWire não o
# processa e o PortAudio trava; com ele, nada sai nos alto-falantes.
_SILENT_NODE = 'djmix_sem_saida'
_SILENT_DESC = 'DJMIX Sem saída'
_NO_OUTPUT   = 'Nenhuma'
_CABLE_CONF = f"""# Criado pelo DJ Mix Player — entrada virtual com o som da saída master.
context.objects = [
    {{ factory = adapter
        args = {{
            factory.name     = support.null-audio-sink
            node.name        = "{_CABLE_NODE}"
            node.description = "{_CABLE_DESC}"
            media.class      = Audio/Source/Virtual
            audio.position   = [ FL FR ]
            monitor.channel-volumes = true
        }}
    }}
    {{ factory = adapter
        args = {{
            factory.name     = support.null-audio-sink
            node.name        = "{_SILENT_NODE}"
            node.description = "{_SILENT_DESC}"
            media.class      = Audio/Sink
            audio.position   = [ FL FR ]
            priority.session = 0
            priority.driver  = 0
        }}
    }}
]
"""
_CABLE_ENABLED = sys.platform.startswith('linux')
_cable_seq = itertools.count(1)
_cable_ready = threading.Event()   # setado quando _ensure_virtual_cable() termina


def _cable_ports(direction: str, node: str) -> list[str]:
    try:
        out = subprocess.run(['pw-link', direction], capture_output=True,
                             text=True, timeout=2).stdout
    except Exception:
        return []
    return [p for p in out.split() if p.startswith(node + ':')]


def _ensure_virtual_cable() -> None:
    """Garante que o DJMIX VIRTUAL CABLE exista: grava o drop-in do PipeWire
    (persiste após reiniciar) e, se o nó não estiver ativo agora, cria-o na
    hora com object.linger (vive até o PipeWire reiniciar)."""
    if not _CABLE_ENABLED or not shutil.which('pw-cli'):
        _cable_ready.set()
        return
    try:
        conf_dir = os.path.join(os.path.expanduser('~'), '.config', 'pipewire',
                                'pipewire.conf.d')
        conf = os.path.join(conf_dir, 'djmix-virtual-cable.conf')
        try:
            with open(conf, encoding='utf-8') as fh:
                current = fh.read()
        except OSError:
            current = ''
        if current != _CABLE_CONF:
            os.makedirs(conf_dir, exist_ok=True)
            with open(conf, 'w', encoding='utf-8') as fh:
                fh.write(_CABLE_CONF)
        if not _cable_ports('-i', _CABLE_NODE):
            subprocess.run(
                ['pw-cli', 'create-node', 'adapter',
                 '{ factory.name=support.null-audio-sink '
                 f'node.name={_CABLE_NODE} node.description="{_CABLE_DESC}" '
                 'media.class=Audio/Source/Virtual audio.position=[FL FR] '
                 'monitor.channel-volumes=true object.linger=true }'],
                capture_output=True, timeout=3)
        if not _cable_ports('-i', _SILENT_NODE):
            subprocess.run(
                ['pw-cli', 'create-node', 'adapter',
                 '{ factory.name=support.null-audio-sink '
                 f'node.name={_SILENT_NODE} node.description="{_SILENT_DESC}" '
                 'media.class=Audio/Sink audio.position=[FL FR] '
                 'priority.session=0 priority.driver=0 object.linger=true }'],
                capture_output=True, timeout=3)
    except Exception as exc:
        log.warning('DJMIX VIRTUAL CABLE: não foi possível criar: %s', exc)
    finally:
        _cable_ready.set()


def _link_to_cable(node: str) -> None:
    """Liga as saídas do stream `node` às entradas do cabo (roda em thread)."""
    _cable_ready.wait(timeout=5.0)
    for _ in range(40):           # as portas aparecem alguns ms após o start()
        outs = _cable_ports('-o', node)
        if outs:
            break
        time.sleep(0.05)
    else:
        return
    ins = _cable_ports('-i', _CABLE_NODE)
    if not ins:
        return
    if len(outs) == 1:            # mono → as duas entradas do cabo
        pairs = [(outs[0], i) for i in ins]
    else:
        by_ch = {p.rsplit('_', 1)[-1]: p for p in ins}
        pairs = [(o, by_ch[o.rsplit('_', 1)[-1]]) for o in outs
                 if o.rsplit('_', 1)[-1] in by_ch]
    for src, dst in pairs:
        try:
            subprocess.run(['pw-link', src, dst], capture_output=True, timeout=2)
        except Exception:
            pass


def _open_output_stream(kwargs: dict, pw_node: str | None = None, pa_port: str | None = None,
                        to_cable: bool = False):
    """Serializa a abertura de saídas PortAudio entre música, CUE e efeitos.
    `to_cable=True` marca o stream como saída master: ele também é enviado
    ao DJMIX VIRTUAL CABLE (Linux)."""
    cable_node = None
    if to_cable and _CABLE_ENABLED:
        cable_node = f'djmix_master_{os.getpid()}_{next(_cable_seq)}'
    with _SD_STREAM_LOCK, _audio_com():
        route = {'PIPEWIRE_NODE': pw_node, 'PULSE_SINK': pw_node} if pw_node else {}
        if cable_node:
            route['PIPEWIRE_PROPS'] = f'{{ node.name={cable_node} }}'
        old_route = {key: os.environ.get(key) for key in route}
        try:
            os.environ.update(route)
            if pw_node and pa_port:
                try:
                    import pulsectl
                    with pulsectl.Pulse('djmix-port') as pulse:
                        pulse.sink_port_set(pw_node, pa_port)
                except Exception:
                    pass
            stream = sd.OutputStream(**kwargs)
            try:
                stream.start()
            except Exception:
                try:
                    stream.close()
                except Exception:
                    pass
                raise
            if cable_node:
                threading.Thread(target=_link_to_cable, args=(cable_node,),
                                 daemon=True).start()
            return stream
        finally:
            for key, value in old_route.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value


def _close_stream_obj(stream) -> None:
    """Fecha um sd.OutputStream já desanexado do engine (fire-and-forget, fora
    da UI thread — .stop()/.close() do WASAPI podem levar centenas de ms)."""
    with _SD_STREAM_LOCK, _audio_com():
        try:
            stream.stop()
        except Exception:
            pass
        try:
            stream.close()
        except Exception:
            pass


def _retire_loader(engine, loader) -> None:
    """Mantém um _LoadThread substituído (desconectado, resultado ignorado)
    vivo até ele realmente terminar. Soltar a última referência Python
    enquanto o QThread ainda está rodando produz 'QThread: Destroyed while
    thread is still running' — e em alguns casos derruba o app. `engine`
    precisa ter uma lista `_old_loaders`."""
    if loader.isFinished():
        return
    engine._old_loaders.append(loader)

    def _cleanup():
        try:
            engine._old_loaders.remove(loader)
        except ValueError:
            pass

    loader.finished.connect(_cleanup)
    loader.requestInterruption()


# ── Stream Open Thread ───────────────────────────────────────────────────────
class _StreamOpenThread(QThread):
    """Fecha o stream antigo (se houver) e abre+inicia o novo sd.OutputStream em
    background. No Windows, sd.OutputStream() + .close() são chamadas WASAPI que
    medem, juntas, várias dezenas a poucas centenas de ms — feitas direto na UI
    thread a cada troca de faixa com sample rate/canais diferentes, isso travava
    a interface visivelmente. `gen` é um número de geração: se uma troca mais
    nova chegar antes desta terminar, o resultado desta é descartado."""
    sig_ready  = pyqtSignal(object, int)   # stream, gen
    sig_failed = pyqtSignal(int)           # gen

    def __init__(self, kwargs: dict, old_stream, gen: int,
                 pw_node: str | None = None, pa_port: str | None = None,
                 allow_device_fallback: bool = True, to_cable: bool = False):
        super().__init__()
        self._to_cable   = to_cable
        self._kwargs     = kwargs
        self._old_stream = old_stream
        self._gen        = gen
        self._pw_node    = pw_node
        self._pa_port    = pa_port
        self._allow_device_fallback = allow_device_fallback

    def run(self):
        if self._old_stream is not None:
            _close_stream_obj(self._old_stream)
        _backends_ready.wait(timeout=5.0)
        candidates = [self._kwargs]
        stable = self._kwargs.copy()
        if stable.pop('latency', None) is not None:
            stable['blocksize'] = 2048
            candidates.append(stable)
        if 'device' in stable and self._allow_device_fallback:
            if 'latency' in self._kwargs:
                candidates.append({key: value for key, value in self._kwargs.items() if key != 'device'})
            candidates.append({key: value for key, value in stable.items() if key != 'device'})
        for settings in candidates:
            try:
                stream = _open_output_stream(settings, self._pw_node, self._pa_port,
                                             self._to_cable)
            except Exception as exc:
                log.warning('Não foi possível abrir a saída de áudio: %s', exc)
                continue
            self.sig_ready.emit(stream, self._gen)
            return
        self.sig_failed.emit(self._gen)


# ── Audio Engine ──────────────────────────────────────────────────────────────
class AudioEngine(QObject):
    sig_pos      = pyqtSignal(float)
    sig_state    = pyqtSignal(str)
    sig_dur      = pyqtSignal(int)
    sig_vu       = pyqtSignal(float, float)
    sig_ended    = pyqtSignal()
    sig_loaded   = pyqtSignal(bool)   # True = carregou OK, False = erro
    sig_output_failed = pyqtSignal()

    def __init__(self, *, allow_device_fallback: bool = True, to_cable: bool = False):
        super().__init__()
        self._to_cable   = to_cable   # saída master → também no DJMIX VIRTUAL CABLE
        self._path       = None
        self._data: _PCMBuffer | None = None
        self._samplerate = 44100
        self._channels   = 2
        self._state      = 'stopped'
        self._duration   = 0
        self._volume     = 0.8
        self._cursor     = 0
        self._lock       = threading.Lock()
        self._stream     = None
        self._device     = None    # None = dispositivo padrão do sistema
        self._allow_device_fallback = allow_device_fallback
        self._device_missing = False
        self._windows_output: tuple[int | None, int | None] | None = None
        self._vu_lock = threading.Lock()
        self._vu_peaks = (0.0, 0.0)

        self._pw_node     = None   # PipeWire/PA sink name para roteamento
        self._pa_port     = None   # PA port name (Flatpak: troca porta ativa)
        self._loader      = None   # _LoadThread em andamento
        self._old_loaders: list = []   # loaders substituídos, vivos até terminarem (ver _retire_loader)
        self._pending_load = False  # True desde load() até _on_loaded()/_on_load_failed()
        self._total_frames = 0     # tamanho REAL da faixa — pode ser > len(self._data)
                                    # enquanto o decode progressivo ainda está estendendo
        self._awaiting_extension = False  # True entre _on_partial_loaded() e o sig_done de extensão
        self._fade_ramp   = None   # ramp pré-computado para fade-in
        self._fade_frames = 0      # frames restantes de fade-in no callback
        self._fo_ramp     = None   # ramp pré-computado para fade-out (~5ms)
        self._fade_out_frames = 0  # frames restantes de fade-out no callback

        self._stream_gen      = 0    # invalida aberturas de stream obsoletas (ver _StreamOpenThread)
        self._opening_gen: int | None = None
        self._opening_streams: list = []   # _StreamOpenThread em andamento (mantém referência viva)
        self._stream_open_attempts = 0
        self._stream_retry_timer = QTimer(self)
        self._stream_retry_timer.setSingleShot(True)
        self._stream_retry_timer.setInterval(150)
        self._stream_retry_timer.timeout.connect(self._retry_stream)

        self._tick_timer = QTimer()
        self._tick_timer.setInterval(40)
        self._tick_timer.timeout.connect(self._tick)
        self._tick_timer.start()

    # ── public API ─────────────────────────────────────────────────────────
    def get_devices(self) -> list[str]:
        return [name for name, _ in _sd_output_devices()]

    def set_device(self, name: str):
        old_idx     = self._device
        old_pw_node = self._pw_node
        old_missing = self._device_missing
        is_default = not name or name == 'Dispositivo padrão'
        if name and sys.platform == 'win32':
            is_default |= name.casefold() in ('driver de som primário', 'primary sound driver')
        if is_default:
            self._device  = None
            self._pw_node = None
            self._pa_port = None
        else:
            pairs = _sd_output_devices()
            self._device  = next((idx for n, idx in pairs if n == name), None)
            self._pw_node = _PW_NODE_MAP.get(name)
            self._pa_port = _PA_PORT_MAP.get(name)
        self._device_missing = not is_default and self._device is None and not self._allow_device_fallback
        if self._device_missing:
            self._invalidate_stream()
            if self._state in ('playing', 'paused'):
                self.stop()
                self.sig_output_failed.emit()
            return
        if self._device == old_idx and self._pw_node == old_pw_node and old_missing == self._device_missing:
            return
        self._windows_output = None
        if self._state in ('playing', 'paused') or self._stream is not None:
            # _start_stream() já fecha o stream antigo (se houver) e abre o
            # novo em background — ver _StreamOpenThread
            self._start_stream(force=True)

    def _playback_output(self) -> tuple[int | None, int | None]:
        if sys.platform != 'win32' or not HAS_SD:
            return self._device, None
        if self._windows_output is None:
            device = self._device
            try:
                if device is None:
                    device = next((api['default_output_device'] for api in sd.query_hostapis()
                                   if api['name'] == 'Windows WASAPI'
                                   and api['default_output_device'] >= 0), None)
                info = sd.query_devices(device, kind='output')
                rate = int(info['default_samplerate']) if info['max_output_channels'] >= 2 else None
            except Exception:
                device, rate = self._device, None
            self._windows_output = device, rate
        return self._windows_output

    def prepare_output(self):
        """Abre a saída padrão em silêncio enquanto a janela é carregada."""
        if not HAS_AV or self._data is not None or self._pending_load or self._stream is not None:
            return
        _, rate = self._playback_output()
        if rate is not None:
            self._samplerate = rate
            self._channels = 2
            self._start_stream()

    def load(self, path: str, *, auto_cue: bool = True):
        """Carrega arquivo em QThread. Emite sig_loaded(bool) ao concluir na thread principal."""
        # NÃO para o áudio aqui — engine continua tocando a faixa atual enquanto a
        # nova decodifica em background; o swap acontece atomicamente em _on_loaded/
        # _on_partial_loaded.
        self._loading_path = path
        self._pending_load = True   # bloqueia sig_ended até _on_partial_loaded()/_on_load_failed()
        self._awaiting_extension = False
        self._stream_open_attempts = 0
        # Desconecta loader antigo (seus sinais serão ignorados) mas mantém a
        # referência viva até ele terminar de verdade — ver _retire_loader
        if self._loader is not None:
            try:
                self._loader.sig_partial.disconnect()
                self._loader.sig_chunk.disconnect()
                self._loader.sig_done.disconnect()
                self._loader.sig_failed.disconnect()
            except Exception:
                pass
            _retire_loader(self, self._loader)
        _, rate = self._playback_output()
        loader = _LoadThread(path, rate if HAS_AV else None, auto_cue=auto_cue, incremental=True)
        loader.sig_partial.connect(self._on_partial_loaded)
        loader.sig_chunk.connect(self._on_chunk_loaded)
        loader.sig_done.connect(self._on_loaded)
        loader.sig_failed.connect(self._on_load_failed)
        self._loader = loader
        loader.start()

    def _invalidate_stream(self, *, wait: bool = False):
        """Fecha o stream atual (se houver) em background e invalida a geração —
        usado quando a taxa/canais mudam no meio da troca de faixa. O play()
        (autoplay ou CUE pendente) que vem em seguida vê self._stream is None
        e abre o novo, também em background, via _start_stream()."""
        self._stream_gen += 1
        self._stream_retry_timer.stop()
        self._stream_open_attempts = 0
        if self._stream is not None:
            old_stream = self._stream
            self._stream = None
            if wait:
                _close_stream_obj(old_stream)
            else:
                threading.Thread(target=_close_stream_obj, args=(old_stream,), daemon=True).start()

    def _on_partial_loaded(self, data, sr, total_frames: int, start_cursor: int):
        """Primeiro pedaço decodificado (ver _LoadThread._run_progressive_sf) —
        já dá pra tocar; o resto do arquivo chega depois via _on_loaded() e só
        estende o buffer, sem reiniciar nada."""
        sender = self.sender()
        if sender is not None and sender is not self._loader:
            return
        import numpy as np
        new_sr = int(sr)
        new_ch = data.shape[1] if data.ndim > 1 else 1
        n = max(1, new_sr // 100)
        ramp = np.linspace(0.0, 1.0, n, dtype='float32').reshape(-1, 1)
        need_restart = (new_sr != self._samplerate or new_ch != self._channels)
        if need_restart:
            self._invalidate_stream()
        self._fade_out_frames = 0
        with self._lock:
            self._data        = _PCMBuffer(data)
            self._cursor      = start_cursor
            self._fade_ramp   = ramp
            self._fade_frames = n
        self._samplerate    = new_sr
        self._channels      = new_ch
        self._path          = getattr(self, '_loading_path', '')
        self._total_frames  = total_frames   # duração REAL — pode ser maior que len(data)
        self._duration       = int(total_frames / new_sr)
        self._awaiting_extension = True
        self._pending_load = False
        self.sig_dur.emit(self._duration)
        self.sig_loaded.emit(True)

    def _on_chunk_loaded(self, data):
        if self.sender() is self._loader and self._awaiting_extension:
            with self._lock:
                self._data.append(data)

    def _on_loaded(self, data, sr, start_cursor: int):
        sender = self.sender()
        if sender is not None and sender is not self._loader:
            return
        if self._awaiting_extension:
            self._awaiting_extension = False
            with self._lock:
                if data is not None and int(sr) == self._samplerate and data.shape[1] == self._channels:
                    self._data = _PCMBuffer(data)
                self._total_frames = len(self._data)
            duration = int(self._total_frames / self._samplerate)
            if duration != self._duration:
                self._duration = duration
                self.sig_dur.emit(duration)
            return
        if data is None:
            return
        # sem decode progressivo (fallback AV/ffmpeg/pygame) — comportamento
        # de sempre: arquivo já vem completo numa única entrega
        import numpy as np
        new_sr = int(sr)
        new_ch = data.shape[1] if data.ndim > 1 else 1
        # pré-computa fade-in de ~10ms para eliminar estalo na entrada da nova música
        n = max(1, new_sr // 100)
        ramp = np.linspace(0.0, 1.0, n, dtype='float32').reshape(-1, 1)
        need_restart = (new_sr != self._samplerate or new_ch != self._channels)
        if need_restart:
            self._invalidate_stream()
        self._fade_out_frames = 0  # cancela fade-out pendente antes do swap
        # swap atômico sob lock — callback continua rodando sem interrupção
        with self._lock:
            self._data        = _PCMBuffer(data)
            self._cursor      = start_cursor
            self._fade_ramp   = ramp
            self._fade_frames = n
        self._samplerate = new_sr
        self._channels   = new_ch
        self._path       = getattr(self, '_loading_path', '')
        self._total_frames = len(data)
        self._duration   = int(len(data) / new_sr)
        self._pending_load = False  # libera detecção de fim-de-faixa para a nova faixa
        self.sig_dur.emit(self._duration)
        self.sig_loaded.emit(True)

    def _on_load_failed(self):
        sender = self.sender()
        if sender is not None and sender is not self._loader:
            return
        self._pending_load = False
        if self._awaiting_extension:
            self._awaiting_extension = False
            self._total_frames = len(self._data)
            self._duration = int(self._total_frames / self._samplerate)
            self.sig_dur.emit(self._duration)
            return
        self.sig_state.emit('stopped')
        self.sig_loaded.emit(False)

    def play(self):
        if self._data is None:
            return
        if self._device_missing:
            self.stop()
            self.sig_output_failed.emit()
            return
        if self._state != 'playing':
            self._stream_open_attempts = 0
            self._state = 'playing'
            self.sig_state.emit('playing')
        # Sempre verifica o stream — pode ter sido fechado por mudança de sample rate
        # mesmo enquanto state já era 'playing' (troca de faixa com taxa diferente).
        if self._stream is None or not self._stream.active:
            self._start_stream()

    def pause(self):
        if self._state == 'playing':
            self._stream_retry_timer.stop()
            self._state = 'paused'
            self._reset_vu()
            self.sig_state.emit('paused')

    def stop(self):
        self._stream_retry_timer.stop()
        self._stream_open_attempts = 0
        if (self._state == 'playing' and self._fo_ramp is not None
                and self._stream is not None and self._stream.active):
            # dispara fade-out de ~5ms no callback antes de silenciar
            self._fade_out_frames = len(self._fo_ramp)
        else:
            with self._lock:
                self._cursor = 0
        self._state = 'stopped'
        self._reset_vu()
        self.sig_state.emit('stopped')
        self.sig_pos.emit(0.0)

    def seek(self, pos: float):
        if self._data is None:
            return
        import numpy as np
        # usa _total_frames (duração REAL) e não len(self._data) — durante o
        # decode progressivo, self._data pode ainda ser só o trecho inicial
        total = self._total_frames or len(self._data)
        new_cursor = int(max(0.0, min(1.0, pos)) * total)
        # ~20ms de fade-in anti-estalo, sempre aplicado (independe do fade-in do CUE)
        n = max(1, self._samplerate // 50)
        ramp = np.linspace(0.0, 1.0, n, dtype='float32').reshape(-1, 1)
        with self._lock:
            self._cursor      = new_cursor
            self._fade_ramp   = ramp
            self._fade_frames = n
        if self._state == 'playing' and (self._stream is None or not self._stream.active):
            self._start_stream()
            self.sig_state.emit('playing')

    def set_volume(self, v: float):
        self._volume = max(0.0, min(1.0, v))

    def pos_seconds(self) -> float:
        if self._data is None:
            return 0.0
        with self._lock:
            cursor = self._cursor
        return cursor / self._samplerate

    @property
    def state(self): return self._state
    @property
    def duration(self): return self._duration

    # ── internal ───────────────────────────────────────────────────────────
    def _retry_stream(self):
        if self._state == 'playing' and not self._pending_load:
            self._start_stream()

    def _start_stream(self, *, force: bool = False):
        """Fecha o stream antigo (se houver) e abre o novo em background — ver
        _StreamOpenThread. sd.OutputStream() + .close() são chamadas WASAPI que
        travavam a UI por até ~300ms a cada troca de faixa com sample rate ou
        canais diferentes; aqui só o trabalho rápido (ramps) fica na UI thread."""
        if not HAS_SD:
            return
        if not force and self._opening_gen == self._stream_gen:
            return
        self._stream_retry_timer.stop()
        if force:
            self._stream_open_attempts = 0
        self._stream_open_attempts += 1
        import numpy as np
        # pré-computa ramp de fade-in de ~20 ms para eliminar estalo na entrada
        # (sempre aplicado, mesmo com o fade-in do CUE desativado)
        n = max(1, self._samplerate // 50)
        self._fade_ramp   = np.linspace(0.0, 1.0, n, dtype='float32').reshape(-1, 1)
        self._fade_frames = n
        # pré-computa ramp de fade-out de ~5 ms para eliminar estalo na saída
        n_fo = max(1, self._samplerate // 200)
        self._fo_ramp = np.linspace(1.0, 0.0, n_fo, dtype='float32').reshape(-1, 1)

        old_stream   = self._stream
        self._stream = None
        self._stream_gen += 1
        gen = self._stream_gen
        self._opening_gen = gen

        def _on_stream_callback(outdata, frames, time_info, status, _gen=gen):
            # o stream antigo continua ATIVO por até ~250ms enquanto é fechado
            # em background (ver _StreamOpenThread) — sem esta checagem, ele
            # continuaria emitindo áudio (a própria faixa nova, já trocada em
            # self._data, mas na taxa/dispositivo do stream ANTIGO) durante
            # essa janela inteira, dando a impressão de uma troca "arrastada"
            # em vez de instantânea. Silencia no próximo buffer (~46ms) assim
            # que uma geração mais nova é disparada.
            if _gen != self._stream_gen:
                outdata[:] = 0
                return
            self._callback(outdata, frames, time_info, status)

        kwargs = dict(
            samplerate=self._samplerate,
            channels=self._channels,
            dtype='float32',
            blocksize=2048,  # ~46ms — mais estável no Windows (scheduler OS tem granularidade maior)
            callback=_on_stream_callback,
        )
        device, _ = self._playback_output()
        if sys.platform == 'win32':
            kwargs.update(blocksize=0, latency='low')
        if device is not None:
            kwargs['device'] = device

        th = _StreamOpenThread(
            kwargs, old_stream, gen, self._pw_node, self._pa_port,
            self._allow_device_fallback or self._device is None, self._to_cable)
        self._opening_streams.append(th)

        def _ready(stream, g, _th=th):
            try:
                self._opening_streams.remove(_th)
            except ValueError:
                pass
            if g != self._stream_gen:
                # uma troca mais nova já disparou outra abertura — descarta esta
                threading.Thread(target=_close_stream_obj, args=(stream,), daemon=True).start()
                return
            self._opening_gen = None
            self._stream = stream

        def _failed(g, _th=th):
            try:
                self._opening_streams.remove(_th)
            except ValueError:
                pass
            if g == self._stream_gen:
                self._opening_gen = None
                self._stream = None
                if self._state == 'playing' and not self._pending_load:
                    # O dispositivo pode estar ocupado momentaneamente por outro stream.
                    if self._stream_open_attempts < 8:
                        self._stream_retry_timer.start()
                    else:
                        self.stop()
                        self.sig_output_failed.emit()

        th.sig_ready.connect(_ready)
        th.sig_failed.connect(_failed)
        th.start()

    def _callback(self, outdata, frames, time_info, status):
        # fade-out tem prioridade — roda mesmo com state='stopped'
        fo = self._fade_out_frames
        if fo > 0 and self._fo_ramp is not None and self._data is not None:
            ramp = self._fo_ramp
            ramp_start = max(0, len(ramp) - fo)
            with self._lock:
                data  = self._data
                start = self._cursor
                chunk = data.read(start, frames)
                self._cursor = start + len(chunk)
            apply_n = min(len(chunk), fo, frames)
            if apply_n > 0:
                r = ramp[ramp_start:ramp_start + apply_n]
                outdata[:apply_n] = chunk[:apply_n] * self._volume * r
            outdata[apply_n:] = 0
            new_fo = max(0, fo - frames)
            self._fade_out_frames = new_fo
            if new_fo == 0:
                with self._lock:
                    self._cursor = 0
            return

        if self._state != 'playing' or self._data is None:
            outdata[:] = 0
            return
        with self._lock:
            data  = self._data   # dentro do lock para sincronizar com swap de música
            start = self._cursor
            # Um CUE pode apontar além do PCM disponível. Mantém o cursor até
            # que os blocos que cobrem aquele ponto cheguem ao buffer.
            chunk = data.read(start, frames)
            self._cursor = start + len(chunk)
        n = len(chunk)
        if n < frames:
            outdata[:n] = chunk * self._volume
            outdata[n:] = 0
        else:
            outdata[:] = chunk * self._volume
        # aplica fade-in pré-computado nos primeiros frames para evitar estalo
        if self._fade_frames > 0 and self._fade_ramp is not None:
            pos    = len(self._fade_ramp) - self._fade_frames
            fade_n = min(self._fade_frames, frames)
            outdata[:fade_n] *= self._fade_ramp[pos:pos + fade_n]
            self._fade_frames -= fade_n
        if n:
            block = outdata[:n]
            high, low = block.max(axis=0), block.min(axis=0)
            left = max(float(high[0]), -float(low[0]))
            right = max(float(high[1]), -float(low[1])) if outdata.shape[1] > 1 else left
            with self._vu_lock:
                if self._state == 'playing':
                    old_left, old_right = self._vu_peaks
                    self._vu_peaks = (max(left, old_left), max(right, old_right))

    def _pos_frac(self) -> float:
        if self._data is None or len(self._data) == 0:
            return 0.0
        with self._lock:
            cursor = self._cursor
        # _total_frames é a duração REAL da faixa — durante o decode progressivo
        # len(self._data) ainda pode ser só o trecho inicial, o que faria o
        # fim-de-faixa (_tick) disparar cedo demais se usássemos ele aqui
        total = self._total_frames or len(self._data)
        return min(1.0, cursor / total)

    def _tick(self):
        if self._state == 'playing':
            frac = self._pos_frac()
            self.sig_pos.emit(frac)
            if self._stream is not None:
                if self._stream.active:
                    self._stream_open_attempts = 0
                elif frac < 1.0 and not self._pending_load:
                    self._reset_vu()
                    if self._stream_open_attempts < 8:
                        self._start_stream()
                    else:
                        self.stop()
                        self.sig_output_failed.emit()
                    return
            # detecta fim da música via timer (stream permanece ativo em silêncio)
            if self._data is not None and frac >= 1.0:
                # _pending_load é True desde load() até _on_loaded()/_on_load_failed().
                # isRunning() voltaria False antes do sinal Qt chegar à thread principal,
                # causando sig_ended prematuro. O flag é a barreira correta.
                if self._pending_load or self._awaiting_extension:
                    self._publish_vu()
                    return
                self._state = 'stopped'
                with self._lock:
                    self._cursor = 0
                self._reset_vu()
                self.sig_state.emit('stopped')
                self.sig_pos.emit(0.0)
                self.sig_ended.emit()
                return
            self._publish_vu()

    def _publish_vu(self):
        with self._vu_lock:
            peaks = self._vu_peaks
            self._vu_peaks = (0.0, 0.0)
        self.sig_vu.emit(*peaks)

    def _reset_vu(self):
        with self._vu_lock:
            self._vu_peaks = (0.0, 0.0)
        self.sig_vu.emit(0.0, 0.0)


# ── CUE Engine ────────────────────────────────────────────────────────────────
class CueEngine(QObject):
    sig_pos    = pyqtSignal(float)   # 0.0–1.0
    sig_state  = pyqtSignal(str)     # playing / paused / stopped
    sig_ended  = pyqtSignal()
    sig_dur    = pyqtSignal(int)     # seconds
    sig_loaded = pyqtSignal(bool)    # True = carregou OK

    def __init__(self):
        super().__init__()
        self._path      = None
        self._data      = None   # numpy array loaded by soundfile
        self._samplerate = 44100
        self._channels  = 2
        self._state     = 'stopped'
        self._duration  = 0
        self._volume    = 0.8
        self._cursor    = 0      # sample cursor (frame index)
        self._lock      = threading.Lock()
        self._stream    = None
        self._device    = None   # None = default
        self._pw_node     = None
        self._pa_port     = None
        self._loader      = None
        self._old_loaders: list = []   # loaders substituídos, vivos até terminarem (ver _retire_loader)
        self._fade_ramp   = None
        self._fade_frames = 0

        self._pos_timer = QTimer()
        self._pos_timer.setInterval(50)
        self._pos_timer.timeout.connect(self._emit_pos)
        self._pos_timer.start()

    # ── public API ─────────────────────────────────────────────────────────
    def get_devices(self) -> list[str]:
        return [name for name, _ in _sd_output_devices()]

    def set_device(self, name: str):
        old_pw_node = self._pw_node
        if not name or name == 'Dispositivo padrão':
            self._device  = None
            self._pw_node = None
            self._pa_port = None
        else:
            pairs = _sd_output_devices()
            self._device  = next((idx for n, idx in pairs if n == name), None)
            self._pw_node = _PW_NODE_MAP.get(name)
            self._pa_port = _PA_PORT_MAP.get(name)
        if self._pw_node != old_pw_node and self._stream is not None:
            self._close_stream()

    def load(self, path: str):
        """Carrega arquivo em QThread. Emite sig_loaded(bool) ao concluir na thread principal."""
        self.stop()
        self._loading_path = path
        if self._loader is not None:
            try:
                self._loader.sig_done.disconnect()
                self._loader.sig_failed.disconnect()
            except Exception:
                pass
            _retire_loader(self, self._loader)
        loader = _LoadThread(path)
        loader.sig_done.connect(self._on_loaded)
        loader.sig_failed.connect(self._on_load_failed)
        self._loader = loader
        loader.start()

    def _on_loaded(self, data, sr, start_cursor: int):
        self._data       = data
        self._samplerate = int(sr)
        self._channels   = data.shape[1] if data.ndim > 1 else 1
        self._path       = getattr(self, '_loading_path', '')
        self._duration   = int(len(data) / self._samplerate)
        with self._lock:
            self._cursor = start_cursor
        self.sig_dur.emit(self._duration)
        self.sig_state.emit('stopped')
        self.sig_loaded.emit(True)

    def _on_load_failed(self):
        self.sig_loaded.emit(False)

    def play(self):
        if not HAS_SF:
            QMessageBox.warning(
                None, 'CUE indisponível',
                'soundfile não está instalado.\nExecute: pip install soundfile'
            )
            return
        if self._data is None:
            return
        if self._state == 'playing':
            return
        if self._state == 'paused':
            # resume — stream is still open; just change state flag
            self._state = 'playing'
            self.sig_state.emit('playing')
            return
        # stopped → start stream from cursor
        self._start_stream()
        self._state = 'playing'
        self.sig_state.emit('playing')

    def pause(self):
        if self._state == 'playing':
            self._state = 'paused'
            self.sig_state.emit('paused')

    def stop(self):
        self._state = 'stopped'
        self._close_stream()
        with self._lock:
            self._cursor = 0
        self.sig_state.emit('stopped')
        self.sig_pos.emit(0.0)

    def seek(self, frac: float):
        if self._data is None:
            return
        total = len(self._data)
        new_cursor = int(max(0.0, min(1.0, frac)) * total)
        was_playing = self._state == 'playing'
        if was_playing:
            self._state = 'paused'   # impede _on_finished de emitir sig_ended
            self._close_stream()
        with self._lock:
            self._cursor = new_cursor
        if was_playing:
            self._start_stream()
            self._state = 'playing'
            self.sig_state.emit('playing')

    def seek_instant(self, frac: float):
        """Move cursor for real-time scrubbing. Never restarts an open stream."""
        if self._data is None:
            return
        with self._lock:
            self._cursor = int(max(0.0, min(1.0, frac)) * len(self._data))
        if self._state != 'playing':
            self._state = 'playing'
            self.sig_state.emit('playing')
            if self._stream is None:
                self._start_stream()

    def set_volume(self, v: float):
        self._volume = max(0.0, min(1.0, v))

    # ── internal ───────────────────────────────────────────────────────────
    def _start_stream(self):
        self._close_stream()
        _backends_ready.wait(timeout=5.0)
        if not HAS_SD or self._data is None:
            return
        import numpy as np
        n = max(1, self._samplerate // 100)
        self._fade_ramp   = np.linspace(0.0, 1.0, n, dtype='float32').reshape(-1, 1)
        self._fade_frames = n
        kwargs = dict(
            samplerate=self._samplerate,
            channels=self._channels,
            dtype='float32',
            blocksize=2048,
            callback=self._callback,
            finished_callback=self._on_finished,
        )
        if self._device is not None:
            kwargs['device'] = self._device
        try:
            self._stream = _open_output_stream(kwargs, self._pw_node, self._pa_port)
        except Exception as e:
            print(f"CueEngine stream error: {e}")
            self._stream = None

    def _close_stream(self):
        if self._stream is not None:
            _close_stream_obj(self._stream)
            self._stream = None

    def _callback(self, outdata, frames, time_info, status):
        if self._state != 'playing' or self._data is None:
            outdata[:] = 0
            return
        with self._lock:
            data  = self._data   # dentro do lock para sincronizar com swap de música
            start = self._cursor
            end   = start + frames
            chunk = data[start:end]
            self._cursor = min(end, len(data))
        n = len(chunk)
        if n < frames:
            outdata[:n]  = chunk * self._volume
            outdata[n:]  = 0
        else:
            outdata[:] = chunk * self._volume
        if self._fade_frames > 0 and self._fade_ramp is not None:
            pos    = len(self._fade_ramp) - self._fade_frames
            fade_n = min(self._fade_frames, frames)
            outdata[:fade_n] *= self._fade_ramp[pos:pos + fade_n]
            self._fade_frames -= fade_n

    def _on_finished(self):
        if self._state == 'playing':
            self._state = 'stopped'
            with self._lock:
                self._cursor = 0
            self.sig_state.emit('stopped')
            self.sig_ended.emit()

    def _emit_pos(self):
        if self._data is None or len(self._data) == 0:
            return
        with self._lock:
            cursor = self._cursor
        frac = cursor / len(self._data)
        self.sig_pos.emit(frac)

    @property
    def state(self): return self._state
    @property
    def duration(self): return self._duration


class WaveformWidget(QWidget):
    seeked   = pyqtSignal(float)   # on mouse release
    scrubbed = pyqtSignal(float)   # on mouse move during drag

    def __init__(self, parent=None):
        super().__init__(parent)
        self._peaks        = None
        self._error_msg    = ''
        self._pos          = 0.0
        self._cues: list   = [None] * 6
        self._drag         = False
        self._zoom         = 1.0
        self._view_start   = 0.0
        self._last_scrub_t = 0.0   # for throttling scrubbed signal
        self.setMinimumHeight(100)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def set_data(self, peaks):
        self._peaks = peaks
        self._error_msg = ''
        self.update()

    def set_error(self, msg: str):
        self._peaks = []
        self._error_msg = msg
        self.update()

    def set_pos(self, frac: float):
        self._pos = max(0.0, min(1.0, frac))
        self._auto_scroll()
        self.update()

    def set_cues(self, slots: list):
        """slots: list of 5 items, each None or float frac."""
        self._cues = (list(slots) + [None] * 6)[:6]
        self.update()

    def set_zoom(self, factor: float):
        self._zoom = max(1.0, min(32.0, factor))
        self._auto_scroll()
        self.update()

    def _auto_scroll(self):
        """Keep playhead in the middle third of the view when zoomed."""
        if self._zoom <= 1.0:
            self._view_start = 0.0
            return
        win = 1.0 / self._zoom
        lo  = self._pos - win * 0.5
        self._view_start = max(0.0, min(1.0 - win, lo))

    def _view_end(self) -> float:
        return min(1.0, self._view_start + 1.0 / self._zoom)

    def _frac_to_x(self, frac: float, w: int) -> int:
        win = self._view_end() - self._view_start
        if win <= 0:
            return 0
        return int((frac - self._view_start) / win * w)

    def _x_to_frac(self, x: int, w: int) -> float:
        win = self._view_end() - self._view_start
        return max(0.0, min(1.0, self._view_start + (x / w) * win))

    def paintEvent(self, _):
        from PyQt6.QtGui import QPen
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()

        p.fillRect(0, 0, w, h, QColor(C['waveform_bg']))

        if self._peaks is None or len(self._peaks) == 0:
            p.setPen(QColor(C['text_dim']))
            p.setFont(QFont('Roboto', 10))
            msg = self._error_msg if self._error_msg else 'Carregando waveform...'
            p.drawText(0, 0, w, h, Qt.AlignmentFlag.AlignCenter, msg)
            p.end()
            return

        peaks = self._peaks
        n     = len(peaks)
        cy    = h / 2.0
        v_start = self._view_start
        v_end   = self._view_end()
        win     = v_end - v_start

        playhead_x = self._frac_to_x(self._pos, w)

        accent = QColor(C['accent'])
        for x in range(w):
            frac_x = v_start + (x / w) * win
            idx = int(frac_x * n)
            idx = max(0, min(n - 1, idx))
            peak_val = float(peaks[idx])
            bar_h = max(1, int(peak_val * (h - 6)))
            col = QColor(accent)
            col.setAlpha(200 if x < playhead_x else 60)
            p.fillRect(x, int(cy - bar_h / 2), 1, bar_h, col)

        # CUE markers
        CUE_COLORS = CUE_SLOT_HUES
        for i, frac in enumerate(self._cues):
            if frac is None:
                continue
            if not (v_start <= frac <= v_end):
                continue
            cx_cue = self._frac_to_x(frac, w)
            cue_col = QColor(CUE_COLORS[i % len(CUE_COLORS)])
            p.setPen(QPen(cue_col, 2))
            p.drawLine(cx_cue, 0, cx_cue, h)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(cue_col)
            tri = QPolygonF([
                QPointF(cx_cue - 6, 0),
                QPointF(cx_cue + 6, 0),
                QPointF(cx_cue,     10),
            ])
            p.drawPolygon(tri)
            p.setPen(QColor('#111111'))
            p.setFont(QFont('Roboto', 6, QFont.Weight.Bold))
            p.drawText(cx_cue - 6, 0, 12, 10, Qt.AlignmentFlag.AlignCenter, str(i + 1))

        # Playhead
        p.setPen(QPen(QColor('white'), 2))
        p.drawLine(playhead_x, 0, playhead_x, h)

        # Zoom indicator bar at bottom (only when zoomed)
        if self._zoom > 1.0:
            bar_y = h - 4
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(80, 80, 80, 120))
            p.drawRect(0, bar_y, w, 4)
            bx = int(self._view_start * w)
            bw = max(4, int(w / self._zoom))
            p.setBrush(QColor(C['accent_lt']))
            p.drawRect(bx, bar_y, bw, 4)

        p.end()

    def mousePressEvent(self, e):
        self._drag = True
        frac = self._x_to_frac(int(e.position().x()), self.width())
        self._pos = frac
        self._last_scrub_t = 0.0
        self.update()
        self._emit_scrubbed(frac)

    def mouseMoveEvent(self, e):
        if self._drag:
            frac = self._x_to_frac(int(e.position().x()), self.width())
            self._pos = frac
            self.update()          # visual always fluid
            self._emit_scrubbed(frac)

    def mouseReleaseEvent(self, e):
        if self._drag:
            frac = self._x_to_frac(int(e.position().x()), self.width())
            self._drag = False
            self.seeked.emit(frac)

    def _emit_scrubbed(self, frac: float):
        now = time.monotonic()
        if now - self._last_scrub_t >= 0.030:   # max ~33 Hz
            self._last_scrub_t = now
            self.scrubbed.emit(frac)

    def wheelEvent(self, e):
        delta = e.angleDelta().y()
        factor = self._zoom * (1.15 if delta > 0 else 1/1.15)
        self.set_zoom(factor)


def _load_waveform_async(path: str, on_ready, on_error) -> None:
    """Carrega os picos do waveform em thread separada (tenta soundfile, depois
    pyav, pygame e ffmpeg, nessa ordem). on_ready(list[float])/on_error(str)
    devem ser thread-safe — normalmente o .emit de um pyqtSignal do chamador,
    que o Qt entrega na thread principal automaticamente. Compartilhado entre
    CueWindow e SFXTrimDialog."""
    def _run():
        import numpy as np
        data = None
        if HAS_SF:
            try:
                raw, _ = sf.read(path, dtype='float32', always_2d=True)
                data = raw
            except Exception:
                pass
        if data is None and HAS_AV:
            try:
                container = _av.open(path)
                ast = next((s for s in container.streams if s.type == 'audio'), None)
                if ast:
                    rs = _av.AudioResampler(format='fltp', layout='stereo', rate=ast.sample_rate or 44100)
                    frs: list = []
                    for frame in container.decode(audio=0):
                        for rf in rs.resample(frame):
                            frs.append(rf.to_ndarray().T.astype('float32'))
                    container.close()
                    if frs:
                        data = np.concatenate(frs, axis=0)
            except Exception:
                pass
        if data is None and HAS_PYGAME:
            try:
                _ensure_pygame_mixer()
                sound = pygame.mixer.Sound(path)
                arr   = pygame.sndarray.array(sound).astype('float32') / 32768.0
                if arr.ndim == 1:
                    arr = arr.reshape(-1, 1)
                data = arr
            except Exception:
                pass
        if data is None and HAS_FFMPEG:
            try:
                import subprocess
                proc = subprocess.run(
                    ['ffmpeg', '-i', path,
                     '-f', 'f32le', '-ar', '44100', '-ac', '2', 'pipe:1'],
                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
                )
                if proc.returncode == 0 and proc.stdout:
                    data = np.frombuffer(proc.stdout, dtype='float32').reshape(-1, 2)
            except Exception as e3:
                print(f"waveform ffmpeg fallback: {e3}")
        if data is None:
            on_error('Waveform não disponível para este formato')
            return
        try:
            mono     = data.mean(axis=1) if data.ndim > 1 else data
            n_chunks = 1800
            total    = len(mono)
            chunk_sz = max(1, total // n_chunks)
            peaks = []
            for i in range(n_chunks):
                s  = i * chunk_sz
                e2 = min(s + chunk_sz, total)
                peaks.append(float(np.abs(mono[s:e2]).max()) if s < total else 0.0)
            mx = max(peaks) if peaks else 1.0
            if mx > 0:
                peaks = [v / mx for v in peaks]
            on_ready(peaks)
        except Exception as ex:
            on_error(f'Erro ao gerar waveform: {ex}')
    threading.Thread(target=_run, daemon=True).start()


# ── CUE Window ────────────────────────────────────────────────────────────────
class CueWindow(QDialog):
    sig_waveform_ready  = pyqtSignal(object)
    sig_waveform_error  = pyqtSignal(str)
    sig_cue_changed     = pyqtSignal(str)

    def __init__(self, cue_engine: 'CueEngine', parent=None):
        super().__init__(parent)
        self._engine      = cue_engine
        self._path        = None
        self._cur_pos     = 0.0
        self._scrub_timer = None   # created lazily, but reused after first scrub
        self._scrub_target = 0.0  # último frac pedido durante o scrub (mouse/setas)
        self._fade_timer  = None  # created lazily — fade-in ao ir até um CUE marcado
        self.setWindowTitle('Editor CUE — Pré-escuta')
        self.setMinimumSize(860, 540)
        self.resize(960, 600)
        self.setModal(False)
        self._build()
        self._connect()
        # Intercept keyboard before any child widget steals it
        QApplication.instance().installEventFilter(self)

    def _build(self):
        self.setStyleSheet(f"""
            QDialog{{
                background:{C['bg']};
                color:{C['text']};
                font-family:'Roboto','DejaVu Sans','Arial',sans-serif;
            }}
            QLabel{{color:{C['text']};font-size:12px;font-weight:bold;}}
            QPushButton{{
                background:{C['panel2']};
                color:{C['text']};
                border:1px solid {C['border2']};
                border-radius:5px;
                padding:6px 16px;
                font-size:12px;
                font-weight:bold;
            }}
            QPushButton:hover{{background:{C['hover']};border:1px solid {C['accent']};}}
        """)

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 16, 20, 16)
        root.setSpacing(10)

        # Header row: title + track name
        hdr_row = QHBoxLayout()
        hdr_lbl = QLabel('EDITOR CUE — PRÉ-ESCUTA')
        hdr_lbl.setStyleSheet(
            f"color:{C['accent_lt']};font-size:14px;font-weight:bold;letter-spacing:2px;")
        self._track_lbl = QLabel('—')
        self._track_lbl.setStyleSheet(
            f"color:{C['text_dim']};font-size:12px;")
        self._track_lbl.setWordWrap(False)
        hdr_row.addWidget(hdr_lbl)
        hdr_row.addSpacing(16)
        hdr_row.addWidget(self._track_lbl, 1)
        root.addLayout(hdr_row)

        # Waveform
        self._waveform = WaveformWidget()
        self._waveform.setMinimumHeight(130)
        root.addWidget(self._waveform)

        # Zoom controls + time
        zoom_row = QHBoxLayout()
        zoom_row.setSpacing(6)
        zoom_lbl = QLabel('ZOOM:')
        zoom_lbl.setStyleSheet(f"color:{C['text_dim']};font-size:11px;letter-spacing:1px;")
        zoom_row.addWidget(zoom_lbl)

        _zoom_btn_style = f"""
            QPushButton{{background:{C['panel']};color:{C['text_dim']};
                border:1px solid {C['border']};border-radius:4px;
                font-size:11px;font-weight:bold;padding:2px 10px;}}
            QPushButton:hover{{color:{C['text']};border-color:{C['border2']};}}
        """
        for label, factor in [('1×', 1.0), ('2×', 2.0), ('4×', 4.0), ('8×', 8.0), ('16×', 16.0)]:
            b = QPushButton(label)
            b.setFixedHeight(24)
            b.setStyleSheet(_zoom_btn_style)
            b.clicked.connect(lambda _, f=factor: self._waveform.set_zoom(f))
            zoom_row.addWidget(b)

        zoom_row.addSpacing(12)
        self._time_lbl = QLabel('00:00')
        self._time_lbl.setStyleSheet(
            f"color:{C['text']};font-size:18px;font-weight:bold;font-family:'Courier New',monospace;")
        zoom_row.addWidget(self._time_lbl)
        zoom_row.addStretch()

        self._dur_lbl = QLabel('/ 00:00')
        self._dur_lbl.setStyleSheet(
            f"color:{C['text_dim']};font-size:13px;font-family:'Courier New',monospace;")
        zoom_row.addWidget(self._dur_lbl)
        root.addLayout(zoom_row)

        # Transport row
        trans_row = QHBoxLayout()
        trans_row.setSpacing(8)
        self._btn_play = QPushButton('▶  PLAY')
        self._btn_play.setFixedHeight(36)
        self._btn_play.setStyleSheet(
            f"QPushButton{{background:{C['accent']};color:white;border:none;"
            f"border-radius:5px;padding:0 22px;font-weight:bold;font-size:13px;}}"
            f"QPushButton:hover{{background:{C['accent_lt']};}}"
        )
        self._btn_stop = QPushButton('■  STOP')
        self._btn_stop.setFixedHeight(36)

        # Volume
        vol_lbl = QLabel('VOL')
        vol_lbl.setStyleSheet(f"color:{C['text_dim']};font-size:11px;letter-spacing:1px;")
        self._vol = VolumeSlider()
        self._vol.set_value(0.8)

        trans_row.addWidget(self._btn_play)
        trans_row.addWidget(self._btn_stop)
        trans_row.addSpacing(16)
        trans_row.addWidget(vol_lbl)
        trans_row.addWidget(self._vol)
        trans_row.addStretch()
        root.addLayout(trans_row)

        # ── CUE Slots (5 buttons) ─────────────────────────────────────────
        cue_hdr_row = QHBoxLayout()
        cue_section_lbl = QLabel('PONTOS CUE  —  clique num slot para marcar/atualizar a posição atual · clique direito para ir até ele ou limpar')
        cue_section_lbl.setStyleSheet(
            f"color:{C['text_dim']};font-size:10px;letter-spacing:1px;margin-top:6px;")
        cue_hdr_row.addWidget(cue_section_lbl, 1)

        # "Limpar cues" fica acima dos slots (não perto do fechar/OK,
        # pra evitar clique acidental por hábito de fechar/salvar)
        self._btn_clear_all = QPushButton('  LIMPAR CUES')
        self._btn_clear_all.setIcon(_flat_icon('x', 12, '#ffffff'))
        self._btn_clear_all.setIconSize(QSize(12, 12))
        self._btn_clear_all.setFixedHeight(22)
        self._btn_clear_all.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._btn_clear_all.setStyleSheet(
            f"QPushButton{{background:#8a1414;color:white;"
            f"border:1px solid #c22222;border-radius:4px;"
            f"font-size:10px;font-weight:bold;padding:0 10px;}}"
            f"QPushButton:hover{{background:#b81c1c;border-color:#ff4444;}}"
            f"QPushButton:disabled{{background:{C['panel2']};color:{C['text_dim']};border-color:{C['border']};}}"
        )
        self._btn_clear_all.setEnabled(False)
        self._btn_clear_all.clicked.connect(self._clear_all_cues)
        cue_hdr_row.addWidget(self._btn_clear_all)
        root.addLayout(cue_hdr_row)

        cue_row = QHBoxLayout()
        cue_row.setSpacing(8)
        self._cue_slot_btns:  list[QPushButton] = []
        self._cue_fade_btns:  list[QPushButton] = []
        CUE_SLOT_COLORS = CUE_SLOT_HUES_DIM
        for i in range(6):
            col = CUE_SLOT_COLORS[i]

            col_layout = QVBoxLayout()
            col_layout.setSpacing(3)

            btn = QPushButton(f'CUE {i+1}\n  — : —  ')
            btn.setFixedHeight(54)
            btn.setMinimumWidth(130)
            btn.setCheckable(False)
            btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            btn.setStyleSheet(f"""
                QPushButton{{
                    background:{C['panel']};
                    color:{C['text_dim']};
                    border:2px solid {C['border']};
                    border-radius:6px;
                    font-size:11px;
                    font-weight:bold;
                    text-align:center;
                    padding:4px;
                }}
                QPushButton:hover{{
                    background:{C['hover']};
                    border-color:{col};
                    color:{C['text']};
                }}
            """)
            btn.clicked.connect(lambda _, idx=i: self._slot_clicked(idx))
            btn.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            btn.customContextMenuRequested.connect(lambda pos, idx=i: self._slot_ctx(idx))
            self._cue_slot_btns.append(btn)
            col_layout.addWidget(btn)

            fade_btn = QPushButton('FADE IN  ✓')
            fade_btn.setFixedHeight(20)
            fade_btn.setCheckable(True)
            fade_btn.setChecked(True)
            fade_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            self._apply_fade_btn_style(fade_btn, True)
            fade_btn.toggled.connect(lambda checked, idx=i: self._fade_toggled(idx, checked))
            self._cue_fade_btns.append(fade_btn)
            col_layout.addWidget(fade_btn)

            cue_row.addLayout(col_layout)
        root.addLayout(cue_row)
        root.addSpacing(10)

        # bottom row: info + OK (fecha a janela, no rodapé como é comum nos apps)
        bot_row = QHBoxLayout()
        info_lbl = QLabel('Espaço = play/pause  ·  ← / → = navegar  ·  Shift+← / → = 5s  ·  Clique direito no slot → limpar  ·  Scroll = zoom')
        info_lbl.setStyleSheet(f"color:{C['text_dim']};font-size:10px;")
        bot_row.addWidget(info_lbl, 1)
        btn_ok = QPushButton('  OK')
        btn_ok.setFixedHeight(32)
        btn_ok.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        btn_ok.setStyleSheet(
            f"QPushButton{{background:#0d7a3d;color:white;border:none;"
            f"border-radius:5px;padding:0 26px;font-weight:bold;font-size:13px;}}"
            f"QPushButton:hover{{background:#12a352;}}"
        )
        btn_ok.clicked.connect(self._on_close)
        bot_row.addWidget(btn_ok)
        root.addLayout(bot_row)

    def _connect(self):
        e = self._engine
        e.sig_pos  .connect(self._on_pos)
        e.sig_state.connect(self._on_state)
        e.sig_dur  .connect(self._on_dur)

        self._waveform.seeked.connect(self._on_seeked)
        self._waveform.scrubbed.connect(self._on_scrubbed)
        self._vol.changed.connect(e.set_volume)

        self._btn_play.clicked.connect(self._toggle)
        self._btn_stop.clicked.connect(e.stop)

        self.sig_waveform_ready.connect(self._waveform.set_data)
        self.sig_waveform_error.connect(self._waveform.set_error)

    # ── public ────────────────────────────────────────────────────────────
    def load(self, path: str):
        self._path = path
        self._track_lbl.setText(display_name(path))
        self._engine.load(path)        # loads but does NOT play
        self._waveform.set_data(None)
        self._waveform.set_zoom(1.0)
        slots = _cue_slots(path)
        self._waveform.set_cues(slots)
        self._refresh_slot_buttons()
        fi = _cue_fadein(path)
        for idx, fb in enumerate(self._cue_fade_btns):
            fb.blockSignals(True)
            fb.setChecked(fi[idx])
            self._apply_fade_btn_style(fb, fi[idx])
            fb.blockSignals(False)
        _load_waveform_async(path, self.sig_waveform_ready.emit, self.sig_waveform_error.emit)

    def clear(self):
        self._engine.stop()
        self._path = None
        self._track_lbl.setText('—')
        self._waveform.set_pos(0.0)
        self._waveform.set_data(None)
        self._waveform.set_cues([None]*6)
        self._time_lbl.setText('00:00')
        self._dur_lbl.setText('/ 00:00')
        self._btn_play.setText('▶  PLAY')
        for btn in self._cue_slot_btns:
            btn.setText(f"CUE {self._cue_slot_btns.index(btn)+1}\n  — : —  ")

    # ── slots / handlers ──────────────────────────────────────────────────
    def _toggle(self):
        if self._engine.state == 'playing':
            self._engine.pause()
        else:
            self._engine.play()

    def _on_seeked(self, frac: float):
        # soltou o mouse: já sabemos que o scrub acabou, sem precisar esperar
        # o timer (que existe só pro caso do teclado, sem evento de "soltar")
        # — trava exatamente aqui, na hora, em vez de deixar tocar mais um
        # tanto antes de corrigir pra trás
        if self._scrub_timer is not None:
            self._scrub_timer.stop()
        self._scrub_target = frac
        self._engine.pause()
        self._engine.seek(frac)

    def _on_scrubbed(self, frac: float):
        """Real-time scrub: move cursor only, stream stays open for scratch audio."""
        self._scrub_target = frac
        self._engine.seek_instant(frac)
        if self._scrub_timer is None:
            self._scrub_timer = QTimer(self)
            self._scrub_timer.setSingleShot(True)
            self._scrub_timer.timeout.connect(self._scrub_stop)
        # curto de propósito — só o suficiente pra não cortar o áudio durante
        # um arrasto/tecla contínuos; comprido demais (era 350ms) fazia tocar
        # bem além do ponto soltado antes de corrigir pra trás
        self._scrub_timer.start(90)

    def _scrub_stop(self):
        self._engine.pause()
        # o áudio continuou avançando durante a espera — trava a agulha
        # exatamente no ponto pedido (último frac), não onde a reprodução
        # real chegou, pra marcar o CUE com precisão
        self._engine.seek(self._scrub_target)
        # keep timer object alive for reuse — just don't null it

    def _slot_clicked(self, idx: int):
        if not self._path:
            return
        # Sempre marca/atualiza no ponto atual, mesmo se já havia um CUE aqui —
        # clicar de novo durante a edição não deve "voltar" pro ponto antigo.
        slots = _cue_slots(self._path)
        slots[idx] = self._cur_pos
        CUE_POINTS[self._path] = slots
        self._waveform.set_cues(slots)
        self._refresh_slot_buttons()
        self.sig_cue_changed.emit(self._path)

    def _slot_ctx(self, idx: int):
        if not self._path:
            return
        slots = _cue_slots(self._path)
        if slots[idx] is None:
            return
        menu = QMenu(self)
        menu.setStyleSheet(f"""
            QMenu{{background:{C['panel2']};border:1px solid {C['border2']};
                   color:{C['text']};padding:4px;}}
            QMenu::item{{padding:5px 18px;border-radius:3px;}}
            QMenu::item:selected{{background:{C['sel']};color:#ffffff;}}
        """)
        a_goto  = menu.addAction(f'▶  Ir até CUE {idx+1}')
        a_clear = menu.addAction(f'✕  Limpar CUE {idx+1}')
        action = menu.exec(self._cue_slot_btns[idx].mapToGlobal(
            self._cue_slot_btns[idx].rect().center()))
        if action == a_goto:
            self._goto_cue(idx, slots[idx])
        elif action == a_clear:
            slots[idx] = None
            CUE_POINTS[self._path] = slots
            if CUE_DEFAULT_START.get(self._path) == idx:
                CUE_DEFAULT_START.pop(self._path, None)
            self._waveform.set_cues(slots)
            self._refresh_slot_buttons()
            self.sig_cue_changed.emit(self._path)

    def _goto_cue(self, idx: int, frac: float):
        """Pula pro CUE marcado, respeitando o fade-in do slot (o menu de
        contexto ('Ir até CUE') pulava direto, sem aplicar o fade)."""
        use_fade = _cue_fadein(self._path)[idx] if self._path else False
        was_playing = self._engine.state == 'playing'
        if use_fade:
            fade_active = self._fade_timer is not None and self._fade_timer.isActive()
            target_vol  = self._fade_target if fade_active else self._engine._volume
            if fade_active:
                self._fade_timer.stop()
            self._engine.set_volume(0.0)
        self._engine.seek(frac)
        if not was_playing:
            self._engine.play()
        if use_fade:
            self._fade_in(target_vol)

    def _fade_in(self, target: float = None, duration_ms: int = 1200):
        if target is None:
            target = self._engine._volume
        self._engine.set_volume(0.0)
        self._fade_target = target
        self._fade_steps   = 30
        self._fade_step    = 0
        if self._fade_timer is None:
            self._fade_timer = QTimer(self)
            self._fade_timer.timeout.connect(self._do_fade_step)
        self._fade_timer.start(duration_ms // self._fade_steps)

    def _do_fade_step(self):
        self._fade_step += 1
        v = self._fade_target * (self._fade_step / self._fade_steps)
        self._engine.set_volume(min(v, self._fade_target))
        if self._fade_step >= self._fade_steps:
            self._fade_timer.stop()
            self._engine.set_volume(self._fade_target)

    def _refresh_slot_buttons(self):
        CUE_SLOT_COLORS = CUE_SLOT_HUES_DIM
        CUE_SLOT_COLORS_LT = CUE_SLOT_HUES
        if not self._path:
            for i, btn in enumerate(self._cue_slot_btns):
                col = CUE_SLOT_COLORS[i]
                btn.setText(f"CUE {i+1}\n  — : —  ")
                btn.setStyleSheet(f"""
                    QPushButton{{background:{C['panel']};color:{C['text_dim']};
                        border:2px solid {C['border']};border-radius:6px;
                        font-size:11px;font-weight:bold;text-align:center;padding:4px;}}
                    QPushButton:hover{{background:{C['hover']};border-color:{col};color:{C['text']};}}
                """)
            self._btn_clear_all.setEnabled(False)
            return
        slots = _cue_slots(self._path)
        self._btn_clear_all.setEnabled(any(v is not None for v in slots))
        dur = self._engine.duration
        for i, btn in enumerate(self._cue_slot_btns):
            frac = slots[i]
            col  = CUE_SLOT_COLORS[i]
            clt  = CUE_SLOT_COLORS_LT[i]
            if frac is None:
                btn.setText(f"CUE {i+1}\n  — : —  ")
                btn.setStyleSheet(f"""
                    QPushButton{{background:{C['panel']};color:{C['text_dim']};
                        border:2px solid {C['border']};border-radius:6px;
                        font-size:11px;font-weight:bold;text-align:center;padding:4px;}}
                    QPushButton:hover{{background:{C['hover']};border-color:{col};color:{C['text']};}}
                """)
            else:
                secs = int(frac * dur) if dur else 0
                m, s = secs // 60, secs % 60
                btn.setText(f"CUE {i+1}\n  {m:02d}:{s:02d}  ")
                btn.setStyleSheet(f"""
                    QPushButton{{background:{col};color:white;
                        border:2px solid {clt};border-radius:6px;
                        font-size:11px;font-weight:bold;text-align:center;padding:4px;}}
                    QPushButton:hover{{background:{clt};border-color:white;color:#1b1f24;}}
                """)

    def _on_pos(self, frac: float):
        self._cur_pos = frac
        self._waveform.set_pos(frac)
        dur = self._engine.duration
        secs = int(frac * dur)
        m, s = secs // 60, secs % 60
        self._time_lbl.setText(f"{m:02d}:{s:02d}")

    def _on_state(self, state: str):
        self._btn_play.setText('⏸  PAUSE' if state == 'playing' else '▶  PLAY')

    def _on_dur(self, secs: int):
        m, s = secs // 60, secs % 60
        self._dur_lbl.setText(f"/ {m:02d}:{s:02d}")
        self._refresh_slot_buttons()

    def _apply_fade_btn_style(self, btn: QPushButton, checked: bool):
        if checked:
            bg, hover, border, fg = (
                ('#e0f5e4', '#cceed2', '#2a8a3a', '#1a7a30') if THEME_IS_LIGHT else
                ('#1a3a1a', '#224422', '#2a6a2a', '#44dd88')
            )
            btn.setText('FADE IN  ✓')
            btn.setStyleSheet(f"""
                QPushButton{{
                    background:{bg};color:{fg};
                    border:1px solid {border};border-radius:3px;
                    font-size:9px;font-weight:bold;letter-spacing:1px;
                }}
                QPushButton:hover{{background:{hover};}}
            """)
        else:
            btn.setText('FADE IN  ✗')
            btn.setStyleSheet(f"""
                QPushButton{{
                    background:{C['panel']};color:{C['text_dim']};
                    border:1px solid {C['border']};border-radius:3px;
                    font-size:9px;font-weight:bold;letter-spacing:1px;
                }}
                QPushButton:hover{{background:{C['hover']};color:{C['text']};}}
            """)

    def _fade_toggled(self, idx: int, checked: bool):
        if self._path:
            fi = _cue_fadein(self._path)
            fi[idx] = checked
            CUE_FADEIN[self._path] = fi
        self._apply_fade_btn_style(self._cue_fade_btns[idx], checked)

    def _clear_all_cues(self):
        if not self._path:
            return
        if QMessageBox.question(
            self, 'Limpar CUEs', 'Limpar todos os pontos CUE desta música?',
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No
        ) != QMessageBox.StandardButton.Yes:
            return
        CUE_POINTS[self._path] = [None] * 6
        CUE_DEFAULT_START.pop(self._path, None)
        self._waveform.set_cues([None] * 6)
        self._refresh_slot_buttons()
        self.sig_cue_changed.emit(self._path)

    def eventFilter(self, obj, event):
        from PyQt6.QtCore import QEvent
        if (self.isVisible()
                and QApplication.activeWindow() is self
                and event.type() == QEvent.Type.KeyPress):
            key  = event.key()
            mods = event.modifiers()
            ctrl  = bool(mods & Qt.KeyboardModifier.ControlModifier)
            shift = bool(mods & Qt.KeyboardModifier.ShiftModifier)
            if key == Qt.Key.Key_Space:
                self._toggle()
                return True
            # F1–F6 marcam os CUEs 1–6 na posição atual
            _fkeys = (Qt.Key.Key_F1, Qt.Key.Key_F2, Qt.Key.Key_F3,
                      Qt.Key.Key_F4, Qt.Key.Key_F5, Qt.Key.Key_F6)
            if key in _fkeys:
                self._slot_clicked(_fkeys.index(key))
                return True
            dur = self._engine.duration
            if dur > 0 and key in (Qt.Key.Key_Left, Qt.Key.Key_Right):
                # Ctrl = 5s, Shift = 1s, plain = 0.1s
                if ctrl:
                    step = 5.0
                elif shift:
                    step = 1.0
                else:
                    step = 0.1
                delta = step / dur
                if key == Qt.Key.Key_Left:
                    new_frac = max(0.0, self._cur_pos - delta)
                else:
                    new_frac = min(1.0, self._cur_pos + delta)
                # toca um trecho no novo ponto (scrub), igual arrastar no waveform —
                # ajuda a localizar a posição de ouvido, como no Audacity
                self._on_scrubbed(new_frac)
                return True
        return False

    def _on_close(self):
        self._engine.stop()
        self.hide()

    def closeEvent(self, ev):
        ev.ignore()
        self._engine.stop()
        self.hide()

    def __del__(self):
        try:
            QApplication.instance().removeEventFilter(self)
        except Exception:
            pass


# ── SFX In/Out Editor ──────────────────────────────────────────────────────────
class SFXTrimDialog(QDialog):
    """Editor de In/Out + fade para um efeito de sonoplastia — igual em espírito
    ao Editor CUE, mas com só 2 marcadores (início/fim do trecho tocado) em vez
    de 5, já que aqui o objetivo é recortar um trecho específico, não navegar
    a música inteira."""
    sig_waveform_ready = pyqtSignal(object)
    sig_waveform_error = pyqtSignal(str)

    _FADE_SECONDS = SFX_FADE_DEFAULT   # duração do fade quando o toggle está ligado

    def __init__(self, path: str, engine: 'CueEngine', parent=None):
        super().__init__(parent)
        self._engine       = engine
        self._path         = path
        self._cur_pos      = 0.0
        self._scrub_timer  = None
        self._scrub_target = 0.0
        # motor à parte, só pra "▶ PRÉVIA": toca exatamente como o slot real
        # tocaria (passa pelo mesmo _resolve_play_path/cache/fade), diferente
        # do PLAY principal, que toca o arquivo bruto pra marcar IN/OUT com
        # precisão (sem isso não dava pra ouvir o fade nem o recorte real)
        self._preview_engine = SFXEngine()
        self.setWindowTitle('Editor In/Out — Sonoplastia')
        self.setMinimumSize(760, 420)
        self.resize(820, 440)
        self.setModal(True)
        self._build()
        self._connect()
        QApplication.instance().installEventFilter(self)
        self._load(path)

    def _build(self):
        self.setStyleSheet(f"""
            QDialog{{
                background:{C['bg']};
                color:{C['text']};
                font-family:'Roboto','DejaVu Sans','Arial',sans-serif;
            }}
            QLabel{{color:{C['text']};font-size:12px;font-weight:bold;}}
            QPushButton{{
                background:{C['panel2']};
                color:{C['text']};
                border:1px solid {C['border2']};
                border-radius:5px;
                padding:6px 16px;
                font-size:12px;
                font-weight:bold;
            }}
            QPushButton:hover{{background:{C['hover']};border:1px solid {C['accent']};}}
        """)

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 16, 20, 16)
        root.setSpacing(10)

        hdr_row = QHBoxLayout()
        hdr_lbl = QLabel('EDITOR IN/OUT — SONOPLASTIA')
        hdr_lbl.setStyleSheet(
            f"color:{C['accent_lt']};font-size:14px;font-weight:bold;letter-spacing:2px;")
        self._track_lbl = QLabel('—')
        self._track_lbl.setStyleSheet(f"color:{C['text_dim']};font-size:12px;")
        self._track_lbl.setWordWrap(False)
        hdr_row.addWidget(hdr_lbl)
        hdr_row.addSpacing(16)
        hdr_row.addWidget(self._track_lbl, 1)
        root.addLayout(hdr_row)

        self._waveform = WaveformWidget()
        self._waveform.setMinimumHeight(130)
        root.addWidget(self._waveform)

        zoom_row = QHBoxLayout()
        zoom_row.setSpacing(6)
        zoom_lbl = QLabel('ZOOM:')
        zoom_lbl.setStyleSheet(f"color:{C['text_dim']};font-size:11px;letter-spacing:1px;")
        zoom_row.addWidget(zoom_lbl)
        _zoom_btn_style = f"""
            QPushButton{{background:{C['panel']};color:{C['text_dim']};
                border:1px solid {C['border']};border-radius:4px;
                font-size:11px;font-weight:bold;padding:2px 10px;}}
            QPushButton:hover{{color:{C['text']};border-color:{C['border2']};}}
        """
        for label, factor in [('1×', 1.0), ('2×', 2.0), ('4×', 4.0), ('8×', 8.0), ('16×', 16.0)]:
            b = QPushButton(label)
            b.setFixedHeight(24)
            b.setStyleSheet(_zoom_btn_style)
            b.clicked.connect(lambda _, f=factor: self._waveform.set_zoom(f))
            zoom_row.addWidget(b)
        zoom_row.addSpacing(12)
        self._time_lbl = QLabel('00:00')
        self._time_lbl.setStyleSheet(
            f"color:{C['text']};font-size:18px;font-weight:bold;font-family:'Courier New',monospace;")
        zoom_row.addWidget(self._time_lbl)
        zoom_row.addStretch()
        self._dur_lbl = QLabel('/ 00:00')
        self._dur_lbl.setStyleSheet(
            f"color:{C['text_dim']};font-size:13px;font-family:'Courier New',monospace;")
        zoom_row.addWidget(self._dur_lbl)
        root.addLayout(zoom_row)

        trans_row = QHBoxLayout()
        trans_row.setSpacing(8)
        self._btn_play = QPushButton('▶  PLAY')
        self._btn_play.setFixedHeight(36)
        self._btn_play.setStyleSheet(
            f"QPushButton{{background:{C['accent']};color:white;border:none;"
            f"border-radius:5px;padding:0 22px;font-weight:bold;font-size:13px;}}"
            f"QPushButton:hover{{background:{C['accent_lt']};}}"
        )
        self._btn_stop = QPushButton('■  STOP')
        self._btn_stop.setFixedHeight(36)
        vol_lbl = QLabel('VOL')
        vol_lbl.setStyleSheet(f"color:{C['text_dim']};font-size:11px;letter-spacing:1px;")
        self._vol = VolumeSlider()
        self._vol.set_value(0.8)
        self._btn_preview = QPushButton('▶  PRÉVIA DO TRECHO')
        self._btn_preview.setFixedHeight(36)
        self._btn_preview.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._btn_preview.setToolTip('Toca o trecho já recortado, com o fade aplicado — igual vai soar no slot real')
        self._btn_preview.setStyleSheet(
            f"QPushButton{{background:{C['panel2']};color:{C['accent_lt']};"
            f"border:1px solid {C['accent']};border-radius:5px;"
            f"padding:0 16px;font-weight:bold;font-size:12px;}}"
            f"QPushButton:hover{{background:{C['hover']};}}"
        )
        self._btn_preview.clicked.connect(self._play_preview)
        trans_row.addWidget(self._btn_play)
        trans_row.addWidget(self._btn_stop)
        trans_row.addSpacing(16)
        trans_row.addWidget(vol_lbl)
        trans_row.addWidget(self._vol)
        trans_row.addStretch()
        trans_row.addWidget(self._btn_preview)
        root.addLayout(trans_row)

        # ── IN / OUT ──────────────────────────────────────────────────────
        hdr_row2 = QHBoxLayout()
        section_lbl = QLabel('IN / OUT  —  clique para marcar/atualizar a posição atual  ·  clique direito para ir até ou resetar')
        section_lbl.setStyleSheet(
            f"color:{C['text_dim']};font-size:10px;letter-spacing:1px;margin-top:6px;")
        hdr_row2.addWidget(section_lbl, 1)
        self._btn_clear_all = QPushButton('  LIMPAR')
        self._btn_clear_all.setIcon(_flat_icon('x', 12, '#ffffff'))
        self._btn_clear_all.setIconSize(QSize(12, 12))
        self._btn_clear_all.setFixedHeight(22)
        self._btn_clear_all.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._btn_clear_all.setStyleSheet(
            f"QPushButton{{background:#8a1414;color:white;"
            f"border:1px solid #c22222;border-radius:4px;"
            f"font-size:10px;font-weight:bold;padding:0 10px;}}"
            f"QPushButton:hover{{background:#b81c1c;border-color:#ff4444;}}"
            f"QPushButton:disabled{{background:{C['panel2']};color:{C['text_dim']};border-color:{C['border']};}}"
        )
        self._btn_clear_all.clicked.connect(self._clear_all)
        hdr_row2.addWidget(self._btn_clear_all)
        root.addLayout(hdr_row2)

        io_row = QHBoxLayout()
        io_row.setSpacing(8)
        self._io_btns: list[QPushButton] = []
        self._fade_btns: list[QPushButton] = []
        for i, label in enumerate(('IN', 'OUT')):
            col_layout = QVBoxLayout()
            col_layout.setSpacing(3)

            btn = QPushButton(f'{label}\n  — : —  ')
            btn.setFixedHeight(54)
            btn.setMinimumWidth(150)
            btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            btn.clicked.connect(lambda _, idx=i: self._mark(idx))
            btn.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            btn.customContextMenuRequested.connect(lambda pos, idx=i: self._ctx(idx))
            self._io_btns.append(btn)
            col_layout.addWidget(btn)

            fade_btn = QPushButton(f'FADE {label}  ✗')
            fade_btn.setFixedHeight(20)
            fade_btn.setCheckable(True)
            fade_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            fade_btn.toggled.connect(lambda checked, idx=i: self._fade_toggled(idx, checked))
            self._fade_btns.append(fade_btn)
            col_layout.addWidget(fade_btn)

            io_row.addLayout(col_layout)
        io_row.addStretch()
        root.addLayout(io_row)
        root.addSpacing(10)

        bot_row = QHBoxLayout()
        info_lbl = QLabel('Espaço = play/pause  ·  ← / → = navegar  ·  Shift+← / → = 5s  ·  Scroll = zoom')
        info_lbl.setStyleSheet(f"color:{C['text_dim']};font-size:10px;")
        bot_row.addWidget(info_lbl, 1)
        btn_ok = QPushButton('  OK')
        btn_ok.setFixedHeight(32)
        btn_ok.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        btn_ok.setStyleSheet(
            f"QPushButton{{background:#0d7a3d;color:white;border:none;"
            f"border-radius:5px;padding:0 26px;font-weight:bold;font-size:13px;}}"
            f"QPushButton:hover{{background:#12a352;}}"
        )
        btn_ok.clicked.connect(self._on_close)
        bot_row.addWidget(btn_ok)
        root.addLayout(bot_row)

    def _connect(self):
        e = self._engine
        e.sig_pos  .connect(self._on_pos)
        e.sig_state.connect(self._on_state)
        e.sig_dur  .connect(self._on_dur)
        self._waveform.seeked.connect(self._on_seeked)
        self._waveform.scrubbed.connect(self._on_scrubbed)
        self._vol.changed.connect(e.set_volume)
        self._btn_play.clicked.connect(self._toggle)
        self._btn_stop.clicked.connect(self._stop_all)
        self.sig_waveform_ready.connect(self._waveform.set_data)
        self.sig_waveform_error.connect(self._waveform.set_error)

    def _stop_all(self):
        self._engine.stop()
        self._preview_engine.stop()

    # ── public ────────────────────────────────────────────────────────────
    def _load(self, path: str):
        self._path = path
        self._track_lbl.setText(display_name(path))
        self._engine.load(path)
        self._waveform.set_data(None)
        self._waveform.set_zoom(1.0)
        trim = get_sfx_trim(path)
        self._waveform.set_cues([trim['in'], trim['out'], None, None, None])
        for idx, fb in enumerate(self._fade_btns):
            checked = trim['fade_in' if idx == 0 else 'fade_out'] > 0
            fb.blockSignals(True)
            fb.setChecked(checked)
            fb.blockSignals(False)
            self._apply_fade_btn_style(fb, checked, idx)
        self._refresh_buttons()
        _load_waveform_async(path, self.sig_waveform_ready.emit, self.sig_waveform_error.emit)

    # ── slots / handlers ──────────────────────────────────────────────────
    def _toggle(self):
        self._preview_engine.stop()
        if self._engine.state == 'playing':
            self._engine.pause()
        else:
            self._engine.play()

    def _play_preview(self):
        """Toca o trecho já recortado/com fade — passa pelo mesmo
        _resolve_play_path que o slot real usa, então é garantido soar
        igual ao que vai tocar de verdade na grade."""
        self._engine.pause()
        self._preview_engine.set_slot(0, self._path)
        self._preview_engine.play(0, self._vol._val)

    def _on_seeked(self, frac: float):
        # soltou o mouse: já sabemos que o scrub acabou — trava exatamente
        # aqui, na hora, em vez de deixar tocar mais um tanto antes de
        # corrigir pra trás (ver _scrub_stop)
        if self._scrub_timer is not None:
            self._scrub_timer.stop()
        self._scrub_target = frac
        self._engine.pause()
        self._engine.seek(frac)

    def _on_scrubbed(self, frac: float):
        self._scrub_target = frac
        self._engine.seek_instant(frac)
        if self._scrub_timer is None:
            self._scrub_timer = QTimer(self)
            self._scrub_timer.setSingleShot(True)
            self._scrub_timer.timeout.connect(self._scrub_stop)
        # curto de propósito — evita tocar bem além do ponto soltado antes de
        # corrigir pra trás (era 350ms)
        self._scrub_timer.start(90)

    def _scrub_stop(self):
        self._engine.pause()
        self._engine.seek(self._scrub_target)

    def _mark(self, idx: int):
        if not self._path:
            return
        trim = get_sfx_trim(self._path)
        key = 'in' if idx == 0 else 'out'
        trim[key] = self._cur_pos
        self._waveform.set_cues([trim['in'], trim['out'], None, None, None])
        self._refresh_buttons()

    def _ctx(self, idx: int):
        if not self._path:
            return
        trim = get_sfx_trim(self._path)
        key = 'in' if idx == 0 else 'out'
        default_val = 0.0 if idx == 0 else 1.0
        menu = QMenu(self)
        menu.setStyleSheet(f"""
            QMenu{{background:{C['panel2']};border:1px solid {C['border2']};
                   color:{C['text']};padding:4px;}}
            QMenu::item{{padding:5px 18px;border-radius:3px;}}
            QMenu::item:selected{{background:{C['sel']};color:#ffffff;}}
        """)
        label = 'IN' if idx == 0 else 'OUT'
        a_goto  = menu.addAction(f'▶  Ir até {label}')
        a_reset = menu.addAction(f'✕  Resetar {label} para {"início" if idx==0 else "fim"}')
        action = menu.exec(self._io_btns[idx].mapToGlobal(self._io_btns[idx].rect().center()))
        if action == a_goto:
            self._engine.seek(trim[key])
            if self._engine.state != 'playing':
                self._engine.play()
        elif action == a_reset:
            trim[key] = default_val
            self._waveform.set_cues([trim['in'], trim['out'], None, None, None])
            self._refresh_buttons()

    def _refresh_buttons(self):
        if not self._path:
            self._btn_clear_all.setEnabled(False)
            return
        trim = get_sfx_trim(self._path)
        self._btn_clear_all.setEnabled(not _sfx_trim_is_default(trim))
        dur = self._engine.duration
        for i, btn in enumerate(self._io_btns):
            frac = trim['in'] if i == 0 else trim['out']
            label = 'IN' if i == 0 else 'OUT'
            secs = int(frac * dur) if dur else 0
            m, s = secs // 60, secs % 60
            btn.setText(f"{label}\n  {m:02d}:{s:02d}  ")
            btn.setStyleSheet(self._slot_style(i))

    def _slot_style(self, idx: int) -> str:
        col = CUE_SLOT_HUES_DIM[idx]
        clt = CUE_SLOT_HUES[idx]
        return f"""
            QPushButton{{background:{col};color:white;
                border:2px solid {clt};border-radius:6px;
                font-size:11px;font-weight:bold;text-align:center;padding:4px;}}
            QPushButton:hover{{background:{clt};border-color:white;color:#1b1f24;}}
        """

    def _on_pos(self, frac: float):
        self._cur_pos = frac
        self._waveform.set_pos(frac)
        dur = self._engine.duration
        secs = int(frac * dur)
        m, s = secs // 60, secs % 60
        self._time_lbl.setText(f"{m:02d}:{s:02d}")

    def _on_state(self, state: str):
        self._btn_play.setText('⏸  PAUSE' if state == 'playing' else '▶  PLAY')

    def _on_dur(self, secs: int):
        m, s = secs // 60, secs % 60
        self._dur_lbl.setText(f"/ {m:02d}:{s:02d}")
        self._refresh_buttons()

    def _apply_fade_btn_style(self, btn: QPushButton, checked: bool, idx: int):
        label = 'IN' if idx == 0 else 'OUT'
        if checked:
            bg, hover, border, fg = (
                ('#e0f5e4', '#cceed2', '#2a8a3a', '#1a7a30') if THEME_IS_LIGHT else
                ('#1a3a1a', '#224422', '#2a6a2a', '#44dd88')
            )
            btn.setText(f'FADE {label}  ✓')
            btn.setStyleSheet(f"""
                QPushButton{{background:{bg};color:{fg};
                    border:1px solid {border};border-radius:3px;
                    font-size:9px;font-weight:bold;letter-spacing:1px;}}
                QPushButton:hover{{background:{hover};}}
            """)
        else:
            btn.setText(f'FADE {label}  ✗')
            btn.setStyleSheet(f"""
                QPushButton{{background:{C['panel']};color:{C['text_dim']};
                    border:1px solid {C['border']};border-radius:3px;
                    font-size:9px;font-weight:bold;letter-spacing:1px;}}
                QPushButton:hover{{background:{C['hover']};color:{C['text']};}}
            """)

    def _fade_toggled(self, idx: int, checked: bool):
        if self._path:
            trim = get_sfx_trim(self._path)
            trim['fade_in' if idx == 0 else 'fade_out'] = self._FADE_SECONDS if checked else 0.0
        self._apply_fade_btn_style(self._fade_btns[idx], checked, idx)

    def _clear_all(self):
        if not self._path:
            return
        if QMessageBox.question(
            self, 'Limpar In/Out', 'Voltar ao padrão (arquivo inteiro, fade in/out ligado)?',
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No
        ) != QMessageBox.StandardButton.Yes:
            return
        SFX_TRIM[self._path] = dict(DEFAULT_SFX_TRIM)
        self._waveform.set_cues([0.0, 1.0, None, None, None])
        for idx, fb in enumerate(self._fade_btns):
            fb.blockSignals(True)
            fb.setChecked(True)
            fb.blockSignals(False)
            self._apply_fade_btn_style(fb, True, idx)
        self._refresh_buttons()

    def eventFilter(self, obj, event):
        from PyQt6.QtCore import QEvent
        if (self.isVisible()
                and QApplication.activeWindow() is self
                and event.type() == QEvent.Type.KeyPress):
            key  = event.key()
            mods = event.modifiers()
            ctrl  = bool(mods & Qt.KeyboardModifier.ControlModifier)
            shift = bool(mods & Qt.KeyboardModifier.ShiftModifier)
            if key == Qt.Key.Key_Space:
                self._toggle()
                return True
            # I = marca In, O = marca Out na posição atual
            if key == Qt.Key.Key_I:
                self._mark(0)
                return True
            if key == Qt.Key.Key_O:
                self._mark(1)
                return True
            dur = self._engine.duration
            if dur > 0 and key in (Qt.Key.Key_Left, Qt.Key.Key_Right):
                if ctrl:
                    step = 5.0
                elif shift:
                    step = 1.0
                else:
                    step = 0.1
                delta = step / dur
                if key == Qt.Key.Key_Left:
                    new_frac = max(0.0, self._cur_pos - delta)
                else:
                    new_frac = min(1.0, self._cur_pos + delta)
                self._on_scrubbed(new_frac)
                return True
        return False

    def _on_close(self):
        self.accept()

    def closeEvent(self, ev):
        self._stop_all()
        self._teardown()
        ev.accept()

    def done(self, r):
        # cobre accept()/reject() (inclusive Esc) — done() não passa por
        # closeEvent(), então sem isso o Esc escapava da limpeza abaixo
        self._stop_all()
        self._teardown()
        super().done(r)

    def _teardown(self):
        """Desconecta do motor compartilhado e remove o filtro de eventos global —
        sem isso o diálogo (recriado a cada abertura) nunca é coletado pelo GC,
        porque a conexão de sinal do engine compartilhado mantém uma referência
        forte a ele, e cada instância acumulada continua recebendo sig_pos/
        sig_state/sig_dur e filtrando TODO evento do app, degradando a
        performance progressivamente ao longo da sessão."""
        if getattr(self, '_torn_down', False):
            return
        self._torn_down = True
        e = self._engine
        for sig, slot in (
            (e.sig_pos,   self._on_pos),
            (e.sig_state, self._on_state),
            (e.sig_dur,   self._on_dur),
        ):
            try: sig.disconnect(slot)
            except Exception: pass
        try:
            QApplication.instance().removeEventFilter(self)
        except Exception:
            pass

    def __del__(self):
        try:
            QApplication.instance().removeEventFilter(self)
        except Exception:
            pass


# ── VU Meter Analógico ────────────────────────────────────────────────────────
class VUMeter(QWidget):
    """
    Arco CCW de 180° (esq/9h) até 360°/0° (dir/3h) passando pelo topo (270°).
    Nível 0 = agulha à esquerda, nível 1 = agulha à direita.
    Convenção de ângulos Qt: 0°=3h, CCW positivo, 270°=12h(topo).
    Convenção do ponteiro: ângulo padrão = 180 - nível*180, Y invertido.
    """
    def __init__(self, ch='L', parent=None):
        super().__init__(parent)
        self.ch    = ch
        self._lvl  = 0.0
        self._peak = 0.0
        self._hold = 0
        self._bg_cache: QPixmap | None = None  # static parts cached here
        self._bg_cache_size = (0, 0)           # invalidate on resize
        self.setMinimumSize(140, 120)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

    def set_level(self, v: float):
        self._lvl = max(0.0, min(1.0, v))
        if self._lvl > self._peak:
            self._peak = self._lvl
            self._hold = 25
        else:
            if self._hold > 0:
                self._hold -= 1
            else:
                self._peak = max(0.0, self._peak - 0.012)
        self.update()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._bg_cache = None  # invalidate static cache on resize

    def _build_bg_cache(self, w: int, h: int) -> tuple:
        """Render static parts (face, zones, ticks) into a QPixmap. Returns (pixmap, metrics)."""
        pix = QPixmap(w, h)
        pix.fill(QColor(C['bg']))
        p = QPainter(pix)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)

        margin = 4
        cx = w / 2.0
        r_tmp = int(min((cx - 2) * 5.0 / 6.0, h - margin - 4))
        ARC_W = max(6, r_tmp // 5)
        cy    = float(h - ARC_W - margin)
        r     = int(min((cx - 2) * 5.0 / 6.0, cy * 5.0 / 6.0 - 1))
        ARC_W = max(6, r // 5)
        r_mid = r - ARC_W // 2
        cxi, cyi = int(cx), int(cy)

        # Face
        p.setPen(QPen(QColor('#2a2a2a'), 2))
        p.setBrush(QColor('#111820'))
        p.drawEllipse(cxi - r - ARC_W, cyi - r - ARC_W,
                      (r + ARC_W) * 2, (r + ARC_W) * 2)

        G_SPAN, Y_SPAN, R_SPAN = 129, 26, 25

        def arc_bg(start_deg, span_deg, color, alpha):
            col = QColor(color); col.setAlpha(alpha)
            p.setPen(QPen(col, ARC_W, Qt.PenStyle.SolidLine, Qt.PenCapStyle.FlatCap))
            p.drawArc(cxi - r_mid, cyi - r_mid, r_mid * 2, r_mid * 2,
                      int(start_deg * 16), int(span_deg * 16))

        arc_bg(180,                    G_SPAN, C['vu_green'],  55)
        arc_bg(180 + G_SPAN,           Y_SPAN, C['vu_yellow'], 55)
        arc_bg(180 + G_SPAN + Y_SPAN,  R_SPAN, C['vu_red'],    55)

        # Ticks and labels
        font_tick = QFont('Roboto', max(5, r // 12), QFont.Weight.Bold)
        SCALE_MAX = 140
        ri = r - ARC_W - 1
        for val in range(0, 141, 20):
            major = (val % 40 == 0 or val == 100)
            pct = val / SCALE_MAX
            a = math.radians(180 - pct * 180)
            ca, sa = math.cos(a), math.sin(a)
            tick_len = 9 if major else 5
            x1 = cxi + int(ri * ca);              y1 = cyi - int(ri * sa)
            x2 = cxi + int((ri - tick_len) * ca); y2 = cyi - int((ri - tick_len) * sa)
            p.setPen(QPen(QColor('#666666' if major else '#404040'), 1))
            p.drawLine(x1, y1, x2, y2)
            if major:
                outer_r = r + ARC_W // 2 + 3
                lbl_r = min(outer_r, int(cx) - 13)
                lx = cxi + int(lbl_r * ca) - 10
                lift = int((1.0 - abs(sa)) * 9)
                ly = cyi - int(lbl_r * sa) - 7 - lift
                p.setPen(QColor('#aaaaaa' if val != 100 else '#ddaa00'))
                p.setFont(font_tick)
                p.drawText(lx, ly, 20, 14, Qt.AlignmentFlag.AlignCenter, str(val))

        # Channel label
        p.setPen(QColor('#aaaaaa'))
        p.setFont(QFont('Roboto', 10, QFont.Weight.Bold))
        p.drawText(0, cyi - r // 2, w, r // 2,
                   Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter,
                   self.ch)
        p.end()
        return pix, (r, ARC_W, r_mid, cxi, cyi, G_SPAN, Y_SPAN, R_SPAN)

    def paintEvent(self, _):
        w, h = self.width(), self.height()

        # Rebuild static background only when size changes
        if self._bg_cache is None or self._bg_cache_size != (w, h):
            self._bg_cache, self._bg_metrics = self._build_bg_cache(w, h)
            self._bg_cache_size = (w, h)

        r, ARC_W, r_mid, cxi, cyi, G_SPAN, Y_SPAN, R_SPAN = self._bg_metrics

        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.drawPixmap(0, 0, self._bg_cache)  # blit static parts

        # ── Zonas preenchidas até o nível atual ───────────────────────────
        def arc(start_deg, span_deg, color, alpha=255):
            col = QColor(color); col.setAlpha(alpha)
            p.setPen(QPen(col, ARC_W, Qt.PenStyle.SolidLine, Qt.PenCapStyle.FlatCap))
            p.drawArc(cxi - r_mid, cyi - r_mid, r_mid * 2, r_mid * 2,
                      int(start_deg * 16), int(span_deg * 16))

        sweep = self._lvl * 180
        g_fill = min(sweep, G_SPAN)
        if g_fill > 0:
            arc(180, g_fill, C['vu_green'])
            sweep -= g_fill
        y_fill = min(sweep, Y_SPAN)
        if y_fill > 0:
            arc(180 + G_SPAN, y_fill, C['vu_yellow'])
            sweep -= y_fill
        r_fill = min(sweep, R_SPAN)
        if r_fill > 0:
            arc(180 + G_SPAN + Y_SPAN, r_fill, C['vu_red'])

        # ── Peak hold ─────────────────────────────────────────────────────
        if self._peak > 0.02:
            pa = math.radians(180 - self._peak * 180)
            pk_c = (C['vu_red'] if self._peak > 0.85 else
                    C['vu_yellow'] if self._peak > 0.65 else C['vu_green'])
            p.setPen(QPen(QColor(pk_c), 2))
            cos_pa, sin_pa = math.cos(pa), math.sin(pa)
            p.drawLine(
                cxi + int((r - ARC_W - 2)  * cos_pa), cyi - int((r - ARC_W - 2)  * sin_pa),
                cxi + int((r - ARC_W - 12) * cos_pa), cyi - int((r - ARC_W - 12) * sin_pa),
            )

        # ── Agulha principal ──────────────────────────────────────────────
        na = math.radians(180 - self._lvl * 180)
        nx = cxi + int((r - ARC_W - 4) * math.cos(na))
        ny = cyi - int((r - ARC_W - 4) * math.sin(na))
        p.setPen(QPen(QColor('white'), 2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawLine(cxi, cyi, nx, ny)

        # Hub
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor('#cccccc'))
        p.drawEllipse(cxi - 4, cyi - 4, 8, 8)
        p.end()


# ── Digital VU Bar (segmentos verticais) ─────────────────────────────────────
class DigitalVUBar(QWidget):
    # Pre-built QColor objects — created once, reused every frame
    _C_BG  = None
    _C_LIT = None   # [green, yellow, red] full
    _C_DIM = None   # [green, yellow, red] dimmed

    @classmethod
    def _init_colors(cls):
        if cls._C_BG is not None:
            return
        cls._C_BG = QColor(C['bg'])
        cls._C_LIT = [QColor(C['vu_green']), QColor(C['vu_yellow']), QColor(C['vu_red'])]
        dims = []
        for c in (C['vu_green'], C['vu_yellow'], C['vu_red']):
            d = QColor(c); d.setAlpha(30); dims.append(d)
        cls._C_DIM = dims

    def __init__(self, parent=None):
        super().__init__(parent)
        DigitalVUBar._init_colors()
        self._lvl  = 0.0
        self._peak = 0.0
        self._hold = 0
        self.setFixedWidth(16)
        self.setMinimumHeight(80)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Expanding)

    def set_level(self, v: float):
        self._lvl = max(0.0, min(1.0, v))
        if self._lvl > self._peak:
            self._peak = self._lvl
            self._hold = 28
        else:
            if self._hold > 0:
                self._hold -= 1
            else:
                self._peak = max(0.0, self._peak - 0.010)
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        w, h = self.width(), self.height()
        p.fillRect(0, 0, w, h, self._C_BG)

        SEG, GAP = 3, 1
        STEP  = SEG + GAP
        total = max(1, h // STEP)
        lit   = int(self._lvl * total)
        lit_c = self._C_LIT
        dim_c = self._C_DIM

        for i in range(total):
            pct = i / total
            ci = 2 if pct >= 0.85 else (1 if pct >= 0.65 else 0)
            y = h - (i + 1) * STEP
            p.fillRect(1, y, w - 2, SEG, lit_c[ci] if i < lit else dim_c[ci])

        if self._peak > 0.02:
            pk_i = min(int(self._peak * total), total - 1)
            pk_y = h - (pk_i + 1) * STEP
            ci = 2 if self._peak >= 0.85 else (1 if self._peak >= 0.65 else 0)
            p.fillRect(1, pk_y, w - 2, SEG, lit_c[ci])
        p.end()


# ── Digital VU Bar Horizontal ─────────────────────────────────────────────────
_VU_STYLES = {
    'analog': 'Analógico estéreo',
    'led': 'Segmentado (LED)',
    'solid': 'Barra contínua',
    'pointer': 'Ponteiro',
}
_VU_CHANNELS = {'left': 'Canal esquerdo', 'right': 'Canal direito'}
_VU_LOGO_SIZE = QSize(320, 160)


def _vu_display_level(peak: float) -> float:
    return max(0.0, min(1.0, 1.0 + math.log10(max(peak, 1e-6)) / 2.4))


def _vu_logo_pixmap(encoded: str) -> QPixmap:
    logo = QPixmap()
    if encoded:
        try:
            logo.loadFromData(base64.b64decode(encoded, validate=True), 'PNG')
        except (ValueError, TypeError):
            pass
    return logo


class HDigitalVUBar(QWidget):
    _FONT_LBL = None

    def __init__(self, label='L', parent=None):
        super().__init__(parent)
        if HDigitalVUBar._FONT_LBL is None:
            HDigitalVUBar._FONT_LBL = QFont('Roboto', 7, QFont.Weight.Bold)
        DigitalVUBar._init_colors()   # reuse same color cache
        self._lvl  = 0.0
        self._peak = 0.0
        self._hold = 0
        self._label = label
        self.meter_style = 'led'
        self._pen_lbl = QPen(QColor('#555555'))
        self.setFixedHeight(10)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def set_level(self, v: float):
        self._lvl = _vu_display_level(v)
        if self._lvl == 0:
            self._peak = 0.0
            self._hold = 0
        elif self._lvl > self._peak:
            self._peak = self._lvl
            self._hold = 6
        else:
            if self._hold > 0:
                self._hold -= 1
            else:
                self._peak = max(0.0, self._peak - 0.010)
        self.update()

    def set_meter_style(self, style: str):
        self.meter_style = style if style in _VU_STYLES else 'led'
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        w, h = self.width(), self.height()
        p.fillRect(0, 0, w, h, DigitalVUBar._C_BG)

        LBL_W = 14
        bar_w = w - LBL_W - 4
        SEG, GAP = 3, 1
        STEP  = SEG + GAP
        total = max(1, bar_w // STEP)
        lit   = int(self._lvl * total)
        lit_c = DigitalVUBar._C_LIT
        dim_c = DigitalVUBar._C_DIM

        p.setPen(self._pen_lbl)
        p.setFont(self._FONT_LBL)
        p.drawText(0, 0, LBL_W, h,
                   Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignHCenter,
                   self._label)

        x0 = LBL_W + 2
        if bar_w <= 0:
            return
        if self.meter_style == 'solid':
            p.fillRect(x0, 1, bar_w, h - 2, dim_c[0])
            gradient = QLinearGradient(x0, 0, x0 + bar_w, 0)
            for stop, color in zip((0.0, 0.72, 1.0), lit_c):
                gradient.setColorAt(stop, color)
            p.fillRect(x0, 1, int(bar_w * self._lvl), h - 2, gradient)
            if self._peak:
                p.fillRect(x0 + min(bar_w - 1, int(bar_w * self._peak)), 1, 1, h - 2, lit_c[1])
            return
        if self.meter_style == 'pointer':
            for step in range(11):
                pct = step / 10
                x = x0 + int((bar_w - 1) * pct)
                p.fillRect(x, h - 3, 1, 2, dim_c[2 if pct >= .85 else 1 if pct >= .65 else 0])
            if self._lvl:
                x = x0 + int((bar_w - 2) * self._lvl)
                p.fillRect(x, 1, 2, h - 3, lit_c[2 if self._lvl >= .85 else 1 if self._lvl >= .65 else 0])
            return
        for i in range(total):
            pct = i / total
            ci = 2 if pct >= 0.85 else (1 if pct >= 0.65 else 0)
            x = x0 + i * STEP
            p.fillRect(x, 1, SEG, h - 2, lit_c[ci] if i < lit else dim_c[ci])

        if self._peak > 0.02:
            pk_i = min(int(self._peak * total), total - 1)
            pk_x = x0 + pk_i * STEP
            ci = 2 if self._peak >= 0.85 else (1 if self._peak >= 0.65 else 0)
            p.fillRect(pk_x, 1, SEG, h - 2, lit_c[ci])
        p.end()


class BrandedVUMeter(QWidget):
    """Mostrador de agulha compacto com identificação própria por canal."""

    sig_customize = pyqtSignal()
    _FACE_SIZE = QSize(164, 116)
    _PIVOT = QPointF(82, 79)

    def __init__(self, channel: str, parent=None):
        super().__init__(parent)
        self._channel = channel
        self._level = 0.0
        self._face = None
        self._logo = QPixmap()
        self._text = ''
        self.setMinimumSize(90, 98)
        self.setAccessibleName(channel)
        self.setToolTip(f'{channel} · duplo clique ou clique direito para personalizar')

    def set_level(self, peak: float):
        level = _vu_display_level(peak)
        if level != self._level:
            self._level = level
            self.update()

    def set_branding(self, *, text: str, logo: str):
        self._text = text
        self._logo = _vu_logo_pixmap(logo)
        instructions = f'{self._channel} · duplo clique ou clique direito para personalizar'
        self.setToolTip(f'{text}\n{instructions}' if text else instructions)
        self._face = None
        self.update()

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.sig_customize.emit()
            event.accept()
        else:
            super().mouseDoubleClickEvent(event)

    def contextMenuEvent(self, event):
        menu = QMenu(self)
        customize = menu.addAction('Personalizar VU…')
        if menu.exec(event.globalPos()) is customize:
            self.sig_customize.emit()

    @classmethod
    def _point(cls, position: float, radius: float) -> QPointF:
        angle = math.radians(150 - position * 120)
        return cls._PIVOT + QPointF(radius * math.cos(angle), -radius * math.sin(angle))

    def resizeEvent(self, event):
        self._face = None
        super().resizeEvent(event)

    def _draw_face(self, painter):
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor('#536270'), 1))
        painter.setBrush(QColor('#17242e'))
        painter.drawRoundedRect(QRectF(1, 1, 162, 114), 8, 8)

        painter.setFont(QFont('Roboto Condensed', 8, QFont.Weight.Bold))
        for i in range(17):
            position = i / 16
            major = i % 4 == 0
            color = '#edac72' if position >= 0.875 else '#7dd0c5'
            painter.setPen(QPen(QColor(color), 1.3 if major else 0.7))
            painter.drawLine(self._point(position, 62), self._point(position, 55 if major else 58))
            if major:
                point = self._point(position, 49)
                painter.setPen(QColor('#cbd6dd'))
                painter.drawText(QRectF(point.x() - 10, point.y() - 6, 20, 12),
                                 Qt.AlignmentFlag.AlignCenter, str(-48 + 3 * i))

        painter.setPen(QColor('#9fafbd'))
        painter.setFont(QFont('Roboto Condensed', 8, QFont.Weight.Bold))
        painter.drawText(QRectF(12, 63, 56, 14), Qt.AlignmentFlag.AlignVCenter,
                         'ESQ' if self._channel == _VU_CHANNELS['left'] else 'DIR')
        painter.drawText(QRectF(125, 63, 27, 14),
                         Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, 'dB')

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor('#202f3c'))
        painter.drawRoundedRect(QRectF(7, 85, 150, 25), 4, 4)
        text_box = QRectF(13, 85, 138, 25)
        if not self._logo.isNull():
            logo_width = 56 if self._text else 138
            fitted = self._logo.size().scaled(QSize(logo_width, 21), Qt.AspectRatioMode.KeepAspectRatio)
            position = 13 + (logo_width - fitted.width()) / 2
            logo_box = QRectF(position, 87 + (21 - fitted.height()) / 2,
                              fitted.width(), fitted.height())
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            painter.drawPixmap(logo_box, self._logo, QRectF(self._logo.rect()))
            text_box = QRectF(73, 85, 78, 25)
        if self._text:
            painter.setFont(QFont('Roboto Condensed', 9, QFont.Weight.Bold))
            painter.setPen(QColor('#e7eef3'))
            visible = painter.fontMetrics().elidedText(
                self._text, Qt.TextElideMode.ElideRight, int(text_box.width()))
            painter.drawText(text_box, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignHCenter,
                             visible)

    def paintEvent(self, event):
        sx = self.width() / self._FACE_SIZE.width()
        sy = self.height() / self._FACE_SIZE.height()
        if self._face is None or self._face.devicePixelRatio() != self.devicePixelRatioF():
            dpr = self.devicePixelRatioF()
            self._face = QPixmap(round(self.width() * dpr), round(self.height() * dpr))
            self._face.setDevicePixelRatio(dpr)
            self._face.fill(Qt.GlobalColor.transparent)
            base = QPainter(self._face)
            base.scale(sx, sy)
            self._draw_face(base)
            base.end()
        painter = QPainter(self)
        painter.drawPixmap(0, 0, self._face)
        painter.scale(sx, sy)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor('#f2c799'), 1.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        painter.drawLine(self._PIVOT, self._point(self._level, 54))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor('#b8c6ce'))
        painter.drawEllipse(self._PIVOT, 3.1, 3.1)
        painter.end()


def _check_mark_url() -> str:
    """PNG de um ✓ branco (o QSS não desenha o check ao estilizar o indicador)."""
    path = Path(tempfile.gettempdir()) / 'djmix_check_mark.png'
    if not path.exists():
        px = QPixmap(36, 36)
        px.fill(Qt.GlobalColor.transparent)
        p = QPainter(px)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        pen = QPen(QColor('#ffffff'), 5)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        p.drawPolyline(QPolygonF([QPointF(8, 19), QPointF(15, 26), QPointF(28, 11)]))
        p.end()
        px.save(str(path), 'PNG')
    return path.as_posix()


def _form_qss() -> str:
    """Folha de estilo dos diálogos de configuração (segue o tema atual)."""
    check = _check_mark_url()
    return f"""
        QDialog{{background:{C['bg']};color:{C['text']};}}
        QLabel{{color:{C['text']};background:transparent;}}
        QLabel#dlgTitle{{color:{C['text']};font-size:17px;font-weight:bold;}}
        QLabel#dlgSubtitle{{color:{C['text_dim']};font-size:12px;}}
        QLabel#sectionTitle{{color:{C['accent_lt']};font-size:11px;font-weight:bold;
            letter-spacing:1.5px;}}
        QLabel#fieldLabel{{color:{C['text_dim']};font-size:12px;}}
        QLabel#hint{{color:{C['text_dim']};font-size:11px;}}
        QFrame#card{{background:{C['panel']};border:1px solid {C['border']};border-radius:10px;}}
        QComboBox, QLineEdit{{
            background:{C['panel2']};border:1px solid {C['border2']};border-radius:6px;
            color:{C['text']};padding:6px 10px;font-size:13px;min-height:20px;}}
        QComboBox:hover, QLineEdit:hover{{border-color:{C['accent_lt']};}}
        QLineEdit:focus{{border-color:{C['accent']};}}
        QComboBox::drop-down{{border:none;width:22px;}}
        QComboBox QAbstractItemView{{background:{C['panel2']};border:1px solid {C['border2']};
            color:{C['text']};selection-background-color:{C['sel']};outline:none;padding:4px;}}
        QPushButton{{background:{C['panel2']};color:{C['text']};border:1px solid {C['border2']};
            border-radius:6px;padding:7px 14px;font-size:13px;}}
        QPushButton:hover{{background:{C['hover']};border-color:{C['accent_lt']};}}
        QPushButton:disabled{{color:{C['text_dim']};border-color:{C['border']};
            background:{C['panel']};}}
        QPushButton#primary{{background:{C['accent']};color:#ffffff;border:none;
            font-weight:bold;padding:8px 22px;}}
        QPushButton#primary:hover{{background:{C['accent_lt']};}}
        QPushButton#ghost{{background:transparent;border:1px solid transparent;color:{C['text_dim']};}}
        QPushButton#ghost:hover{{background:{C['hover']};color:{C['text']};}}
        QPushButton#danger{{background:#c62828;border:1px solid #c62828;padding:7px 0;}}
        QPushButton#danger:hover{{background:#e53935;border-color:#e53935;}}
        QPushButton#danger:disabled{{background:{C['panel2']};border-color:{C['border2']};}}
        QPushButton#accentOutline{{background:transparent;color:{C['accent_lt']};
            border:1px solid {C['accent']};font-weight:bold;}}
        QPushButton#accentOutline:hover{{background:{C['hover']};}}
        QPushButton#accentOutline:disabled{{color:{C['text_dim']};border-color:{C['border2']};}}
        QCheckBox{{color:{C['text']};font-size:13px;spacing:8px;}}
        QCheckBox::indicator{{width:18px;height:18px;border-radius:4px;
            border:1px solid {C['border2']};background:{C['panel2']};}}
        QCheckBox::indicator:hover{{border-color:{C['accent_lt']};}}
        QCheckBox::indicator:checked{{background:{C['accent']};border-color:{C['accent']};
            image:url({check});}}
        QSlider::groove:horizontal{{height:6px;border-radius:3px;background:{C['border2']};}}
        QSlider::sub-page:horizontal{{height:6px;border-radius:3px;background:{C['accent']};}}
        QSlider::handle:horizontal{{width:16px;height:16px;margin:-6px 0;border-radius:8px;
            background:{C['text']};border:2px solid {C['accent']};}}
        QSlider::handle:horizontal:hover{{background:{C['accent_lt']};}}
    """


def _form_card(title: str) -> tuple[QFrame, QVBoxLayout]:
    """Cartão com título de seção para agrupar campos."""
    card = QFrame()
    card.setObjectName('card')
    lay = QVBoxLayout(card)
    lay.setContentsMargins(16, 14, 16, 16)
    lay.setSpacing(10)
    head = QLabel(title.upper())
    head.setObjectName('sectionTitle')
    lay.addWidget(head)
    return card, lay


def _form_field(label: str, widget, hint: str = '') -> QVBoxLayout:
    box = QVBoxLayout()
    box.setSpacing(4)
    lbl = QLabel(label)
    lbl.setObjectName('fieldLabel')
    box.addWidget(lbl)
    if isinstance(widget, QWidget):
        box.addWidget(widget)
    else:
        box.addLayout(widget)
    if hint:
        h = QLabel(hint)
        h.setObjectName('hint')
        h.setWordWrap(True)
        box.addWidget(h)
    return box


class VUBrandingDialog(QDialog):
    """Logo e texto de cada canal do VU analógico, com prévia ao vivo."""

    def __init__(self, branding: dict, parent=None):
        super().__init__(parent)
        self.setWindowTitle('Personalizar VU estéreo')
        self.setModal(True)
        self.setStyleSheet(_form_qss())
        self._logos = {}
        self._editors = {}
        self._previews = {}
        self._remove_btns = {}

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 20)
        root.setSpacing(16)

        title = QLabel('Logo e texto do VU')
        title.setObjectName('dlgTitle')
        root.addWidget(title)
        sub = QLabel('Personalize cada canal do VU analógico estéreo. '
                     'A prévia mostra como vai ficar no player.')
        sub.setObjectName('dlgSubtitle')
        sub.setWordWrap(True)
        root.addWidget(sub)

        channels = QHBoxLayout()
        channels.setSpacing(14)
        for key, channel_title in _VU_CHANNELS.items():
            data = branding.get(key, {})
            card, lay = _form_card(channel_title)

            preview = BrandedVUMeter(channel_title)
            preview.setFixedSize(246, 174)
            preview.set_level(0.12)
            preview.setToolTip('')
            preview.setContextMenuPolicy(Qt.ContextMenuPolicy.PreventContextMenu)
            preview_row = QHBoxLayout()
            preview_row.addStretch()
            preview_row.addWidget(preview)
            preview_row.addStretch()
            lay.addLayout(preview_row)
            self._previews[key] = preview

            logo_row = QHBoxLayout()
            logo_row.setSpacing(6)
            choose = QPushButton('  Escolher logo')
            choose.setObjectName('accentOutline')
            choose.setIcon(_flat_icon('image', 16, C['accent_lt']))
            choose.setCursor(Qt.CursorShape.PointingHandCursor)
            choose.clicked.connect(lambda _, channel=key: self._choose_logo(channel))
            remove = QPushButton()
            remove.setObjectName('danger')
            remove.setIcon(_flat_icon('trash', 16, '#ffffff'))
            remove.setToolTip('Remover logo')
            remove.setAccessibleName(f'Remover logo do {channel_title.lower()}')
            remove.setCursor(Qt.CursorShape.PointingHandCursor)
            remove.setFixedWidth(38)
            remove.clicked.connect(lambda _, channel=key: self._set_logo(channel, ''))
            self._remove_btns[key] = remove
            logo_row.addWidget(choose, 1)
            logo_row.addWidget(remove)
            lay.addLayout(_form_field('Logo', logo_row, 'PNG, JPG, WEBP ou BMP'))

            editor = QLineEdit(data.get('text', ''))
            editor.setMaxLength(80)
            editor.setClearButtonEnabled(True)
            editor.setAccessibleName(f'Texto do {channel_title.lower()}')
            editor.setPlaceholderText('Ex.: nome da rádio ou do DJ')
            editor.textChanged.connect(lambda _, channel=key: self._refresh_preview(channel))
            self._editors[key] = editor
            lay.addLayout(_form_field('Texto', editor))

            self._set_logo(key, data.get('logo', ''))
            channels.addWidget(card, 1)
        root.addLayout(channels)

        buttons = QHBoxLayout()
        buttons.addStretch()
        cancel = QPushButton('Cancelar')
        cancel.clicked.connect(self.reject)
        save = QPushButton('Salvar')
        save.setObjectName('primary')
        save.setDefault(True)
        save.clicked.connect(self.accept)
        buttons.addWidget(cancel)
        buttons.addSpacing(6)
        buttons.addWidget(save)
        root.addLayout(buttons)
        root.setSizeConstraint(QVBoxLayout.SizeConstraint.SetFixedSize)

    def _refresh_preview(self, channel: str):
        editor = self._editors.get(channel)
        self._previews[channel].set_branding(
            text=editor.text().strip() if editor is not None else '',
            logo=self._logos.get(channel, ''))
        self._previews[channel].setToolTip('')

    def _set_logo(self, channel: str, encoded: str):
        self._logos[channel] = encoded
        self._remove_btns[channel].setEnabled(bool(encoded))
        self._refresh_preview(channel)

    def _choose_logo(self, channel: str):
        path, _ = QFileDialog.getOpenFileName(
            self, 'Escolher logo do VU', '', 'Imagens (*.png *.jpg *.jpeg *.webp *.bmp)')
        if not path:
            return
        reader = QImageReader(path)
        reader.setAutoTransform(True)
        size = reader.size()
        if size.width() > _VU_LOGO_SIZE.width() or size.height() > _VU_LOGO_SIZE.height():
            reader.setScaledSize(size.scaled(_VU_LOGO_SIZE, Qt.AspectRatioMode.KeepAspectRatio))
        image = reader.read()
        if image.isNull():
            QMessageBox.warning(self, 'Logo do VU', 'Não foi possível abrir essa imagem.')
            return
        if image.width() > _VU_LOGO_SIZE.width() or image.height() > _VU_LOGO_SIZE.height():
            image = image.scaled(_VU_LOGO_SIZE, Qt.AspectRatioMode.KeepAspectRatio,
                                 Qt.TransformationMode.SmoothTransformation)
        buffer = QBuffer()
        buffer.open(QIODevice.OpenModeFlag.WriteOnly)
        if image.save(buffer, 'PNG'):
            self._set_logo(channel, base64.b64encode(bytes(buffer.data())).decode('ascii'))

    def branding(self) -> dict:
        return {channel: {'text': editor.text().strip(), 'logo': self._logos[channel]}
                for channel, editor in self._editors.items()}


class VUResizeHandle(QWidget):
    sig_started = pyqtSignal()
    sig_resized = pyqtSignal(int)
    sig_finished = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._origin = None
        self.setFixedWidth(8)
        self.setCursor(Qt.CursorShape.SizeHorCursor)
        self.setAccessibleName('Borda de redimensionamento do VU')
        self.setToolTip('Arraste a borda para ajustar a largura do VU')

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._origin = event.globalPosition().x()
            self.sig_started.emit()
            event.accept()
        else:
            super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._origin is not None:
            self.sig_resized.emit(round(self._origin - event.globalPosition().x()))
            event.accept()
        else:
            super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self._origin is not None:
            self._origin = None
            self.sig_finished.emit()
            event.accept()
        else:
            super().mouseReleaseEvent(event)

    def paintEvent(self, event):
        painter = QPainter(self)
        center = self.width() // 2
        painter.fillRect(center, 7, 1, self.height() - 14, QColor(C['border2']))
        color = QColor(C['accent_lt'] if self.underMouse() else C['text_dim'])
        for offset in (-7, 0, 7):
            painter.fillRect(center - 1, self.height() // 2 + offset, 3, 3, color)
        painter.end()


_CLOCK_STYLES = {
    'seconds': 'Digital com segundos',
    'large': 'Digital grande',
    '12h': 'Digital 12 h (AM/PM)',
    'analog': 'Analógico',
}


class LocalClock(QLabel):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAccessibleName('Hora local')
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._now = QTime.currentTime()
        self.set_clock_style('seconds')

    def set_clock_style(self, style: str):
        self.clock_style = style if style in _CLOCK_STYLES else 'seconds'
        self.setFixedSize(42 if self.clock_style == 'analog' else 108, 34)
        size = 21 if self.clock_style == 'large' else 17
        self.setStyleSheet(
            f"background:{C['panel2']};color:{C['text']};"
            f"border:1px solid {C['border2']};border-radius:5px;"
            f"font-family:Consolas,monospace;font-size:{size}px;font-weight:bold;")
        self.set_time(QTime.currentTime())

    def set_time(self, now: QTime):
        self._now = now
        full = now.toString('HH:mm:ss')
        self.setToolTip(full)
        formats = {'seconds': 'HH:mm:ss', 'large': 'HH:mm', '12h': 'hh:mm AP'}
        self.setText(now.toString(formats.get(self.clock_style, 'HH:mm:ss')))
        if self.clock_style == 'analog':
            self.update()

    def paintEvent(self, event):
        if self.clock_style != 'analog':
            super().paintEvent(event)
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        center = QPointF(self.width() / 2, self.height() / 2)
        painter.setPen(QPen(QColor(C['border2']), 1))
        painter.setBrush(QColor(C['panel2']))
        painter.drawEllipse(center, 15, 15)
        for hour in range(12):
            angle = hour * math.tau / 12
            unit = QPointF(math.sin(angle), -math.cos(angle))
            painter.setPen(QPen(QColor(C['text_dim']), 1))
            painter.drawLine(center + unit * 12, center + unit * (9 if hour % 3 == 0 else 10.5))
        now = self._now
        hands = (
            ((now.hour() % 12 + now.minute() / 60) / 12, 7, 1.8, C['text']),
            ((now.minute() + now.second() / 60) / 60, 10, 1.4, C['text']),
            (now.second() / 60, 12, 0.9, C['accent_lt']),
        )
        for turn, length, stroke, color in hands:
            angle = turn * math.tau
            painter.setPen(QPen(QColor(color), stroke, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            painter.drawLine(center, center + QPointF(math.sin(angle), -math.cos(angle)) * length)
        painter.end()


# ── Delegate: garante cor verde na música tocando em qualquer estado ──────────
from PyQt6.QtWidgets import QStyledItemDelegate, QStyle, QStyleOptionViewItem
from PyQt6.QtGui import QColor


def _playlist_track_columns(path: str, name: str) -> tuple[str, str]:
    """Conserva a divisão escrita no nome de exibição, inclusive após renomear."""
    name = name.strip()
    for separator in (' — ', ' – ', ' - '):
        left, found, right = name.partition(separator)
        if found and left.strip() and right.strip():
            return left.strip(), right.strip()
    return _ARTIST_CACHE.get(path, ''), name


class SongDelegate(QStyledItemDelegate):
    PLAYING_ROLE  = Qt.ItemDataRole.UserRole + 2
    MISSING_ROLE  = Qt.ItemDataRole.UserRole + 4
    _CUE_BADGE_FONT = QFont('Roboto', 9, QFont.Weight.Bold)
    split_x: int | None = None

    def _draw_name(self, painter, rect, index):
        name = index.data(Qt.ItemDataRole.DisplayRole) or ''
        flags = Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft
        if self.split_x is None:
            painter.drawText(rect, flags, name)
            return
        path = index.data(Qt.ItemDataRole.UserRole) or ''
        artist, title = _playlist_track_columns(path, name)
        middle = max(rect.left(), min(rect.right() + 1, self.split_x))
        cols = ((QRectF(rect.left(), rect.top(), max(0, middle - rect.left() - 5), rect.height()), artist),
                (QRectF(middle + 5, rect.top(), max(0, rect.right() - middle - 4), rect.height()), title))
        metrics = painter.fontMetrics()
        for col, text in cols:
            if col.width() > 0:
                painter.drawText(col, flags, metrics.elidedText(
                    text, Qt.TextElideMode.ElideRight, int(col.width())))

    def paint(self, painter, option, index):
        playing = index.data(self.PLAYING_ROLE)
        path = index.data(Qt.ItemDataRole.UserRole)  # PATH_ROLE
        missing   = index.data(self.MISSING_ROLE)
        cue_count = sum(1 for v in CUE_POINTS.get(path, []) if v is not None) if path else 0
        has_cues  = bool(cue_count)
        played    = bool(path and path in PLAYED_PATHS)

        if playing:
            painter.save()
            mouseover = bool(option.state & QStyle.StateFlag.State_MouseOver)
            bg = PLAYLIST_COLORS['item_hover'] if mouseover else PLAYLIST_COLORS['playing_bg']
            painter.fillRect(option.rect, QColor(bg))
            fg_color = QColor(PLAYLIST_COLORS['playing_text'])
            # triângulo ▶ à esquerda
            tri_h = 10
            tri_w = 8
            cy = option.rect.center().y()
            x0 = option.rect.left() + 5
            from PyQt6.QtGui import QPolygon
            tri = QPolygon([
                QPoint(x0,           cy - tri_h // 2),
                QPoint(x0,           cy + tri_h // 2),
                QPoint(x0 + tri_w,   cy),
            ])
            painter.setRenderHint(painter.RenderHint.Antialiasing)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(fg_color)
            painter.drawPolygon(tri)
            # texto deslocado para dar espaço ao triângulo
            painter.setPen(fg_color)
            font = QFont(option.font)   # cópia explícita — option é reutilizado pelo Qt entre items
            font.setBold(True)
            painter.setFont(font)
            right_pad = 50 if has_cues else 4
            self._draw_name(painter, option.rect.adjusted(5 + tri_w + 1, 0, -right_pad, 0), index)
            painter.restore()
        elif missing:
            painter.save()
            selected  = bool(option.state & QStyle.StateFlag.State_Selected)
            mouseover = bool(option.state & QStyle.StateFlag.State_MouseOver)
            if THEME_IS_LIGHT:
                bg_sel, bg_hov, bg_norm, fg = '#f5e3e3', '#f8ecec', '#faf2f2', '#9a8a8a'
            else:
                bg_sel, bg_hov, bg_norm, fg = '#2a1a1a', '#221818', '#1a1218', '#555566'
            if selected:
                bg = QColor(bg_sel)
            elif mouseover:
                bg = QColor(bg_hov)
            else:
                bg = QColor(bg_norm)
            painter.fillRect(option.rect, bg)
            painter.setPen(QColor(fg))
            right_pad = 50 if has_cues else 4
            self._draw_name(painter, option.rect.adjusted(8, 0, -right_pad, 0), index)
            painter.restore()
        elif played:
            painter.save()
            selected  = bool(option.state & QStyle.StateFlag.State_Selected)
            mouseover = bool(option.state & QStyle.StateFlag.State_MouseOver)
            pb = PLAYLIST_COLORS['played_bg']
            if selected:
                bg = QColor(PLAYLIST_COLORS['item_sel'])
            elif mouseover:
                bg = QColor(PLAYLIST_COLORS['item_hover'])
            else:
                bg = QColor(pb)
            painter.fillRect(option.rect, bg)
            pt = PLAYLIST_COLORS['played_text']
            painter.setPen(QColor(PLAYLIST_COLORS['item_text']) if (selected or mouseover) else QColor(pt))
            right_pad = 50 if has_cues else 4
            self._draw_name(painter, option.rect.adjusted(8, 0, -right_pad, 0), index)
            painter.restore()
        elif self.split_x is not None:
            item = QStyleOptionViewItem(option)
            self.initStyleOption(item, index)
            item.text = ''
            style = item.widget.style() if item.widget is not None else QApplication.style()
            style.drawControl(QStyle.ControlElement.CE_ItemViewItem, item, painter, item.widget)
            painter.save()
            painter.setFont(item.font)
            painter.setPen(QColor(PLAYLIST_COLORS['item_text']))
            self._draw_name(painter, option.rect.adjusted(8, 0, -50 if has_cues else -4, 0), index)
            painter.restore()
        else:
            if has_cues:
                painter.save()
                super().paint(painter, option, index)
                painter.restore()
            else:
                super().paint(painter, option, index)

        # Draw CUE badge on right side for any item with CUE points
        if has_cues:
            painter.save()
            badge_text = f"◉ {cue_count}"
            painter.setFont(self._CUE_BADGE_FONT)
            painter.setPen(QColor('#00ccff'))
            painter.drawText(
                option.rect.adjusted(0, 0, -6, 0),
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight,
                badge_text
            )
            painter.restore()


# ── Playlist Model (virtual — Qt only creates delegates for visible rows) ──────
class PlaylistModel(QAbstractListModel):
    PATH_ROLE    = Qt.ItemDataRole.UserRole
    NAME_ROLE    = Qt.ItemDataRole.UserRole + 1
    PLAYING_ROLE = Qt.ItemDataRole.UserRole + 2
    PLAYED_ROLE  = Qt.ItemDataRole.UserRole + 3
    MISSING_ROLE = Qt.ItemDataRole.UserRole + 4

    def __init__(self, parent=None):
        super().__init__(parent)
        self._paths:    list[str]       = []
        self._path_set: set[str]        = set()
        self._names:    dict[str, str]  = {}
        self._missing:  dict[str, bool] = {}
        self._playing:  str | None      = None
        self._overlay_playing: str | None = None
        self._panel_id: int             = 0   # preenchido pelo PlaylistPanel

    # ── QAbstractListModel interface ──────────────────────────────────────
    def rowCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self._paths)

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or index.row() >= len(self._paths):
            return None
        path = self._paths[index.row()]
        if role == Qt.ItemDataRole.DisplayRole:
            return f"  {self._names.get(path) or Path(path).stem.upper()}"
        if role == self.PATH_ROLE:    return path
        if role == self.NAME_ROLE:    return self._names.get(path) or Path(path).stem.upper()
        if role == self.PLAYING_ROLE: return path in (self._playing, self._overlay_playing)
        if role == self.PLAYED_ROLE:  return path in PLAYED_PATHS
        if role == self.MISSING_ROLE: return self._missing.get(path, False)
        return None

    def flags(self, index: QModelIndex) -> Qt.ItemFlag:
        if not index.isValid():
            return Qt.ItemFlag.NoItemFlags
        return (Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
                | Qt.ItemFlag.ItemIsDragEnabled)

    _DRAG_MIME = 'application/x-djmix-track'

    def mimeTypes(self) -> list[str]:
        return [self._DRAG_MIME]

    def mimeData(self, indexes) -> QMimeData:
        mime = QMimeData()
        items = []
        rows: list[int] = []
        seen_rows: set[int] = set()
        for idx in sorted(indexes, key=lambda i: i.row()):
            if idx.isValid() and idx.row() not in seen_rows:
                seen_rows.add(idx.row())
                path = self.path_at(idx.row())
                if path:
                    items.append({'path': path, 'name': self._names.get(path, '')})
                    rows.append(idx.row())
        if items:
            import json as _json
            payload = _json.dumps(
                {'items': items, 'rows': rows, 'panel_id': self._panel_id}).encode()
            mime.setData(self._DRAG_MIME, payload)
        return mime

    # ── data manipulation ─────────────────────────────────────────────────
    def load_paths(self, paths: list[str], names: dict[str, str],
                   missing: dict[str, bool] | None = None) -> None:
        self.beginResetModel()
        self._paths    = list(paths)
        self._path_set = set(paths)
        self._names    = names          # referência compartilhada — não copia 50k entradas
        self._missing  = dict(missing) if missing else {}
        self.endResetModel()

    def add_path(self, path: str, name: str = '') -> bool:
        if path in self._path_set:
            return False
        row = len(self._paths)
        self.beginInsertRows(QModelIndex(), row, row)
        self._paths.append(path)
        self._path_set.add(path)
        if name:
            self._names[path] = name
        self.endInsertRows()
        return True

    def remove_row(self, row: int) -> str | None:
        if row < 0 or row >= len(self._paths):
            return None
        path = self._paths[row]
        self.beginRemoveRows(QModelIndex(), row, row)
        self._paths.pop(row)
        self._path_set.discard(path)
        self.endRemoveRows()
        return path

    def remove_path(self, path: str) -> bool:
        if path not in self._path_set:
            return False
        row = self._paths.index(path)
        self.remove_row(row)
        return True

    def insert_path_at(self, path: str, name: str, row: int) -> bool:
        if path in self._path_set:
            return False
        row = max(0, min(row, len(self._paths)))
        self.beginInsertRows(QModelIndex(), row, row)
        self._paths.insert(row, path)
        self._path_set.add(path)
        if name:
            self._names[path] = name
        self.endInsertRows()
        return True

    def move_rows(self, rows: list[int], insert_before: int) -> None:
        """Move múltiplas linhas para antes de insert_before."""
        rows = sorted(set(rows))
        n = len(self._paths)
        rows = [r for r in rows if 0 <= r < n]
        if not rows:
            return
        paths_to_move = [self._paths[r] for r in rows]
        # quantas linhas movidas estão antes do ponto de inserção
        rows_before = sum(1 for r in rows if r < insert_before)
        actual_insert = max(0, insert_before - rows_before)
        self.beginResetModel()
        for r in reversed(rows):
            self._paths.pop(r)
        for i, path in enumerate(paths_to_move):
            self._paths.insert(actual_insert + i, path)
        self.endResetModel()

    def move_row(self, from_row: int, to_row: int) -> None:
        if from_row == to_row or from_row < 0 or to_row < 0:
            return
        n = len(self._paths)
        if from_row >= n or to_row >= n:
            return
        dest = to_row + 1 if to_row > from_row else to_row
        if not self.beginMoveRows(QModelIndex(), from_row, from_row, QModelIndex(), dest):
            return
        path = self._paths.pop(from_row)
        insert_at = to_row if to_row < from_row else to_row
        self._paths.insert(insert_at, path)
        self.endMoveRows()

    def sort_by_name(self, reverse: bool = False) -> None:
        pairs = [(self._names.get(p) or Path(p).stem.upper(), p) for p in self._paths]
        pairs.sort(key=lambda x: x[0].lower(), reverse=reverse)
        self.beginResetModel()
        self._paths = [p for _, p in pairs]
        self.endResetModel()

    def set_playing(self, path: str | None) -> None:
        old = self._playing
        self._playing = path
        for i, p in enumerate(self._paths):
            if p == old or p == path:
                idx = self.index(i)
                self.dataChanged.emit(idx, idx, [self.PLAYING_ROLE])

    def set_overlay_playing(self, path: str | None):
        old = self._overlay_playing
        self._overlay_playing = path
        for row, candidate in enumerate(self._paths):
            if candidate in (old, path):
                index = self.index(row)
                self.dataChanged.emit(index, index, [self.PLAYING_ROLE])

    def update_missing(self, missing: dict[str, bool]) -> None:
        self._missing.update(missing)
        if self._paths:
            self.dataChanged.emit(self.index(0), self.index(len(self._paths) - 1),
                                  [self.MISSING_ROLE])

    def clear(self) -> None:
        self.beginResetModel()
        self._paths.clear()
        self._path_set.clear()
        self.endResetModel()

    def paths(self) -> list[str]:
        return list(self._paths)

    def path_at(self, row: int) -> str | None:
        if 0 <= row < len(self._paths):
            return self._paths[row]
        return None

    def name_at(self, row: int) -> str | None:
        p = self.path_at(row)
        return self._names.get(p) if p else None

    def rename_path(self, path: str, name: str) -> None:
        self._names[path] = name
        if path in self._paths:
            row = self._paths.index(path)
            idx = self.index(row)
            self.dataChanged.emit(idx, idx, [Qt.ItemDataRole.DisplayRole])

    def contains(self, path: str) -> bool:
        return path in self._path_set


# ── Bulk importer (background thread) ────────────────────────────────────────
class BulkImporter(QThread):
    """Lê display_name + mtime de cada arquivo em background e emite batches para a UI."""
    sig_batch    = pyqtSignal(list)   # [(path, name), ...]
    sig_progress = pyqtSignal(int, int)  # (done, total)

    def __init__(self, paths: list[str], parent=None):
        super().__init__(parent)
        self._paths     = paths
        self._cancelled = False

    def cancel(self) -> None:
        self._cancelled = True

    def run(self) -> None:
        _backends_ready.wait(timeout=30)
        total = len(self._paths)
        batch: list[tuple[str, str]] = []
        for i, path in enumerate(self._paths):
            if self._cancelled:
                break
            name = display_name(path)
            mt   = _file_mtime(path)
            try:
                DB.ensure_track(path, name, mt)
                name = DB.get_track_name(path) or name
            except Exception:
                pass
            batch.append((path, name))
            if len(batch) >= 50:
                self.sig_batch.emit(batch)
                batch = []
            if (i + 1) % 10 == 0 or i == total - 1:
                self.sig_progress.emit(i + 1, total)
        if batch:
            self.sig_batch.emit(batch)


# ── Diálogo de progresso de importação ───────────────────────────────────────
class _ImportProgressDialog(QDialog):
    def __init__(self, total: int, parent=None):
        super().__init__(parent)
        self.setWindowTitle('Adicionando músicas')
        self.setModal(True)
        self.setFixedSize(400, 130)
        self.setWindowFlag(Qt.WindowType.WindowCloseButtonHint, False)
        self.setStyleSheet(f"""
            QDialog{{background:{C['bg']};color:{C['text']};}}
            QLabel{{color:{C['text']};font-size:13px;font-weight:bold;}}
            QProgressBar{{background:{C['panel']};border:1px solid {C['border2']};
                border-radius:5px;height:18px;text-align:center;color:{C['text']};
                font-size:11px;}}
            QProgressBar::chunk{{background:{C['accent']};border-radius:4px;}}
            QPushButton{{background:{C['panel2']};color:{C['text_dim']};
                border:1px solid {C['border2']};border-radius:5px;
                font-size:12px;padding:4px 20px;}}
            QPushButton:hover{{background:{C['hover']};color:{C['text']};}}
        """)
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 16)
        root.setSpacing(10)
        self._lbl = QLabel(f'Preparando {total} músicas...')
        self._bar = QProgressBar()
        self._bar.setRange(0, total)
        self._bar.setValue(0)
        btn = QPushButton('Cancelar')
        btn.setFixedHeight(30)
        btn.clicked.connect(self.reject)
        root.addWidget(self._lbl)
        root.addWidget(self._bar)
        root.addWidget(btn, alignment=Qt.AlignmentFlag.AlignRight)

    def set_progress(self, done: int, total: int) -> None:
        self._bar.setValue(done)
        self._lbl.setText(f'Carregando {done} de {total} músicas...')


# ── JSON importer (background thread) ────────────────────────────────────────
class JsonImporter(QThread):
    sig_progress = pyqtSignal(int, int)  # (done, total)
    sig_done     = pyqtSignal()
    sig_error    = pyqtSignal(str)

    def __init__(self, data: dict, parent=None):
        super().__init__(parent)
        self._data      = data
        self._cancelled = False

    def cancel(self) -> None:
        self._cancelled = True

    @staticmethod
    def collect_paths(data: dict) -> list[str]:
        playlists = data if isinstance(data, list) else data.get('playlists', [])
        paths: list[str] = []
        for page in playlists:
            for panel in (page if isinstance(page, list) else []):
                songs = panel.get('songs', []) if isinstance(panel, dict) else panel
                paths.extend(songs)
        for p in ([] if isinstance(data, list) else data.get('sfx_slots', [])):
            if p:
                paths.append(p)
        for p in ([] if isinstance(data, list) else data.get('play_deck_slots', [])):
            if p:
                paths.append(p)
        return list(dict.fromkeys(paths))

    def run(self) -> None:
        # Só insere as faixas no banco — o save de playlists fica na thread principal
        # para evitar acesso concorrente ao DB._conn por _validator / _meta_loader.
        _backends_ready.wait(timeout=30)
        all_paths = self.collect_paths(self._data)
        total     = len(all_paths)
        try:
            with DB._conn:
                for i, path in enumerate(all_paths):
                    if self._cancelled:
                        return
                    DB.ensure_track(path, display_name(path), _file_mtime(path))
                    if (i + 1) % 10 == 0 or i == total - 1:
                        self.sig_progress.emit(i + 1, total)
            self.sig_done.emit()
        except Exception as exc:
            import traceback as _tb
            _tb.print_exc()
            self.sig_error.emit(str(exc))


# ── Diálogo de progresso de importação JSON ───────────────────────────────────
class _JsonImportProgressDialog(QDialog):
    def __init__(self, total: int, parent=None):
        super().__init__(parent)
        self.setWindowTitle('Importando configurações')
        self.setModal(True)
        self.setFixedSize(400, 130)
        self.setWindowFlag(Qt.WindowType.WindowCloseButtonHint, False)
        self.setStyleSheet(f"""
            QDialog{{background:{C['bg']};color:{C['text']};}}
            QLabel{{color:{C['text']};font-size:13px;font-weight:bold;}}
            QProgressBar{{background:{C['panel']};border:1px solid {C['border2']};
                border-radius:5px;height:18px;text-align:center;color:{C['text']};
                font-size:11px;}}
            QProgressBar::chunk{{background:{C['accent']};border-radius:4px;}}
            QPushButton{{background:{C['panel2']};color:{C['text_dim']};
                border:1px solid {C['border2']};border-radius:5px;
                font-size:12px;padding:4px 20px;}}
            QPushButton:hover{{background:{C['hover']};color:{C['text']};}}
        """)
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 16)
        root.setSpacing(10)
        self._lbl = QLabel(f'Preparando {total} faixas...')
        self._bar = QProgressBar()
        self._bar.setRange(0, max(total, 1))
        self._bar.setValue(0)
        btn = QPushButton('Cancelar')
        btn.setFixedHeight(30)
        btn.clicked.connect(self.reject)
        root.addWidget(self._lbl)
        root.addWidget(self._bar)
        root.addWidget(btn, alignment=Qt.AlignmentFlag.AlignRight)

    def set_progress(self, done: int, total: int) -> None:
        self._bar.setValue(done)
        self._lbl.setText(f'Importando {done} de {total} faixas...')


class PlaylistPanel(QWidget):
    sig_play             = pyqtSignal(str, object, bool)  # caminho, playlist, alternar reprodução
    sig_play_pre         = pyqtSignal(str)
    sig_stop             = pyqtSignal()
    sig_cue              = pyqtSignal(str)
    sig_focus            = pyqtSignal(str)
    sig_activated        = pyqtSignal(object)   # emite self quando o painel é clicado
    sig_track_name       = pyqtSignal(str, str, object)
    sig_automix_changed  = pyqtSignal(bool)

    def __init__(self, name: str, color: str, parent=None):
        super().__init__(parent)
        self._name         = name
        self._default_name = name
        self._color        = color
        self._repeat            = 0   # 0=off  1=repeat one  2=repeat all
        self._sequential        = True
        self._overlay           = False
        self._automix           = False
        self._automix_fade_secs = 5
        self._columns_enabled = False
        self._column_fraction: float | None = None
        self._default_column_fraction = 0.5
        self._dragging_columns = False
        self._style_state  = None
        self._hdr_inactive = f"background:{PLAYLIST_COLORS['header']};border-radius:3px 3px 0 0;"
        self.setAcceptDrops(True)
        _PANEL_REGISTRY[id(self)] = self
        self._build()
        self._model._panel_id = id(self)
        self._norm_cache: list[tuple[str, str, str]] = []
        self._norm_cache_dirty = True
        self._model.modelReset.connect(self._mark_norm_cache_dirty)
        self._model.rowsInserted.connect(self._mark_norm_cache_dirty)
        self._model.rowsRemoved.connect(self._mark_norm_cache_dirty)
        self._model.rowsMoved.connect(self._mark_norm_cache_dirty)
        self._model.layoutChanged.connect(self._mark_norm_cache_dirty)
        self._model.dataChanged.connect(self._on_filter_data_changed)

    def _build(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        # ── header bar ───────────────────────────────────────────────────
        hdr = QWidget()
        self._hdr = hdr
        hdr.setFixedHeight(30)
        hdr.setStyleSheet(self._hdr_inactive)
        hl = QHBoxLayout(hdr)
        hl.setContentsMargins(8, 0, 4, 0)
        hl.setSpacing(3)

        self._lbl = QLabel(self._name.upper())
        self._lbl.setStyleSheet(f"color:{PLAYLIST_COLORS['header_text']}; font-weight:bold; font-size:15px; font-family:'Roboto','DejaVu Sans','Arial',sans-serif; letter-spacing:1px;")
        self._lbl.mouseDoubleClickEvent = lambda _: self._rename()
        self._lbl.setCursor(Qt.CursorShape.IBeamCursor)
        self._lbl.setToolTip('Duplo clique para renomear')
        hl.addWidget(self._lbl)
        hl.addStretch()

        self._btn_automix = QPushButton('AUTO MIX')
        self._btn_automix.setFixedSize(58, 20)
        self._btn_automix.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._btn_automix.setToolTip('Auto Mix: crossfade automático de 5s entre músicas\nClique direito para alterar a duração')
        self._btn_automix.clicked.connect(self._toggle_automix)
        self._btn_automix.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._btn_automix.customContextMenuRequested.connect(self._automix_ctx_menu)
        self._btn_automix.setVisible(False)
        self._apply_automix_style()
        hl.addWidget(self._btn_automix)

        self._btn_repeat = QPushButton('↻')
        self._btn_repeat.setFixedSize(26, 20)
        self._btn_repeat.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._btn_repeat.setToolTip('Repetir: OFF')
        self._btn_repeat.clicked.connect(self._cycle_repeat)
        self._apply_repeat_style()
        hl.addWidget(self._btn_repeat)

        self._btn_menu = QPushButton('⋮')
        self._btn_menu.setToolTip('Mais opções')
        self._btn_menu.setFixedSize(20, 20)
        self._btn_menu.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._apply_hdr_btn_style(self._btn_menu)
        self._btn_menu.clicked.connect(self._show_hdr_menu)
        hl.addWidget(self._btn_menu)

        layout.addWidget(hdr)

        # ── sub-header: count + filter ────────────────────────────────────
        subhdr = QWidget()
        self._subhdr = subhdr
        subhdr.setFixedHeight(30)
        subhdr.setStyleSheet(f"background:{self._darker(PLAYLIST_COLORS['header'])};")
        shl = QHBoxLayout(subhdr)
        shl.setContentsMargins(6, 0, 4, 0)
        shl.setSpacing(4)

        self._count = QLabel("0 músicas")
        self._count.setStyleSheet(
            "color:rgba(255,255,255,.7);font-size:11px;")
        shl.addWidget(self._count)
        shl.addStretch()

        self._filter_edit = QLineEdit()
        self._filter_edit.setPlaceholderText('FILTRAR...')
        self._filter_edit.setFixedSize(260, 20)
        self._filter_edit.setStyleSheet("""
            QLineEdit{
                background:rgba(0,0,0,.3);
                border:none;
                border-radius:3px;
                color:rgba(255,255,255,.8);
                font-size:10px;
                padding:0 4px 0 2px;
            }
            QLineEdit:focus{
                background:rgba(0,0,0,.55);
            }
        """)
        from PyQt6.QtGui import QPen, QPixmap, QIcon
        _px = QPixmap(14, 14)
        _px.fill(Qt.GlobalColor.transparent)
        _pi = QPainter(_px)
        _pi.setRenderHint(QPainter.RenderHint.Antialiasing)
        _pi.setPen(QPen(QColor('white'), 1.5))
        _pi.setBrush(Qt.BrushStyle.NoBrush)
        _pi.drawEllipse(1, 1, 8, 8)
        _pi.drawLine(8, 8, 13, 13)
        _pi.end()
        self._filter_edit.addAction(
            QIcon(_px), QLineEdit.ActionPosition.LeadingPosition)
        self._filter_timer = QTimer()
        self._filter_timer.setSingleShot(True)
        self._filter_timer.setInterval(150)
        self._filter_timer.timeout.connect(self._do_filter)
        self._filter_edit.textChanged.connect(lambda _: self._filter_timer.start())
        shl.addWidget(self._filter_edit)

        self._btn_clear = QPushButton('✕')
        self._btn_clear.setFixedSize(18, 18)
        self._btn_clear.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._btn_clear.setStyleSheet("""
            QPushButton{
                background:rgba(255,255,255,.18);
                color:rgba(255,255,255,.8);
                border:none;
                border-radius:3px;
                font-size:9px;
                font-weight:bold;
            }
            QPushButton:hover{
                background:rgba(255,255,255,.32);
                color:white;
            }
        """)
        self._btn_clear.clicked.connect(self._filter_edit.clear)
        shl.addWidget(self._btn_clear)

        _arrow_style = """
            QPushButton{background:rgba(255,255,255,.10);color:rgba(255,255,255,.7);
                        border:none;border-radius:3px;font-size:10px;font-weight:bold;}
            QPushButton:hover{background:rgba(255,255,255,.24);color:white;}
            QPushButton:disabled{color:rgba(255,255,255,.25);}
        """
        shl.addSpacing(4)
        for arrow, tip, fn in [
            ('▲', 'Mover para cima',  lambda: self._move_song(-1)),
            ('▼', 'Mover para baixo', lambda: self._move_song(+1)),
        ]:
            b = QPushButton(arrow)
            b.setFixedSize(18, 18)
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            b.setToolTip(tip)
            b.setStyleSheet(_arrow_style)
            b.clicked.connect(fn)
            shl.addWidget(b)

        layout.addWidget(subhdr)

        self._column_header = QWidget()
        self._column_header.setFixedHeight(21)
        self._column_header.setMouseTracking(True)
        self._column_header.setStyleSheet(f"background:{PLAYLIST_COLORS['header']};")
        for key, name in (('_artist_header', 'Artista'), ('_title_header', 'Título')):
            label = QLabel(name, self._column_header)
            label.setStyleSheet(f"color:{PLAYLIST_COLORS['header_text']};"
                                "font-size:11px;font-weight:bold;padding-left:6px;")
            label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            setattr(self, key, label)
        self._artist_header.setStyleSheet(self._artist_header.styleSheet() +
                                         f"border-right:1px solid {C['border2']};")
        self._column_header.setToolTip('Arraste a divisória para ajustar as colunas')
        layout.addWidget(self._column_header)
        self._column_header.hide()

        # ── song list ─────────────────────────────────────────────────────
        self._model = PlaylistModel()
        self._list  = QListView()
        self._list.setModel(self._model)
        self._song_delegate = SongDelegate(self._list)
        self._list.setItemDelegate(self._song_delegate)
        self._list.setSelectionMode(QListView.SelectionMode.ExtendedSelection)
        self._list.setDragEnabled(True)
        self._list.setDragDropMode(QListView.DragDropMode.DragOnly)
        self._list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._list.setUniformItemSizes(True)
        self._list.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        _pl_weight = QFont.Weight.Light if CURRENT_THEME == 'bpm' else QFont.Weight.Bold
        self._list.setFont(QFont('Roboto', 15, _pl_weight))
        self.set_active(False)  # sets _style_state = 'inactive' so first refresh is free
        self._list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._list.customContextMenuRequested.connect(self._ctx)
        self._list.clicked.connect(lambda _: self.sig_activated.emit(self))
        self._list.viewport().installEventFilter(self)
        self._list.doubleClicked.connect(self._on_double_click)
        self._list.selectionModel().currentChanged.connect(
            lambda cur, _: self.sig_focus.emit(self._model.path_at(cur.row()) or '') if cur.isValid() else None)
        # clicked() dispara mesmo clicando na música que já era a "atual" do
        # modelo (voltar pra uma playlist e clicar na mesma música de antes) —
        # currentChanged sozinho não refaz o CUE nesse caso, pois o índice
        # não mudou de verdade.
        self._list.clicked.connect(
            lambda idx: self.sig_focus.emit(self._model.path_at(idx.row()) or '') if idx.isValid() else None)
        self._list.keyPressEvent = self._list_key_press
        layout.addWidget(self._list)

        self._column_line = QFrame(self._list.viewport())
        self._column_line.setStyleSheet(f"background:{C['border2']};")
        self._column_line.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._column_line.hide()
        self._column_header.installEventFilter(self)
        self._list.verticalScrollBar().valueChanged.connect(
            lambda _: self._sync_track_columns() if self._columns_enabled else None)

        # ── drop indicator (linha azul entre itens) ───────────────────────
        from PyQt6.QtWidgets import QFrame as _QFrame
        self._drop_line = _QFrame(self._list.viewport())
        self._drop_line.setFixedHeight(2)
        self._drop_line.setStyleSheet("background:#4488ff;border:none;")
        self._drop_line.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._drop_line.hide()

        # ── auto-scroll durante drag ──────────────────────────────────────
        self._scroll_timer = QTimer(self)
        self._scroll_timer.setInterval(40)
        self._scroll_dir   = 0
        self._scroll_speed = 0
        self._scroll_timer.timeout.connect(self._do_drag_scroll)

    def set_automix_visible(self, visible: bool) -> None:
        self._btn_automix.setVisible(visible)

    def _toggle_automix(self):
        self._automix = not self._automix
        self._apply_automix_style()
        self.sig_automix_changed.emit(self._automix)

    def _automix_ctx_menu(self):
        menu = QMenu(self)
        menu.setStyleSheet(
            f"QMenu{{background:{C['panel2']};border:1px solid {C['border2']};"
            f"color:{C['text']};padding:4px;}}"
            f"QMenu::item{{padding:6px 18px;border-radius:3px;font-size:12px;}}"
            f"QMenu::item:selected{{background:{C['sel']};color:#fff;}}"
            f"QMenu::item:checked{{font-weight:bold;}}"
        )
        lbl = menu.addAction('DURAÇÃO DO FADE:')
        lbl.setEnabled(False)
        menu.addSeparator()
        for secs in (5, 10, 15):
            act = menu.addAction(f'{secs} segundos')
            act.setCheckable(True)
            act.setChecked(self._automix_fade_secs == secs)
            act.setData(secs)
        chosen = menu.exec(QCursor.pos())
        if chosen and chosen.data():
            self._automix_fade_secs = chosen.data()
            self._btn_automix.setToolTip(
                f'Auto Mix: crossfade automático de {self._automix_fade_secs}s entre músicas\n'
                f'Clique direito para alterar a duração'
            )

    def _apply_automix_style(self):
        if self._automix:
            self._btn_automix.setStyleSheet(
                "QPushButton{background:#1a7a3a;color:white;"
                "border:none;border-radius:3px;font-size:8px;font-weight:bold;}"
                "QPushButton:hover{background:#22aa44;}"
            )
        else:
            self._btn_automix.setStyleSheet(
                f"QPushButton{{background:rgba(255,255,255,.12);color:{PLAYLIST_COLORS['header_text']};"
                "border:none;border-radius:3px;font-size:8px;}"
                "QPushButton:hover{background:rgba(255,255,255,.28);}"
            )

    def _apply_hdr_btn_style(self, btn: QPushButton) -> None:
        btn.setStyleSheet(
            f"QPushButton{{background:rgba(255,255,255,.12);color:{PLAYLIST_COLORS['header_text']};"
            "border:none;border-radius:3px;font-size:13px;}"
            "QPushButton:hover{background:rgba(255,255,255,.28);}"
        )

    def _show_hdr_menu(self):
        """Menu '⋮' do cabeçalho: agrupa renomear/adicionar/limpar num só botão
        pra caber em layouts com mais colunas (senão os botões se encavalavam)."""
        menu = QMenu(self)
        menu.setStyleSheet(
            f"QMenu{{background:{C['panel2']};border:1px solid {C['border2']};"
            f"color:{C['text']};padding:4px;}}"
            f"QMenu::item{{padding:6px 18px;border-radius:3px;font-size:12px;}}"
            f"QMenu::item:selected{{background:{C['sel']};color:#fff;}}"
        )
        a_rename = menu.addAction('✎  Renomear playlist')
        a_add    = menu.addAction('＋  Adicionar músicas')
        a_folder = menu.addAction('⊕  Adicionar pasta')
        a_shuf   = menu.addAction('⇄  Embaralhar playlist')
        a_sequential = menu.addAction('Reprodução sequencial')
        a_sequential.setCheckable(True)
        a_sequential.setChecked(self._sequential)
        a_sequential.toggled.connect(self._set_sequential)
        a_overlay = menu.addAction('Overlay (Mix Trax)')
        a_overlay.setCheckable(True)
        a_overlay.setChecked(self._overlay)
        a_overlay.toggled.connect(self._set_overlay)
        menu.addSeparator()
        a_clear  = menu.addAction('✕  Limpar playlist')
        pos = self._btn_menu.mapToGlobal(self._btn_menu.rect().bottomRight())
        pos.setX(pos.x() - menu.sizeHint().width())
        action = menu.exec(pos)
        if   action == a_rename: self._rename()
        elif action == a_add:    self._add_files()
        elif action == a_folder: self._add_folder()
        elif action == a_shuf:   self._shuffle_songs()
        elif action == a_clear:  self._clear()

    def _set_sequential(self, enabled: bool):
        self._sequential = enabled

    def _set_overlay(self, enabled: bool):
        self._overlay = enabled

    def _apply_list_style(self, active):
        if active == 'focused':
            self._list.setStyleSheet(_SS_PANEL['focused'])
        elif active:
            self._list.setStyleSheet(_SS_PANEL['active'])
        else:
            self._list.setStyleSheet(_SS_PANEL['inactive'])

    def set_track_columns(self, enabled: bool, fraction: float):
        self._columns_enabled = enabled
        self._default_column_fraction = fraction
        self._column_header.setVisible(enabled)
        self._column_line.setVisible(enabled)
        self._list.viewport().setMouseTracking(enabled or self._list.hasMouseTracking())
        if not enabled:
            self._list.viewport().unsetCursor()
        self._sync_track_columns()

    def set_column_fraction(self, value):
        self._column_fraction = Database.normalize_column_fraction(value)
        self._sync_track_columns()

    def _sync_track_columns(self):
        view = self._list.viewport()
        self._song_delegate.split_x = None
        if self._columns_enabled and view.width() > 0:
            width = view.width()
            margin = min(55, width // 3)
            fraction = self._column_fraction or self._default_column_fraction
            x = max(margin, min(width - margin, round(width * fraction)))
            self._song_delegate.split_x = x
            self._column_line.setGeometry(x, 0, 1, view.height())
            self._column_line.raise_()
            start = view.mapToGlobal(QPoint()).x() - self._column_header.mapToGlobal(QPoint()).x()
            self._artist_header.setGeometry(start, 0, x + 1, self._column_header.height())
            self._title_header.setGeometry(start + x + 1, 0, width - x - 1, self._column_header.height())
        view.update()

    def _column_mouse_event(self, obj, ev):
        from PyQt6.QtCore import QEvent
        view = self._list.viewport()
        event_type = ev.type()
        if event_type == QEvent.Type.Resize:
            self._sync_track_columns()
            return False
        if event_type == QEvent.Type.Leave and not self._dragging_columns:
            obj.unsetCursor()
            return False
        if event_type not in (QEvent.Type.MouseMove, QEvent.Type.MouseButtonPress,
                              QEvent.Type.MouseButtonRelease):
            return False
        x = round(ev.globalPosition().x()) - view.mapToGlobal(QPoint()).x()
        split = self._song_delegate.split_x
        near = split is not None and abs(x - split) <= 5
        if event_type == QEvent.Type.MouseMove:
            if self._dragging_columns:
                self._column_fraction = max(0.18, min(0.82, x / max(1, view.width())))
                self._sync_track_columns()
                return True
            if near:
                obj.setCursor(Qt.CursorShape.SizeHorCursor)
            else:
                obj.unsetCursor()
        elif ev.button() == Qt.MouseButton.LeftButton:
            if event_type == QEvent.Type.MouseButtonPress and near and not ev.modifiers():
                self._dragging_columns = True
                obj.setCursor(Qt.CursorShape.SizeHorCursor)
                return True
            if event_type == QEvent.Type.MouseButtonRelease and self._dragging_columns:
                self._dragging_columns = False
                return True
        return False

    def eventFilter(self, obj, ev):
        from PyQt6.QtCore import QEvent
        if self._columns_enabled and obj in (self._column_header, self._list.viewport()):
            if self._column_mouse_event(obj, ev):
                return True
        if obj is self._list.viewport():
            if ev.type() == QEvent.Type.MouseButtonPress:
                self.sig_activated.emit(self)
            elif ev.type() == QEvent.Type.MouseButtonDblClick:
                ctrl = bool(ev.modifiers() & Qt.KeyboardModifier.ControlModifier)
                if ctrl:
                    idx = self._list.indexAt(ev.position().toPoint())
                    if idx.isValid():
                        path = self._model.path_at(idx.row())
                        if path:
                            self.sig_play_pre.emit(path)
                    return True
        return False

    def set_active(self, active: bool):
        new_state = 'active' if active else 'inactive'
        hdr_ss    = _SS_PANEL['hdr_active'] if active else self._hdr_inactive
        list_ss   = _SS_PANEL['active']     if active else _SS_PANEL['inactive']
        if self._style_state == new_state:
            return
        self._style_state = new_state
        self._list.setStyleSheet(list_ss)
        self._hdr.setStyleSheet(hdr_ss)

    def set_focused(self):
        if self._style_state == 'focused':
            return
        self._style_state = 'focused'
        self._list.setStyleSheet(_SS_PANEL['focused'])
        self._hdr.setStyleSheet(_SS_PANEL['hdr_focused'])

    def _on_double_click(self, idx):
        if not idx.isValid():
            return
        path = self._model.path_at(idx.row()) or ''
        if path:
            self.sig_play.emit(path, self, True)

    def _list_key_press(self, event):
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            idx = self._list.currentIndex()
            if idx.isValid():
                path = self._model.path_at(idx.row())
                if path:
                    if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
                        self.sig_play_pre.emit(path)
                    else:
                        self.sig_play.emit(path, self, False)
        elif event.key() == Qt.Key.Key_Delete:
            sel_rows = sorted(
                {i.row() for i in self._list.selectionModel().selectedRows()},
                reverse=True)
            if not sel_rows:
                return
            n = len(sel_rows)
            msg = (f'Remover {n} música{"s" if n > 1 else ""} da playlist?')
            if QMessageBox.question(self, 'Remover', msg) == QMessageBox.StandardButton.Yes:
                for r in sel_rows:
                    self._model.remove_row(r)
                self._upd_count()
        elif event.key() == Qt.Key.Key_A and (event.modifiers() & Qt.KeyboardModifier.ControlModifier):
            self._list.selectAll()
        else:
            QListView.keyPressEvent(self._list, event)

    # ── drag & drop ───────────────────────────────────────────────────────
    # ── helpers drag ──────────────────────────────────────────────────────
    def _local_drag_pt(self, e) -> 'QPoint':
        """Ponto do evento convertido para coordenadas do viewport da lista."""
        return e.position().toPoint() - self._list.pos()

    def _drop_row_at(self, local_pt) -> int:
        """Linha de inserção (insert-before) para um ponto no viewport."""
        idx = self._list.indexAt(local_pt)
        if not idx.isValid():
            return self._model.rowCount()
        row  = idx.row()
        rect = self._list.visualRect(idx)
        return row + 1 if local_pt.y() > rect.top() + rect.height() / 2 else row

    def _show_drop_indicator(self, insert_row: int):
        n   = self._model.rowCount()
        vp  = self._list.viewport()
        if n == 0:
            self._drop_line.hide()
            return
        if insert_row >= n:
            rect = self._list.visualRect(self._model.index(n - 1, 0))
            y = rect.bottom()
        else:
            rect = self._list.visualRect(self._model.index(insert_row, 0))
            y = rect.top()
        self._drop_line.setGeometry(0, y - 1, vp.width(), 2)
        self._drop_line.show()
        self._drop_line.raise_()

    def _hide_drop_indicator(self):
        self._drop_line.hide()
        self._scroll_timer.stop()
        self._scroll_dir = 0

    def _do_drag_scroll(self):
        bar = self._list.verticalScrollBar()
        bar.setValue(bar.value() + self._scroll_dir * self._scroll_speed)

    def _update_drag_scroll(self, local_y: int):
        ZONE = 40
        vp_h = self._list.viewport().height()
        if local_y < ZONE:
            self._scroll_dir   = -1
            self._scroll_speed = max(1, int((ZONE - local_y) / 6))
        elif local_y > vp_h - ZONE:
            self._scroll_dir   = 1
            self._scroll_speed = max(1, int((local_y - (vp_h - ZONE)) / 6))
        else:
            self._scroll_dir = 0
            self._scroll_timer.stop()
            return
        if not self._scroll_timer.isActive():
            self._scroll_timer.start()

    def dragEnterEvent(self, e: QDragEnterEvent):
        if (e.mimeData().hasFormat('application/x-djmix-track')
                or e.mimeData().hasUrls()):
            e.acceptProposedAction()

    def dragMoveEvent(self, e):
        if e.mimeData().hasFormat('application/x-djmix-track') or e.mimeData().hasUrls():
            e.acceptProposedAction()
            local_pt = self._local_drag_pt(e)
            self._show_drop_indicator(self._drop_row_at(local_pt))
            self._update_drag_scroll(local_pt.y())

    def dragLeaveEvent(self, e):
        self._hide_drop_indicator()

    def dropEvent(self, e: QDropEvent):
        self._hide_drop_indicator()
        import json as _json
        if e.mimeData().hasFormat('application/x-djmix-track'):
            try:
                data   = _json.loads(bytes(e.mimeData().data('application/x-djmix-track')))
                items  = data.get('items', [])
                src_rows = data.get('rows', [])
                src_id = data.get('panel_id', 0)
            except Exception:
                e.ignore(); return
            local_pt   = self._local_drag_pt(e)
            insert_row = self._drop_row_at(local_pt)
            src = _PANEL_REGISTRY.get(src_id)
            # ── mesma playlist → reordenar ────────────────────────────────
            if src is self and src_rows:
                self._model.move_rows(src_rows, insert_row)
                e.acceptProposedAction()
                return
            # ── outra playlist → mover/copiar ─────────────────────────────
            copy_mode = bool(e.modifiers() & Qt.KeyboardModifier.ControlModifier)
            any_added = False
            for item in items:
                path = item.get('path')
                name = item.get('name', '')
                if not path:
                    continue
                if self._model.insert_path_at(path, name, insert_row):
                    any_added = True
                    insert_row += 1   # próximo item da leva entra logo depois
                    if not copy_mode and src is not None and src is not self:
                        src._model.remove_path(path)
            if any_added:
                self._upd_count()
            if not copy_mode and src is not None and src is not self:
                src._upd_count()
            e.acceptProposedAction()
            return
        # drop externo (arquivo/pasta)
        singles: list[str] = []
        folders: list[str] = []
        for url in e.mimeData().urls():
            p = url.toLocalFile()
            if Path(p).suffix.lower() in AUDIO_EXTENSIONS:
                singles.append(p)
            elif os.path.isdir(p):
                folders.append(p)
        e.acceptProposedAction()
        if singles:
            self._bulk_import(singles)
        for folder in folders:
            self._add_dir(folder)

    # ── actions ───────────────────────────────────────────────────────────
    def _add_files(self):
        paths, _ = QFileDialog.getOpenFileNames(
            self, 'Adicionar músicas', _MUSIC_FOLDER or str(Path.home()), FORMATS_FILTER)
        if paths:
            self._bulk_import(paths)

    def _add_folder(self):
        d = QFileDialog.getExistingDirectory(
            self, 'Selecionar pasta', _MUSIC_FOLDER or str(Path.home()))
        if d:
            self._add_dir(d)

    def _add_dir(self, folder: str):
        paths: list[str] = []
        for root, _, files in os.walk(folder):
            for f in sorted(files):
                if Path(f).suffix.lower() in AUDIO_EXTENSIONS:
                    paths.append(os.path.join(root, f))
        if paths:
            self._bulk_import(paths)

    def _bulk_import(self, paths: list[str]) -> None:
        if len(paths) <= 5:
            for p in paths:
                self.add_song(p)
            return
        dlg      = _ImportProgressDialog(len(paths), parent=self)
        importer = BulkImporter(paths, parent=self)
        importer.sig_batch.connect(self._on_import_batch)
        importer.sig_progress.connect(dlg.set_progress)
        importer.finished.connect(dlg.accept)
        dlg.rejected.connect(importer.cancel)
        importer.start()
        dlg.exec()

    def _on_import_batch(self, batch: list) -> None:
        for path, name in batch:
            self._model.add_path(path, name)
        self._upd_count()

    def _apply_repeat_style(self):
        _REPEAT_STYLES = [
            # off — mesma cor dos outros ícones do cabeçalho (renomear/add/limpar)
            ("↻",  'Repetir: OFF',
             f"QPushButton{{background:rgba(255,255,255,.12);color:{PLAYLIST_COLORS['header_text']};"
             f"border:none;border-radius:3px;font-size:13px;font-weight:bold;}}"
             f"QPushButton:hover{{background:rgba(255,255,255,.28);}}"),
            # repeat 1 — azul accent
            ("↻1", 'Repetir: 1 música',
             "QPushButton{background:#1464b4;color:white;"
             "border:none;border-radius:3px;font-size:11px;font-weight:bold;}"
             "QPushButton:hover{background:#1878d4;}"),
            # repeat all — verde
            ("↻∞", 'Repetir: tudo',
             "QPushButton{background:#1a7a3a;color:white;"
             "border:none;border-radius:3px;font-size:11px;font-weight:bold;}"
             "QPushButton:hover{background:#22aa44;}"),
        ]
        text, tip, style = _REPEAT_STYLES[self._repeat]
        self._btn_repeat.setText(text)
        self._btn_repeat.setToolTip(tip)
        self._btn_repeat.setStyleSheet(style)

    def _cycle_repeat(self):
        self._repeat = (self._repeat + 1) % 3
        self._apply_repeat_style()

    @staticmethod
    def _ask_upper(parent, title: str, label: str, text: str = '') -> tuple[str, bool]:
        from PyQt6.QtWidgets import QInputDialog, QLineEdit
        from PyQt6.QtGui import QValidator

        class _UpperValidator(QValidator):
            def validate(self, s, pos):
                return QValidator.State.Acceptable, s.upper(), pos

        dlg = QInputDialog(parent)
        dlg.setWindowTitle(title)
        dlg.setLabelText(label)
        dlg.setTextValue(text.upper())
        le = dlg.findChild(QLineEdit)
        if le:
            le.setValidator(_UpperValidator(le))
        ok = dlg.exec() == QDialog.DialogCode.Accepted
        return dlg.textValue().strip(), ok

    def _rename(self):
        new_name, ok = self._ask_upper(self, 'Renomear playlist', 'Novo nome:', self._name)
        if ok and new_name:
            self._name = new_name
            self._lbl.setText(self._name)

    def _rename_song(self, path: str):
        current = self._model.name_at(self._model._paths.index(path)) or display_name(path)
        new_name, ok = self._ask_upper(self, 'Renomear exibição', 'Nome de exibição:', current)
        if ok and new_name:
            self._set_song_name(path, new_name, custom=True)

    def _restore_song_name(self, path: str):
        self._set_song_name(path, display_name(path), custom=False)

    def _set_song_name(self, path: str, name: str, *, custom: bool):
        try:
            DB.set_track_name(path, name, _file_mtime(path), custom=custom)
        except sqlite3.Error as error:
            QMessageBox.warning(self, 'Renomear música', f'Não foi possível salvar o nome:\n{error}')
            return
        self._model.rename_path(path, name)
        self.sig_track_name.emit(path, name, self)

    def _clear(self):
        if QMessageBox.question(
            self, 'Limpar', f'Limpar "{self._name}"?'
        ) == QMessageBox.StandardButton.Yes:
            self._model.clear()
            self._upd_count()

    def _move_song(self, delta: int):
        row = self._list.currentIndex().row()
        if row < 0:
            return
        new_row = max(0, min(row + delta, self._model.rowCount() - 1))
        if new_row == row:
            return
        self._model.move_row(row, new_row)
        self._list.setCurrentIndex(self._model.index(new_row))

    def _move_to_top(self):
        row = self._list.currentIndex().row()
        if row <= 0:
            return
        self._model.move_row(row, 0)
        self._list.setCurrentIndex(self._model.index(0))

    def _move_to_bottom(self):
        row = self._list.currentIndex().row()
        n = self._model.rowCount()
        if row < 0 or row >= n - 1:
            return
        self._model.move_row(row, n - 1)
        self._list.setCurrentIndex(self._model.index(n - 1))

    def _sort_songs(self, reverse: bool = False):
        self._model.sort_by_name(reverse)

    def _shuffle_songs(self):
        import random
        paths = list(self._model._paths)
        random.shuffle(paths)
        names   = dict(self._model._names)
        missing = dict(self._model._missing)
        self._model.load_paths(paths, names, missing)

    def _ctx(self, pos):
        from PyQt6.QtCore import QItemSelectionModel
        idx = self._list.indexAt(pos)
        sel_model = self._list.selectionModel()
        sel_rows = sorted({i.row() for i in sel_model.selectedRows()})
        if idx.isValid() and idx.row() not in sel_rows:
            # clique direito fora da seleção atual — igual gerenciador de
            # arquivos: passa a selecionar só o item clicado
            sel_model.clearSelection()
            sel_model.select(idx, QItemSelectionModel.SelectionFlag.Select
                              | QItemSelectionModel.SelectionFlag.Rows)
            self._list.setCurrentIndex(idx)
            sel_rows = [idx.row()]

        sel_paths = [p for p in (self._model.path_at(r) for r in sel_rows) if p]
        multi = len(sel_paths) > 1
        path  = sel_paths[0] if sel_paths and not multi else None

        menu = QMenu(self)
        menu.setStyleSheet(f"""
            QMenu{{background:{C['panel2']};border:1px solid {C['border2']};
                   color:{C['text']};padding:4px;font-size:14px;font-weight:bold;}}
            QMenu::item{{padding:7px 20px;border-radius:3px;}}
            QMenu::item:selected{{background:{C['sel']};color:#ffffff;}}
            QMenu::item:disabled{{color:{C['text_dim']};}}
        """)
        if multi:
            _sub_style = f"""
                QMenu{{background:{C['panel2']};border:1px solid {C['border2']};
                       color:{C['text']};padding:4px;}}
                QMenu::item{{padding:6px 18px;border-radius:3px;font-size:13px;}}
                QMenu::item:selected{{background:{C['sel']};color:#ffffff;}}
                QMenu::item:disabled{{color:{C['text_dim']};}}
            """
            n = len(sel_paths)
            m_send = menu.addMenu(f'➤  Enviar para  ({n} músicas)')
            m_send.setStyleSheet(_sub_style)
            send_actions: list[tuple] = []
            for pid, panel in _PANEL_REGISTRY.items():
                if panel is self:
                    continue
                act = m_send.addAction(panel._name)
                act.setEnabled(any(p not in panel._model._path_set for p in sel_paths))
                send_actions.append((act, panel))

            m_copy = menu.addMenu(f'⧉  Copiar para  ({n} músicas)')
            m_copy.setStyleSheet(_sub_style)
            copy_actions: list[tuple] = []
            for pid, panel in _PANEL_REGISTRY.items():
                if panel is self:
                    continue
                act = m_copy.addAction(panel._name)
                act.setEnabled(any(p not in panel._model._path_set for p in sel_paths))
                copy_actions.append((act, panel))

            menu.addSeparator()
            a_remove = menu.addAction(f'✕  Remover da lista  ({n} músicas)')
            menu.addSeparator()
            a_export_pl = menu.addAction('⬆  Exportar playlist...')
            a_import_pl = menu.addAction('⬇  Importar playlist...')
            action = menu.exec(self._list.mapToGlobal(pos))
            if action == a_remove:
                for r in sorted(sel_rows, reverse=True):
                    self._model.remove_row(r)
                self._upd_count()
            elif action == a_export_pl:
                self._export_playlist()
            elif action == a_import_pl:
                self._import_playlist()
            else:
                for act, dest_panel in send_actions:
                    if action == act:
                        moved = False
                        for p in sel_paths:
                            if p in dest_panel._model._path_set:
                                continue
                            name = self._model._names.get(p, '')
                            if dest_panel._model.add_path(p, name):
                                self._model.remove_path(p)
                                moved = True
                        if moved:
                            dest_panel._upd_count()
                            self._upd_count()
                        break
                for act, dest_panel in copy_actions:
                    if action == act:
                        copied = False
                        for p in sel_paths:
                            if p in dest_panel._model._path_set:
                                continue
                            name = self._model._names.get(p, '')
                            if dest_panel._model.add_path(p, name):
                                copied = True
                        if copied:
                            dest_panel._upd_count()
                        break
            return

        if path:
            a_play   = menu.addAction('▶  Reproduzir')
            a_cue    = menu.addAction('CUE')

            m_start = menu.addMenu('⏵  Iniciar tocando...')
            cue_slots   = CUE_POINTS.get(path, [None] * 6)
            cur_default = CUE_DEFAULT_START.get(path)
            a_start_begin = m_start.addAction('Do início')
            a_start_begin.setCheckable(True)
            a_start_begin.setChecked(cur_default is None)
            a_start_cues = []
            for i in range(6):
                a = m_start.addAction(f'Cue{i+1}')
                a.setCheckable(True)
                a.setEnabled(cue_slots[i] is not None)
                a.setChecked(cur_default == i)
                a_start_cues.append(a)

            menu.addSeparator()
            a_top    = menu.addAction('⏫  Mover para o topo')
            a_up     = menu.addAction('▲  Mover para cima')
            a_down   = menu.addAction('▼  Mover para baixo')
            a_bot    = menu.addAction('⏬  Mover para o fim')
            menu.addSeparator()
            a_az     = menu.addAction('↑  Ordenar A → Z')
            a_za     = menu.addAction('↓  Ordenar Z → A')
            a_shuf   = menu.addAction('⇄  Embaralhar')
            menu.addSeparator()
            a_rename_song  = menu.addAction('✎  Renomear música')
            a_restore_song = menu.addAction('↺  Restaurar nome original')
            # submenu Enviar para
            _sub_style = f"""
                QMenu{{background:{C['panel2']};border:1px solid {C['border2']};
                       color:{C['text']};padding:4px;}}
                QMenu::item{{padding:6px 18px;border-radius:3px;font-size:13px;}}
                QMenu::item:selected{{background:{C['sel']};color:#ffffff;}}
                QMenu::item:disabled{{color:{C['text_dim']};}}
            """
            menu.addSeparator()
            m_send = menu.addMenu('➤  Enviar para')
            m_send.setStyleSheet(_sub_style)
            send_actions: list[tuple] = []   # (action, panel)
            for pid, panel in _PANEL_REGISTRY.items():
                if panel is self:
                    continue
                act = m_send.addAction(panel._name)
                act.setEnabled(path not in panel._model._path_set)
                send_actions.append((act, panel))

            m_copy = menu.addMenu('⧉  Copiar para')
            m_copy.setStyleSheet(_sub_style)
            copy_actions: list[tuple] = []   # (action, panel)
            for pid, panel in _PANEL_REGISTRY.items():
                if panel is self:
                    continue
                act = m_copy.addAction(panel._name)
                act.setEnabled(path not in panel._model._path_set)
                copy_actions.append((act, panel))

            menu.addSeparator()
            a_rename = menu.addAction('✎  Renomear playlist')
            menu.addSeparator()
            a_reset_played = menu.addAction('↺  Resetar tocadas desta playlist')
            menu.addSeparator()
            a_remove = menu.addAction('✕  Remover da lista')
            menu.addSeparator()
            a_export_pl = menu.addAction('⬆  Exportar playlist...')
            a_import_pl = menu.addAction('⬇  Importar playlist...')
            action = menu.exec(self._list.mapToGlobal(pos))
            if   action == a_play:   self.sig_play.emit(path, self, False)
            elif action == a_cue:    self.sig_cue.emit(path)
            elif action == a_start_begin: CUE_DEFAULT_START.pop(path, None)
            elif action in a_start_cues:  CUE_DEFAULT_START[path] = a_start_cues.index(action)
            elif action == a_top:    self._move_to_top()
            elif action == a_up:     self._move_song(-1)
            elif action == a_down:   self._move_song(+1)
            elif action == a_bot:    self._move_to_bottom()
            elif action == a_az:     self._sort_songs(reverse=False)
            elif action == a_za:     self._sort_songs(reverse=True)
            elif action == a_shuf:   self._shuffle_songs()
            elif action == a_rename_song:  self._rename_song(path)
            elif action == a_restore_song: self._restore_song_name(path)
            elif action == a_rename: self._rename()
            elif action == a_reset_played:
                for p in self._model.paths():
                    PLAYED_PATHS.discard(p)
                self._list.viewport().update()
            elif action == a_remove:
                self._model.remove_row(idx.row())
                self._upd_count()
            elif action == a_export_pl: self._export_playlist()
            elif action == a_import_pl: self._import_playlist()
            else:
                for act, dest_panel in send_actions:
                    if action == act:
                        name = self._model._names.get(path, '')
                        dest_panel._model.add_path(path, name)
                        dest_panel._upd_count()
                        self._model.remove_row(idx.row())
                        self._upd_count()
                        break
                for act, dest_panel in copy_actions:
                    if action == act:
                        name = self._model._names.get(path, '')
                        dest_panel._model.add_path(path, name)
                        dest_panel._upd_count()
                        break
        else:
            a1 = menu.addAction('＋  Adicionar músicas')
            a2 = menu.addAction('⊕  Adicionar pasta')
            a3 = menu.addAction('✎  Renomear playlist')
            menu.addSeparator()
            a_az = menu.addAction('↑  Ordenar A → Z')
            a_za = menu.addAction('↓  Ordenar Z → A')
            a_shuf2 = menu.addAction('⇄  Embaralhar')
            menu.addSeparator()
            a_reset_played2 = menu.addAction('↺  Resetar tocadas desta playlist')
            menu.addSeparator()
            a_export_pl = menu.addAction('⬆  Exportar playlist...')
            a_import_pl = menu.addAction('⬇  Importar playlist...')
            action = menu.exec(self._list.mapToGlobal(pos))
            if   action == a1:     self._add_files()
            elif action == a2:     self._add_folder()
            elif action == a3:     self._rename()
            elif action == a_az:   self._sort_songs(reverse=False)
            elif action == a_za:   self._sort_songs(reverse=True)
            elif action == a_shuf2: self._shuffle_songs()
            elif action == a_reset_played2:
                for p in self._model.paths():
                    PLAYED_PATHS.discard(p)
                self._list.viewport().update()
            elif action == a_export_pl: self._export_playlist()
            elif action == a_import_pl: self._import_playlist()

    # ── public ────────────────────────────────────────────────────────────
    def add_song(self, path: str, name: str = '') -> None:
        if not name:
            name = DB.get_track_name(path) or display_name(path)
        if self._model.add_path(path, name):
            # persist track in DB so next startup reads from cache
            mt = _file_mtime(path)
            try:
                DB.ensure_track(path, name, mt)
            except Exception:
                pass
            self._upd_count()

    def load_paths(self, paths: list[str], names: dict[str, str]) -> None:
        self._model.load_paths(paths, names)
        self._upd_count()

    def _mark_norm_cache_dirty(self) -> None:
        self._norm_cache_dirty = True
        if self._filter_edit.text():
            self._filter_timer.start()

    def _on_filter_data_changed(self, _first, _last, roles):
        if not roles or Qt.ItemDataRole.DisplayRole in roles:
            self._mark_norm_cache_dirty()

    def _rebuild_norm_cache(self) -> None:
        cache = []
        for i in range(self._model.rowCount()):
            path = self._model.path_at(i) or ''
            name = self._model.name_at(i) or ''
            cache.append((
                _normalize(name),
                _normalize(Path(path).name),
                _normalize(get_artist(path)),
            ))
        self._norm_cache = cache
        self._norm_cache_dirty = False

    def filter(self, q: str) -> None:
        self._filter_edit.blockSignals(True)
        self._filter_edit.setText(q)
        self._filter_edit.blockSignals(False)
        self._filter_timer.stop()
        self._do_filter()

    def _do_filter(self) -> None:
        matches = _search_matcher(self._filter_edit.text())
        if self._norm_cache_dirty:
            self._rebuild_norm_cache()
        cache = self._norm_cache
        if not cache:
            cache = [('' , '', '')] * self._model.rowCount()
        self._list.setUpdatesEnabled(False)
        try:
            for i, (n_name, n_file, n_artist) in enumerate(cache):
                hidden = not (matches(n_name) or matches(n_file) or matches(n_artist))
                if self._list.isRowHidden(i) != hidden:
                    self._list.setRowHidden(i, hidden)
        finally:
            self._list.setUpdatesEnabled(True)

    def set_playing(self, path: str | None) -> None:
        self._model.set_playing(path)
        self.set_active(bool(path) and self._model.contains(path))

    def to_dict(self) -> dict:
        return {
            'name':             self._name,
            'songs':            self._model.paths(),
            'repeat':           self._repeat,
            'sequential':       self._sequential,
            'overlay':          self._overlay,
            'artist_column_fraction': self._column_fraction,
            'automix':          self._automix,
            'automix_fade_secs': self._automix_fade_secs,
        }

    def _export_playlist(self) -> None:
        import re, json as _json
        paths = self._model.paths()
        safe  = re.sub(r'[\\/:*?"<>|]', '_', self._name)
        dest, _ = QFileDialog.getSaveFileName(
            self, 'Exportar Playlist', f'{safe}.json', 'JSON (*.json)')
        if not dest:
            return
        data = {
            'version': 1,
            **self.to_dict(),
            'cue_points': {p: CUE_POINTS[p] for p in paths if p in CUE_POINTS},
            'cue_fadein': {p: CUE_FADEIN[p]  for p in paths if p in CUE_FADEIN},
        }
        with open(dest, 'w', encoding='utf-8') as f:
            _json.dump(data, f, ensure_ascii=False, indent=2)
        QMessageBox.information(self, 'Exportar Playlist',
                                f'Playlist exportada:\n{dest}')

    def _import_playlist(self) -> None:
        import json as _json
        src, _ = QFileDialog.getOpenFileName(
            self, 'Importar Playlist', '', 'JSON (*.json)')
        if not src:
            return
        try:
            with open(src, 'r', encoding='utf-8') as f:
                data = _json.load(f)
        except Exception as e:
            QMessageBox.warning(self, 'Importar Playlist',
                                f'Erro ao ler arquivo:\n{e}')
            return
        songs = data.get('songs', [])
        if not songs:
            QMessageBox.information(self, 'Importar Playlist',
                                    'Nenhuma música no arquivo.')
            return
        replace = True
        if self._model.paths():
            msg = QMessageBox(self)
            msg.setWindowTitle('Importar Playlist')
            msg.setText('Esta playlist já possui músicas.\nO que deseja fazer?')
            btn_rep = msg.addButton('Substituir', QMessageBox.ButtonRole.DestructiveRole)
            btn_add = msg.addButton('Adicionar',  QMessageBox.ButtonRole.AcceptRole)
            msg.addButton('Cancelar', QMessageBox.ButtonRole.RejectRole)
            msg.exec()
            clicked = msg.clickedButton()
            if clicked is btn_rep:
                replace = True
            elif clicked is btn_add:
                replace = False
            else:
                return
        if replace:
            self._model.clear()
            self._sequential = bool(data.get('sequential', True))
            self._overlay = bool(data.get('overlay', False))
            self.set_column_fraction(data.get('artist_column_fraction'))
        for p in songs:
            self._model.add_path(p, DB.get_track_name(p) or display_name(p))
        for p, slots in data.get('cue_points', {}).items():
            if isinstance(slots, list):
                CUE_POINTS[p] = ([(float(v) if v is not None else None)
                                  for v in slots] + [None]*6)[:6]
        for p, flags in data.get('cue_fadein', {}).items():
            if isinstance(flags, list):
                CUE_FADEIN[p] = ([bool(v) for v in flags] + [True]*6)[:6]
        DB.save_cue_points(CUE_POINTS, CUE_FADEIN)
        self._upd_count()

    def clear_data(self) -> None:
        self._model.clear()
        self._repeat = 0
        self._sequential = True
        self._overlay = False
        self.set_column_fraction(None)
        self._apply_repeat_style()
        self._upd_count()
        self._name = self._default_name
        self._lbl.setText(self._default_name)

    def _upd_count(self):
        n = self._model.rowCount()
        self._count.setText(f"  {n} música{'s' if n != 1 else ''}")

    @staticmethod
    def _darker(hex_col: str) -> str:
        return QColor(hex_col).darker(140).name()


# ── Tab Page (grid configurável) ──────────────────────────────────────────────
class TabPage(QWidget):
    sig_play      = pyqtSignal(str, object, bool)
    sig_play_pre  = pyqtSignal(str)
    sig_stop      = pyqtSignal()
    sig_cue       = pyqtSignal(str)
    sig_focus     = pyqtSignal(str)
    sig_activated = pyqtSignal(object)
    sig_track_name = pyqtSignal(str, str, object)

    def __init__(self, idx: int, cols: int = 3, rows: int = 3, parent=None):
        super().__init__(parent)
        self._panels: list[PlaylistPanel] = []
        self._idx  = idx
        self._cols = cols
        self._rows = rows
        self._build()

    def _build(self):
        g = QGridLayout(self)
        g.setSpacing(7)
        g.setContentsMargins(8, 8, 8, 8)
        for i in range(self._rows * self._cols):
            r, c = divmod(i, self._cols)
            panel = PlaylistPanel(
                f"PLAYLIST {i + 1 + self._idx * self._rows * self._cols}",
                PANEL_HEADERS[i % len(PANEL_HEADERS)]
            )
            panel.sig_play.connect(self.sig_play)
            panel.sig_play_pre.connect(self.sig_play_pre)
            panel.sig_stop.connect(self.sig_stop)
            panel.sig_cue.connect(self.sig_cue)
            panel.sig_focus.connect(self.sig_focus)
            panel.sig_activated.connect(self.sig_activated)
            panel.sig_track_name.connect(self.sig_track_name)
            panel.set_automix_visible(True)
            self._panels.append(panel)
            g.addWidget(panel, r, c)
        for c in range(self._cols):  g.setColumnStretch(c, 1)
        for r in range(self._rows):  g.setRowStretch(r, 1)

        lists = [p._list for p in self._panels]
        for i in range(len(lists) - 1):
            QWidget.setTabOrder(lists[i], lists[i + 1])
        QWidget.setTabOrder(lists[-1], lists[0])

    def get_panels(self) -> list: return self._panels

    def filter(self, q: str):
        for p in self._panels: p.filter(q)

    def set_playing(self, path: str | None, panel: PlaylistPanel | None = None):
        for p in self._panels:
            p.set_playing(path if panel is None or p is panel else None)

    def set_track_columns(self, enabled: bool, fraction: float):
        for panel in self._panels:
            panel.set_track_columns(enabled, fraction)

    def to_dict(self) -> list:   return [p.to_dict() for p in self._panels]
    def from_dict(self, data: list):
        pass  # No longer used; loading is done via load_paths in MainWindow._load()


# ── Transport Button (custom painted) ────────────────────────────────────────
class TransportButton(QWidget):
    """
    Botão circular com ícone geométrico desenhado via QPainter.
    icon: 'play' | 'stop' | 'pause' | 'prev' | 'next'
    """
    clicked = pyqtSignal()

    def __init__(self, icon: str, size: int = 60, accent: bool = False,
                 accent_triplet: tuple | None = None, parent=None):
        super().__init__(parent)
        self._icon    = icon
        self._accent  = accent
        self._ac      = accent_triplet
        self._hovered = False
        self._pressed = False
        self.setFixedSize(size, size)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h   = self.width(), self.height()
        cx, cy = w / 2.0, h / 2.0
        r      = min(w, h) / 2.0 - 3.0
        if self._pressed:
            r -= 1.5

        ac    = self._ac[0] if self._ac else C['accent']
        ac_lt = self._ac[1] if self._ac else C['accent_lt']
        ac2   = self._ac[2] if self._ac else C['accent2']

        # --- glow externo ---
        if self._hovered:
            glow_r = r + 3.0
            gc_in  = QColor(ac_lt if self._accent else '#3a4a6a')
            gc_in.setAlpha(110)
            gc_out = QColor(gc_in)
            gc_out.setAlpha(0)
            glow = QRadialGradient(cx, cy, glow_r)
            glow.setColorAt(0.72, gc_in)
            glow.setColorAt(1.0, gc_out)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(glow)
            p.drawEllipse(QRectF(cx - glow_r, cy - glow_r, glow_r * 2, glow_r * 2))

        # --- fundo do círculo ---
        p.setPen(Qt.PenStyle.NoPen)
        if self._accent:
            grad = QRadialGradient(cx, cy - r * 0.35, r * 1.3)
            hi = QColor(ac_lt); hi.setHsv(hi.hsvHue(), max(0, hi.hsvSaturation() - 60), min(255, hi.value() + 70))
            grad.setColorAt(0.0, hi)
            grad.setColorAt(0.45, QColor(ac))
            grad.setColorAt(1.0, QColor(ac2))
        else:
            grad = QRadialGradient(cx, cy - r * 0.35, r * 1.3)
            grad.setColorAt(0.0, QColor('#2e3f5e'))
            grad.setColorAt(1.0, QColor('#111820'))
        p.setBrush(grad)
        p.drawEllipse(QRectF(cx - r, cy - r, r * 2, r * 2))

        # --- borda ---
        ring_color = QColor(ac_lt if self._accent else C['border2'])
        if self._hovered:
            ring_color = QColor(ac_lt if self._accent else C['accent_lt'])
        p.setPen(ring_color)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(QRectF(cx - r, cy - r, r * 2, r * 2))

        # --- ícone geométrico ---
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor('white'))

        if self._icon == 'play':
            # Triângulo apontando para direita com centróide em (cx, cy)
            s = r * 0.38
            w_ = s * 1.8           # largura do triângulo
            x0 = cx - w_ / 3.0    # base deslocada para centróide ficar em cx
            tri = QPolygonF([
                QPointF(x0,        cy - s),
                QPointF(x0,        cy + s),
                QPointF(x0 + w_,   cy),
            ])
            p.drawPolygon(tri)

        elif self._icon == 'stop':
            s = r * 0.33
            p.drawRect(QRectF(cx - s, cy - s, s * 2, s * 2))

        elif self._icon == 'pause':
            bw = r * 0.18
            bh = r * 0.48
            gap = r * 0.14
            p.drawRect(QRectF(cx - gap - bw, cy - bh, bw, bh * 2))
            p.drawRect(QRectF(cx + gap,       cy - bh, bw, bh * 2))

        elif self._icon == 'prev':
            # Barra vertical + triângulo apontando para esquerda
            s  = r * 0.28
            bw = r * 0.13
            gap = r * 0.06
            bar_x = cx - s * 1.1 - bw / 2 - gap
            p.drawRect(QRectF(bar_x, cy - s, bw, s * 2))
            w_ = s * 1.5
            x0 = bar_x + bw + gap * 2
            tri = QPolygonF([
                QPointF(x0 + w_,  cy - s),
                QPointF(x0 + w_,  cy + s),
                QPointF(x0,       cy),
            ])
            p.drawPolygon(tri)

        elif self._icon == 'next':
            # Triângulo apontando para direita + barra vertical
            s  = r * 0.28
            bw = r * 0.13
            gap = r * 0.06
            w_ = s * 1.5
            x0 = cx - w_ / 3.0 - gap
            tri = QPolygonF([
                QPointF(x0,        cy - s),
                QPointF(x0,        cy + s),
                QPointF(x0 + w_,   cy),
            ])
            p.drawPolygon(tri)
            bar_x = x0 + w_ + gap * 2
            p.drawRect(QRectF(bar_x - bw / 2, cy - s, bw, s * 2))

        p.end()

    def set_icon(self, icon: str):
        self._icon = icon
        self.update()

    def enterEvent(self, _):  self._hovered = True;  self.update()
    def leaveEvent(self, _):  self._hovered = False; self.update()
    def mousePressEvent(self, _):   self._pressed = True;  self.update()
    def mouseReleaseEvent(self, e):
        self._pressed = False
        self.update()
        if self.rect().contains(e.position().toPoint()):
            self.clicked.emit()


# ── Seek Bar ──────────────────────────────────────────────────────────────────
class SeekBar(QWidget):
    seeked = pyqtSignal(float)

    def __init__(self, accent_triplet: tuple | None = None, parent=None):
        super().__init__(parent)
        self._pos  = 0.0
        self._drag = False
        self._ac   = accent_triplet
        self.setFixedHeight(18)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def set_pos(self, v: float):
        if not self._drag:
            self._pos = v
            self.update()

    def paintEvent(self, _):
        p  = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()
        cy = h // 2

        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(C['border2']))
        p.drawRoundedRect(0, cy - 2, w, 4, 2, 2)

        fill = int(self._pos * w)
        if fill > 4:
            g = QLinearGradient(0, 0, fill, 0)
            g.setColorAt(0, QColor(self._ac[2] if self._ac else C['accent2']))
            g.setColorAt(1, QColor(self._ac[1] if self._ac else C['accent_lt']))
            p.setBrush(g)
            p.drawRoundedRect(0, cy - 2, fill, 4, 2, 2)

        kx = max(6, min(w - 6, int(self._pos * w)))
        p.setBrush(QColor('white'))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(kx - 6, cy - 6, 12, 12)
        p.end()

    def _frac(self, e) -> float:
        return max(0.0, min(1.0, e.position().x() / self.width()))

    def mousePressEvent(self,  e): self._drag = True;  self._pos = self._frac(e); self.update()
    def mouseMoveEvent(self,   e):
        if self._drag: self._pos = self._frac(e); self.update()
    def mouseReleaseEvent(self,e): self._drag = False; self._pos = self._frac(e); self.seeked.emit(self._pos); self.update()


# ── Volume Slider (custom drawn — sem artefatos de plataforma) ────────────────
class VolumeSlider(QWidget):
    changed = pyqtSignal(float)

    def __init__(self, accent_triplet: tuple | None = None, parent=None):
        super().__init__(parent)
        self._val  = 0.8
        self._drag = False
        self._ac   = accent_triplet
        self.setFixedWidth(140)
        self.setFixedHeight(18)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def set_value(self, v: float):
        self._val = max(0.0, min(1.0, v))
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()
        cy = h // 2

        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(C['border2']))
        p.drawRoundedRect(0, cy - 2, w, 4, 2, 2)

        fill = int(self._val * w)
        if fill > 4:
            g = QLinearGradient(0, 0, fill, 0)
            g.setColorAt(0, QColor(self._ac[2] if self._ac else C['accent2']))
            g.setColorAt(1, QColor(self._ac[1] if self._ac else C['accent_lt']))
            p.setBrush(g)
            p.drawRoundedRect(0, cy - 2, fill, 4, 2, 2)

        kx = max(6, min(w - 6, int(self._val * w)))
        p.setBrush(QColor('white'))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(kx - 6, cy - 6, 12, 12)
        p.end()

    def _frac(self, e) -> float:
        return max(0.0, min(1.0, e.position().x() / self.width()))

    def mousePressEvent(self,  e): self._drag = True;  self._val = self._frac(e); self.update(); self.changed.emit(self._val)
    def mouseMoveEvent(self,   e):
        if self._drag: self._val = self._frac(e); self.update(); self.changed.emit(self._val)
    def mouseReleaseEvent(self,e): self._drag = False; self._val = self._frac(e); self.update(); self.changed.emit(self._val)


# ── CUE Button (2 linhas: "CUE X" + "Fn" pequeno) ────────────────────────────
class CueButton(QAbstractButton):
    def __init__(self, num: int, parent=None):
        super().__init__(parent)
        self._num    = num
        self._active = False
        self._col    = ''
        self._clt    = ''
        self.setCheckable(True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedSize(62, 40)

    def set_active(self, active: bool, col: str = '', clt: str = ''):
        self._active = active
        self._col    = col
        self._clt    = clt
        self.setChecked(active)
        self.update()

    def sizeHint(self):
        return QSize(62, 40)

    def enterEvent(self, e):
        self.update(); super().enterEvent(e)

    def leaveEvent(self, e):
        self.update(); super().leaveEvent(e)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r   = self.rect().adjusted(0, 0, -1, -1)
        hov = self.underMouse()

        # fundo
        if self._active:
            bg = QColor(self._clt if hov else self._col)
        elif hov:
            bg = QColor(C['hover'])
        else:
            bg = QColor(C['panel'])
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(bg)
        p.drawRoundedRect(r, 5, 5)

        # borda
        if self._active:
            border = QColor(self._clt)
        elif hov:
            border = QColor(C['border2'])
        else:
            border = QColor(C['border'])
        p.setPen(border)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(r, 5, 5)

        rf = QRectF(r)

        cy = rf.y() + rf.height() / 2

        # linha 1 — "CUE X" negrito
        f1 = QFont(); f1.setPixelSize(11); f1.setBold(True)
        p.setFont(f1)
        c1 = QColor('#ffffff' if self._active else (C['text'] if hov else C['text_dim']))
        p.setPen(c1)
        p.drawText(QRectF(rf.x(), cy - 13, rf.width(), 14),
                   Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter,
                   f'CUE {self._num}')

        # linha 2 — "Fn" pequeno
        f2 = QFont(); f2.setPixelSize(10)
        p.setFont(f2)
        c2 = QColor('#ffffff' if (self._active and hov) else (self._clt if self._active else C['text_dim']))
        p.setPen(c2)
        p.drawText(QRectF(rf.x(), cy - 1, rf.width(), 12),
                   Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter,
                   f'F{self._num}')


# ── Transport Bar ─────────────────────────────────────────────────────────────
class TransportBar(QWidget):
    COVER_SIZE = 78

    sig_play   = pyqtSignal()
    sig_pause  = pyqtSignal()
    sig_stop   = pyqtSignal()
    sig_prev   = pyqtSignal()
    sig_next   = pyqtSignal()
    sig_seek   = pyqtSignal(float)
    sig_volume = pyqtSignal(float)

    def __init__(self, accent_triplet: tuple | None = None, parent=None):
        super().__init__(parent)
        self._dur   = 0
        self._state = 'stopped'
        self._ac    = accent_triplet
        self._compact_layout = None
        self._song_name = 'Nenhuma música selecionada'
        self._build()

    def _build(self):
        outer = QHBoxLayout(self)
        self._outer = outer
        outer.setContentsMargins(16, 2, 16, 2)
        outer.setSpacing(10)

        # ── Capa do álbum (se os metadados tiverem uma embutida) ─────────
        self._cover = QLabel()
        self._cover.setFixedSize(self.COVER_SIZE, self.COVER_SIZE)
        self._cover.setScaledContents(True)
        self._cover.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._cover.setStyleSheet(
            f"background:{C['panel']};border:1px solid {C['border2']};border-radius:6px;"
        )
        self._cover.setPixmap(get_cover_placeholder(self.COVER_SIZE))
        outer.addWidget(self._cover, 0, Qt.AlignmentFlag.AlignVCenter)

        root = QVBoxLayout()
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(1)
        outer.addLayout(root, 1)

        # ── Linha 1: tempo (esq) | nome da música (centro) ──────────────
        top_row = QHBoxLayout()
        top_row.setSpacing(0)
        top_row.setContentsMargins(0, 0, 0, 0)

        self._title = QLabel(self._song_name)
        self._title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self._title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._title.setFixedHeight(22)
        title_clr = self._ac[1] if self._ac else C['text_dim']
        self._title.setStyleSheet(
            f"color:{title_clr};font-size:13px;font-weight:500;"
            "letter-spacing:0.5px;"
        )
        top_row.addWidget(self._title, 1)
        root.addLayout(top_row)

        # ── Linha 2: seek bar largura total ──────────────────────────────
        self._seek = SeekBar(self._ac)
        self._seek.seeked.connect(self.sig_seek)
        root.addWidget(self._seek)

        # ── Linha 3: tempo | botões | volume ─────────────────────────────
        btn_row = QHBoxLayout()
        self._buttons_layout = btn_row
        btn_row.setSpacing(10)
        btn_row.setContentsMargins(12, 2, 0, 0)
        btn_row.setAlignment(Qt.AlignmentFlag.AlignVCenter)

        # Tempo à esquerda dos botões
        self._elapsed = QLabel('00:00.000')
        elapsed_clr = self._ac[0] if self._ac else C['text']
        self._elapsed.setStyleSheet(
            f"color:{elapsed_clr};font-family:'Courier New',Courier;"
            f"font-size:18px;font-weight:bold;letter-spacing:1px;"
        )
        self._total = QLabel('-00:00.000')
        self._total.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        remaining_clr = self._ac[1] if self._ac else C['accent_lt']
        self._total.setStyleSheet(
            f"color:{remaining_clr};font-family:'Courier New',Courier;"
            f"font-size:14px;font-weight:bold;letter-spacing:1px;"
        )
        time_col = QVBoxLayout()
        time_col.setSpacing(0)
        time_col.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        time_col.addWidget(self._elapsed)
        time_col.addWidget(self._total)
        btn_row.addLayout(time_col)

        self._btn_prev      = TransportButton('prev', size=32, accent=False)
        self._btn_stop      = TransportButton('stop', size=36, accent=False)
        self._btn_playpause = TransportButton('play', size=52, accent=True, accent_triplet=self._ac)
        self._btn_next      = TransportButton('next', size=32, accent=False)

        for _b in (self._btn_prev, self._btn_stop, self._btn_playpause, self._btn_next):
            _b.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        self._btn_prev     .clicked.connect(self.sig_prev)
        self._btn_stop     .clicked.connect(self._on_stop)
        self._btn_playpause.clicked.connect(self._toggle)
        self._btn_next     .clicked.connect(self.sig_next)

        btn_row.addStretch(1)
        btn_row.addWidget(self._btn_prev)
        btn_row.addWidget(self._btn_stop)
        btn_row.addWidget(self._btn_playpause)
        btn_row.addWidget(self._btn_next)
        btn_row.addStretch(1)

        # Volume ao lado direito dos botões
        vlbl = QLabel('VOLUME')
        self._volume_label = vlbl
        vlbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        vlbl.setContentsMargins(0, 5, 0, 0)
        self._vol = VolumeSlider(self._ac)
        self._vol.set_value(0.8)
        self._vol.changed.connect(self.sig_volume)

        vol_col = QVBoxLayout()
        vol_col.setSpacing(4)
        vol_col.setContentsMargins(0, 0, 0, 0)
        vol_col.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        vol_col.addWidget(vlbl)
        vol_col.addWidget(self._vol)
        btn_row.addLayout(vol_col)

        root.addLayout(btn_row)

    # ── internos ──────────────────────────────────────────────────────────
    def _toggle(self):
        if self._state == 'playing':
            self.sig_pause.emit()
        else:
            self.sig_play.emit()

    def _on_stop(self):
        self.sig_stop.emit()

    # ── public ────────────────────────────────────────────────────────────
    def set_compact(self, compact: bool, *, show_cover: bool):
        layout = (compact, show_cover)
        if layout != self._compact_layout:
            self._compact_layout = layout
            margin = 5 if compact else 16
            self._outer.setContentsMargins(margin, 2, margin, 2)
            self._outer.setSpacing(6 if compact else 10)
            self._buttons_layout.setSpacing(3 if compact else 10)
            self._buttons_layout.setContentsMargins(0 if compact else 12, 2, 0, 0)
            vol_width = 48 if compact else 140
            self._vol.setFixedWidth(vol_width)
            self._volume_label.setFixedWidth(vol_width)
            vol_label_color = self._ac[1] if self._ac else C['text_dim']
            self._volume_label.setStyleSheet(
                f"color:{vol_label_color};font-size:{8 if compact else 11}px;"
                f"letter-spacing:{0 if compact else 2}px;font-weight:bold;")
            buttons = (self._btn_prev, self._btn_stop, self._btn_playpause, self._btn_next)
            for button, size in zip(buttons, (26, 29, 42, 26) if compact else (32, 36, 52, 32)):
                button.setFixedSize(size, size)
            cover_size = 50 if compact else self.COVER_SIZE
            self._cover.setFixedSize(cover_size, cover_size)
            self._cover.setVisible(show_cover)
            elapsed = self._ac[0] if self._ac else C['text']
            remaining = self._ac[1] if self._ac else C['accent_lt']
            for label, color, size in ((self._elapsed, elapsed, 13 if compact else 18),
                                       (self._total, remaining, 11 if compact else 14)):
                label.setStyleSheet(f"color:{color};font-family:'Courier New',Courier;"
                                    f"font-size:{size}px;font-weight:bold;")
        self._elide_title()

    def _elide_title(self):
        margins = self._outer.contentsMargins()
        width = self.width() - margins.left() - margins.right()
        if not self._cover.isHidden():
            width -= self._cover.width() + self._outer.spacing()
        self._title.setText(self._title.fontMetrics().elidedText(
            self._song_name, Qt.TextElideMode.ElideMiddle, max(0, width)))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._elide_title()

    def set_song(self, name: str):
        self._song_name = name
        self._elide_title()
        self._title.setToolTip(name)

    def set_cover(self, pixmap: 'QPixmap | None'):
        if pixmap is not None and not pixmap.isNull():
            self._cover.setPixmap(pixmap)
        else:
            self._cover.setPixmap(get_cover_placeholder(self.COVER_SIZE))

    def set_pos(self, frac: float, elapsed: float):
        self._seek.set_pos(frac)
        self._elapsed.setText(_fmt_mmssms(elapsed))
        self._total.setText(f"-{_fmt_mmssms(max(0.0, self._dur - elapsed))}")

    def set_duration(self, secs: int):
        self._dur = secs
        self._total.setText(f"-{_fmt_mmssms(secs)}")

    def set_state(self, state: str):
        self._state = state
        if state == 'playing':
            self._btn_playpause.set_icon('pause')
        else:
            self._btn_playpause.set_icon('play')
        if state == 'stopped':
            self._seek.set_pos(0.0)
            self._elapsed.setText(_fmt_mmssms(0.0))
            self._total.setText(f"-{_fmt_mmssms(self._dur)}")


class SFXEngine:
    """Toca efeitos de sonoplastia via sounddevice (ou pygame como fallback)."""

    _DECODE_CACHE_MAX = 64   # arquivos decodificados mantidos em memória (LRU)

    def __init__(self, size: int = 50, to_cable: bool = False):
        self._to_cable = to_cable   # saída master → também no DJMIX VIRTUAL CABLE
        self._slots: list[str | None] = [None] * size
        self._active_idx: int | None  = None
        self._active_source = None
        self._device: int | None      = None
        self._pw_node: str | None     = None
        self._pa_port: str | None     = None
        self._volume: float           = 1.0
        # sounddevice stream state
        self._stream     = None
        self._play_data  = None   # numpy float32 array (frames × channels)
        self._play_pos: int = 0
        self._lock       = threading.Lock()
        # pygame fallback
        self._active_sound = None
        # cache de PCM decodificado (path resolvido -> (data, sr)) para eliminar
        # a latência de sf.read()/disco a cada toque repetido do mesmo slot —
        # sem isso, todo clique de sonoplastia decodifica o arquivo de novo na
        # UI thread antes do som começar, o que é sentido como atraso perceptível
        self._decode_cache: 'OrderedDict[str, tuple]' = OrderedDict()

    def _decode_cached(self, path: str):
        # inclui mtime na chave para não servir áudio velho se o arquivo em disco
        # mudar entre um toque e outro (ex.: mesmo caminho, conteúdo substituído)
        key = (path, _file_mtime(path))
        cache = self._decode_cache
        hit = cache.get(key)
        if hit is not None:
            cache.move_to_end(key)
            return hit
        data, sr = sf.read(path, dtype='float32', always_2d=True)
        cache[key] = (data, sr)
        if len(cache) > self._DECODE_CACHE_MAX:
            cache.popitem(last=False)
        return data, sr

    def set_device(self, name: str) -> None:
        """Define o dispositivo de saída pelo nome (igual ao configurado em Configurações)."""
        if not name or name == 'Dispositivo padrão':
            self._device  = None
            self._pw_node = None
            self._pa_port = None
        else:
            pairs = _sd_output_devices()
            self._device  = next((idx for n, idx in pairs if n == name), None)
            self._pw_node = _PW_NODE_MAP.get(name)
            self._pa_port = _PA_PORT_MAP.get(name)

    def set_slot(self, idx: int, path: str | None):
        self._slots[idx] = path

    def get_slot(self, idx: int) -> str | None:
        return self._slots[idx]

    def set_volume(self, volume: float) -> None:
        """Ajusta ao vivo o volume do som ativo."""
        self._volume = max(0.0, min(1.0, volume))
        if self._active_sound is not None:
            try:
                self._active_sound.set_volume(self._volume)
            except Exception:
                pass

    @property
    def active_idx(self) -> int | None:
        return self._active_idx

    def stop(self):
        """Para o som ativo (sounddevice ou pygame)."""
        with self._lock:
            self._play_data = None
        if self._stream is not None:
            _close_stream_obj(self._stream)
            self._stream = None
        if self._active_sound is not None:
            try:
                self._active_sound.stop()
            except Exception:
                pass
            self._active_sound = None
        self._active_idx = None
        self._active_source = None

    def play(self, idx: int, volume: float = 1.0, *, restart: bool = False) -> float:
        """Para qualquer som ativo, toca o slot idx e retorna duração (0 se falhar)."""
        path = self._slots[idx]
        if not path:
            self.stop()
            return 0.0
        if not restart:
            self.stop()
        self._volume = max(0.0, min(1.0, volume))
        resolved = self._resolve_play_path(path)
        source = (resolved, _file_mtime(resolved), self._device)
        if restart:
            if self._active_idx == idx and self._active_source == source:
                dur = self._restart_active()
                if dur > 0:
                    return dur
            self.stop()

        # --- sounddevice (device-aware) ---
        if HAS_SD and HAS_SF:
            dur = self._play_sd(idx, resolved)
            if dur > 0:
                self._active_source = source
                return dur

        # --- pygame fallback ---
        if not HAS_PYGAME:
            return 0.0
        _ensure_pygame_mixer()
        try:
            sound = pygame.mixer.Sound(resolved)
            sound.set_volume(self._volume)
            sound.play()
            self._active_sound = sound
            self._active_idx   = idx
            self._active_source = source
            return sound.get_length()
        except Exception as e:
            print(f"SFX pygame: {e}")
            return 0.0

    def _restart_active(self) -> float:
        """Volta ao início reaproveitando a saída e o áudio já carregado."""
        if self._stream is not None:
            with self._lock:
                if self._play_data is not None:
                    self._play_pos = 0
                    return len(self._play_data) / self._stream.samplerate
        if self._active_sound is not None:
            try:
                self._active_sound.stop()
                self._active_sound.set_volume(self._volume)
                if self._active_sound.play() is not None:
                    return self._active_sound.get_length()
            except pygame.error as e:
                print(f"SFX pygame: {e}")
        return 0.0

    def _play_sd(self, idx: int, path: str) -> float:
        """Reproduz via sounddevice. Retorna duração ou 0 se falhar."""
        try:
            import numpy as np
            data, sr = self._decode_cached(path)
        except Exception as e:
            print(f"SFX sf.read: {e}")
            return 0.0

        nch = data.shape[1]
        dur = len(data) / float(sr)

        with self._lock:
            self._play_data = data
            self._play_pos  = 0

        def _cb(outdata, frames, _time, _status):
            with self._lock:
                pd = self._play_data
                if pd is None:
                    outdata[:] = 0
                    raise sd.CallbackStop()
                start = self._play_pos
                chunk = pd[start:start + frames]
                n     = len(chunk)
                vol   = self._volume
                if n > 0:
                    out_nch = outdata.shape[1]
                    if chunk.shape[1] != out_nch:
                        if chunk.shape[1] == 1:
                            chunk = np.tile(chunk, (1, out_nch))
                        else:
                            chunk = chunk[:, :out_nch]
                    outdata[:n] = chunk * vol
                    if n < frames:
                        outdata[n:] = 0
                else:
                    outdata[:] = 0
                self._play_pos = start + n
                if n < frames:
                    self._play_data = None
                    raise sd.CallbackStop()

        kwargs: dict = dict(samplerate=int(sr), channels=nch,
                            dtype='float32', callback=_cb)
        if self._device is not None:
            kwargs['device'] = self._device
        try:
            stream = _open_output_stream(kwargs, self._pw_node, self._pa_port,
                                         to_cable=self._to_cable)
        except Exception:
            try:
                kwargs.pop('device', None)
                stream = _open_output_stream(kwargs, to_cable=self._to_cable)
            except Exception as e:
                print(f"SFX sd.OutputStream: {e}")
                with self._lock:
                    self._play_data = None
                return 0.0

        self._stream     = stream
        self._active_idx = idx
        return dur

    # Formatos que pygame.mixer.Sound não consegue tocar de forma confiável
    # (SDL_mixer não tem codec nativo) — sempre converte para WAV em cache.
    _NEEDS_CONVERSION = {'.wma', '.m4a', '.aac', '.opus'}

    def _resolve_play_path(self, path: str) -> str:
        """Retorna o path a ser carregado pelo pygame: o original se for um
        formato nativo e sem trim, ou um WAV em cache (recortado + fade)."""
        trim = SFX_TRIM.get(path, DEFAULT_SFX_TRIM)
        ext  = Path(path).suffix.lower()
        needs_conversion = ext in self._NEEDS_CONVERSION
        needs_processing = _sfx_trim_needs_processing(trim)

        if not needs_processing and not needs_conversion:
            return path
        if not (HAS_SF or HAS_AV or HAS_FFMPEG):
            return path
        try:
            mtime  = _file_mtime(path)
            key    = _sfx_cache_key(path, mtime, trim['in'], trim['out'],
                                     trim['fade_in'], trim['fade_out'])
            cached = SFX_CACHE_DIR / f"{key}.wav"
            if not cached.exists():
                wav_bytes = _render_sfx_segment(
                    path, trim['in'], trim['out'], trim['fade_in'], trim['fade_out'])
                SFX_CACHE_DIR.mkdir(parents=True, exist_ok=True)
                tmp = cached.with_name(cached.name + f'.tmp-{os.getpid()}-{threading.get_ident()}')
                tmp.write_bytes(wav_bytes)
                os.replace(tmp, cached)
            return str(cached)
        except Exception as e:
            print(f"SFX render: {e}")
            return path


# ── Settings Dialog ───────────────────────────────────────────────────────────
class MusicSearchDialog(QDialog):
    sig_play = pyqtSignal(str)
    sig_add  = pyqtSignal(str, int)   # path, índice global do painel
    sig_sfx  = pyqtSignal(str, int)   # path, índice do slot SFX
    sig_deck = pyqtSignal(str, int)   # path, índice do slot Play Deck (0-127)

    MAX_RESULTS = 300
    MAX_SCAN_FILES = 300000   # limite de segurança (ex: apontar sem querer pra unidade inteira)
    MIN_SEARCH_CHARS = 2      # abaixo disso não filtra — evita varrer a lista à toa a cada letra
    SEARCH_SLICE_SECONDS = 0.002

    def __init__(self, music_folder: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle('Buscar Música')
        self.setWindowModality(Qt.WindowModality.NonModal)
        self.resize(640, 520)
        self._playlist_names: list[str] = []
        self._sfx_names:  list[str] = [''] * 50
        self._deck_names: list[str] = [''] * 128
        self.setStyleSheet(f"background:{C['bg']};color:{C['text']};")
        self._folder     = music_folder
        self._all_files: list[str] = []
        self._all_entries: list[tuple[str, str, str, str]] = []  # caminho, nome, chave original e caminho normalizado
        self._display_names: dict[str, tuple[str, str]] = {}
        self._scan_result: list | None = None   # preenchido pela thread, lido pelo timer
        self._scan_progress: tuple[int, int] = (0, 0)   # (feitos, total) — idem

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 18)
        root.setSpacing(10)

        title = QLabel('BUSCAR MÚSICA')
        title.setStyleSheet(
            f"color:{C['accent_lt']};font-size:14px;font-weight:bold;letter-spacing:2px;")
        root.addWidget(title)

        self._folder_lbl = QLabel(f'Pasta: {music_folder or "(não configurada em ⚙ CONFIG.)"}')
        self._folder_lbl.setStyleSheet(f"color:{C['text_dim']};font-size:10px;")
        root.addWidget(self._folder_lbl)

        self._search_edit = QLineEdit()
        self._search_edit.setPlaceholderText('Digite o nome da música...')
        self._search_edit.setFixedHeight(36)
        self._search_edit.setStyleSheet(f"""
            QLineEdit{{
                background:{C['panel']};border:1px solid {C['border2']};
                border-radius:5px;color:{C['text']};padding:6px 10px;font-size:13px;
            }}
            QLineEdit:focus{{border-color:{C['accent_lt']};}}
        """)
        # busca ao vivo (filtra conforme digita) — Enter só ativa o item já
        # selecionado na lista, não dispara uma nova busca
        self._search_edit.textChanged.connect(self._on_search_text_changed)
        self._search_edit.returnPressed.connect(self._play_selected)

        # mesma paleta do STOP da sonoplastia — padroniza a cor de "limpar/parar"
        # em todo o layout, em vez de cada tela inventar seu próprio vermelho
        _stop_bg, _stop_hover, _stop_border, _stop_fg = (
            ('#fbe0e0', '#f6c9c9', '#e6432a', '#c62828') if THEME_IS_LIGHT else
            ('#5a0000', '#7a0000', '#aa0000', '#ff4444')
        )
        self._btn_clear_search = QPushButton('  LIMPAR')
        self._btn_clear_search.setIcon(_flat_icon('x', 12, _stop_fg))
        self._btn_clear_search.setIconSize(QSize(12, 12))
        self._btn_clear_search.setToolTip('Limpar busca')
        self._btn_clear_search.setFixedHeight(36)
        self._btn_clear_search.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._btn_clear_search.setStyleSheet(
            f"QPushButton{{background:{_stop_bg};color:{_stop_fg};"
            f"border:1px solid {_stop_border};border-radius:5px;"
            f"font-size:12px;font-weight:bold;padding:0 16px;}}"
            f"QPushButton:hover{{background:{_stop_hover};border-color:{_stop_fg};}}")
        self._btn_clear_search.clicked.connect(self._reset_search_ui)

        search_row = QHBoxLayout()
        search_row.setSpacing(8)
        search_row.addWidget(self._search_edit, 1)
        search_row.addWidget(self._btn_clear_search)
        root.addLayout(search_row)

        # debounce: evita varrer a lista de arquivos a cada tecla — só filtra
        # ~150ms depois que o usuário parar de digitar
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(150)
        self._search_timer.timeout.connect(self._do_search)
        self._result_timer = QTimer(self)
        self._result_timer.setSingleShot(True)
        self._result_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._result_timer.setInterval(4)
        self._result_timer.timeout.connect(self._continue_search)
        self._search_rows = None

        self._status_lbl = QLabel('Aguardando...')
        self._status_lbl.setStyleSheet(f"color:{C['text_dim']};font-size:10px;")
        root.addWidget(self._status_lbl)

        self._progress_bar = QProgressBar()
        self._progress_bar.setFixedHeight(6)
        self._progress_bar.setTextVisible(False)
        self._progress_bar.setStyleSheet(f"""
            QProgressBar{{background:{C['panel']};border:none;border-radius:3px;}}
            QProgressBar::chunk{{background:{C['accent_lt']};border-radius:3px;}}
        """)
        self._progress_bar.setVisible(False)
        root.addWidget(self._progress_bar)

        self._list = QListWidget()
        self._list.setUniformItemSizes(True)
        self._list.setStyleSheet(f"""
            QListWidget{{
                background:{C['panel']};border:1px solid {C['border']};
                border-radius:5px;color:{C['text']};font-size:14px;outline:none;
            }}
            QListWidget::item{{padding:8px 12px;border-bottom:1px solid {C['border']};}}
            QListWidget::item:selected{{background:{C['sel']};color:white;}}
            QListWidget::item:hover{{background:{C['hover']};color:{C['text']};}}
            QListWidget::item:selected:hover{{background:{C['sel']};color:white;}}
        """)
        self._list.itemDoubleClicked.connect(self._on_item_activated)
        self._list.itemActivated.connect(self._on_item_activated)
        self._list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._list.customContextMenuRequested.connect(self._ctx_menu)
        root.addWidget(self._list, 1)

        # ↓/↑ no campo de busca passa o foco pra lista e já navega; digitar ou
        # apagar com a lista focada volta pro campo de busca (ver eventFilter)
        self._search_edit.installEventFilter(self)
        self._list.installEventFilter(self)

        hint = QLabel('Duplo clique ou Enter para tocar  ·  ↓/↑ navega os resultados  ·  '
                      'Botão direito para adicionar à playlist')
        hint.setStyleSheet(f"color:{C['text_dim']};font-size:10px;")
        root.addWidget(hint)

        # Timer polling: evita emitir sinal cross-thread (mais seguro no Windows/PyQt6)
        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(200)
        self._poll_timer.timeout.connect(self._check_scan)

        if music_folder and Path(music_folder).is_dir():
            self._start_scan(music_folder)
        else:
            self._status_lbl.setText(
                'Pasta não configurada. Defina em ⚙ CONFIG. e reabra a busca.')

    def set_folder(self, folder: str):
        self._search_timer.stop()
        self._cancel_search_rows()
        self._folder = folder
        self._folder_lbl.setText(f'Pasta: {folder or "(não configurada)"}')
        self._all_files = []
        self._all_entries = []
        self._scan_result = None
        self._list.clear()
        if folder and Path(folder).is_dir():
            self._start_scan(folder)
        else:
            self._status_lbl.setText('Pasta inválida.')

    def _start_scan(self, folder: str):
        self._scan_result = None
        self._scan_progress = (0, 0)
        self._status_lbl.setText('Buscando arquivos...')
        self._progress_bar.setRange(0, 0)   # indeterminada até saber o total
        self._progress_bar.setVisible(True)
        self._list.clear()

        def _scan():
            results = []
            truncated = False
            try:
                for p in Path(folder).rglob('*'):
                    try:
                        if p.is_file() and p.suffix.lower() in AUDIO_EXTENSIONS:
                            results.append(str(p))
                            if len(results) >= self.MAX_SCAN_FILES:
                                truncated = True
                                break
                    except Exception:
                        continue
            except Exception:
                pass
            try:
                results.sort(key=lambda x: Path(x).name.lower())
            except Exception:
                pass

            # Monta as chaves de busca aqui (thread em segundo plano) — ler o
            # artista dos metadados é I/O de disco por arquivo; fazer isso na
            # thread principal (como estava) trava a UI enquanto lê milhares
            # de arquivos, especialmente em HD. Reporta progresso real (feito/
            # total) pra tela não parecer travada nesse meio tempo.
            total = len(results)
            self._scan_progress = (0, total)
            entries = []
            artist_batch: list[tuple[str, str, float]] = []
            for i, p in enumerate(results):
                disp   = Path(p).stem.upper()
                artist = get_artist(p)
                key    = _normalize(Path(p).name + ' ' + artist)
                entries.append((p, disp, key, os.path.normcase(p)))
                artist_batch.append((p, artist, _file_mtime(p)))
                if i % 20 == 0 or i == total - 1:
                    self._scan_progress = (i + 1, total)

            # Salva no banco pra próxima execução do app não precisar reler
            # os metadados de arquivos já vistos (só grava uma vez, em lote).
            try:
                DB.save_artist_cache(artist_batch)
            except Exception:
                pass

            self._scan_result = (results, entries, truncated)   # escrita atômica, lida pelo timer

        threading.Thread(target=_scan, daemon=True).start()
        self._poll_timer.start()

    def _check_scan(self):
        done, total = self._scan_progress
        if total > 0:
            if self._progress_bar.maximum() != total:
                self._progress_bar.setRange(0, total)
            self._progress_bar.setValue(done)
            self._status_lbl.setText(f'Lendo metadados... {done}/{total}')

        if self._scan_result is None:
            return
        self._poll_timer.stop()
        self._progress_bar.setVisible(False)
        paths, entries, truncated = self._scan_result
        self._scan_result = None
        self._all_files = paths
        self._all_entries = entries

        n = len(entries)
        if n == 0:
            self._status_lbl.setText('Nenhum arquivo de áudio encontrado nessa pasta.')
        else:
            msg = (f'{n} arquivo{"s" if n != 1 else ""} encontrado{"s" if n != 1 else ""}'
                   ' — digite para buscar')
            if truncated:
                msg = (f'⚠ Limite de {self.MAX_SCAN_FILES} arquivos atingido — pode haver mais '
                       'músicas na pasta que não foram listadas.')
            self._status_lbl.setText(msg)
            self._search_edit.setFocus()
            if len(self._search_edit.text().strip()) >= self.MIN_SEARCH_CHARS:
                self._do_search()

    def _on_search_text_changed(self, text: str):
        """Debounce da busca ao vivo. Campo vazio (ex.: apagou tudo com
        Backspace) limpa a lista de resultados, igual ao botão '✕' — em vez
        de mostrar tudo de novo. Abaixo de MIN_SEARCH_CHARS também não filtra,
        pra não varrer a lista inteira a troco de nada."""
        term = text.strip()
        self._cancel_search_rows()
        self._list.clear()
        if not term:
            self._search_timer.stop()
            self._clear_results()
            return
        if len(term) < self.MIN_SEARCH_CHARS:
            self._search_timer.stop()
            self._status_lbl.setText(f'Digite ao menos {self.MIN_SEARCH_CHARS} caracteres...')
            return
        self._search_timer.start()

    def _clear_results(self):
        """Limpa só a lista de resultados e a mensagem de status — não mexe
        no campo de busca (usado pelo texto vazio e por _reset_search_ui)."""
        self._list.clear()
        n = len(self._all_entries)
        if n > 0:
            self._status_lbl.setText(
                f'{n} arquivo{"s" if n != 1 else ""} encontrado{"s" if n != 1 else ""}'
                ' — digite para buscar')

    def _do_search(self):
        self._cancel_search_rows()
        text = self._search_edit.text().strip()
        if not self._all_entries or len(text) < self.MIN_SEARCH_CHARS:
            return
        self._list.clear()
        self._status_lbl.setText('Buscando…')
        self._search_rows = self._iter_search_rows(_search_matcher(text))
        self._continue_search()

    def _cancel_search_rows(self):
        self._result_timer.stop()
        self._search_rows = None

    def _iter_search_rows(self, matches):
        seen_names = set()
        for path, disp, key, path_key in self._all_entries:
            name, normalized = self._display_names.get(path_key, (disp, ''))
            if matches(key) or (normalized and matches(normalized)):
                dedup_key = name.strip().casefold()
                if dedup_key not in seen_names:
                    seen_names.add(dedup_key)
                    yield name, path
                    continue
            yield None

    def _continue_search(self):
        if self._search_rows is None:
            return
        # Devolve o controle entre lotes, mesmo quando poucas faixas batem.
        # O callback de áudio em Python precisa conseguir executar nesse intervalo.
        deadline = time.perf_counter() + self.SEARCH_SLICE_SECONDS
        for row in self._search_rows:
            if row is not None:
                name, path = row
                item = QListWidgetItem(name)
                item.setData(Qt.ItemDataRole.UserRole, path)
                self._list.addItem(item)
                if self._list.count() == 1:
                    self._list.setCurrentRow(0)
                if self._list.count() >= self.MAX_RESULTS:
                    break
            if time.perf_counter() >= deadline:
                self._result_timer.start()
                return

        self._search_rows = None
        shown = self._list.count()
        total = len(self._all_entries)
        if shown >= self.MAX_RESULTS and shown < total:
            self._status_lbl.setText(f'Mostrando {shown} de {total} — refine a busca')
        else:
            self._status_lbl.setText(
                f'{shown} resultado{"s" if shown != 1 else ""} de {total} arquivos')

    def _reset_search_ui(self):
        """Volta ao estado inicial: campo e lista vazios
        (usado ao reabrir o diálogo e pelo botão '✕' de limpar busca)."""
        self._search_timer.stop()
        self._cancel_search_rows()
        self._search_edit.blockSignals(True)
        self._search_edit.clear()
        self._search_edit.blockSignals(False)
        self._clear_results()
        self._search_edit.setFocus()

    def showEvent(self, event):
        super().showEvent(event)
        self._display_names = {
            os.path.normcase(path): (name, _normalize(name))
            for path, name in DB.get_track_names().items() if name
        }
        self._reset_search_ui()

    def hideEvent(self, event):
        self._search_timer.stop()
        self._cancel_search_rows()
        super().hideEvent(event)

    def set_track_name(self, path: str, name: str):
        self._display_names[os.path.normcase(path)] = name, _normalize(name)
        if self.isVisible() and len(self._search_edit.text().strip()) >= self.MIN_SEARCH_CHARS:
            self._cancel_search_rows()
            self._search_timer.start()

    def eventFilter(self, obj, event):
        from PyQt6.QtCore import QEvent
        if event.type() != QEvent.Type.KeyPress:
            return super().eventFilter(obj, event)
        key = event.key()
        if obj is self._search_edit:
            if key in (Qt.Key.Key_Down, Qt.Key.Key_Up) and self._list.count() > 0:
                row = self._list.currentRow()
                if key == Qt.Key.Key_Down:
                    new_row = min(row + 1, self._list.count() - 1) if row >= 0 else 0
                else:
                    new_row = max(row - 1, 0) if row >= 0 else 0
                self._list.setCurrentRow(new_row)
                self._list.setFocus()
                return True
        elif obj is self._list:
            # digitar (ou apagar) com a lista focada volta pro campo de busca,
            # em vez de disparar a busca incremental padrão do QListWidget
            if key == Qt.Key.Key_Backspace:
                self._search_edit.setFocus()
                self._search_edit.backspace()
                return True
            text = event.text()
            mods = event.modifiers()
            if (text and text.isprintable()
                    and not (mods & (Qt.KeyboardModifier.ControlModifier
                                      | Qt.KeyboardModifier.AltModifier))):
                self._search_edit.setFocus()
                self._search_edit.insert(text)
                return True
        return super().eventFilter(obj, event)

    def set_playlists(self, names: list[str]):
        self._playlist_names = names

    def set_sfx_names(self, names: list[str]):
        self._sfx_names = names

    def set_deck_names(self, names: list[str]):
        self._deck_names = names

    def _ctx_menu(self, pos):
        item = self._list.itemAt(pos)
        if not item:
            return
        path = item.data(Qt.ItemDataRole.UserRole)
        if not path:
            return
        menu = QMenu(self)
        menu.setStyleSheet(f"""
            QMenu{{background:{C['panel2']};border:1px solid {C['border2']};
                   color:{C['text']};padding:4px;}}
            QMenu::item{{padding:6px 18px;border-radius:3px;font-size:13px;}}
            QMenu::item:selected{{background:{C['sel']};color:#ffffff;}}
            QMenu::separator{{height:1px;background:{C['border2']};margin:3px 0;}}
        """)
        def _trunc(s: str, n: int = 28) -> str:
            return s if len(s) <= n else s[:n - 1] + '…'

        act_play = menu.addAction('▶  Tocar agora')
        menu.addSeparator()
        add_actions = []
        for i, name in enumerate(self._playlist_names):
            add_actions.append((menu.addAction(f'+ Adicionar a  {_trunc(name)}'), i))
        menu.addSeparator()
        sfx_actions  = []
        deck_actions = []
        mnu_style = f"""
            QMenu{{background:{C['panel2']};border:1px solid {C['border2']};
                   color:{C['text']};padding:4px;}}
            QMenu::item{{padding:6px 18px;border-radius:3px;font-size:13px;}}
            QMenu::item:selected{{background:{C['sel']};color:#ffffff;}}
            QMenu::separator{{height:1px;background:{C['border2']};margin:3px 0;}}
        """
        for tab_i, tab_letter in enumerate('ABCDE'):
            sub = menu.addMenu(f'Sonoplastia {tab_letter}')
            sub.setStyleSheet(mnu_style)
            for local in range(10):
                abs_i = tab_i * 10 + local
                label = _trunc(self._sfx_names[abs_i]) if self._sfx_names[abs_i] else '— vazio —'
                sfx_actions.append((sub.addAction(f'{tab_letter}{(local+1)%10}  [{label}]'), abs_i))
        for pg in range(2):
            sub = menu.addMenu(f'Play Deck {pg + 1}')
            sub.setStyleSheet(mnu_style)
            base = pg * 64
            for i in range(64):
                abs_i = base + i
                label = _trunc(self._deck_names[abs_i]) if self._deck_names[abs_i] else '— vazio —'
                deck_actions.append((sub.addAction(f'{abs_i + 1}  [{label}]'), abs_i))
        action = menu.exec(self._list.viewport().mapToGlobal(pos))
        if action == act_play:
            self.sig_play.emit(path)
        else:
            for act, idx in add_actions:
                if action == act:
                    self.sig_add.emit(path, idx)
                    return
            for act, idx in sfx_actions:
                if action == act:
                    self.sig_sfx.emit(path, idx)
                    return
            for act, idx in deck_actions:
                if action == act:
                    self.sig_deck.emit(path, idx)
                    return

    def _on_item_activated(self, item):
        if item:
            path = item.data(Qt.ItemDataRole.UserRole)
            if path:
                self.sig_play.emit(path)

    def _play_selected(self):
        self._on_item_activated(self._list.currentItem())


class LayoutPickerBtn(QPushButton):
    """Miniatura de layout: canvas escuro + células sólidas + legenda."""
    BW, BH  = 116, 94   # tamanho total do botão
    PAD     = 10         # margem interna
    GAP     = 3          # espaço entre células
    LBL_H   = 20         # altura da legenda na base

    def __init__(self, cols: int, rows: int, parent=None):
        super().__init__(parent)
        self._cols = cols
        self._rows = rows
        self.setCheckable(True)
        self.setFixedSize(self.BW, self.BH)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._apply_style()

    def _apply_style(self):
        checked = self.isChecked()
        border  = f"2px solid {C['accent']}" if checked else f"1px solid {C['border2']}"
        if checked:
            bg = '#e3f7ea' if THEME_IS_LIGHT else '#0c1e14'
        else:
            bg = C['panel']
        hover   = '' if checked else (
            f"QPushButton:hover {{ background: {C['hover']};"
            f" border: 1px solid {C['accent_lt']}; }}")
        self.setStyleSheet(
            f"QPushButton {{ background:{bg}; border:{border};"
            f" border-radius:10px; }}" + hover)

    def setChecked(self, v):
        super().setChecked(v)
        self._apply_style()

    def paintEvent(self, ev):
        super().paintEvent(ev)

        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        checked = self.isChecked()

        # ── canvas da grade ────────────────────────────────────────────
        # Usa a largura REAL do widget (self.width()), não a constante BW —
        # o botão renderiza mais largo do que BW assume (confirmado num
        # print: sobra bem mais espaço à direita do canvas que à esquerda),
        # então desenhar com base em BW deixa o conteúdo fixo à esquerda
        # com a folga toda do lado direito.
        bw = self.width()
        cw = bw - self.PAD * 2 - 16
        cx = (bw - cw) // 2
        cy = self.PAD
        ch = self.BH - self.PAD * 2 - self.LBL_H

        # fundo do canvas — segue o tema, não fica escuro fixo dentro de um
        # botão claro
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(C['panel2'] if THEME_IS_LIGHT else '#0e1720'))
        p.drawRoundedRect(cx, cy, cw, ch, 5, 5)

        # células
        if checked:
            cell_color = QColor('#00cc55')
        else:
            cell_color = QColor(C['border2'] if THEME_IS_LIGHT else '#2e4860')
        cell_w = cw / self._cols
        cell_h = ch / self._rows

        p.setBrush(cell_color)
        for r in range(self._rows):
            for c in range(self._cols):
                x = cx + int(c * cell_w) + self.GAP
                y = cy + int(r * cell_h) + self.GAP
                w = max(1, int(cell_w) - self.GAP * 2)
                h = max(1, int(cell_h) - self.GAP * 2)
                p.drawRoundedRect(x, y, w, h, 2, 2)

        # ── legenda ────────────────────────────────────────────────────
        # logo abaixo do canvas, com a mesma margem (PAD) usada em cima —
        # antes ficava colada na borda inferior, sem espaço embaixo
        lbl_y = cy + ch
        p.setPen(QColor(C['accent'] if checked else C['text_dim']))
        font = QFont('Roboto', 9, QFont.Weight.Bold if checked else QFont.Weight.Normal)
        p.setFont(font)
        p.drawText(0, lbl_y, bw, self.LBL_H,
                   Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter,
                   f'{self._cols} × {self._rows}')
        p.end()


class ShortcutsDialog(QDialog):
    _COL1 = [
        ('SAÍDA PRINCIPAL', [
            ('Enter',           'Tocar música selecionada'),
            ('Duplo clique',    'Tocar música'),
            ('Espaço',          'Play / Pause'),
            ('←  →',            'Retroceder / Avançar 2s'),
            ('F1 – F6',         'Acionar CUE 1–6'),
            ('Ctrl+F',          'Buscar música'),
        ]),
        ('PRÉ ESCUTA', [
            ('Ctrl+P',          'Alternar aba Saída / Pré-escuta'),
            ('Ctrl+Enter',      'Pré-escutar música selecionada'),
            ('Ctrl+Duplo clique','Pré-escutar música'),
            ('Ctrl+Espaço',     'Play / Pause pré-escuta'),
            ('Ctrl+←  Ctrl+→',  'Retroceder / Avançar 2s'),
        ]),
        ('JANELA CUE (SONOPLASTIA)', [
            ('Espaço',          'Play / Pause'),
            ('←  →',            'Retroceder / Avançar 2s'),
            ('F1 – F6',         'Definir / ir para CUE 1–6'),
        ]),
    ]
    _COL2 = [
        ('PLAYLISTS  (aba atual)', [
            ('Ctrl+1 – Ctrl+9', 'Focar playlist 1–9'),
            ('Ctrl+Alt+0',      'Focar playlist 10'),
            ('Ctrl+Alt+1',      'Focar playlist 11'),
            ('Ctrl+Alt+2',      'Focar playlist 12'),
            ('↑  ↓',            'Navegar nas músicas'),
            ('Ctrl+A',          'Selecionar todas as músicas'),
            ('Delete',          'Remover música(s) selecionada(s)'),
            ('Digitar',         'Filtrar músicas da playlist ativa'),
            ('Esc',             'Limpar filtro da playlist ativa'),
        ]),
        ('ABAS', [
            ('Alt+1 – Alt+8',   'Mudar para aba 1–8'),
            ('Clique direito na aba', 'Selecionar layout da aba'),
        ]),
    ]

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle('Atalhos do Teclado')
        self.setModal(True)
        self.setStyleSheet(f"""
            QDialog{{background:{C['bg']};color:{C['text']};}}
            QLabel{{color:{C['text']};}}
        """)
        root = QVBoxLayout(self)
        root.setSpacing(8)
        root.setContentsMargins(20, 16, 20, 16)

        title = QLabel('ATALHOS DO TECLADO')
        title.setStyleSheet(f"font-size:13px;font-weight:bold;color:{C['accent_lt']};letter-spacing:2px;")
        root.addWidget(title)

        sep = QWidget(); sep.setFixedHeight(1)
        sep.setStyleSheet(f"background:{C['border2']};")
        root.addWidget(sep)
        root.addSpacing(2)

        cols = QHBoxLayout()
        cols.setSpacing(20)

        key_ss = (f"background:{C['panel2']};color:{C['accent_lt']};"
                  f"border:1px solid {C['border2']};border-radius:4px;"
                  "font-size:10px;font-weight:bold;font-family:monospace;"
                  "padding:2px 6px;")
        grp_ss = (f"font-size:9px;font-weight:bold;color:{C['text_dim']};"
                  "letter-spacing:1px;margin-top:4px;")
        desc_ss = f"font-size:11px;color:{C['text']};"

        for col_groups in (self._COL1, self._COL2):
            col = QVBoxLayout()
            col.setSpacing(4)
            for group_name, shortcuts in col_groups:
                grp_lbl = QLabel(group_name)
                grp_lbl.setStyleSheet(grp_ss)
                col.addWidget(grp_lbl)
                for key, desc in shortcuts:
                    row = QHBoxLayout()
                    row.setSpacing(8)
                    key_lbl = QLabel(key)
                    key_lbl.setFixedWidth(130)
                    key_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                    key_lbl.setStyleSheet(key_ss)
                    desc_lbl = QLabel(desc)
                    desc_lbl.setStyleSheet(desc_ss)
                    row.addWidget(key_lbl)
                    row.addWidget(desc_lbl, 1)
                    col.addLayout(row)
            col.addStretch()
            cols.addLayout(col, 1)

        root.addLayout(cols)
        root.addSpacing(4)

        btn_close = QPushButton('Fechar')
        btn_close.setFixedHeight(30)
        btn_close.setStyleSheet(f"""
            QPushButton{{background:{C['panel2']};color:{C['text']};
                border:1px solid {C['border2']};border-radius:5px;
                font-size:11px;font-weight:bold;padding:0 20px;}}
            QPushButton:hover{{background:{C['hover']};color:{C['accent_lt']};
                border-color:{C['accent_lt']};}}
        """)
        btn_close.clicked.connect(self.accept)
        root.addWidget(btn_close, alignment=Qt.AlignmentFlag.AlignRight)


class _ThemeDialog(QDialog):
    """Escolhe o preset de tema (layout) do app. A troca é aplicada ao reiniciar."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle('Tema')
        self.setModal(True)
        self.setMinimumWidth(340)
        self.setStyleSheet(f"""
            QDialog{{background:{C['bg']};color:{C['text']};}}
            QLabel{{color:{C['text']};}}
        """)
        self._current = DB.get_settings().get('theme', 'bpm')

        root = QVBoxLayout(self)
        root.setSpacing(10)
        root.setContentsMargins(24, 20, 24, 20)

        title = QLabel('TEMA')
        title.setStyleSheet(f"font-size:13px;font-weight:bold;color:{C['accent_lt']};letter-spacing:2px;")
        root.addWidget(title)

        sep = QWidget(); sep.setFixedHeight(1)
        sep.setStyleSheet(f"background:{C['border2']};")
        root.addWidget(sep)
        root.addSpacing(4)

        info = QLabel('Escolha o visual do app. A mudança é aplicada ao reiniciar.')
        info.setWordWrap(True)
        info.setStyleSheet(f"color:{C['text_dim']};font-size:11px;")
        root.addWidget(info)
        root.addSpacing(4)

        self._btns: dict[str, QPushButton] = {}
        for key, label in THEME_LABELS.items():
            btn = QPushButton(label)
            btn.setFixedHeight(40)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            btn.clicked.connect(lambda _, k=key: self._select(k))
            self._btns[key] = btn
            root.addWidget(btn)
        self._refresh_btns()

        root.addSpacing(8)
        btn_close = QPushButton('Fechar')
        btn_close.setFixedHeight(32)
        btn_close.setStyleSheet(f"""
            QPushButton{{background:{C['panel2']};color:{C['text']};
                border:1px solid {C['border2']};border-radius:5px;
                font-size:11px;font-weight:bold;padding:0 20px;}}
            QPushButton:hover{{background:{C['hover']};color:{C['accent_lt']};
                border-color:{C['accent_lt']};}}
        """)
        btn_close.clicked.connect(self.accept)
        root.addWidget(btn_close, alignment=Qt.AlignmentFlag.AlignRight)

    def _refresh_btns(self) -> None:
        for key, btn in self._btns.items():
            if key == self._current:
                btn.setStyleSheet(f"""
                    QPushButton{{background:{C['accent']};color:white;
                        border:2px solid {C['accent_lt']};border-radius:6px;
                        font-size:12px;font-weight:bold;}}
                """)
            else:
                btn.setStyleSheet(f"""
                    QPushButton{{background:{C['panel2']};color:{C['text']};
                        border:2px solid {C['border2']};border-radius:6px;
                        font-size:12px;font-weight:bold;}}
                    QPushButton:hover{{border-color:{C['accent_lt']};}}
                """)

    def _select(self, key: str) -> None:
        if key == self._current:
            return
        DB.set_setting('theme', key)
        self._current = key
        self._refresh_btns()

        msg = QMessageBox(self)
        msg.setWindowTitle('Tema alterado')
        msg.setText(f'Tema "{THEME_LABELS[key]}" salvo. Reinicie o app para aplicar.')
        msg.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        msg.button(QMessageBox.StandardButton.Yes).setText('Reiniciar agora')
        msg.button(QMessageBox.StandardButton.No).setText('Depois')
        msg.setDefaultButton(QMessageBox.StandardButton.No)
        msg.setStyleSheet(f"""
            QMessageBox{{background:{C['bg']};color:{C['text']};}}
            QLabel{{color:{C['text']};font-size:13px;}}
            QPushButton{{background:{C['panel']};color:{C['text']};
                border:1px solid {C['border2']};border-radius:5px;
                font-size:12px;padding:5px 18px;min-width:70px;}}
            QPushButton:hover{{background:{C['hover']};border-color:{C['accent_lt']};}}
            QPushButton:default{{background:{C['accent']};color:#fff;border:none;font-weight:bold;}}
        """)
        if msg.exec() == QMessageBox.StandardButton.Yes:
            parent = self.parent()
            self.accept()
            if parent is not None and hasattr(parent, '_restart_app'):
                parent._restart_app()


class LayoutDialog(QDialog):
    # todos os layouts disponíveis, em ordem (3 por linha no grid)
    ALL_LAYOUTS = [
        (1, 1), (2, 1), (3, 1),
        (4, 1), (5, 1), (6, 1),
        (7, 1), (2, 2), (3, 2),
        (4, 2), (3, 3), (4, 3),
    ]

    def __init__(self, current_cols: int, current_rows: int, parent=None):
        super().__init__(parent)
        self.setWindowTitle('Layout das Playlists')
        self.setModal(True)
        self.setFixedSize(520, 530)
        self.setStyleSheet(f"background:{C['bg']};color:{C['text']};")
        self._cols = current_cols
        self._rows = current_rows
        self._btns: list[LayoutPickerBtn] = []

        root = QVBoxLayout(self)
        root.setContentsMargins(30, 26, 30, 26)
        root.setSpacing(0)

        title = QLabel('LAYOUT DAS PLAYLISTS')
        title.setStyleSheet(
            f"color:{C['accent_lt']};font-size:13px;"
            f"font-weight:bold;letter-spacing:3px;")
        root.addWidget(title)
        root.addSpacing(10)

        sep = QFrame()
        sep.setFrameShape(QFrame.Shape.HLine)
        sep.setFixedHeight(1)
        sep.setStyleSheet(f"background:{C['border2']};border:none;")
        root.addWidget(sep)
        root.addSpacing(20)

        grid = QGridLayout()
        grid.setSpacing(14)
        grid.setContentsMargins(0, 0, 0, 0)
        for i, (cols, rows) in enumerate(self.ALL_LAYOUTS):
            btn = LayoutPickerBtn(cols, rows, self)
            btn.setChecked(cols == current_cols and rows == current_rows)
            btn.clicked.connect(lambda _, c=cols, r=rows: self._pick(c, r))
            self._btns.append(btn)
            grid.addWidget(btn, i // 3, i % 3)
        root.addLayout(grid)
        root.addStretch()

    def _pick(self, cols: int, rows: int):
        self._cols = cols
        self._rows = rows
        for btn in self._btns:
            btn.setChecked(btn._cols == cols and btn._rows == rows)
            btn.update()
        self.accept()

    def chosen(self) -> tuple[int, int]:
        return self._cols, self._rows


class _FlatBtn(QPushButton):
    """Botão flat padronizado com ícone geométrico.
    kind: 'export' | 'import' | 'reset_all' | 'update'
    """
    # (background, hover, borda, ícone, texto) — por modo, pra não virar um
    # retângulo quase preto dentro de um diálogo de fundo claro.
    _THEMES_BY_MODE = {
        'dark': {
            'export':       ('#0d2a1a', '#163520', '#1a6632', '#00cc55', '#ccffdd'),
            'import':       ('#0d1a2a', '#132035', '#1a3366', '#4499ff', '#cce0ff'),
            'reset_all':    ('#2a0a0a', '#380e0e', '#8b0000', '#ff4444', '#ffcccc'),
            'update':       ('#1e0d2a', '#281035', '#4d1a66', '#aa66ff', '#e8ccff'),
        },
        'claro': {
            'export':       ('#e3f7ea', '#d0f0dc', '#1a6632', '#0a8a3d', '#0a5c29'),
            'import':       ('#e3edfb', '#d2e3f9', '#1a3366', '#1464b4', '#0d3d73'),
            'reset_all':    ('#fbe3e3', '#f8d0d0', '#8b0000', '#c62828', '#7a1414'),
            'update':       ('#efe3fb', '#e6d2f8', '#4d1a66', '#7a3fc4', '#4a2170'),
        },
    }

    @property
    def _THEMES(self):
        return self._THEMES_BY_MODE['claro' if THEME_IS_LIGHT else 'dark']

    def __init__(self, kind: str, label: str, parent=None):
        super().__init__(parent)
        self._kind    = kind
        self._label   = label
        self._hovered = False
        self.setFixedHeight(36)
        font = self.font()
        font.setPointSize(10)
        font.setBold(True)
        font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 1)
        from PyQt6.QtGui import QFontMetrics
        self.setMinimumWidth(QFontMetrics(font).horizontalAdvance(label.upper()) + 12 + 16 + 10 + 14)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)

    def event(self, ev):
        t = ev.type()
        if t == t.HoverEnter:
            self._hovered = True;  self.update()
        elif t == t.HoverLeave:
            self._hovered = False; self.update()
        return super().event(ev)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()

        base_bg, hover_bg, border_c, icon_c, text_c = (
            QColor(v) for v in self._THEMES[self._kind])

        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(hover_bg if self._hovered else base_bg)
        p.drawRoundedRect(0, 0, w, h, 6, 6)
        p.setPen(QPen(border_c, 1))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(1, 1, w - 2, h - 2, 5, 5)

        ix, iy, sz = 12, (h - 16) // 2, 16
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(icon_c))

        if self._kind == 'export':
            p.drawRect(ix + 6, iy + 6, 4, 7)
            p.drawPolygon(QPoint(ix + 8, iy), QPoint(ix + 2, iy + 8), QPoint(ix + 14, iy + 8))
            p.drawRect(ix, iy + 13, 16, 3)
        elif self._kind == 'import':
            p.drawRect(ix, iy, 16, 3)
            p.drawRect(ix + 6, iy + 3, 4, 7)
            p.drawPolygon(QPoint(ix + 8, iy + 16), QPoint(ix + 2, iy + 8), QPoint(ix + 14, iy + 8))
        elif self._kind == 'update':
            # seta circular dupla (sync/refresh)
            from PyQt6.QtGui import QPainterPath
            stroke = QPen(QColor(icon_c), 2)
            stroke.setCapStyle(Qt.PenCapStyle.RoundCap)
            p.setPen(stroke)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawArc(ix + 1, iy + 2, 13, 13, 60 * 16, -300 * 16)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(icon_c))
            p.drawPolygon(QPoint(ix + 8, iy + 1), QPoint(ix + 3, iy + 5), QPoint(ix + 13, iy + 5))
        else:  # reset_all — ícone de lixeira
            p.drawRect(ix + 2, iy + 4, 12, 11)   # corpo
            p.drawRect(ix,     iy + 3,  16, 2)    # tampa
            p.drawRect(ix + 5, iy,       6, 3)    # alça
            p.setBrush(QColor(base_bg if not self._hovered else hover_bg))
            for lx in (ix + 5, ix + 8, ix + 11):
                p.drawRect(lx, iy + 6, 2, 6)      # listras internas

        font = self.font()
        font.setPointSize(10)
        font.setBold(True)
        font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 1)
        p.setFont(font)
        p.setPen(QColor(text_c))
        p.drawText(self.rect().adjusted(ix + sz + 10, 0, -8, 0),
                   Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                   self._label.upper())
        p.end()


class _SFXBtn(QPushButton):
    """Botão de slot de sonoplastia com suporte a drag & drop de áudio."""
    sig_drop = pyqtSignal(int, str)   # (local_idx, path)

    def __init__(self, local_idx: int, parent=None):
        super().__init__(parent)
        self._local_idx = local_idx
        self.setAcceptDrops(True)

    def dragEnterEvent(self, ev):
        if ev.mimeData().hasFormat('application/x-djmix-track'):
            ev.acceptProposedAction()
            return
        urls = ev.mimeData().urls()
        if urls and Path(urls[0].toLocalFile()).suffix.lower() in AUDIO_EXTENSIONS:
            ev.acceptProposedAction()
        else:
            ev.ignore()

    def dragMoveEvent(self, ev):
        ev.acceptProposedAction()

    def dropEvent(self, ev):
        if ev.mimeData().hasFormat('application/x-djmix-track'):
            import json as _json
            try:
                data  = _json.loads(bytes(ev.mimeData().data('application/x-djmix-track')))
                items = data.get('items', [])
                path  = items[0].get('path') if items else None
            except Exception:
                path = None
            if path:
                self.sig_drop.emit(self._local_idx, path)
                ev.acceptProposedAction()
            return
        urls = ev.mimeData().urls()
        if urls:
            path = urls[0].toLocalFile()
            if Path(path).suffix.lower() in AUDIO_EXTENSIONS:
                self.sig_drop.emit(self._local_idx, path)
                ev.acceptProposedAction()


# ── Play Deck ─────────────────────────────────────────────────────────────────
class PlayDeckPanel(QWidget):
    """Painel 8×8 (64 slots) — funciona como aba ou janela flutuante."""
    sig_play = pyqtSignal(int)         # abs slot idx
    sig_stop = pyqtSignal()
    sig_ctx  = pyqtSignal(int, object) # (abs_idx, btn)
    sig_drop = pyqtSignal(int, str)    # (abs_idx, path)
    sig_dock_requested   = pyqtSignal()
    sig_undock_requested = pyqtSignal()

    _COLS  = 8
    _ROWS  = 8
    _PAGES = 2

    def __init__(self, engine: 'SFXEngine', parent=None):
        super().__init__(parent)
        self._engine     = engine
        self._docked     = True
        self._cur_page   = 0
        self._btns: list[_SFXBtn] = []
        self._page_btns: list[QPushButton] = []
        self._build()

    # ── build ─────────────────────────────────────────────────────────────
    def _build(self):
        self.setAutoFillBackground(True)
        p = self.palette()
        p.setColor(p.ColorRole.Window, QColor(C['bg']))
        p.setColor(p.ColorRole.WindowText, QColor(C['text']))
        self.setPalette(p)
        root = QVBoxLayout(self)
        root.setContentsMargins(10, 8, 10, 10)
        root.setSpacing(6)

        # header
        hdr = QHBoxLayout()
        hdr.setSpacing(6)

        _pg_active = (
            f"QPushButton{{background:{C['accent']};color:#fff;"
            f"border:none;border-radius:4px;"
            f"font-size:10px;font-weight:bold;padding:0 10px;}}"
        )
        _pg_inactive = (
            f"QPushButton{{background:{C['panel2']};color:{C['text_dim']};"
            f"border:1px solid {C['border2']};border-radius:4px;"
            f"font-size:10px;font-weight:bold;padding:0 10px;}}"
            f"QPushButton:hover{{background:{C['hover']};color:{C['text']};"
            f"border-color:{C['accent_lt']};}}"
        )
        for p in range(self._PAGES):
            pb = QPushButton(f'DECK {p + 1}')
            pb.setFixedHeight(30)
            pb.setMinimumWidth(80)
            pb.setCheckable(True)
            pb.setChecked(p == 0)
            pb.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            pb.setStyleSheet(_pg_active if p == 0 else _pg_inactive)
            pb.clicked.connect(lambda _, pg=p: self._switch_page(pg))
            hdr.addWidget(pb)
            self._page_btns.append(pb)

        hdr.addStretch()

        _stop_bg, _stop_hover, _stop_border, _stop_fg = (
            ('#fbe0e0', '#f6c9c9', '#e6432a', '#c62828') if THEME_IS_LIGHT else
            ('#5a0000', '#7a0000', '#aa0000', '#ff4444')
        )
        btn_stop = QPushButton(' STOP')
        btn_stop.setIcon(_flat_icon('stop', 13, _stop_fg))
        btn_stop.setIconSize(QSize(13, 13))
        btn_stop.setFixedSize(80, 30)
        btn_stop.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        btn_stop.setStyleSheet(
            f"QPushButton{{background:{_stop_bg};color:{_stop_fg};"
            f"border:1px solid {_stop_border};border-radius:4px;"
            f"font-size:10px;font-weight:bold;padding:0;}}"
            f"QPushButton:hover{{background:{_stop_hover};border-color:{_stop_fg};}}")
        btn_stop.clicked.connect(self.sig_stop)
        hdr.addWidget(btn_stop)

        _pin_ss = (
            f"QPushButton{{background:{C['panel2']};color:{C['text_dim']};"
            f"border:1px solid {C['border2']};border-radius:4px;"
            f"font-size:10px;font-weight:bold;padding:0 10px;}}"
            f"QPushButton:checked{{background:{C['accent']};color:#fff;"
            f"border-color:{C['accent_lt']};}}"
            f"QPushButton:hover{{border-color:{C['accent_lt']};color:{C['text']};}}"
        )
        self._btn_float = QPushButton('🔓 SOLTAR')
        self._btn_float.setCheckable(True)
        self._btn_float.setFixedHeight(30)
        self._btn_float.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._btn_float.setStyleSheet(_pin_ss)
        self._btn_float.clicked.connect(self._on_float_clicked)
        hdr.addWidget(self._btn_float)
        root.addLayout(hdr)

        sep = QWidget(); sep.setFixedHeight(1)
        sep.setStyleSheet(f"background:{C['border2']};")
        root.addWidget(sep)

        # 2 páginas de 8×8 em QStackedWidget
        self._grid_stack = QStackedWidget()
        per_page = self._COLS * self._ROWS
        for pg in range(self._PAGES):
            page_w = QWidget()
            grid = QGridLayout(page_w)
            grid.setSpacing(3)
            grid.setContentsMargins(0, 4, 0, 0)
            for r in range(self._ROWS):
                grid.setRowStretch(r, 1)
            for c in range(self._COLS):
                grid.setColumnStretch(c, 1)
            for i in range(per_page):
                abs_i = pg * per_page + i
                r, c  = divmod(i, self._COLS)
                btn   = _SFXBtn(abs_i)
                btn.setMinimumHeight(30)
                btn.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
                btn.setText(f'{abs_i + 1}\n— vazio —')
                btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
                btn.setStyleSheet(self._btn_style(None))
                btn.clicked.connect(lambda _, idx=abs_i: self.sig_play.emit(idx))
                btn.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
                btn.customContextMenuRequested.connect(
                    lambda _, idx=abs_i, b=btn: self.sig_ctx.emit(idx, b))
                btn.sig_drop.connect(self.sig_drop)
                self._btns.append(btn)
                grid.addWidget(btn, r, c)
            self._grid_stack.addWidget(page_w)
        root.addWidget(self._grid_stack, 1)

    # ── público ───────────────────────────────────────────────────────────
    def _switch_page(self, pg: int):
        self._cur_page = pg
        self._grid_stack.setCurrentIndex(pg)
        _pg_active = (
            f"QPushButton{{background:{C['accent']};color:#fff;"
            f"border:none;border-radius:4px;"
            f"font-size:10px;font-weight:bold;padding:0 10px;}}"
        )
        _pg_inactive = (
            f"QPushButton{{background:{C['panel2']};color:{C['text_dim']};"
            f"border:1px solid {C['border2']};border-radius:4px;"
            f"font-size:10px;font-weight:bold;padding:0 10px;}}"
            f"QPushButton:hover{{background:{C['hover']};color:{C['text']};"
            f"border-color:{C['accent_lt']};}}"
        )
        for i, pb in enumerate(self._page_btns):
            pb.setChecked(i == pg)
            pb.setStyleSheet(_pg_active if i == pg else _pg_inactive)

    def refresh_btn(self, abs_idx: int, path: str | None, playing: bool = False):
        if abs_idx < 0 or abs_idx >= len(self._btns):
            return
        btn          = self._btns[abs_idx]
        custom_label = PLAY_DECK_LABELS.get(abs_idx, '')
        custom_color = PLAY_DECK_COLORS.get(abs_idx, '')
        name = (custom_label if custom_label else Path(path).stem) if path else '— vazio —'
        if len(name) > 12:
            sp = name.rfind(' ', 0, 13)
            if sp > 3:
                line1, rest = name[:sp], name[sp + 1:]
            else:
                line1, rest = name[:12], name[12:]
            if len(rest) > 12:
                rest = rest[:11] + '…'
            name = f'{line1}\n{rest}'
        btn.setText(f'{abs_idx + 1}\n{name}')
        btn.setStyleSheet(self._btn_style(path, playing, custom_color))

    def set_docked(self, docked: bool):
        self._docked = docked
        if docked:
            self._btn_float.setChecked(False)
            self._btn_float.setText('🔓 SOLTAR')
            self.setWindowTitle('')
        else:
            self._btn_float.setChecked(True)
            self._btn_float.setText('📌 PRENDER')
            self.setWindowTitle('Play Deck')

    # ── interno ───────────────────────────────────────────────────────────
    def _on_float_clicked(self):
        if self._docked:
            self.sig_undock_requested.emit()
        else:
            self.sig_dock_requested.emit()

    def _btn_style(self, path: str | None, playing: bool = False, custom_color: str = '') -> str:
        if playing:
            bg, hover, border, fg = (
                ('#fde3df', '#fbd0c9', '#e6432a', '#c23a1e') if THEME_IS_LIGHT else
                ('#3a1a1a', '#4a2222', '#ff4422', '#ff6644')
            )
            return (f"QPushButton{{background:{bg};color:{fg};"
                    f"border:2px solid {border};border-radius:4px;"
                    f"font-size:9px;font-weight:bold;text-align:center;padding:2px;}}"
                    f"QPushButton:hover{{background:{hover};border-color:{fg};}}")
        if custom_color and path:
            col = QColor(custom_color)
            lum = 0.299 * col.redF() + 0.587 * col.greenF() + 0.114 * col.blueF()
            fg  = '#111111' if lum > 0.55 else '#ffffff'
            h, s, v, _ = col.getHsvF()
            hover  = QColor.fromHsvF(h, s, max(0.0, v - 0.08)).name()
            border = QColor.fromHsvF(h, min(1.0, s + 0.15), max(0.0, v - 0.2)).name()
            return (f"QPushButton{{background:{custom_color};color:{fg};"
                    f"border:1px solid {border};border-radius:4px;"
                    f"font-size:9px;font-weight:bold;text-align:center;padding:2px;}}"
                    f"QPushButton:hover{{background:{hover};border-color:{border};}}")
        if path:
            bg, hover, border, fg = (
                ('#e0f5e4', '#cceed2', '#2a8a3a', '#1a7a30') if THEME_IS_LIGHT else
                ('#1a3a1a', '#224422', '#2a5a2a', '#44dd88')
            )
            return (f"QPushButton{{background:{bg};color:{fg};"
                    f"border:1px solid {border};border-radius:4px;"
                    f"font-size:9px;font-weight:bold;text-align:center;padding:2px;}}"
                    f"QPushButton:hover{{background:{hover};border-color:{fg};}}")
        return (f"QPushButton{{background:{C['panel']};color:{C['text_dim']};"
                f"border:1px solid {C['border']};border-radius:4px;"
                f"font-size:9px;font-weight:bold;text-align:center;padding:2px;}}"
                f"QPushButton:hover{{background:{C['hover']};color:{C['text']};}}")

    def closeEvent(self, e):
        # Quando fecha como janela flutuante, volta a ser aba
        e.ignore()
        self.sig_dock_requested.emit()


# ── Diálogo de atualização disponível ────────────────────────────────────────
class _UpdateDialog(QDialog):
    _sig_progress = pyqtSignal(int, int)   # baixado, total
    _sig_error    = pyqtSignal(str)
    _sig_done     = pyqtSignal()

    def __init__(self, tag: str, dl_url: str, sha256: str, body: str, current: str, parent=None):
        super().__init__(parent)
        self._dl_url = dl_url
        self._sha256 = sha256
        self._tag = tag
        self._updating = False
        self._sig_progress.connect(self._on_progress)
        self._sig_error.connect(self._on_error)
        self._sig_done.connect(self._on_done)
        self.setWindowTitle('Atualização disponível')
        self.setModal(True)
        self.setFixedWidth(460)
        self.setStyleSheet(f"""
            QDialog{{background:{C['bg']};color:{C['text']};}}
            QLabel{{color:{C['text']};}}
            QTextEdit{{background:{C['panel']};color:{C['text_dim']};
                border:1px solid {C['border2']};border-radius:5px;
                font-size:11px;padding:6px;}}
            QPushButton{{border-radius:5px;font-size:13px;
                font-weight:bold;padding:0 22px;}}
        """)
        root = QVBoxLayout(self)
        root.setContentsMargins(28, 24, 28, 20)
        root.setSpacing(14)

        # cabeçalho
        lbl_new = QLabel(f'DJ Mix Player  <span style="color:{C["playing"]};font-size:20px;">v{tag}</span>  disponível!')
        lbl_new.setStyleSheet(f'font-size:15px;font-weight:bold;color:{C["text"]};')
        lbl_new.setTextFormat(Qt.TextFormat.RichText)
        root.addWidget(lbl_new)

        lbl_cur = QLabel(f'Versão instalada: v{current}')
        lbl_cur.setStyleSheet(f'font-size:11px;color:{C["text_dim"]};')
        root.addWidget(lbl_cur)

        if body:
            sep = QFrame()
            sep.setFrameShape(QFrame.Shape.HLine)
            sep.setStyleSheet(f'background:{C["border2"]};border:none;')
            sep.setFixedHeight(1)
            root.addWidget(sep)
            from PyQt6.QtWidgets import QTextEdit
            txt = QTextEdit()
            txt.setReadOnly(True)
            txt.setPlainText(body)
            txt.setFixedHeight(120)
            root.addWidget(txt)

        # progresso (oculto até iniciar a atualização)
        self._progress = QProgressBar()
        self._progress.setRange(0, 100)
        self._progress.setTextVisible(True)
        self._progress.setFixedHeight(18)
        self._progress.setStyleSheet(
            f"QProgressBar{{background:{C['panel']};border:1px solid {C['border2']};"
            f"border-radius:4px;color:{C['text']};font-size:10px;text-align:center;}}"
            f"QProgressBar::chunk{{background:{C['accent']};border-radius:4px;}}"
        )
        self._progress.hide()
        root.addWidget(self._progress)

        self._status_lbl = QLabel('')
        self._status_lbl.setStyleSheet(f"font-size:11px;color:{C['text_dim']};")
        self._status_lbl.hide()
        root.addWidget(self._status_lbl)

        # botões
        btn_row = QHBoxLayout()
        btn_row.setSpacing(10)
        btn_row.addStretch()

        self._later_btn = QPushButton('Agora não')
        self._later_btn.setFixedHeight(36)
        self._later_btn.setStyleSheet(
            f"QPushButton{{background:{C['panel2']};color:{C['text_dim']};"
            f"border:1px solid {C['border2']};border-radius:5px;font-size:13px;font-weight:bold;padding:0 22px;}}"
            f"QPushButton:hover{{background:{C['hover']};color:{C['text']};}}"
        )
        self._later_btn.clicked.connect(self.reject)

        self._download_btn = QPushButton('  Atualizar agora')
        self._download_btn.setFixedHeight(36)
        self._download_btn.setIcon(self._download_icon())
        self._download_btn.setIconSize(QSize(16, 16))
        self._download_btn.setStyleSheet(
            f"QPushButton{{background:{C['accent']};color:#ffffff;"
            f"border:none;border-radius:5px;font-size:13px;font-weight:bold;padding:0 22px;}}"
            f"QPushButton:hover{{background:{C['accent_lt']};color:#ffffff;}}"
            f"QPushButton:disabled{{background:{C['panel2']};color:{C['text_dim']};}}"
        )
        self._download_btn.clicked.connect(self._start_update)

        btn_row.addWidget(self._later_btn)
        btn_row.addWidget(self._download_btn)
        root.addLayout(btn_row)

    @staticmethod
    def _download_icon() -> QIcon:
        px = QPixmap(16, 16)
        px.fill(Qt.GlobalColor.transparent)
        p = QPainter(px)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        pen = QPen(QColor('#ffffff'))
        pen.setWidth(2)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        p.drawLine(8, 2, 8, 11)          # haste vertical
        p.drawLine(8, 11, 4, 7)          # ala esquerda
        p.drawLine(8, 11, 12, 7)         # ala direita
        p.drawLine(2, 14, 14, 14)        # linha base
        p.end()
        return QIcon(px)

    def _start_update(self) -> None:
        self._updating = True
        self._download_btn.setEnabled(False)
        self._later_btn.setEnabled(False)
        self._progress.show()
        self._status_lbl.setText('Baixando atualização...')
        self._status_lbl.show()
        threading.Thread(target=self._run_update, daemon=True).start()

    def _run_update(self) -> None:
        ext = '.exe' if sys.platform.startswith('win') else '.deb'
        fd, tmp_path = tempfile.mkstemp(suffix=ext, prefix='djmix_update_')
        os.close(fd)
        try:
            from updater import download_update, install_windows, install_linux, relaunch_linux
            download_update(self._dl_url, tmp_path, self._sha256,
                             on_progress=lambda d, t: self._sig_progress.emit(d, t))
            if sys.platform.startswith('win'):
                install_windows(tmp_path)
            elif sys.platform.startswith('linux'):
                ok = install_linux(tmp_path)
                os.remove(tmp_path)
                if not ok:
                    raise RuntimeError('Instalação cancelada ou senha não informada.')
                relaunch_linux()
            else:
                raise RuntimeError('Plataforma não suportada para atualização automática.')
        except Exception as e:
            self._sig_error.emit(str(e))
            return
        self._sig_done.emit()

    def _on_progress(self, downloaded: int, total: int) -> None:
        if total > 0:
            self._progress.setRange(0, 100)
            self._progress.setValue(int(downloaded * 100 / total))
            self._status_lbl.setText(
                f'Baixando... {downloaded // (1024 * 1024)}MB / {total // (1024 * 1024)}MB')
        else:
            self._progress.setRange(0, 0)
            self._status_lbl.setText(f'Baixando... {downloaded // (1024 * 1024)}MB')

    def _on_error(self, msg: str) -> None:
        self._updating = False
        self._status_lbl.setText(f'Erro: {msg}')
        self._download_btn.setEnabled(True)
        self._later_btn.setEnabled(True)

    def _on_done(self) -> None:
        if sys.platform.startswith('linux'):
            # dpkg já substituiu os arquivos; o processo antigo continua rodando
            # com o código antigo em memória. QApplication.quit() não basta aqui:
            # chamado de dentro do loop aninhado deste diálogo modal (.exec()),
            # ele só encerra esse loop, não o app inteiro — por isso um os._exit
            # direto, que garante o encerramento real e libera os dispositivos de
            # áudio antes do processo novo (relaunch_linux) tentar abri-los.
            self._status_lbl.setText('Fechando para concluir a atualização...')
            QTimer.singleShot(400, lambda: os._exit(0))
        else:
            self._status_lbl.setText('Instalando atualização — o app vai fechar e reabrir sozinho...')
            QTimer.singleShot(1500, lambda: os._exit(0))

    def reject(self) -> None:
        if getattr(self, '_updating', False):
            return
        super().reject()

    def closeEvent(self, e) -> None:
        if getattr(self, '_updating', False):
            e.ignore()
            return
        super().closeEvent(e)


# ── Diálogo de Perfis ─────────────────────────────────────────────────────────
class ProfileDialog(QDialog):
    """Gerencia perfis de playlists, sonoplastia e Play Deck."""

    sig_load = pyqtSignal(dict)   # emite dados do perfil para o MainWindow carregar

    def __init__(self, current_data: dict, active_profile: str | None = None, parent=None):
        super().__init__(parent)
        self._current_data  = current_data
        self._active_profile = active_profile
        self._loaded_name: str | None = None
        self.setWindowTitle('Perfis')
        self.setFixedSize(440, 380)
        self.setStyleSheet(f"""
            QDialog{{background:{C['bg']};color:{C['text']};}}
            QLabel{{color:{C['text']};font-size:13px;}}
            QListWidget{{
                background:{C['panel']};color:{C['text']};
                border:1px solid {C['border2']};border-radius:5px;
                font-size:13px;outline:none;
            }}
            QListWidget::item{{padding:6px 10px;}}
            QListWidget::item:selected{{
                background:{C['accent']};color:#fff;border-radius:3px;
            }}
            QListWidget::item:hover:!selected{{background:{C['hover']};border-radius:3px;}}
            QPushButton{{
                background:{C['panel2']};color:{C['text']};
                border:1px solid {C['border2']};border-radius:5px;
                font-size:12px;padding:5px 14px;min-height:28px;
            }}
            QPushButton:hover{{background:{C['hover']};border-color:{C['accent_lt']};}}
            QPushButton:disabled{{color:{C['text_dim']};border-color:{C['border']};}}
        """)

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(12)

        ativo = active_profile or '—'
        self._lbl_ativo = QLabel(f'Perfil ativo:  {ativo}')
        self._lbl_ativo.setStyleSheet(
            f'color:{C["accent_lt"]};font-size:12px;font-weight:bold;'
            f'background:{C["panel"]};border-radius:4px;padding:4px 10px;')
        root.addWidget(self._lbl_ativo)

        lbl = QLabel('Perfis salvos:')
        lbl.setStyleSheet(f'color:{C["text"]};font-size:12px;font-weight:bold;')
        root.addWidget(lbl)

        body = QHBoxLayout()
        body.setSpacing(10)

        self._list = QListWidget()
        self._list.setSelectionMode(QListWidget.SelectionMode.SingleSelection)
        self._list.itemSelectionChanged.connect(self._on_selection)
        body.addWidget(self._list, 1)

        btn_col = QVBoxLayout()
        btn_col.setSpacing(6)

        self._btn_load   = QPushButton('▶  Carregar')
        self._btn_save   = QPushButton('💾  Salvar')
        self._btn_saveas = QPushButton('📋  Salvar como...')
        self._btn_rename = QPushButton('✏  Renomear')
        self._btn_delete = QPushButton('🗑  Excluir')

        self._btn_load.setToolTip('Carrega o perfil selecionado imediatamente')
        self._btn_save.setToolTip('Sobrescreve o perfil selecionado com o estado atual')
        self._btn_saveas.setToolTip('Salva o estado atual com um novo nome')

        self._btn_load.clicked.connect(self._do_load)
        self._btn_save.clicked.connect(self._do_save)
        self._btn_saveas.clicked.connect(self._do_save_as)
        self._btn_rename.clicked.connect(self._do_rename)
        self._btn_delete.clicked.connect(self._do_delete)

        for btn in (self._btn_load, self._btn_save, self._btn_saveas,
                    self._btn_rename, self._btn_delete):
            btn.setFixedHeight(32)
            btn_col.addWidget(btn)

        btn_col.addStretch()
        body.addLayout(btn_col)
        root.addLayout(body, 1)

        close_btn = QPushButton('Fechar')
        close_btn.setFixedHeight(30)
        close_btn.clicked.connect(self.accept)
        root.addWidget(close_btn, alignment=Qt.AlignmentFlag.AlignRight)

        self._refresh_list()
        self._on_selection()

    def _refresh_list(self, select: str | None = None):
        target = select or self._active_profile
        self._list.clear()
        for name in DB.list_profiles():
            self._list.addItem(name)
        if target:
            items = self._list.findItems(target, Qt.MatchFlag.MatchExactly)
            if items:
                self._list.setCurrentItem(items[0])
            elif self._list.count() > 0:
                self._list.setCurrentRow(0)
        elif self._list.count() > 0:
            self._list.setCurrentRow(0)
        self._on_selection()

    def _on_selection(self):
        has = self._list.currentItem() is not None
        is_default = has and self._list.currentItem().text() == _PROFILE_DEFAULT
        self._btn_load.setEnabled(has)
        self._btn_save.setEnabled(has and not is_default)
        self._btn_rename.setEnabled(has and not is_default)
        self._btn_delete.setEnabled(has and not is_default)

    def _selected_name(self) -> str | None:
        item = self._list.currentItem()
        return item.text() if item else None

    def _do_load(self):
        name = self._selected_name()
        if not name:
            return
        data = DB.load_profile(name)
        if data is None:
            QMessageBox.warning(self, 'Perfis', f'Perfil "{name}" não encontrado.')
            return
        self._loaded_name    = name
        self._active_profile = name
        self._lbl_ativo.setText(f'Perfil ativo:  {name}')
        self.sig_load.emit(data)
        self.accept()

    def _do_save(self):
        name = self._selected_name()
        if not name:
            return
        msg = QMessageBox(self)
        msg.setWindowTitle('Salvar perfil')
        msg.setText(f'Sobrescrever o perfil "{name}" com o estado atual?')
        msg.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        msg.setDefaultButton(QMessageBox.StandardButton.No)
        msg.setStyleSheet(f'QMessageBox{{background:{C["bg"]};color:{C["text"]};}} QLabel{{color:{C["text"]};}}')
        if msg.exec() == QMessageBox.StandardButton.Yes:
            DB.save_profile(name, self._current_data)
            self._refresh_list(select=name)

    def _do_save_as(self):
        from PyQt6.QtWidgets import QInputDialog
        name, ok = QInputDialog.getText(self, 'Salvar como', 'Nome do novo perfil:')
        name = name.strip()
        if not ok or not name:
            return
        if name == _PROFILE_DEFAULT:
            QMessageBox.warning(self, 'Perfis', f'O nome "{_PROFILE_DEFAULT}" é reservado e não pode ser usado.')
            return
        if DB.load_profile(name) is not None:
            msg = QMessageBox(self)
            msg.setWindowTitle('Perfil existente')
            msg.setText(f'Já existe um perfil com o nome "{name}".\nSobrescrever?')
            msg.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
            msg.setDefaultButton(QMessageBox.StandardButton.No)
            msg.setStyleSheet(f'QMessageBox{{background:{C["bg"]};color:{C["text"]};}} QLabel{{color:{C["text"]};}}')
            if msg.exec() != QMessageBox.StandardButton.Yes:
                return
        DB.save_profile(name, self._current_data)
        self._refresh_list(select=name)

    def _do_rename(self):
        old = self._selected_name()
        if not old:
            return
        from PyQt6.QtWidgets import QInputDialog
        new, ok = QInputDialog.getText(self, 'Renomear', 'Novo nome:', text=old)
        new = new.strip()
        if not ok or not new or new == old:
            return
        if old == _PROFILE_DEFAULT or new == _PROFILE_DEFAULT:
            QMessageBox.warning(self, 'Perfis', f'O perfil "{_PROFILE_DEFAULT}" não pode ser renomeado.')
            return
        try:
            DB.rename_profile(old, new)
            self._refresh_list(select=new)
        except Exception as e:
            QMessageBox.warning(self, 'Erro', f'Não foi possível renomear: {e}')

    def _do_delete(self):
        name = self._selected_name()
        if not name:
            return
        msg = QMessageBox(self)
        msg.setWindowTitle('Excluir perfil')
        msg.setText(f'Excluir o perfil "{name}"?')
        msg.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        msg.setDefaultButton(QMessageBox.StandardButton.No)
        msg.setStyleSheet(f'QMessageBox{{background:{C["bg"]};color:{C["text"]};}} QLabel{{color:{C["text"]};}}')
        if msg.exec() == QMessageBox.StandardButton.Yes:
            DB.delete_profile(name)
            # Seleciona e carrega PADRÃO imediatamente
            default_data = DB.load_profile(_PROFILE_DEFAULT)
            if default_data is not None:
                self._loaded_name    = _PROFILE_DEFAULT
                self._active_profile = _PROFILE_DEFAULT
                self._lbl_ativo.setText(f'Perfil ativo:  {_PROFILE_DEFAULT}')
                self.sig_load.emit(default_data)
            self._refresh_list(select=_PROFILE_DEFAULT)


class SettingsDialog(QDialog):
    sig_profiles      = pyqtSignal()
    sig_customize_vu  = pyqtSignal()
    _sig_update_found = pyqtSignal(str, str, str, str)   # version, url, sha256, changelog
    _sig_no_update    = pyqtSignal()

    def __init__(self, devices: list, main_device: str, cue_device: str,
                 music_folder: str = '', save_callback=None, parent=None, *,
                 vu_style='led', clock_style='seconds', mix_trax_volume=0.45,
                 track_columns=False):
        super().__init__(parent)
        self.setWindowTitle('Configurações')
        self.setModal(True)
        self._save_callback  = save_callback
        self._reset_all      = False
        self._import_file    = ''
        self._update_btn_ref = None
        self._sig_update_found.connect(self._on_update_found)
        self._sig_no_update.connect(self._on_no_update)
        self.setStyleSheet(_form_qss())

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 18)
        root.setSpacing(16)

        header = QHBoxLayout()
        title_box = QVBoxLayout()
        title_box.setSpacing(2)
        title = QLabel('Configurações')
        title.setObjectName('dlgTitle')
        title_box.addWidget(title)
        subtitle = QLabel('Áudio, aparência, biblioteca e manutenção do DJ Mix Player')
        subtitle.setObjectName('dlgSubtitle')
        title_box.addWidget(subtitle)
        header.addLayout(title_box, 1)
        root.addLayout(header)

        default_device = 'Dispositivo padrão'
        choices = [default_device, *(name for name in devices if name != default_device)]

        grid = QGridLayout()
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(14)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)

        # ── Áudio ──────────────────────────────────────────────────
        audio, audio_lay = _form_card('Áudio')
        self._main_combo = QComboBox()
        self._main_combo.addItems(choices)
        if main_device:
            idx = self._main_combo.findText(main_device)
            if idx >= 0:
                self._main_combo.setCurrentIndex(idx)
        audio_lay.addLayout(_form_field('Saída principal', self._main_combo))

        self._cue_combo = QComboBox()
        self._cue_combo.addItems(choices)
        if cue_device:
            idx = self._cue_combo.findText(cue_device)
            if idx >= 0:
                self._cue_combo.setCurrentIndex(idx)
        audio_lay.addLayout(_form_field('Pré-escuta (fone)', self._cue_combo))

        self._mix_volume = QSlider(Qt.Orientation.Horizontal)
        self._mix_volume.setRange(0, 100)
        self._mix_volume.setValue(round(mix_trax_volume * 100))
        self._mix_volume.setAccessibleName('Volume do Mix Trax')
        percent = QLabel(f'{self._mix_volume.value()}%')
        percent.setFixedWidth(40)
        percent.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        percent.setStyleSheet('font-weight:bold;')
        self._mix_volume.valueChanged.connect(lambda value: percent.setText(f'{value}%'))
        mix_row = QHBoxLayout()
        mix_row.setSpacing(10)
        mix_row.addWidget(self._mix_volume, 1)
        mix_row.addWidget(percent)
        audio_lay.addLayout(_form_field('Volume do Mix Trax', mix_row,
                                        'Volume das playlists marcadas como Overlay'))
        audio_lay.addStretch()
        grid.addWidget(audio, 0, 0)

        # ── Aparência ──────────────────────────────────────────────
        look, look_lay = _form_card('Aparência')
        self._vu_combo = QComboBox()
        for key, label in _VU_STYLES.items():
            self._vu_combo.addItem(label, key)
        self._vu_combo.setCurrentIndex(max(0, self._vu_combo.findData(vu_style)))
        look_lay.addLayout(_form_field('Estilo do VU', self._vu_combo))

        self._customize_vu_btn = QPushButton('  Personalizar logo e texto do VU')
        self._customize_vu_btn.setObjectName('accentOutline')
        self._customize_vu_btn.setIcon(_flat_icon('image', 16, C['accent_lt']))
        self._customize_vu_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._customize_vu_btn.clicked.connect(self.sig_customize_vu)
        look_lay.addWidget(self._customize_vu_btn)
        self._vu_combo.currentIndexChanged.connect(self._sync_vu_customize)
        self._sync_vu_customize()

        self._clock_combo = QComboBox()
        for key, label in _CLOCK_STYLES.items():
            self._clock_combo.addItem(label, key)
        self._clock_combo.setCurrentIndex(max(0, self._clock_combo.findData(clock_style)))
        look_lay.addLayout(_form_field('Relógio', self._clock_combo))
        look_lay.addStretch()
        grid.addWidget(look, 0, 1)

        # ── Biblioteca ─────────────────────────────────────────────
        library, lib_lay = _form_card('Biblioteca')
        folder_row = QHBoxLayout()
        folder_row.setSpacing(6)
        self._folder_edit = QLineEdit()
        self._folder_edit.setReadOnly(True)
        self._folder_edit.setText(music_folder)
        self._folder_edit.setToolTip(music_folder)
        self._folder_edit.setPlaceholderText('Nenhuma pasta selecionada')
        btn_browse = QPushButton('Alterar…')
        btn_browse.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_browse.clicked.connect(self._browse_folder)
        folder_row.addWidget(self._folder_edit, 1)
        folder_row.addWidget(btn_browse)
        lib_lay.addLayout(_form_field('Pasta de músicas', folder_row))

        self._track_columns_check = QCheckBox('Mostrar colunas Artista e Título nas playlists')
        self._track_columns_check.setChecked(track_columns)
        lib_lay.addWidget(self._track_columns_check)

        btn_profiles = QPushButton('  Gerenciar perfis')
        btn_profiles.setIcon(_flat_icon('user', 15, C['accent_lt']))
        btn_profiles.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_profiles.clicked.connect(self.sig_profiles)
        lib_lay.addWidget(btn_profiles)
        lib_lay.addStretch()
        grid.addWidget(library, 1, 0)

        # ── Manutenção ─────────────────────────────────────────────
        system, sys_lay = _form_card('Backup e manutenção')
        sys_grid = QGridLayout()
        sys_grid.setSpacing(8)
        btn_export = _FlatBtn('export', 'Exportar')
        btn_export.setToolTip('Salvar playlists e configurações num arquivo .json')
        btn_export.clicked.connect(self._do_export)
        btn_import = _FlatBtn('import', 'Importar')
        btn_import.setToolTip('Carregar playlists e configurações de um arquivo .json')
        btn_import.clicked.connect(self._do_import)
        btn_update = _FlatBtn('update', 'Atualizações')
        btn_update.setToolTip(f'Verificar se há versão mais nova (atual: v{APP_VERSION})')
        btn_update.clicked.connect(self._do_check_update)
        btn_reset_all = _FlatBtn('reset_all', 'Resetar tudo')
        btn_reset_all.setToolTip('Apagar todas as playlists, músicas e configurações')
        btn_reset_all.clicked.connect(self._do_reset_all)
        sys_grid.addWidget(btn_export, 0, 0)
        sys_grid.addWidget(btn_import, 0, 1)
        sys_grid.addWidget(btn_update, 1, 0)
        sys_grid.addWidget(btn_reset_all, 1, 1)
        sys_lay.addLayout(sys_grid)
        sys_lay.addStretch()
        grid.addWidget(system, 1, 1)

        # as duas colunas com a mesma largura (a da direita era mais estreita)
        cards = (audio, look, library, system)
        col_w = max(card.sizeHint().width() for card in cards) + 20
        for card in cards:
            card.setMinimumWidth(col_w)
        root.addLayout(grid)

        footer = QHBoxLayout()
        info_lbl = QLabel(f'{APP_NAME} v{APP_VERSION}  ·  {APP_AUTHOR}')
        info_lbl.setObjectName('hint')
        footer.addWidget(info_lbl)
        footer.addStretch()
        btn_cancel = QPushButton('Cancelar')
        btn_cancel.clicked.connect(self.reject)
        btn_ok = QPushButton('Salvar')
        btn_ok.setObjectName('primary')
        btn_ok.setDefault(True)
        btn_ok.clicked.connect(self.accept)
        footer.addWidget(btn_cancel)
        footer.addSpacing(6)
        footer.addWidget(btn_ok)
        root.addLayout(footer)

        self.setMinimumWidth(760)
        root.setSizeConstraint(QVBoxLayout.SizeConstraint.SetFixedSize)

    def _sync_vu_customize(self, *_):
        analog = self._vu_combo.currentData() == 'analog'
        self._customize_vu_btn.setEnabled(analog)
        self._customize_vu_btn.setToolTip(
            'Personalizar o logo e o texto de cada canal do VU analógico' if analog
            else 'Disponível com o estilo "Analógico estéreo"')

    def vu_style(self) -> str:
        return self._vu_combo.currentData()

    def clock_style(self) -> str:
        return self._clock_combo.currentData()

    def mix_trax_volume(self) -> float:
        return self._mix_volume.value() / 100.0

    def track_columns(self) -> bool:
        return self._track_columns_check.isChecked()

    def _do_reset_all(self):
        msg = QMessageBox(self)
        msg.setWindowTitle('Resetar tudo')
        msg.setText(
            'Isso vai apagar TODAS as playlists, músicas, slots de sonoplastia,\n'
            'configurações de dispositivos e histórico de tocadas.\n\n'
            'Não há como desfazer. Continuar?'
        )
        msg.setStandardButtons(
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        msg.setDefaultButton(QMessageBox.StandardButton.No)
        msg.setStyleSheet(f"""
            QMessageBox{{background:{C['bg']};color:{C['text']};}}
            QLabel{{color:{C['text']};font-size:13px;}}
            QPushButton{{background:{C['panel']};color:{C['text']};
                border:1px solid {C['border2']};border-radius:5px;
                font-size:12px;padding:5px 18px;min-width:70px;}}
            QPushButton:hover{{background:{C['hover']};border-color:{C['accent_lt']};}}
            QPushButton[text="Yes"]{{background:#8b0000;color:#fff;border:none;font-weight:bold;}}
            QPushButton:default{{background:#8b0000;color:#fff;border:none;font-weight:bold;}}
        """)
        if msg.exec() == QMessageBox.StandardButton.Yes:
            self._reset_all = True
            self.accept()

    def _do_export(self):
        dest, _ = QFileDialog.getSaveFileName(
            self, 'Exportar Configurações', 'djmix_backup.json',
            'JSON (*.json)')
        if not dest:
            return
        if self._save_callback:
            self._save_callback()
        data = DB.export_to_json()
        # Override with current dialog settings
        data.setdefault('settings', {})
        data['settings']['main_device']  = self.main_device()
        data['settings']['cue_device']   = self.cue_device()
        data['settings']['music_folder'] = self.music_folder()
        with open(dest, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        QMessageBox.information(self, 'Exportar', f'Configurações exportadas para:\n{dest}')

    def _do_import(self):
        src, _ = QFileDialog.getOpenFileName(
            self, 'Importar Configurações', '',
            'JSON (*.json)')
        if not src:
            return
        msg = QMessageBox(self)
        msg.setWindowTitle('Importar Configurações')
        msg.setText('Importar vai substituir todas as configurações atuais.\nContinuar?')
        msg.setStandardButtons(
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        msg.setDefaultButton(QMessageBox.StandardButton.No)
        msg.setStyleSheet(f"""
            QMessageBox{{background:{C['bg']};color:{C['text']};}}
            QLabel{{color:{C['text']};font-size:13px;}}
            QPushButton{{background:{C['panel']};color:{C['text']};
                border:1px solid {C['border2']};border-radius:5px;
                font-size:12px;padding:5px 18px;min-width:70px;}}
            QPushButton:hover{{background:{C['hover']};border-color:{C['accent_lt']};}}
            QPushButton:default{{background:{C['accent']};color:#fff;border:none;font-weight:bold;}}
        """)
        if msg.exec() == QMessageBox.StandardButton.Yes:
            self._import_file = src
            self.accept()

    def _do_check_update(self):
        if not HAS_UPDATER:
            QMessageBox.information(self, 'Atualização', 'Verificador não disponível.')
            return
        from updater import check_for_update
        self._update_btn_ref = self.sender()
        if self._update_btn_ref:
            self._update_btn_ref.setEnabled(False)
        # Emitir sinais é thread-safe — o slot roda na thread principal
        check_for_update(
            on_update_found=lambda ver, url, sha256, changelog: self._sig_update_found.emit(ver, url, sha256, changelog),
            on_no_update=lambda: self._sig_no_update.emit(),
        )

    @staticmethod
    def _msg_style():
        return f"""
            QMessageBox {{
                background: {C['panel']};
                color: {C['text']};
            }}
            QLabel {{
                color: {C['text']};
                font-size: 13px;
            }}
            QPushButton {{
                background: {C['panel2']};
                color: {C['text']};
                border: 1px solid {C['border2']};
                border-radius: 6px;
                font-size: 12px;
                font-weight: bold;
                padding: 6px 22px;
                min-width: 80px;
            }}
            QPushButton:hover {{
                background: {C['hover']};
                border-color: {C['accent_lt']};
            }}
            QPushButton:default {{
                background: {C['accent']};
                color: #ffffff;
                border: none;
            }}
            QPushButton:default:hover {{
                background: {C['accent_lt']};
            }}
        """

    def _on_update_found(self, ver: str, dl_url: str, sha256: str, changelog: str):
        if self._update_btn_ref:
            self._update_btn_ref.setEnabled(True)
        _UpdateDialog(ver, dl_url, sha256, changelog, APP_VERSION, parent=self).exec()

    def _on_no_update(self):
        if self._update_btn_ref:
            self._update_btn_ref.setEnabled(True)
        msg = QMessageBox(self)
        msg.setWindowTitle('Atualização')
        msg.setText(f'Você já está na versão mais recente (v{APP_VERSION}).')
        msg.setStandardButtons(QMessageBox.StandardButton.Ok)
        msg.setDefaultButton(QMessageBox.StandardButton.Ok)
        msg.setStyleSheet(self._msg_style())
        msg.exec()

    def _browse_folder(self):
        folder = QFileDialog.getExistingDirectory(self, 'Selecionar pasta de músicas',
                                                  self._folder_edit.text() or str(Path.home()))
        if folder:
            self._folder_edit.setText(folder)

    def main_device(self) -> str:
        return self._main_combo.currentText()

    def cue_device(self) -> str:
        return self._cue_combo.currentText()

    def music_folder(self) -> str:
        return self._folder_edit.text()


class SFXVolumeDialog(QDialog):
    """Ajusta o volume da sonoplastia/Play Deck e o quanto a música principal é abaixada ao tocá-los."""
    sig_sfx_volume  = pyqtSignal(float)
    sig_duck_level  = pyqtSignal(float)

    def __init__(self, sfx_volume: float, duck_level: float, parent=None):
        super().__init__(parent)
        self.setWindowTitle('Volume da Sonoplastia')
        self.setModal(True)
        self.setMinimumWidth(360)
        self.setStyleSheet(f"""
            QDialog{{background:{C['bg']};color:{C['text']};}}
            QLabel{{color:{C['text']};}}
        """)
        root = QVBoxLayout(self)
        root.setSpacing(10)
        root.setContentsMargins(24, 20, 24, 20)

        title = QLabel('VOLUME DA SONOPLASTIA')
        title.setStyleSheet(f"font-size:13px;font-weight:bold;color:{C['accent_lt']};letter-spacing:2px;")
        root.addWidget(title)

        sep = QWidget(); sep.setFixedHeight(1)
        sep.setStyleSheet(f"background:{C['border2']};")
        root.addWidget(sep)
        root.addSpacing(4)

        self._sfx_slider = self._make_row(
            root, 'Sonoplastia',
            'Volume do efeito sonoro/Play Deck tocado (0 mudo, 100 volume máximo).',
            sfx_volume, self._on_sfx_volume)

        self._duck_slider = self._make_row(
            root, 'Música principal (ao tocar)',
            'Volume da música principal enquanto a sonoplastia ou o Play Deck '
            'tocam por cima dela (0 silencia a música, 100 mantém no volume normal).',
            duck_level, self._on_duck_level)

        root.addSpacing(6)
        btn_row = QHBoxLayout(); btn_row.setSpacing(8)

        btn_reset = QPushButton('Restaurar padrão')
        btn_reset.setFixedHeight(32)
        btn_reset.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        btn_reset.setStyleSheet(f"""
            QPushButton{{background:{C['panel2']};color:{C['text_dim']};
                border:1px solid {C['border2']};border-radius:5px;
                font-size:11px;font-weight:bold;padding:0 16px;}}
            QPushButton:hover{{background:{C['hover']};color:{C['text']};}}
        """)
        btn_reset.clicked.connect(self._reset)

        btn_close = QPushButton('Fechar')
        btn_close.setFixedHeight(32)
        btn_close.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        btn_close.setStyleSheet(f"""
            QPushButton{{background:{C['panel2']};color:{C['text']};
                border:1px solid {C['border2']};border-radius:5px;
                font-size:11px;font-weight:bold;padding:0 20px;}}
            QPushButton:hover{{background:{C['hover']};color:{C['accent_lt']};
                border-color:{C['accent_lt']};}}
        """)
        btn_close.clicked.connect(self.accept)

        btn_row.addWidget(btn_reset)
        btn_row.addStretch()
        btn_row.addWidget(btn_close)
        root.addLayout(btn_row)

    def _make_row(self, root: QVBoxLayout, label: str, help_text: str,
                   value: float, on_change) -> VolumeSlider:
        lbl_row = QHBoxLayout(); lbl_row.setSpacing(8)
        lbl = QLabel(label)
        lbl.setStyleSheet(f"color:{C['text']};font-size:12px;font-weight:bold;")
        pct = QLabel(f'{int(round(value * 100))}%')
        pct.setStyleSheet(f"color:{C['accent_lt']};font-size:12px;font-weight:bold;")
        pct.setFixedWidth(40)
        pct.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        lbl_row.addWidget(lbl, 1)
        lbl_row.addWidget(pct)
        root.addLayout(lbl_row)

        slider = VolumeSlider()
        slider.setFixedWidth(312)
        slider.set_value(value)
        slider.changed.connect(lambda v: (pct.setText(f'{int(round(v * 100))}%'), on_change(v)))
        root.addWidget(slider)
        slider._pct_lbl = pct

        help_lbl = QLabel(help_text)
        help_lbl.setWordWrap(True)
        help_lbl.setStyleSheet(f"color:{C['text_dim']};font-size:10px;")
        root.addWidget(help_lbl)
        root.addSpacing(6)
        return slider

    def _on_sfx_volume(self, v: float):
        self.sig_sfx_volume.emit(v)

    def _on_duck_level(self, v: float):
        self.sig_duck_level.emit(v)

    def _reset(self):
        for slider, val in ((self._sfx_slider, 1.0), (self._duck_slider, 0.25)):
            slider.set_value(val)
            slider._pct_lbl.setText(f'{int(round(val * 100))}%')
        self.sig_sfx_volume.emit(1.0)
        self.sig_duck_level.emit(0.25)


# ── Main Window ───────────────────────────────────────────────────────────────
class MainWindow(QMainWindow):
    _sig_update = pyqtSignal(str, str, str, str)   # version, dl_url, sha256, changelog

    def __init__(self, splash: '_SplashScreen | None' = None):
        super().__init__()
        self._splash = splash
        self._sig_update.connect(self._show_update_dialog)
        self._splash_msg('Inicializando áudio...', 20)
        self._engine        = AudioEngine(to_cable=True)
        self._pre_engine    = AudioEngine(allow_device_fallback=False)
        self._overlay_engine = AudioEngine(to_cable=True)
        self._overlay_current: str | None = None
        self._overlay_panel: PlaylistPanel | None = None
        self._mix_trax_volume = 0.45
        self._overlay_engine.set_volume(self._mix_trax_volume)
        self._xfade_engine  = AudioEngine(to_cable=True)
        self._cover_loaders: list = []   # _CoverLoadThread em andamento (mantém referência viva)
        self._xfade_active      = False
        self._xfade_next_path: str | None = None
        self._xfade_next_row: int = -1
        self._xfade_step        = 0
        self._xfade_total_steps = 50
        self._xfade_target_vol: float = 1.0
        self._xfade_timer       = QTimer(self)
        self._xfade_timer.setInterval(100)
        self._xfade_timer.timeout.connect(self._xfade_tick)
        self._pre_current:  str | None = None
        self._pre_load_play = False
        self._cue_engine    = CueEngine()
        self._sfx_trim_engine = CueEngine()   # pré-escuta própria do editor In/Out da sonoplastia
        self._current: str | None = None
        self._pages:   list[TabPage] = []
        self._track_columns_enabled = False
        self._track_column_fraction = 0.5
        self._cur_panel     = None   # PlaylistPanel com a música atual
        self._cur_row       = -1     # índice da música atual no painel
        self._main_device:   str = ''
        self._cue_device:    str = ''
        self._music_folder:  str = ''
        self._active_profile: str | None = None
        self._search_dlg: MusicSearchDialog | None = None
        self._download_dlg = None
        self._focused: str | None = None        # song with keyboard/mouse focus
        self._active_panel: 'PlaylistPanel | None' = None  # último painel clicado
        self._sfx_engine      = SFXEngine(to_cable=True)
        self._play_deck_engine = SFXEngine(size=128, to_cable=True)
        self._deck_panel:     'PlayDeckPanel | None' = None   # set in _build
        self._sfx_orig_vol: float = 0.8
        self._duck_owners: set = set()   # 'sfx'/'deck' que exigem música principal abaixada
        self._sfx_volume:     float = 1.0   # volume de reprodução da sonoplastia/Play Deck (0-1)
        self._sfx_duck_level: float = 0.25  # % do volume principal mantido durante sonoplastia/Play Deck
        self._sfx_btns:     list  = []
        self._sfx_tab_btns: list  = []
        self._sfx_page:     int   = 0
        self._sfx_fade_dir: str   = 'out'
        self._sfx_fade_target: float = 0.0
        self._sfx_fade_step:   float = 0.0
        self._sfx_fade_timer  = QTimer(self)
        self._sfx_fade_timer.setInterval(25)
        self._sfx_fade_timer.timeout.connect(self._sfx_fade_tick)
        self._sfx_restore_timer = QTimer(self)
        self._sfx_restore_timer.setSingleShot(True)
        self._sfx_restore_timer.timeout.connect(self._sfx_on_ended)
        self._pd_fade_target: float = 0.0
        self._pd_fade_step:   float = 0.0
        self._pd_fade_timer  = QTimer(self)
        self._pd_fade_timer.setInterval(25)
        self._pd_fade_timer.timeout.connect(self._pd_fade_tick)
        self._pd_restore_timer = QTimer(self)
        self._pd_restore_timer.setSingleShot(True)
        self._pd_restore_timer.timeout.connect(self._pd_on_ended)
        self._splash_msg('Construindo interface...', 50)
        self._build()
        self._cue_window = CueWindow(self._cue_engine, self)
        self._wire()
        # Debounce timer for panel focus updates (avoids 64× setStyleSheet per keystroke)
        self._focus_timer = QTimer(self)
        self._focus_timer.setSingleShot(True)
        self._focus_timer.setInterval(80)
        self._focus_timer.timeout.connect(self._update_focused_panel_style)
        self._splash_msg('Carregando playlists...', 80)
        DB.open()
        self._load()
        if sys.platform == 'win32':
            QTimer.singleShot(0, self._warm_main_output)
        self._validator = FileValidator(DB, parent=self)
        self._validator.sig_done.connect(self._on_validation_done)
        self._validator.start()
        self.setWindowTitle(f'DJ Mix Player  v{APP_VERSION}')
        self.resize(1280, 820)
        self.setMinimumSize(900, 600)
        QTimer.singleShot(300, self._refresh_panel_styles)
        if HAS_UPDATER:
            QTimer.singleShot(4000, self._check_update)
        # Inicia carregamento de metadados em background após o app abrir
        QTimer.singleShot(800, self._start_metadata_loader)

    def _warm_main_output(self):
        if _backends_ready.is_set():
            self._engine.prepare_output()
        else:
            QTimer.singleShot(100, self._warm_main_output)

    def _splash_msg(self, msg: str, progress: int = 0) -> None:
        if self._splash is not None:
            try:
                self._splash.set_status(msg, progress)
            except RuntimeError:
                self._splash = None

    # ── Auto-update ──────────────────────────────────────────────────────
    def _check_update(self):
        if HAS_UPDATER:
            check_for_update(
                on_update_found=lambda ver, url, sha256, changelog: self._sig_update.emit(ver, url, sha256, changelog)
            )

    def _show_update_dialog(self, ver: str, dl_url: str, sha256: str, changelog: str):
        _UpdateDialog(ver, dl_url, sha256, changelog, APP_VERSION, parent=self).exec()

    # ── UI construction ───────────────────────────────────────────────────
    def _build(self):
        self.setStyleSheet(f"""
            QMainWindow{{
                background:{C['bg']};
            }}
            QWidget{{
                color:{C['text']};
                font-family:'Roboto','DejaVu Sans','Arial',sans-serif;
                font-size:11px;
                font-weight:bold;
            }}
            QTabWidget::pane{{border:none;background:{C['bg']};}}
            QTabBar::tab{{
                background:{C['panel']};
                color:{C['text_dim']};
                padding:5px 18px;
                margin-right:2px;
                border-radius:3px 3px 0 0;
                font-weight:bold;font-size:13px;letter-spacing:1px;
            }}
            QTabBar::tab:selected{{
                background:{C['header']};
                color:{C['accent_lt']};
                border-bottom:2px solid {C['accent_lt']};
            }}
            QTabBar::tab:hover:!selected{{
                background:{C['hover']};
                color:{C['text']};
            }}
            QDialog, QMessageBox, QInputDialog{{
                background:{C['header']};
                color:{C['text']};
                font-family:'Roboto','DejaVu Sans','Arial',sans-serif;
                font-size:17px;
                font-weight:bold;
            }}
            QDialog QLabel, QMessageBox QLabel, QInputDialog QLabel{{
                color:{C['text']};
                font-size:17px;
                font-weight:bold;
            }}
            QDialog QLineEdit, QInputDialog QLineEdit{{
                background:{C['panel']};
                color:{C['text']};
                border:1px solid {C['border2']};
                border-radius:4px;
                padding:6px 10px;
                font-size:17px;
                font-weight:bold;
            }}
            QDialog QPushButton, QMessageBox QPushButton, QInputDialog QPushButton{{
                background:{C['accent']};
                color:white;
                border:none;
                border-radius:5px;
                padding:8px 24px;
                font-size:16px;
                font-weight:bold;
                min-width:80px;
            }}
            QDialog QPushButton:hover, QMessageBox QPushButton:hover, QInputDialog QPushButton:hover{{
                background:{C['accent_lt']};
            }}
            QToolTip{{
                color: {C['tooltip_text']};
                background-color: {C['tooltip_bg']};
                border: 1px solid {C['accent']};
                padding: 4px 8px;
                border-radius: 4px;
                font-size: 13px;
                font-weight: bold;
            }}
        """)

        cw = QWidget()
        self.setCentralWidget(cw)
        root = QVBoxLayout(cw)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # ── top bar ───────────────────────────────────────────────────────
        topbar = QWidget()
        topbar.setFixedHeight(54)
        topbar.setStyleSheet(
            f"background:{C['header']};border-bottom:1px solid {C['border2']};")
        tbl = QHBoxLayout(topbar)
        tbl.setContentsMargins(18, 0, 18, 0)
        tbl.setSpacing(14)

        logo = QLabel()
        logo.setStyleSheet('background:transparent;')
        _base_path = Path(sys._MEIPASS) if hasattr(sys, '_MEIPASS') else Path(__file__).parent
        for _name in ('icon_256.png', 'icon_256.ico', 'icon.png', 'icon.ico'):
            _icon_path = _base_path / 'assets' / _name
            if _icon_path.exists():
                logo.setPixmap(QPixmap(str(_icon_path)).scaled(
                    36, 36, Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation))
                break
        tbl.addWidget(logo)

        tbl.addSpacing(16)

        cue_wrap = QWidget()
        cue_wrap.setStyleSheet('background:transparent;')
        cue_lay = QHBoxLayout(cue_wrap)
        cue_lay.setContentsMargins(0, 0, 0, 0)
        cue_lay.setSpacing(4)
        self._cue_btns: list[CueButton] = []
        for i in range(1, 7):
            b = CueButton(i)
            self._cue_btns.append(b)
            cue_lay.addWidget(b)
        tbl.addWidget(cue_wrap)

        tbl.addSpacing(12)

        # Buscar música button
        self._btn_search = QPushButton('  BUSCAR MÚSICA')
        self._btn_search.setIcon(_flat_icon('lupa', 15, '#cccccc'))
        self._btn_search.setIconSize(QSize(15, 15))
        self._btn_search.setFixedHeight(34)
        self._btn_search.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._btn_search.setEnabled(False)   # habilitado só quando pasta configurada
        self._btn_search.setToolTip('Configure a pasta de músicas em ⚙ CONFIG. para habilitar')
        self._btn_search.setStyleSheet(f"""
            QPushButton{{
                background:{C['panel2']};color:{C['text']};
                border:1px solid {C['border2']};border-radius:5px;
                font-size:11px;font-weight:bold;letter-spacing:1px;padding:0 14px;
            }}
            QPushButton:hover{{
                background:{C['hover']};color:{C['accent_lt']};
                border-color:{C['accent_lt']};
            }}
            QPushButton:disabled{{
                background:{C['panel']};color:{C['text_dim']};
                border-color:{C['border']};
            }}
        """)
        self._btn_search.clicked.connect(self._open_search)
        tbl.addWidget(self._btn_search)

        tbl.addSpacing(8)

        # Limpar tocadas button
        _reset_bg, _reset_hover, _reset_border, _reset_fg = (
            ('#fdf0dc', '#fae6c2', '#cc9933', '#8a5a00') if THEME_IS_LIGHT else
            ('#2a1e08', '#352510', '#664d00', '#ffaa22')
        )
        btn_clear_played = QPushButton('  RESET')
        btn_clear_played.setIcon(_flat_icon('reset', 13, _reset_fg))
        btn_clear_played.setIconSize(QSize(13, 13))
        btn_clear_played.setFixedHeight(34)
        btn_clear_played.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        btn_clear_played.setToolTip('Limpar o histórico de músicas tocadas em todas as playlists')
        btn_clear_played.setStyleSheet(f"""
            QPushButton{{
                background:{_reset_bg};color:{_reset_fg};
                border:1px solid {_reset_border};border-radius:5px;
                font-size:11px;font-weight:bold;letter-spacing:1px;padding:0 14px;
            }}
            QPushButton:hover{{
                background:{_reset_hover};border-color:{_reset_fg};
            }}
        """)
        btn_clear_played.clicked.connect(self._clear_played)
        tbl.addWidget(btn_clear_played)

        tbl.addStretch()

        # Indicador de carregamento de metadados em background
        self._lbl_meta = QLabel('')
        self._lbl_meta.setStyleSheet(
            f'color:{C["text_dim"]};font-size:10px;background:transparent;'
        )
        self._lbl_meta.setVisible(False)
        tbl.addWidget(self._lbl_meta)
        tbl.addSpacing(8)

        self._clock = LocalClock()
        self._clock_timer = QTimer(self)
        self._clock_timer.setInterval(200)
        self._clock_timer.timeout.connect(self._update_clock)
        self._update_clock()
        self._clock_timer.start()
        tbl.addWidget(self._clock)
        tbl.addSpacing(4)

        # Settings gear button
        self._btn_settings = QPushButton('⚙')
        self._btn_settings.setFixedSize(36, 36)
        self._btn_settings.setToolTip('Configurações')
        self._btn_settings.setStyleSheet(f"""
            QPushButton{{
                background:transparent;
                color:{C['text_dim']};
                border:1px solid {C['border']};
                border-radius:5px;
                font-size:16px;
                font-weight:bold;
                padding:0;
            }}
            QPushButton:hover{{
                color:{C['accent_lt']};
                border-color:{C['border2']};
            }}
        """)
        self._btn_settings.clicked.connect(self._open_settings)
        tbl.addWidget(self._btn_settings)

        root.addWidget(topbar)

        # ── content area: sidebar + stack ────────────────────────────────
        content = QWidget()
        cl = QHBoxLayout(content)
        cl.setContentsMargins(0, 0, 0, 0)
        cl.setSpacing(0)

        # Left sidebar with numbered tab buttons
        sidebar = QWidget()
        sidebar.setFixedWidth(58)
        sidebar.setStyleSheet(
            f"background:{C['header']};border-right:1px solid {C['border2']};")
        sl = QVBoxLayout(sidebar)
        sl.setContentsMargins(3, 10, 3, 10)
        sl.setSpacing(6)

        self._tab_btns: list[QPushButton] = []
        for i in range(8):
            b = QPushButton(str(i + 1))
            b.setFixedSize(52, 36)
            b.setCheckable(True)
            b.setChecked(i == 0)
            b.clicked.connect(lambda _, idx=i: self._switch_tab(idx))
            b.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            b.customContextMenuRequested.connect(lambda _, idx=i: self._tab_layout_ctx_menu(idx))
            self._tab_btns.append(b)
            sl.addWidget(b)

        sl.addSpacing(4)
        self._btn_deck = QPushButton('PLAY\nDECK')
        self._btn_deck.setFixedSize(52, 36)
        self._btn_deck.setCheckable(True)
        self._btn_deck.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._btn_deck.clicked.connect(self._on_deck_btn)
        sl.addWidget(self._btn_deck)

        sl.addStretch()

        # Botões de utilidade
        _small_btn_style = f"""
            QPushButton{{background:{C['panel']};color:{C['text_dim']};
                border:1px solid {C['border2']};border-radius:4px;
                font-size:8px;font-weight:bold;letter-spacing:1px;}}
            QPushButton:hover{{background:{C['hover']};color:{C['text']};
                border-color:{C['accent_lt']};}}
        """
        btn_theme = QPushButton('TEMA')
        btn_theme.setFixedSize(52, 28)
        btn_theme.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        btn_theme.setStyleSheet(_small_btn_style)
        btn_theme.clicked.connect(lambda: _ThemeDialog(self).exec())
        sl.addWidget(btn_theme)

        sl.addSpacing(4)

        btn_shortcuts = QPushButton('ATALHOS')
        btn_shortcuts.setFixedSize(52, 28)
        btn_shortcuts.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        btn_shortcuts.setStyleSheet(_small_btn_style)
        btn_shortcuts.clicked.connect(lambda: ShortcutsDialog(self).exec())
        sl.addWidget(btn_shortcuts)

        sl.addSpacing(4)

        btn_download = QPushButton('BAIXAR\nMÚSICA')
        btn_download.setFixedSize(52, 36)
        btn_download.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        btn_download.setStyleSheet(_small_btn_style)
        btn_download.setToolTip('Baixar músicas/playlists do Spotify')
        btn_download.clicked.connect(self._open_download_dialog)
        sl.addWidget(btn_download)

        self._update_tab_btns(0)
        cl.addWidget(sidebar)

        # Stacked pages
        self._tab_layouts: list[tuple[int, int]] = [(4, 2)] * 8
        # Full panel data cache: preserves data for all panels across layout changes
        self._full_panel_data: list[list[dict]] = [[] for _ in range(8)]
        self._stack = QStackedWidget()
        for i in range(8):
            cols, rows = self._tab_layouts[i]
            page = TabPage(i, cols, rows)
            page.sig_play.connect(self._play_from_playlist)
            page.sig_play_pre.connect(self._play_pre)
            page.sig_stop.connect(self._stop)
            page.sig_cue.connect(self._on_cue)
            page.sig_focus.connect(self._on_focus)
            page.sig_activated.connect(self._set_active_panel)
            page.sig_track_name.connect(self._on_track_name_changed)
            self._pages.append(page)
            self._stack.addWidget(page)

        self._deck_panel = PlayDeckPanel(self._play_deck_engine)
        self._deck_panel.sig_play.connect(self._pd_play)
        self._deck_panel.sig_stop.connect(self._pd_stop_all)
        self._deck_panel.sig_ctx.connect(self._pd_ctx)
        self._deck_panel.sig_drop.connect(self._pd_set_slot)
        self._deck_panel.sig_undock_requested.connect(self._pd_undock)
        self._deck_panel.sig_dock_requested.connect(self._pd_dock)
        self._stack.addWidget(self._deck_panel)

        cl.addWidget(self._stack, 1)

        root.addWidget(content, 1)

        # ── bottom bar ────────────────────────────────────────────────────
        bottom = QWidget()
        bottom.setFixedHeight(132)
        bottom.setStyleSheet(
            f"background:{C['header']};")
        bl = QHBoxLayout(bottom)
        bl.setContentsMargins(0, 0, 10, 0)
        bl.setSpacing(0)

        # Wrapper: tab selector + stacked transport bars
        transport_wrap = QWidget()
        transport_wrap.setStyleSheet("background:transparent;")
        transport_wrap.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        twl = QVBoxLayout(transport_wrap)
        twl.setContentsMargins(0, 4, 0, 0)
        twl.setSpacing(2)

        tab_row = QWidget()
        tab_hl  = QHBoxLayout(tab_row)
        tab_hl.setContentsMargins(16, 0, 16, 0)
        tab_hl.setSpacing(0)
        self._btn_tab_saida = QPushButton('SAÍDA')
        self._btn_tab_pre   = QPushButton('PRÉ ESCUTA')
        for _tb in (self._btn_tab_saida, self._btn_tab_pre):
            _tb.setFixedHeight(15)
            _tb.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._btn_tab_saida.clicked.connect(lambda: self._switch_player_tab(0))
        self._btn_tab_pre  .clicked.connect(lambda: self._switch_player_tab(1))
        tab_hl.addWidget(self._btn_tab_saida)
        tab_hl.addWidget(self._btn_tab_pre)
        self._btn_stop_overlay = QPushButton('■  MIX TRAX')
        self._btn_stop_overlay.setFixedHeight(15)
        self._btn_stop_overlay.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._btn_stop_overlay.setStyleSheet(
            "QPushButton{background:#52326d;color:#fff;border:0;border-radius:3px;"
            "font-size:8px;font-weight:bold;padding:0 7px;}"
            "QPushButton:hover{background:#70478f;}")
        self._btn_stop_overlay.clicked.connect(self._stop_overlay)
        self._btn_stop_overlay.hide()
        tab_hl.addWidget(self._btn_stop_overlay)
        tab_hl.addStretch()
        twl.addWidget(tab_row)

        self._transport_stack = QStackedWidget()
        self._transport = TransportBar()
        self._transport.setStyleSheet("background:transparent;")
        self._pre_transport = TransportBar(accent_triplet=PRE_AC)
        self._pre_transport.setStyleSheet("background:transparent;")
        self._transport_stack.addWidget(self._transport)
        self._transport_stack.addWidget(self._pre_transport)
        twl.addWidget(self._transport_stack, 1)

        bl.addWidget(transport_wrap, 1)

        # VU separator
        self._vu_separator = QFrame()
        self._vu_separator.setFrameShape(QFrame.Shape.VLine)
        self._vu_separator.setStyleSheet(f"color:{C['border2']};margin:10px 0;")
        bl.addWidget(self._vu_separator)

        self._vu_preferred_width = 0
        self._vu_resize_handle = VUResizeHandle()
        self._vu_resize_handle.sig_started.connect(self._start_vu_resize)
        self._vu_resize_handle.sig_resized.connect(self._resize_analog_vu)
        self._vu_resize_handle.sig_finished.connect(self._save_analog_vu_width)
        bl.addWidget(self._vu_resize_handle)

        self._analog_vu_wrap = QWidget()
        analog_layout = QHBoxLayout(self._analog_vu_wrap)
        analog_layout.setContentsMargins(5, 5, 5, 5)
        analog_layout.setSpacing(4)
        self._analog_meters = {}
        self._vu_branding = {}
        for channel, title in _VU_CHANNELS.items():
            meter = BrandedVUMeter(title)
            meter.sig_customize.connect(self._open_vu_branding)
            self._analog_meters[channel] = meter
            analog_layout.addWidget(meter, 1)
        bl.addWidget(self._analog_vu_wrap)

        # VU horizontal + Sonoplastia
        vu_wrap = QWidget()
        self._sfx_wrap = vu_wrap
        vu_root = QVBoxLayout(vu_wrap)
        vu_root.setContentsMargins(6, 2, 6, 7)
        vu_root.setSpacing(2)

        self._hvu_l = HDigitalVUBar('L')
        self._hvu_r = HDigitalVUBar('R')
        vu_root.addWidget(self._hvu_l)
        vu_root.addWidget(self._hvu_r)

        # ── Sonoplastia: header com abas ─────────────────────────────────
        sfx_header = QWidget()
        sfx_h = QHBoxLayout(sfx_header)
        self._sfx_header = sfx_h
        sfx_h.setContentsMargins(0, 0, 0, 0)
        sfx_h.setSpacing(4)
        sfx_lbl = QLabel('SONOPLASTIA')
        sfx_lbl.setStyleSheet(
            f"color:{C['text_dim']};font-size:9px;font-weight:bold;letter-spacing:2px;")
        sfx_h.addWidget(sfx_lbl)
        sfx_h.addStretch()
        self._btn_sfx_metralhadora = QPushButton('Metralhadora')
        self._btn_sfx_metralhadora.setCheckable(True)
        self._btn_sfx_metralhadora.setFixedHeight(16)
        self._btn_sfx_metralhadora.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._btn_sfx_metralhadora.setToolTip(
            'Ative para reiniciar o som ao apertar o mesmo botão durante a reprodução.')
        self._btn_sfx_metralhadora.setStyleSheet(
            f"QPushButton{{background:{C['panel2']};color:{C['text_dim']};"
            f"border:1px solid {C['border2']};border-radius:3px;"
            f"font-size:9px;font-weight:bold;padding:0 6px;}}"
            f"QPushButton:hover{{background:{C['hover']};}}"
            f"QPushButton:checked{{background:{C['sel']};color:#ffffff;"
            f"border-color:{C['accent_lt']};}}")
        self._btn_sfx_metralhadora.clicked.connect(
            lambda checked: DB.set_setting('sfx_metralhadora', '1' if checked else '0'))
        sfx_h.addWidget(self._btn_sfx_metralhadora)
        _stop_bg, _stop_hover, _stop_border, _stop_fg = (
            ('#fbe0e0', '#f6c9c9', '#e6432a', '#c62828') if THEME_IS_LIGHT else
            ('#5a0000', '#7a0000', '#aa0000', '#ff4444')
        )
        btn_stop = QPushButton(' STOP')
        btn_stop.setIcon(_flat_icon('stop', 10, _stop_fg))
        btn_stop.setIconSize(QSize(10, 10))
        btn_stop.setFixedSize(46, 16)
        btn_stop.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        btn_stop.setStyleSheet(
            f"QPushButton{{background:{_stop_bg};color:{_stop_fg};"
            f"border:1px solid {_stop_border};border-radius:3px;"
            f"font-size:7px;font-weight:bold;padding:0;}}"
            f"QPushButton:hover{{background:{_stop_hover};border-color:{_stop_fg};}}")
        btn_stop.clicked.connect(self._sfx_stop_all)
        sfx_h.addWidget(btn_stop)
        sfx_h.addSpacing(4)
        btn_sfx_vol = QPushButton()
        btn_sfx_vol.setIcon(_flat_icon('sliders', 11, C['text_dim']))
        btn_sfx_vol.setIconSize(QSize(11, 11))
        btn_sfx_vol.setFixedSize(20, 16)
        btn_sfx_vol.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        btn_sfx_vol.setToolTip('Ajustar volume da sonoplastia e da música principal')
        btn_sfx_vol.setStyleSheet(
            f"QPushButton{{background:{C['panel2']};"
            f"border:1px solid {C['border2']};border-radius:3px;padding:0;}}"
            f"QPushButton:hover{{background:{C['hover']};border-color:{C['accent_lt']};}}")
        btn_sfx_vol.clicked.connect(self._open_sfx_volume_dialog)
        sfx_h.addWidget(btn_sfx_vol)
        sfx_h.addSpacing(4)
        self._sfx_tab_btns = []
        for pi, letter in enumerate('ABCDE'):
            tb = QPushButton(letter)
            tb.setFixedSize(22, 16)
            tb.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            tb.setStyleSheet(self._sfx_tab_style(pi == 0))
            tb.clicked.connect(lambda _, p=pi: self._sfx_page_switch(p))
            self._sfx_tab_btns.append(tb)
            sfx_h.addWidget(tb)
        vu_root.addWidget(sfx_header)

        # ── 10 botões da aba atual (2 linhas × 5) ────────────────────────
        sfx_grid = QGridLayout()
        sfx_grid.setSpacing(2)
        sfx_grid.setContentsMargins(0, 0, 0, 0)
        self._sfx_btns = []
        for i in range(10):
            btn = _SFXBtn(i)
            btn.setText(f'{(i+1)%10}\n— vazio —')
            btn.setFixedHeight(30)
            btn.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            btn.setStyleSheet(self._sfx_btn_style(None))
            btn.clicked.connect(lambda _, idx=i: self._play_sfx(idx))
            btn.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            btn.customContextMenuRequested.connect(
                lambda pos, idx=i, b=btn: self._sfx_ctx(idx, b))
            btn.sig_drop.connect(self._sfx_drop)
            self._sfx_btns.append(btn)
            sfx_grid.addWidget(btn, i // 5, i % 5)
        for column in range(5):
            sfx_grid.setColumnStretch(column, 1)
        vu_root.addLayout(sfx_grid)

        bl.addWidget(vu_wrap)

        root.addWidget(bottom)
        self._set_vu_style('analog')
        self._update_player_tab_style(0)

    # ── signal wiring ─────────────────────────────────────────────────────
    def _wire(self):
        e = self._engine
        e.sig_pos   .connect(self._on_pos)
        e.sig_state .connect(self._transport.set_state)
        e.sig_dur   .connect(self._transport.set_duration)
        e.sig_vu    .connect(self._on_vu)
        e.sig_ended .connect(self._on_ended)
        e.sig_loaded.connect(self._on_load_result)
        e.sig_output_failed.connect(self._clear_playing)

        t = self._transport
        t.sig_play  .connect(e.play)
        t.sig_pause .connect(e.pause)
        t.sig_stop  .connect(self._stop)
        t.sig_prev  .connect(self._prev)
        t.sig_next  .connect(self._next)
        t.sig_seek  .connect(e.seek)
        t.sig_volume.connect(e.set_volume)

        pe = self._pre_engine
        pe.sig_pos   .connect(self._on_pre_pos)
        pe.sig_state .connect(self._pre_transport.set_state)
        pe.sig_dur   .connect(self._pre_transport.set_duration)
        pe.sig_ended .connect(self._on_pre_ended)
        pe.sig_loaded.connect(self._on_pre_load_result)
        pe.sig_output_failed.connect(self._on_pre_output_failed)

        pt = self._pre_transport
        pt.sig_play  .connect(self._resume_preview)
        pt.sig_pause .connect(pe.pause)
        pt.sig_stop  .connect(self._pre_stop)
        pt.sig_prev  .connect(self._pre_prev)
        pt.sig_next  .connect(self._pre_next)
        pt.sig_seek  .connect(pe.seek)
        pt.sig_volume.connect(pe.set_volume)

        self._overlay_engine.sig_loaded.connect(self._on_overlay_loaded)
        self._overlay_engine.sig_ended.connect(self._on_overlay_ended)
        self._overlay_engine.sig_output_failed.connect(self._on_overlay_failed)

        xe = self._xfade_engine
        xe.sig_loaded.connect(self._on_xfade_loaded)
        xe.sig_ended .connect(self._on_xfade_ended)

        self._cue_window.sig_cue_changed.connect(self._on_cue_changed)

        for i, b in enumerate(self._cue_btns):
            b.clicked.connect(lambda _, idx=i: self._on_cue_btn(idx))

        for i in range(10):
            digit = (i + 1) % 10
            # só no teclado numérico (KeypadModifier) — sem isso, o mesmo atalho
            # também disparava com os números acima das letras
            key = getattr(Qt.Key, f'Key_{digit}')
            sc = QShortcut(QKeySequence(key | Qt.KeyboardModifier.KeypadModifier), self)
            sc.setContext(Qt.ShortcutContext.WindowShortcut)
            sc.activated.connect(lambda idx=i: self._play_sfx(idx))

        QApplication.instance().installEventFilter(self)

    def eventFilter(self, obj, event):
        from PyQt6.QtCore import QEvent
        if (event.type() == QEvent.Type.KeyPress
                and QApplication.activeWindow() is self):
            key    = event.key()
            mods   = event.modifiers()
            ctrl   = bool(mods & Qt.KeyboardModifier.ControlModifier)
            alt    = bool(mods & Qt.KeyboardModifier.AltModifier)
            shift  = bool(mods & Qt.KeyboardModifier.ShiftModifier)
            keypad = bool(mods & Qt.KeyboardModifier.KeypadModifier)

            # Ctrl+F abre a busca mesmo com o foco no campo de filtrar da playlist
            if ctrl and not alt and not shift and key == Qt.Key.Key_F and self._btn_search.isEnabled():
                self._open_search()

            # Ctrl+P alterna entre SAÍDA e PRÉ ESCUTA
            if ctrl and not alt and not shift and key == Qt.Key.Key_P:
                cur = self._transport_stack.currentIndex()
                self._switch_player_tab(1 - cur)
                return True

            # Esc → limpa o filtro da playlist ativa (funciona mesmo com o
            # foco já no campo de filtro, por isso vem antes do early-return
            # de QLineEdit logo abaixo)
            if not ctrl and not alt and not shift and key == Qt.Key.Key_Escape:
                if self._active_panel is not None and self._active_panel._filter_edit.text():
                    self._active_panel._filter_edit.clear()
                    self._active_panel._list.setFocus()
                    return True

            # Ctrl+Enter também funciona quando o campo de filtro está focado.
            if ctrl and not alt and not shift and key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                self._preview_selected()
                return True

            focused = QApplication.focusWidget()
            if isinstance(focused, QLineEdit):
                return False
            plain = not ctrl and not alt and not shift

            _NUM = {
                Qt.Key.Key_0: 0, Qt.Key.Key_1: 1, Qt.Key.Key_2: 2,
                Qt.Key.Key_3: 3, Qt.Key.Key_4: 4, Qt.Key.Key_5: 5,
                Qt.Key.Key_6: 6, Qt.Key.Key_7: 7, Qt.Key.Key_8: 8,
                Qt.Key.Key_9: 9,
            }

            # Ctrl+Alt+0,1,2 → playlists 10, 11, 12
            if ctrl and alt and not shift and key in (Qt.Key.Key_0, Qt.Key.Key_1, Qt.Key.Key_2):
                self._focus_playlist(9 + _NUM[key])
                return True

            # Alt+1…9 → abas (índice 0–7; 9 ignorado se não existir)
            if alt and not ctrl and not shift and key in _NUM:
                tab_idx = _NUM[key] - 1
                if 0 <= tab_idx < len(self._pages):
                    self._switch_tab(tab_idx)
                    self._focus_playlist(0)
                return True

            # Ctrl+1…9 → playlists 1–9  (Ctrl+F já tratado acima)
            if ctrl and not alt and not shift:
                if key in _NUM and _NUM[key] >= 1:
                    self._focus_playlist(_NUM[key] - 1)
                    return True

            # Ctrl+Espaço → play/pause pré-escuta
            if ctrl and not alt and not shift and key == Qt.Key.Key_Space:
                if self._pre_engine.state == 'playing':
                    self._pre_engine.pause()
                else:
                    self._resume_preview()
                return True

            # Ctrl+← → seek pré-escuta ±2s
            if ctrl and not alt and not shift and key in (Qt.Key.Key_Left, Qt.Key.Key_Right):
                dur = self._pre_engine.duration
                if dur > 0:
                    delta = 2.0 / dur
                    frac  = self._pre_engine._pos_frac()
                    self._pre_engine.seek(max(0.0, frac - delta) if key == Qt.Key.Key_Left
                                          else min(1.0, frac + delta))
                return True

            # Enter → toca música selecionada na saída principal
            if plain and key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                if self._active_panel:
                    idx2 = self._active_panel._list.currentIndex()
                    if idx2.isValid():
                        path = self._active_panel._model.path_at(idx2.row())
                        if path:
                            self._play_from_playlist(path, self._active_panel)
                return True

            # Espaço → play/pause saída principal
            if plain and key == Qt.Key.Key_Space:
                if self._engine.state == 'playing':
                    self._engine.pause()
                else:
                    self._engine.play()
                return True

            # ← → seek ±2s  |  F1–F6 → CUE  (sem modificadores)
            if plain:
                dur = self._engine.duration
                if dur > 0 and key in (Qt.Key.Key_Left, Qt.Key.Key_Right):
                    delta = 2.0 / dur
                    frac  = self._engine._pos_frac()
                    self._engine.seek(max(0.0, frac - delta) if key == Qt.Key.Key_Left
                                      else min(1.0, frac + delta))
                    return True
                _FN = {Qt.Key.Key_F1: 0, Qt.Key.Key_F2: 1, Qt.Key.Key_F3: 2,
                       Qt.Key.Key_F4: 3, Qt.Key.Key_F5: 4, Qt.Key.Key_F6: 5}
                if key in _FN:
                    self._on_cue_btn(_FN[key])
                    return True

            # Caractere imprimível → redireciona para o filtro do painel ativo
            # (teclado numérico fica de fora — é reservado pra sonoplastia)
            if self._active_panel is not None:
                text = event.text()
                if text and text.isprintable() and not ctrl and not alt and not keypad:
                    fe = self._active_panel._filter_edit
                    fe.setFocus()
                    fe.setText(fe.text() + text)
                    fe.setCursorPosition(len(fe.text()))
                    return True
                if (key == Qt.Key.Key_Backspace and not ctrl and not alt
                        and self._active_panel._filter_edit.text()):
                    fe = self._active_panel._filter_edit
                    fe.setFocus()
                    return False   # deixa o backspace agir normalmente no campo

        return False

    def _focus_playlist(self, idx: int):
        cur_page = self._pages[self._stack.currentIndex()]
        panels   = cur_page.get_panels()
        if idx >= len(panels):
            return
        target = panels[idx]
        # mesma razão do _switch_tab: sem limpar, o CUE ficava com o estado
        # da música focada na playlist anterior até um clique novo
        self._focused = None
        self._refresh_cue_buttons()
        for p in panels:
            is_playing = bool(self._current and self._current in p._model.paths())
            if is_playing:
                p.set_active(True)
            elif p is target:
                p.set_focused()
            else:
                p.set_active(False)
        lst = target._list
        lst.setFocus()
        if not lst.currentIndex().isValid() and target._model.rowCount() > 0:
            for i in range(target._model.rowCount()):
                if not lst.isRowHidden(i):
                    lst.setCurrentIndex(target._model.index(i))
                    break

    def _on_cue_changed(self, path: str):
        # Repaint all playlist lists so the CUE badge appears/updates
        for pg in self._pages:
            for panel in pg.get_panels():
                panel._list.update()
        self._refresh_cue_buttons()

    def _on_focus(self, path: str):
        self._focused = path
        self._refresh_cue_buttons()
        # Debounce: hold 80 ms so rapid arrow-key navigation doesn't trigger
        # dozens of setStyleSheet calls per second.
        self._focus_timer.start()

    def _update_focused_panel_style(self, path: str = ''):
        path = path or self._focused or ''
        for pg in self._pages:
            for panel in pg.get_panels():
                is_playing = bool(self._current and panel is self._cur_panel
                                  and panel._model.contains(self._current))
                is_focused = bool(path and path in panel._model.paths())
                if is_playing:
                    panel.set_active(True)
                elif is_focused:
                    panel.set_focused()
                else:
                    panel.set_active(False)

    def _refresh_cue_buttons(self):
        path = self._focused or self._current
        slots = _cue_slots(path) if path else [None] * 6
        for i, btn in enumerate(self._cue_btns):
            if slots[i] is not None:
                btn.set_active(True, CUE_SLOT_HUES_DIM[i], CUE_SLOT_HUES[i])
            else:
                btn.set_active(False)

    def _on_cue_btn(self, idx: int):
        path = self._focused or self._current
        if not path:
            return
        slots = _cue_slots(path)
        frac = slots[idx]
        if frac is None:
            return
        if path != self._current:
            # precisa carregar outra música — ação de CUE executada em _on_load_result;
            # não para o engine: ele continua tocando até o swap atômico em _on_loaded
            self._current      = path
            self._pending_path = path
            self._pending_cue  = lambda: self._apply_cue(path, idx, frac)
            self._set_current_playlist(path, self._active_panel)
            name = display_name(path)
            self._transport.set_song(name)
            self._request_cover(path, self._transport.set_cover,
                                 lambda: self._current == path)
            for pg in self._pages:
                pg.set_playing(path, self._cur_panel)
            self._engine.load(path, auto_cue=False)
            self._refresh_cue_buttons()
            return
        self._apply_cue(path, idx, frac)

    def _apply_cue(self, path: str, idx: int, frac: float):
        use_fade    = _cue_fadein(path)[idx]
        was_playing = self._engine.state == 'playing'
        if use_fade:
            fade_active = hasattr(self, '_fade_timer') and self._fade_timer.isActive()
            target_vol  = self._fade_target if fade_active else self._engine._volume
            if fade_active:
                self._fade_timer.stop()
            self._engine.set_volume(0.0)
        self._engine.seek(frac)
        if not was_playing:
            self._engine.play()
        if use_fade:
            self._fade_in(target_vol)
        self._refresh_cue_buttons()

    def _fade_in(self, target: float = None, duration_ms: int = 1200):
        if target is None:
            target = self._engine._volume
        self._engine.set_volume(0.0)
        self._fade_target  = target
        self._fade_steps   = 30
        self._fade_step    = 0
        if not hasattr(self, '_fade_timer'):
            self._fade_timer = QTimer(self)
            self._fade_timer.timeout.connect(self._do_fade_step)
        self._fade_timer.start(duration_ms // self._fade_steps)

    def _do_fade_step(self):
        self._fade_step += 1
        v = self._fade_target * (self._fade_step / self._fade_steps)
        self._engine.set_volume(min(v, self._fade_target))
        if self._fade_step >= self._fade_steps:
            self._fade_timer.stop()
            self._engine.set_volume(self._fade_target)

    def _refresh_panel_styles(self):
        for pg in self._pages:
            for panel in pg.get_panels():
                panel.set_active(False)

    # ── tab navigation ────────────────────────────────────────────────────
    def _load_tab_panels(self, idx: int) -> None:
        """Popula os painéis de uma aba (lazy — só na primeira visita)."""
        if idx in getattr(self, '_lazy_loaded_tabs', set()):
            return
        pages_data  = getattr(self, '_lazy_pages_data',  [])
        track_names = getattr(self, '_lazy_track_names', {})
        if idx >= len(self._pages):
            return
        page       = self._pages[idx]
        page_panels = pages_data[idx] if idx < len(pages_data) else []
        for panel_idx, panel_obj in enumerate(page.get_panels()):
            d = page_panels[panel_idx] if panel_idx < len(page_panels) else {}
            panel_obj._name = d.get('name', panel_obj._default_name)
            panel_obj._lbl.setText(panel_obj._name)
            panel_obj._repeat = int(d.get('repeat', 0)) % 3
            panel_obj._sequential = bool(d.get('sequential', True))
            panel_obj._overlay = bool(d.get('overlay', False))
            panel_obj.set_column_fraction(d.get('artist_column_fraction'))
            panel_obj._apply_repeat_style()
            if d.get('automix'):
                panel_obj._automix = True
                panel_obj._apply_automix_style()
            try:
                fade = int(d.get('automix_fade_secs', 5))
                if fade in (5, 10, 15):
                    panel_obj._automix_fade_secs = fade
                    panel_obj._btn_automix.setToolTip(
                        f'Auto Mix: crossfade automático de {fade}s entre músicas\n'
                        f'Clique direito para alterar a duração'
                    )
            except (TypeError, ValueError):
                pass
            panel_obj.load_paths(d.get('songs', []), track_names)
            panel_obj._upd_count()
        self._lazy_loaded_tabs.add(idx)
        log.info(f'_load_tab_panels: aba {idx} carregada')

    def _switch_tab(self, idx: int):
        self._stack.setCurrentIndex(idx)
        self._update_tab_btns(idx)
        # Limpa o foco ao trocar de aba — sem isso, o botão de CUE ficava
        # mostrando o estado da música focada na aba anterior (ou nem
        # atualizava) até clicar em outra música e voltar.
        self._focused = None
        self._refresh_cue_buttons()

    def _set_active_panel(self, panel: 'PlaylistPanel'):
        self._active_panel = panel

    def _update_tab_btns(self, active: int):
        _active_ss = f"""
            QPushButton{{
                background:{C['accent']};
                color:white;
                border:none;
                border-radius:8px;
                font-size:17px;
                font-weight:bold;
            }}
        """
        _inactive_ss = f"""
            QPushButton{{
                background:{C['panel2']};
                color:{C['text_dim']};
                border:1px solid {C['border2']};
                border-radius:8px;
                font-size:17px;
                font-weight:bold;
            }}
            QPushButton:hover{{
                background:{C['hover']};
                color:{C['text']};
                border:1px solid {C['accent']};
            }}
        """
        for i, b in enumerate(self._tab_btns):
            b.setStyleSheet(_active_ss if i == active else _inactive_ss)
        deck_active = (active == 8)
        self._btn_deck.setChecked(deck_active)
        self._btn_deck.setStyleSheet(
            _active_ss.replace('font-size:17px;', 'font-size:10px;') if deck_active
            else _inactive_ss.replace('font-size:17px;', 'font-size:10px;')
        )

    def _tab_layout_ctx_menu(self, tab_idx: int):
        cols, rows = self._tab_layouts[tab_idx]
        dlg = LayoutDialog(cols, rows, parent=self)
        if dlg.exec():
            self._set_tab_layout(tab_idx, *dlg.chosen())

    _PANEL_LAYOUTS = [(1,1),(2,1),(3,1),(4,1),(5,1),(6,1),(7,1),(2,2),(3,2),(4,2),(3,3),(4,3)]
    _MAX_PANELS_PER_TAB = 12  # 4×3

    @staticmethod
    def _smallest_layout_for(n: int) -> tuple:
        for c, r in MainWindow._PANEL_LAYOUTS:
            if c * r >= n:
                return (c, r)
        return (4, 3)

    def _flush_tab_to_cache(self, tab_idx: int) -> None:
        """Sync current visible panel state into _full_panel_data[tab_idx]."""
        visible = self._pages[tab_idx].to_dict()
        cache = self._full_panel_data[tab_idx]
        for j, d in enumerate(visible):
            if j < len(cache):
                cache[j] = d
            else:
                cache.append(d)

    def _tab_active_panels(self, tab_idx: int) -> list:
        """Return only panels with songs from _full_panel_data[tab_idx], ordered by position."""
        return [d for d in self._full_panel_data[tab_idx] if d.get('songs')]

    def _rebuild_tab(self, tab_idx: int, cols: int, rows: int,
                     track_names: dict) -> None:
        """Replace tab's page with a new (cols×rows) layout and populate from cache."""
        old = self._pages[tab_idx]
        if self._overlay_panel in old.get_panels():
            self._stop_overlay()
        self._stack.removeWidget(old)
        old.deleteLater()
        page = TabPage(tab_idx, cols, rows)
        page.sig_play.connect(self._play_from_playlist)
        page.sig_play_pre.connect(self._play_pre)
        page.sig_stop.connect(self._stop)
        page.sig_cue.connect(self._on_cue)
        page.sig_focus.connect(self._on_focus)
        page.sig_activated.connect(self._set_active_panel)
        page.sig_track_name.connect(self._on_track_name_changed)
        page.set_track_columns(self._track_columns_enabled, self._track_column_fraction)
        self._pages[tab_idx] = page
        self._stack.insertWidget(tab_idx, page)
        self._tab_layouts[tab_idx] = (cols, rows)
        cache = self._full_panel_data[tab_idx]
        for j, panel_obj in enumerate(page.get_panels()):
            if j >= len(cache):
                break
            d = cache[j]
            name = d.get('name') or panel_obj._default_name
            panel_obj._name = name
            panel_obj._lbl.setText(name)
            panel_obj._repeat = int(d.get('repeat', 0)) % 3
            panel_obj._sequential = bool(d.get('sequential', True))
            panel_obj._overlay = bool(d.get('overlay', False))
            panel_obj.set_column_fraction(d.get('artist_column_fraction'))
            panel_obj._apply_repeat_style()
            panel_obj.load_paths(d.get('songs', []), track_names)
            panel_obj._upd_count()

    def _push_panels_forward(self, start_tab: int, panels: list,
                              track_names: dict) -> None:
        """Prepend overflow panels to subsequent tabs (before existing panels).
        Empty/placeholder panels in receiving tabs are discarded."""
        panels = [d for d in panels if d.get('songs')]
        if not panels:
            return
        remaining = list(panels)
        for tab_idx in range(start_tab, 8):
            if not remaining:
                break
            # Keep only panels with songs in the receiving tab
            existing = self._tab_active_panels(tab_idx)
            space = self._MAX_PANELS_PER_TAB - len(existing)
            if space <= 0:
                continue
            to_add = remaining[:space]
            remaining = remaining[space:]
            # Prepend: pushed panels come first, then this tab's own panels
            new_cache = to_add + existing
            self._full_panel_data[tab_idx] = new_cache
            self._rebuild_tab(tab_idx, *self._smallest_layout_for(len(new_cache)),
                              track_names)

    def _pull_panels_from_next(self, start_tab: int, needed: int,
                                track_names: dict) -> list:
        """Pull panels from the front of subsequent tabs (reversing a push).
        Returns the pulled panel dicts."""
        pulled = []
        for tab_idx in range(start_tab, 8):
            if len(pulled) >= needed:
                break
            existing = self._tab_active_panels(tab_idx)
            if not existing:
                continue
            take = min(needed - len(pulled), len(existing))
            pulled.extend(existing[:take])
            remaining = existing[take:]
            self._full_panel_data[tab_idx] = remaining
            if remaining:
                self._rebuild_tab(tab_idx, *self._smallest_layout_for(len(remaining)),
                                  track_names)
            else:
                # Tab emptied: keep current layout but clear visible panels
                self._rebuild_tab(tab_idx, *self._tab_layouts[tab_idx], track_names)
        return pulled

    def _set_tab_layout(self, tab_idx: int, cols: int, rows: int):
        if (cols, rows) == self._tab_layouts[tab_idx]:
            return

        track_names = DB.get_track_names() if DB._conn else {}
        self._flush_tab_to_cache(tab_idx)

        # Work only with panels that have content (strip empty placeholders)
        active = self._tab_active_panels(tab_idx)
        self._full_panel_data[tab_idx] = active
        n_new = cols * rows

        if n_new < len(active):
            # Reducing: push overflow to subsequent tabs
            self._full_panel_data[tab_idx] = active[:n_new]
            self._push_panels_forward(tab_idx + 1, active[n_new:], track_names)
        elif n_new > len(active):
            # Expanding: pull from subsequent tabs to fill new slots
            needed = n_new - len(active)
            pulled = self._pull_panels_from_next(tab_idx + 1, needed, track_names)
            self._full_panel_data[tab_idx] = active + pulled

        self._rebuild_tab(tab_idx, cols, rows, track_names)
        self._stack.setCurrentIndex(tab_idx)

    # ── slots ─────────────────────────────────────────────────────────────
    def _request_cover(self, path: str | None, setter, guard) -> None:
        """Aplica a capa via `setter` (ex.: self._transport.set_cover) sem
        travar a UI: abrir o arquivo + parsear tags + decodificar a imagem
        embutida rodava síncrono na thread principal a cada troca de faixa,
        e era sentido como uma micro-travada ao tocar músicas em sequência.
        Agora só usa o cache (instantâneo) ou dispara um _CoverLoadThread e
        aplica o resultado depois, se `guard()` ainda disser que essa capa
        continua sendo a da faixa atual (evita aplicar capa de faixa já trocada)."""
        if not path:
            setter(get_cover_placeholder(78))
            return
        key = (path, _file_mtime(path), 78)
        if key in _COVER_CACHE:
            _COVER_CACHE.move_to_end(key)
            pm = _COVER_CACHE[key]
            setter(pm if pm is not None else get_cover_placeholder(78))
            return

        th = _CoverLoadThread(path, 78)
        self._cover_loaders.append(th)

        def _done(p, size, img, _th=th):
            try:
                self._cover_loaders.remove(_th)
            except ValueError:
                pass
            pm = QPixmap.fromImage(img) if img is not None else None
            _COVER_CACHE[(p, _file_mtime(p), size)] = pm
            if len(_COVER_CACHE) > _COVER_CACHE_MAX:
                _COVER_CACHE.popitem(last=False)
            if guard():
                setter(pm if pm is not None else get_cover_placeholder(78))

        th.sig_done.connect(_done)
        th.start()

    def _set_current_playlist(self, path: str, panel: PlaylistPanel | None):
        self._cur_panel = None
        self._cur_row = -1
        if panel is not None:
            paths = panel._model.paths()
            if path in paths:
                self._cur_panel = panel
                self._cur_row = paths.index(path)
                return
        for page in self._pages:
            for candidate in page.get_panels():
                paths = candidate._model.paths()
                if path in paths:
                    self._cur_panel = candidate
                    self._cur_row = paths.index(path)
                    return

    def _play_from_playlist(self, path: str, panel: PlaylistPanel, toggle: bool = False):
        if self._transport_stack.currentIndex() == 1:
            self._play_pre(path)
        elif panel._overlay:
            if toggle and path == self._overlay_current and panel is self._overlay_panel:
                self._stop_overlay()
            else:
                self._play_overlay(path, panel)
        elif toggle and path == self._current and panel is self._cur_panel:
            self._stop()
        else:
            self._play(path, panel)

    def _play(self, path: str, panel: PlaylistPanel | None = None):
        if self._xfade_active:
            self._cancel_xfade()
        self._current      = path
        self._pending_path = path
        self._pending_cue  = None
        self._load_autoplay = True
        PLAYED_PATHS.add(path)

        self._set_current_playlist(path, panel)
        # O carregamento roda em paralelo com a atualização da interface.
        self._engine.load(path, auto_cue=CUE_DEFAULT_START.get(path) is None)

        panel_name = None
        if self._cur_panel is not None:
            panel_name = self._cur_panel._model.name_at(self._cur_row)
        name = panel_name or display_name(path)
        self._transport.set_song(name)
        self._request_cover(path, self._transport.set_cover,
                             lambda: self._current == path)
        for pg in self._pages:
            pg.set_playing(path, self._cur_panel)
        self._refresh_cue_buttons()

    def _on_load_result(self, success: bool):
        if not success:
            path = getattr(self, '_pending_path', None)
            ext  = Path(path).suffix.upper() if path else ''
            QMessageBox.warning(
                self, 'Formato não suportado',
                f'Não foi possível carregar o arquivo:\n{Path(path).name if path else ""}\n\n'
                f'Formato {ext} não é suportado pelo backend de áudio.'
            )
            return
        # autoplay: sempre executado na thread principal via este slot
        if getattr(self, '_load_autoplay', False):
            self._load_autoplay = False
            path        = getattr(self, '_pending_path', None) or self._current
            default_idx = CUE_DEFAULT_START.get(path) if path else None
            slots       = CUE_POINTS.get(path) if path else None
            if default_idx is not None and slots and slots[default_idx] is not None:
                # começa direto do CUE marcado como padrão, em vez do início
                self._apply_cue(path, default_idx, slots[default_idx])
            else:
                self._engine.play()
        # ação de CUE pendente (quando _on_cue_btn carregou nova música)
        cb = getattr(self, '_pending_cue', None)
        if cb:
            self._pending_cue = None
            cb()

    def _stop(self):
        if self._xfade_active:
            self._cancel_xfade()
        self._load_autoplay = False  # cancela autoplay de carregamento em progresso
        self._engine.stop()
        self._clear_playing()

    def _clear_playing(self):
        if self._xfade_active:
            self._cancel_xfade()
        self._current = None
        for pg in self._pages:
            pg.set_playing(None)
        self._refresh_cue_buttons()

    def _on_pos(self, frac: float):
        self._transport.set_pos(frac, self._engine.pos_seconds())
        if (not self._xfade_active
                and not self._engine._pending_load
                and self._cur_panel is not None
                and self._cur_panel._sequential
                and getattr(self._cur_panel, '_automix', False)):
            dur        = self._engine.duration
            fade_secs  = getattr(self._cur_panel, '_automix_fade_secs', 5)
            if dur > fade_secs * 2:
                remaining = dur - self._engine.pos_seconds()
                if 0 < remaining <= fade_secs:
                    self._start_xfade()

    def _on_vu(self, l: float, r: float):
        if self._vu_style == 'analog':
            self._analog_meters['left'].set_level(l)
            self._analog_meters['right'].set_level(r)
        else:
            self._hvu_l.set_level(l)
            self._hvu_r.set_level(r)

    def _set_vu_style(self, style: str):
        self._vu_style = style if style in _VU_STYLES else 'analog'
        analog = self._vu_style == 'analog'
        self._analog_vu_wrap.setVisible(analog)
        self._vu_resize_handle.setVisible(analog)
        self._vu_separator.setVisible(not analog)
        for meter in (self._hvu_l, self._hvu_r):
            meter.set_meter_style(self._vu_style)
            meter.setVisible(not analog)
        self._on_vu(0.0, 0.0)
        self._update_vu_layout()

    def _update_vu_layout(self):
        analog = self._vu_style == 'analog'
        width = max(900, self.width())
        self._sfx_header.setSpacing(3 if analog else 4)
        sfx_width = max(346, min(450, width * 35 // 100)) if analog else 540
        self._sfx_wrap.setFixedWidth(sfx_width)
        minimum, maximum = self._vu_width_limits()
        preferred = self._vu_preferred_width or min(340, width // 4)
        vu_width = max(minimum, min(maximum, preferred))
        self._analog_vu_wrap.setFixedWidth(vu_width)
        room = width - sfx_width - 10
        room -= vu_width + self._vu_resize_handle.width() if analog else 3
        compact_player = analog or room < 520
        for player in (self._transport, self._pre_transport):
            player.set_compact(compact_player, show_cover=not compact_player or room >= 380)

    def _vu_width_limits(self) -> tuple[int, int]:
        minimum = self._analog_vu_wrap.minimumSizeHint().width()
        available = max(900, self.width()) - self._sfx_wrap.width() - self._vu_resize_handle.width() - 10
        return minimum, max(minimum, min(600, available - 320))

    def _start_vu_resize(self):
        self._vu_drag_start_width = self._analog_vu_wrap.width()

    def _resize_analog_vu(self, delta: int):
        minimum, maximum = self._vu_width_limits()
        candidate = max(minimum, min(maximum, self._vu_drag_start_width + delta))
        if candidate != self._analog_vu_wrap.width():
            self._vu_preferred_width = candidate
            self._update_vu_layout()

    def _save_analog_vu_width(self):
        DB.set_setting('vu_width', str(self._vu_preferred_width))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, '_vu_style'):
            self._update_vu_layout()

    def _apply_vu_branding(self, branding: dict):
        self._vu_branding = {}
        for channel, meter in self._analog_meters.items():
            data = branding.get(channel)
            fields = {key: data[key] if isinstance(data, dict) and isinstance(data.get(key), str) else ''
                      for key in ('text', 'logo')}
            self._vu_branding[channel] = fields
            meter.set_branding(**fields)

    def _open_vu_branding(self, *, parent=None):
        dlg = VUBrandingDialog(self._vu_branding, parent=parent or self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self._apply_vu_branding(dlg.branding())
            DB.set_setting('vu_branding', json.dumps(self._vu_branding, ensure_ascii=False))

    def _update_clock(self):
        self._clock.set_time(QTime.currentTime())

    def _prev(self):
        if self._cur_panel is not None and self._cur_row > 0:
            row = self._cur_row - 1
            path = self._cur_panel._model.path_at(row)
            if path:
                self._play(path, self._cur_panel)
                self._cur_panel._list.setCurrentIndex(self._cur_panel._model.index(row))
                self._cur_panel._list.scrollTo(self._cur_panel._model.index(row))

    def _next(self):
        if self._cur_panel is not None and self._cur_row >= 0:
            row = self._cur_row + 1
            path = self._cur_panel._model.path_at(row)
            if path:
                self._play(path, self._cur_panel)
                self._cur_panel._list.setCurrentIndex(self._cur_panel._model.index(row))
                self._cur_panel._list.scrollTo(self._cur_panel._model.index(row))

    def _on_ended(self):
        panel = self._cur_panel
        if self._xfade_active:
            if panel is not None and panel._sequential:
                self._complete_xfade()
                return
            self._cancel_xfade()

        next_row = self._automatic_next_row()
        if next_row is not None:
            self._play(panel._model.path_at(next_row), panel)
            index = panel._model.index(next_row)
            panel._list.setCurrentIndex(index)
            panel._list.scrollTo(index)
            return

        self._current   = None
        self._cur_panel = None
        self._cur_row   = -1
        for pg in self._pages:
            pg.set_playing(None)
        self._refresh_cue_buttons()

    def _automatic_next_row(self, panel=None, path=None) -> int | None:
        if panel is None:
            panel, path = self._cur_panel, self._current
        if panel is None or not panel._sequential:
            return None
        songs = panel._model.paths()
        if path not in songs:
            return None
        row = songs.index(path)
        if panel._repeat == 1:
            return row
        if row + 1 < len(songs):
            return row + 1
        return 0 if panel._repeat == 2 else None

    # ── auto mix (crossfade) ─────────────────────────────────────────────────
    def _start_xfade(self):
        panel = self._cur_panel
        next_row = self._automatic_next_row()
        if next_row is None:
            return

        self._xfade_active      = True
        self._xfade_next_path   = panel._model.path_at(next_row)
        self._xfade_next_row    = next_row
        self._xfade_step        = 0
        self._xfade_total_steps = getattr(panel, '_automix_fade_secs', 5) * 10
        self._xfade_target_vol  = self._engine._volume

        self._xfade_engine.set_device(self._main_device)
        self._xfade_engine.set_volume(0.0)
        self._xfade_engine.load(
            self._xfade_next_path, auto_cue=CUE_DEFAULT_START.get(self._xfade_next_path) is None)
        self._xfade_timer.start()

    def _on_xfade_loaded(self, success: bool):
        if success and self._xfade_active:
            if self._cur_panel is None or not self._cur_panel._sequential:
                self._cancel_xfade()
                return
            path        = self._xfade_next_path
            default_idx = CUE_DEFAULT_START.get(path) if path else None
            slots       = CUE_POINTS.get(path) if path else None
            if default_idx is not None and slots and slots[default_idx] is not None:
                self._xfade_engine.seek(slots[default_idx])
            self._xfade_engine.play()

    def _on_xfade_ended(self):
        pass  # xfade track ended before main; harmless

    def _xfade_tick(self):
        if not self._xfade_active:
            self._xfade_timer.stop()
            return
        if self._cur_panel is None or not self._cur_panel._sequential:
            self._cancel_xfade()
            return
        self._xfade_step += 1
        t   = min(self._xfade_step / self._xfade_total_steps, 1.0)
        vol = self._xfade_target_vol
        self._engine.set_volume(vol * (1.0 - t))
        self._xfade_engine.set_volume(vol * t)
        if self._xfade_step >= self._xfade_total_steps:
            self._xfade_timer.stop()

    def _cancel_xfade(self):
        self._xfade_timer.stop()
        self._xfade_active = False
        self._xfade_engine.stop()
        self._engine.set_volume(self._xfade_target_vol)

    def _complete_xfade(self):
        self._xfade_timer.stop()
        self._xfade_active = False

        next_path = self._xfade_next_path
        next_row  = self._xfade_next_row
        panel     = self._cur_panel
        old_main  = self._engine
        old_xfade = self._xfade_engine

        self._rewire_main_engine(old_main, old_xfade)
        self._rewire_xfade_engine(old_xfade, old_main)

        self._engine       = old_xfade
        self._xfade_engine = old_main

        self._engine.set_volume(self._xfade_target_vol)
        self._xfade_engine.stop()

        self._current      = next_path
        self._pending_path = next_path
        self._cur_row      = next_row

        self._transport.set_song(display_name(next_path))
        self._request_cover(next_path, self._transport.set_cover,
                             lambda: self._current == next_path)
        self._transport.set_duration(self._engine.duration)
        self._transport.set_state('playing')
        for pg in self._pages:
            pg.set_playing(next_path, panel)
        self._refresh_cue_buttons()
        if panel:
            panel._list.setCurrentIndex(panel._model.index(next_row))
            panel._list.scrollTo(panel._model.index(next_row))

    def _rewire_main_engine(self, old_e, new_e):
        t = self._transport
        for sig, slot in [
            (t.sig_play,   old_e.play),
            (t.sig_pause,  old_e.pause),
            (t.sig_seek,   old_e.seek),
            (t.sig_volume, old_e.set_volume),
        ]:
            try: sig.disconnect(slot)
            except Exception: pass
        for sig, slot in [
            (old_e.sig_pos,    self._on_pos),
            (old_e.sig_state,  t.set_state),
            (old_e.sig_dur,    t.set_duration),
            (old_e.sig_vu,     self._on_vu),
            (old_e.sig_ended,  self._on_ended),
            (old_e.sig_loaded, self._on_load_result),
            (old_e.sig_output_failed, self._clear_playing),
        ]:
            try: sig.disconnect(slot)
            except Exception: pass
        t.sig_play  .connect(new_e.play)
        t.sig_pause .connect(new_e.pause)
        t.sig_seek  .connect(new_e.seek)
        t.sig_volume.connect(new_e.set_volume)
        new_e.sig_pos   .connect(self._on_pos)
        new_e.sig_state .connect(t.set_state)
        new_e.sig_dur   .connect(t.set_duration)
        new_e.sig_vu    .connect(self._on_vu)
        new_e.sig_ended .connect(self._on_ended)
        new_e.sig_loaded.connect(self._on_load_result)
        new_e.sig_output_failed.connect(self._clear_playing)

    def _rewire_xfade_engine(self, old_xe, new_xe):
        try: old_xe.sig_loaded.disconnect(self._on_xfade_loaded)
        except Exception: pass
        try: old_xe.sig_ended .disconnect(self._on_xfade_ended)
        except Exception: pass
        new_xe.sig_loaded.connect(self._on_xfade_loaded)
        new_xe.sig_ended .connect(self._on_xfade_ended)

    # ── pré-escuta ────────────────────────────────────────────────────────────
    def _switch_player_tab(self, idx: int):
        self._transport_stack.setCurrentIndex(idx)
        self._update_player_tab_style(idx)

    def _update_player_tab_style(self, active_idx: int):
        _pre_clr = '#c05800'
        for i, (btn, clr) in enumerate([
            (self._btn_tab_saida, C['accent']),
            (self._btn_tab_pre,   _pre_clr),
        ]):
            if i == active_idx:
                btn.setStyleSheet(
                    f"QPushButton{{background:{clr};color:#fff;border:none;"
                    f"border-radius:3px;font-size:8px;font-weight:bold;"
                    f"padding:2px 8px;letter-spacing:1px;}}"
                    f"QPushButton:hover{{background:{clr};}}")
            else:
                btn.setStyleSheet(
                    f"QPushButton{{background:transparent;color:{C['text_dim']};border:none;"
                    f"border-radius:3px;font-size:8px;font-weight:bold;"
                    f"padding:2px 8px;letter-spacing:1px;}}"
                    f"QPushButton:hover{{color:{C['text']};background:{C['hover']};}}")

    def _play_pre(self, path: str):
        self._pre_current   = path
        self._pre_load_play = True
        self._pre_engine.stop()
        self._pre_engine.load(path)
        self._switch_player_tab(1)
        name = display_name(path)
        self._pre_transport.set_song(name)
        self._request_cover(path, self._pre_transport.set_cover,
                             lambda: self._pre_current == path)

    def _preview_selected(self):
        panel = self._active_panel
        index = panel._list.currentIndex() if panel is not None else QModelIndex()
        path = panel._model.path_at(index.row()) if index.isValid() else None
        path = path or self._focused
        if path:
            self._play_pre(path)

    def _resume_preview(self):
        if self._pre_current is None:
            self._preview_selected()
        elif not self._pre_engine._pending_load:
            self._pre_transport.set_song(display_name(self._pre_current))
            self._pre_engine.play()

    def _on_pre_pos(self, frac: float):
        self._pre_transport.set_pos(frac, self._pre_engine.pos_seconds())

    def _on_pre_ended(self):
        self._pre_engine.stop()

    def _on_pre_load_result(self, ok: bool):
        if not ok:
            self._pre_load_play = False
            self._pre_current = None
            self._pre_transport.set_song('Não foi possível carregar a pré-escuta')
            return
        self._pre_transport.set_duration(self._pre_engine.duration)
        if self._pre_load_play:
            self._pre_load_play = False
            self._pre_engine.play()

    def _on_pre_output_failed(self):
        self._pre_load_play = False
        self._pre_transport.set_song('Pré-escuta indisponível — confira a saída em Configurações')

    def _pre_stop(self):
        self._pre_load_play = False
        self._pre_engine.stop()
        self._pre_current = None
        self._pre_transport.set_song('Nenhuma música selecionada')
        self._pre_transport.set_cover(None)

    def _pre_prev(self):
        pass

    def _pre_next(self):
        pass

    # ── Overlay / Mix Trax ────────────────────────────────────────────────
    def _play_overlay(self, path: str, panel: PlaylistPanel):
        if self._overlay_panel is not None and self._overlay_panel is not panel:
            self._overlay_panel._model.set_overlay_playing(None)
        self._overlay_panel = panel
        self._overlay_current = path
        panel._model.set_overlay_playing(path)
        row = panel._model.paths().index(path)
        name = panel._model.name_at(row) or Path(path).stem
        self._btn_stop_overlay.setToolTip(f'Parar Mix Trax · {name}')
        self._btn_stop_overlay.show()
        self._overlay_engine.load(path)

    def _on_overlay_loaded(self, ok: bool):
        if self._overlay_current is not None:
            if ok:
                self._overlay_engine.play()
            else:
                self._on_overlay_failed()

    def _on_overlay_ended(self):
        panel = self._overlay_panel
        row = self._automatic_next_row(panel, self._overlay_current) if panel is not None else None
        if row is not None and panel._overlay:
            self._play_overlay(panel._model.path_at(row), panel)
        else:
            self._stop_overlay()

    def _on_overlay_failed(self):
        self._stop_overlay()
        QMessageBox.warning(self, 'Mix Trax', 'Não foi possível iniciar a faixa de overlay.')

    def _stop_overlay(self):
        self._overlay_current = None
        self._overlay_engine.stop()
        if self._overlay_panel is not None:
            self._overlay_panel._model.set_overlay_playing(None)
        self._overlay_panel = None
        self._btn_stop_overlay.hide()

    # ── Play Deck ─────────────────────────────────────────────────────────────
    def _on_deck_btn(self):
        if self._deck_panel._docked:
            self._stack.setCurrentIndex(8)
            self._update_tab_btns(8)
            self._focused = None
            self._refresh_cue_buttons()
        else:
            self._deck_panel.show()
            self._deck_panel.raise_()

    def _pd_undock(self):
        cur = self._stack.currentIndex()
        self._stack.removeWidget(self._deck_panel)
        self._deck_panel.setParent(None)
        self._deck_panel.setWindowFlag(Qt.WindowType.Window, True)
        self._deck_panel.set_docked(False)
        self._deck_panel.show()
        screen = self.screen().availableGeometry()
        dp = self._deck_panel
        dp.move(screen.center().x() - dp.width() // 2,
                screen.center().y() - dp.height() // 2)
        self._update_tab_btns(cur if cur < 8 else 0)

    def _pd_dock(self):
        self._deck_panel.hide()
        self._stack.insertWidget(8, self._deck_panel)
        self._deck_panel.set_docked(True)
        self._stack.setCurrentIndex(8)
        self._update_tab_btns(8)
        self._focused = None
        self._refresh_cue_buttons()

    def _pd_play(self, abs_idx: int):
        if not self._play_deck_engine.get_slot(abs_idx):
            path, _ = QFileDialog.getOpenFileName(
                self, f'Escolher som para slot {abs_idx + 1}',
                self._music_folder or str(Path.home()), FORMATS_FILTER)
            if path:
                self._pd_set_slot(abs_idx, path)
            return
        # toggle: clicou no que já está tocando → para com fade in
        if self._play_deck_engine.active_idx == abs_idx:
            self._pd_restore_timer.stop()
            self._pd_fade_timer.stop()
            prev = abs_idx
            self._play_deck_engine.stop()
            self._deck_panel.refresh_btn(prev, self._play_deck_engine.get_slot(prev), False)
            self._duck_release('deck')
            return
        # cancela fade/timer anteriores
        self._pd_restore_timer.stop()
        self._pd_fade_timer.stop()
        prev = self._play_deck_engine.active_idx
        if prev is not None:
            self._play_deck_engine.stop()
            self._deck_panel.refresh_btn(prev, self._play_deck_engine.get_slot(prev), False)
        self._duck_acquire('deck')
        # toca imediatamente — duck da música principal roda em paralelo (ver
        # mesmo motivo em _play_sfx logo acima)
        dur = self._play_deck_engine.play(abs_idx, self._sfx_volume)
        self._deck_panel.refresh_btn(abs_idx, self._play_deck_engine.get_slot(abs_idx), True)
        self._pd_start_fade_out()
        if dur <= 0:
            self._duck_release('deck')
            return
        self._pd_restore_timer.start(int(dur * 1000) + 50)

    def _pd_start_fade_out(self):
        cur    = self._engine._volume
        target = self._sfx_orig_vol * self._sfx_duck_level
        diff   = cur - target
        self._pd_fade_target = target
        self._pd_fade_step   = diff / self._SFX_FADE_OUT_STEPS if diff > 0 else 0
        self._pd_fade_timer.start()

    def _pd_fade_tick(self):
        new_vol = max(self._pd_fade_target, self._engine._volume - self._pd_fade_step)
        self._engine.set_volume(new_vol)
        if new_vol <= self._pd_fade_target + 0.001:
            self._pd_fade_timer.stop()
            self._engine.set_volume(self._pd_fade_target)

    def _pd_on_ended(self):
        """Chamado quando o som do Play Deck terminou naturalmente."""
        prev = self._play_deck_engine.active_idx
        self._play_deck_engine.stop()
        if prev is not None and self._deck_panel:
            self._deck_panel.refresh_btn(prev, self._play_deck_engine.get_slot(prev), False)
        self._duck_release('deck')

    def _pd_stop_all(self):
        self._pd_restore_timer.stop()
        self._pd_fade_timer.stop()
        prev = self._play_deck_engine.active_idx
        self._play_deck_engine.stop()
        if prev is not None and self._deck_panel:
            self._deck_panel.refresh_btn(prev, self._play_deck_engine.get_slot(prev), False)
        self._duck_release('deck')

    def _pd_ctx(self, abs_idx: int, btn):
        menu = QMenu(self)
        menu.setStyleSheet(f"""
            QMenu{{background:{C['panel2']};border:1px solid {C['border2']};
                   color:{C['text']};padding:4px;font-size:14px;}}
            QMenu::item{{padding:8px 22px;border-radius:3px;}}
            QMenu::item:selected{{background:{C['sel']};color:#ffffff;}}
            QMenu::item:disabled{{color:{C['text_dim']};opacity:0.5;}}
        """)
        current_path = self._play_deck_engine.get_slot(abs_idx)
        slot_lbl = str(abs_idx + 1)
        a_set      = menu.addAction(f'Escolher arquivo para slot {slot_lbl}')
        a_edit     = menu.addAction('Editar In/Out')
        a_edit.setEnabled(bool(current_path))
        menu.addSeparator()
        has_label  = abs_idx in PLAY_DECK_LABELS
        has_color  = abs_idx in PLAY_DECK_COLORS
        a_rename   = menu.addAction('Renomear etiqueta...')
        a_rename.setEnabled(bool(current_path))
        a_color    = menu.addAction('Cor do botão...')
        a_color.setEnabled(bool(current_path))
        a_clr_lbl  = menu.addAction('Limpar etiqueta')
        a_clr_lbl.setEnabled(has_label)
        a_clr_col  = menu.addAction('Limpar cor')
        a_clr_col.setEnabled(has_color)
        menu.addSeparator()
        a_clear    = menu.addAction(f'✕  Limpar slot {slot_lbl}')
        pos = btn.mapToGlobal(btn.rect().topLeft())
        pos.setX(pos.x() + 10)
        pos.setY(pos.y() + 10)
        action = menu.exec(pos)
        if action == a_set:
            path, _ = QFileDialog.getOpenFileName(
                self, f'Escolher som para slot {slot_lbl}',
                self._music_folder or str(Path.home()), FORMATS_FILTER)
            if path:
                self._pd_set_slot(abs_idx, path)
        elif action == a_edit and current_path:
            SFXTrimDialog(current_path, self._sfx_trim_engine, self).exec()
        elif action == a_rename and current_path:
            cur_lbl = PLAY_DECK_LABELS.get(abs_idx, '')
            text, ok = PlaylistPanel._ask_upper(self, 'Renomear etiqueta', 'Nova etiqueta:', cur_lbl)
            if ok:
                if text:
                    PLAY_DECK_LABELS[abs_idx] = text
                else:
                    PLAY_DECK_LABELS.pop(abs_idx, None)
                if self._deck_panel:
                    self._deck_panel.refresh_btn(abs_idx, current_path,
                                                 self._play_deck_engine.active_idx == abs_idx)
        elif action == a_color:
            from PyQt6.QtWidgets import QColorDialog
            initial = QColor(PLAY_DECK_COLORS[abs_idx]) if has_color else QColor('#1a3a1a')
            color = QColorDialog.getColor(initial, self, f'Cor do slot {slot_lbl}')
            if color.isValid():
                PLAY_DECK_COLORS[abs_idx] = color.name()
                if self._deck_panel:
                    self._deck_panel.refresh_btn(abs_idx, current_path,
                                                 self._play_deck_engine.active_idx == abs_idx)
        elif action == a_clr_lbl:
            PLAY_DECK_LABELS.pop(abs_idx, None)
            if self._deck_panel:
                self._deck_panel.refresh_btn(abs_idx, current_path,
                                             self._play_deck_engine.active_idx == abs_idx)
        elif action == a_clr_col:
            PLAY_DECK_COLORS.pop(abs_idx, None)
            if self._deck_panel:
                self._deck_panel.refresh_btn(abs_idx, current_path,
                                             self._play_deck_engine.active_idx == abs_idx)
        elif action == a_clear:
            self._pd_set_slot(abs_idx, None)

    def _pd_set_slot(self, abs_idx: int, path: str | None):
        self._play_deck_engine.set_slot(abs_idx, path)
        if self._deck_panel:
            self._deck_panel.refresh_btn(abs_idx, path,
                                         self._play_deck_engine.active_idx == abs_idx)
        if self._search_dlg:
            names = list(self._search_dlg._deck_names)
            names[abs_idx] = display_name(path) if path else ''
            self._search_dlg.set_deck_names(names)

    def _start_json_import(self, data: dict) -> None:
        from PyQt6.QtWidgets import QApplication as _QApp

        # Para threads de background que usam DB._conn
        if hasattr(self, '_meta_loader') and self._meta_loader.isRunning():
            self._meta_loader.requestInterruption()
            self._meta_loader.wait(10000)
        if hasattr(self, '_validator') and self._validator.isRunning():
            self._validator.cancel()
            self._validator.wait(10000)

        all_paths = JsonImporter.collect_paths(data)
        total     = len(all_paths)

        prog      = _JsonImportProgressDialog(total, self)
        cancelled = [False]
        prog.rejected.connect(lambda: cancelled.__setitem__(0, True))
        prog.show()
        _QApp.processEvents()

        # Insere todas as faixas na thread principal, em lotes, commitando entre lotes.
        # processEvents() é chamado ENTRE transações — nunca dentro de "with DB._conn:".
        BATCH = 50
        try:
            for batch_start in range(0, max(total, 1), BATCH):
                if cancelled[0]:
                    return
                batch = all_paths[batch_start:batch_start + BATCH]
                with DB._conn:
                    for path in batch:
                        DB.ensure_track(path, display_name(path), _file_mtime(path))
                done = min(batch_start + BATCH, total)
                prog.set_progress(done, total)
                _QApp.processEvents()
        except Exception as exc:
            prog.accept()
            import traceback as _tb
            _tb.print_exc()
            QMessageBox.warning(self, 'Importar', f'Erro ao importar faixas: {exc}')
            return

        prog.accept()
        _QApp.processEvents()

        if cancelled[0]:
            return

        # Todos os tracks estão commitados — salva o restante na thread principal
        try:
            playlists = data if isinstance(data, list) else data.get('playlists', [])
            settings  = {} if isinstance(data, list) else data.get('settings', {})

            if settings:
                DB.set_settings({k: str(v) for k, v in settings.items()})

            pages_data = []
            for page in playlists:
                panels = []
                for panel in (page if isinstance(page, list) else [page]):
                    panels.append(panel if isinstance(panel, dict)
                                  else {'name': '', 'repeat': 0, 'songs': []})
                pages_data.append(panels)

            DB.clear_playlists()
            DB.save_playlists(pages_data)

            cue_points: dict[str, list] = {}
            cue_fadein: dict[str, list] = {}
            for path, slots in data.get('cue_points', {}).items():
                if isinstance(slots, list):
                    cue_points[path] = ([(float(v) if v is not None else None)
                                         for v in slots] + [None]*6)[:6]
            for path, flags in data.get('cue_fadein', {}).items():
                if isinstance(flags, list):
                    cue_fadein[path] = ([bool(v) for v in flags] + [True]*6)[:6]
            DB.save_cue_points(cue_points, cue_fadein)
            DB.save_sfx_slots(data.get('sfx_slots', []))
            DB.save_play_deck_slots(data.get('play_deck_slots', []))
            DB.save_played_history(set(data.get('played_paths', [])))
            if 'profiles' in data:
                DB.import_profiles(data.get('profiles', {}))
        except Exception as _imp_err:
            import traceback as _tb
            _tb.print_exc()
            QMessageBox.warning(self, 'Importar', f'Erro ao salvar dados: {_imp_err}')
            return

        for page in self._pages:
            for panel in page.get_panels():
                panel.clear_data()
        CUE_POINTS.clear()
        CUE_FADEIN.clear()
        PLAYED_PATHS.clear()
        SFX_LABELS.clear()
        SFX_COLORS.clear()
        PLAY_DECK_LABELS.clear()
        PLAY_DECK_COLORS.clear()
        self._load()

    def _do_full_reset(self):
        try:
            # Para tudo que estiver tocando
            try: self._engine.stop()
            except Exception as e: print(f"reset/engine: {e}")
            try: self._cue_engine.stop()
            except Exception as e: print(f"reset/cue: {e}")
            try:
                self._sfx_fade_timer.stop()
                self._sfx_restore_timer.stop()
                self._sfx_engine.stop()
            except Exception as e: print(f"reset/sfx_stop: {e}")
            self._current   = None
            self._cur_panel = None
            self._cur_row   = -1

            # Limpa playlists e painéis
            for pg in self._pages:
                try: pg.set_playing(None)
                except Exception as e: print(f"reset/set_playing: {e}")
                for panel in pg.get_panels():
                    try:
                        panel.clear_data()
                        panel.set_active(False)
                    except Exception as e: print(f"reset/panel: {e}")

            # Reseta slots de sonoplastia
            for i in range(50):
                self._sfx_engine.set_slot(i, None)
            for i in range(10):
                try: self._sfx_refresh_btn(self._sfx_page * 10 + i)
                except Exception as e: print(f"reset/sfx_btn: {e}")

            # Reseta configurações
            global _MUSIC_FOLDER
            self._main_device  = ''
            self._cue_device   = ''
            self._music_folder = ''
            _MUSIC_FOLDER      = ''
            self._engine.set_device('')
            self._cue_engine.set_device('')
            self._pre_engine.set_device('')
            self._stop_overlay()
            self._overlay_engine.set_device('')
            self._mix_trax_volume = 0.45
            self._overlay_engine.set_volume(self._mix_trax_volume)
            self._sfx_engine.set_device('')
            self._play_deck_engine.set_device('')
            self._btn_sfx_metralhadora.setChecked(False)
            self._set_vu_style('analog')
            self._vu_preferred_width = 0
            self._update_vu_layout()
            self._clock.set_clock_style('seconds')
            self._track_column_fraction = 0.5
            self._set_track_columns(False)
            self._apply_vu_branding({})
            try: self._refresh_search_btn()
            except Exception as e: print(f"reset/search_btn: {e}")

            # Reseta histórico de tocadas e CUE points
            PLAYED_PATHS.clear()
            CUE_POINTS.clear()
            CUE_FADEIN.clear()

        except Exception as e:
            print(f"reset error: {e}")

        # Limpa o banco de dados e salva estado limpo
        try:
            if DB._conn:
                import json as _json
                _empty = _json.dumps({'playlists': [], 'sfx_slots': [], 'play_deck_slots': []})
                with DB._conn:
                    DB._conn.execute("DELETE FROM playlist_tracks")
                    DB._conn.execute("DELETE FROM playlists")
                    DB._conn.execute("DELETE FROM cue_points")
                    DB._conn.execute("DELETE FROM sfx_slots")
                    DB._conn.execute("DELETE FROM played_history")
                    DB._conn.execute("DELETE FROM settings")
                    # Apaga todos os perfis exceto PADRÃO, e reseta o PADRÃO para vazio
                    DB._conn.execute("DELETE FROM profiles WHERE name != ?", (_PROFILE_DEFAULT,))
                    DB._conn.execute("UPDATE profiles SET data=? WHERE name=?",
                                     (_empty, _PROFILE_DEFAULT))
        except Exception as e:
            print(f"reset/db: {e}")
        self._save()
        self._active_profile = _PROFILE_DEFAULT
        DB.set_setting('active_profile', _PROFILE_DEFAULT)

    def _clear_played(self):
        msg = QMessageBox(self)
        msg.setWindowTitle('Limpar tocadas')
        msg.setText('Limpar o histórico de músicas tocadas em todas as playlists?')
        msg.setStandardButtons(
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        msg.setDefaultButton(QMessageBox.StandardButton.No)
        msg.setStyleSheet(f"""
            QMessageBox{{background:{C['bg']};color:{C['text']};}}
            QLabel{{color:{C['text']};font-size:13px;}}
            QPushButton{{background:{C['panel']};color:{C['text']};
                border:1px solid {C['border2']};border-radius:5px;
                font-size:12px;padding:5px 18px;min-width:70px;}}
            QPushButton:hover{{background:{C['hover']};border-color:{C['accent_lt']};}}
            QPushButton:default{{background:{C['accent']};color:#fff;border:none;font-weight:bold;}}
        """)
        if msg.exec() == QMessageBox.StandardButton.Yes:
            PLAYED_PATHS.clear()
            for pg in self._pages:
                for panel in pg.get_panels():
                    panel._list.viewport().update()
            self._recheck_files()

    def _recheck_files(self):
        """Relança o FileValidator para detectar arquivos que voltaram a estar disponíveis."""
        if self._validator.isRunning():
            return
        self._validator = FileValidator(DB, parent=self)
        self._validator.sig_done.connect(self._on_validation_done)
        self._validator.start()

    def _collect_profile_data(self) -> dict:
        """Coleta estado atual (playlists + slots) para salvar como perfil."""
        pages_data = [[p.to_dict() for p in page.get_panels()]
                      for page in self._pages]
        sfx_slots  = [self._sfx_engine.get_slot(i) for i in range(50)]
        pd_slots   = [self._play_deck_engine.get_slot(i) for i in range(128)]
        return {'playlists': pages_data,
                'sfx_slots': sfx_slots,
                'play_deck_slots': pd_slots}

    def _apply_profile(self, data: dict) -> None:
        """Aplica um perfil imediatamente sem interromper a reprodução."""
        playlists = data.get('playlists', [])
        track_names = DB.get_track_names()

        # ── playlists ──────────────────────────────────────────────────
        for pi, page in enumerate(self._pages):
            page_data = playlists[pi] if pi < len(playlists) else []
            for pj, panel in enumerate(page.get_panels()):
                d = page_data[pj] if pj < len(page_data) else {}
                panel._name = d.get('name', panel._default_name)
                panel._lbl.setText(panel._name)
                panel._repeat = int(d.get('repeat', 0)) % 3
                panel._sequential = bool(d.get('sequential', True))
                panel._overlay = bool(d.get('overlay', False))
                panel.set_column_fraction(d.get('artist_column_fraction'))
                panel._apply_repeat_style()
                panel._automix = bool(d.get('automix', False))
                panel._apply_automix_style()
                try:
                    fade = int(d.get('automix_fade_secs', 5))
                    if fade in (5, 10, 15):
                        panel._automix_fade_secs = fade
                except (TypeError, ValueError):
                    pass
                panel.load_paths(d.get('songs', []), track_names)
                panel._upd_count()

        # Restaura indicador de tocando (não para a música)
        if self._current:
            for page in self._pages:
                page.set_playing(self._current, self._cur_panel)
        if self._overlay_panel is not None and (
                not self._overlay_panel._overlay or
                not self._overlay_panel._model.contains(self._overlay_current)):
            self._stop_overlay()

        # ── SFX slots ──────────────────────────────────────────────────
        sfx_slots = data.get('sfx_slots', [])
        for i in range(50):
            path = sfx_slots[i] if i < len(sfx_slots) else None
            self._sfx_engine.set_slot(i, path)
            self._sfx_refresh_btn(i)

        # ── Play Deck slots ────────────────────────────────────────────
        pd_slots = data.get('play_deck_slots', [])
        for i in range(128):
            path = pd_slots[i] if i < len(pd_slots) else None
            self._play_deck_engine.set_slot(i, path)
            if self._deck_panel:
                self._deck_panel.refresh_btn(i, path)

        # Update full panel cache with profile data then flush visible state
        for i in range(8):
            page_data = playlists[i] if i < len(playlists) else []
            self._full_panel_data[i] = list(page_data)
            self._flush_tab_to_cache(i)

        # Persiste no banco para sobreviver a reinicializações
        pages_data = [list(self._full_panel_data[i]) for i in range(8)]
        DB.save_playlists(pages_data)
        DB.save_sfx_slots([self._sfx_engine.get_slot(i) for i in range(50)])
        DB.save_play_deck_slots(
            [self._play_deck_engine.get_slot(i) for i in range(128)])

    def _open_profiles(self, *, parent=None):
        current_data = self._collect_profile_data()
        dlg = ProfileDialog(current_data=current_data,
                            active_profile=self._active_profile, parent=parent or self)
        dlg.sig_load.connect(self._apply_profile)
        dlg.exec()
        if dlg._loaded_name:
            self._active_profile = dlg._loaded_name
            DB.set_setting('active_profile', self._active_profile)

    def _open_settings(self):
        dlg = SettingsDialog(
            devices=self._cue_engine.get_devices(),
            main_device=self._main_device,
            cue_device=self._cue_device,
            music_folder=self._music_folder,
            save_callback=self._save,
            parent=self,
            vu_style=self._vu_style,
            clock_style=self._clock.clock_style,
            mix_trax_volume=self._mix_trax_volume,
            track_columns=self._track_columns_enabled,
        )
        dlg.sig_profiles.connect(lambda: self._open_profiles(parent=dlg))
        dlg.sig_customize_vu.connect(lambda: self._open_vu_branding(parent=dlg))
        dlg.exec()
        if dlg._reset_all:
            self._do_full_reset()
            return
        if dlg._import_file:
            try:
                with open(dlg._import_file, 'r', encoding='utf-8') as f:
                    data = json.load(f)
            except Exception as e:
                QMessageBox.warning(self, 'Importar', f'Erro ao ler arquivo: {e}')
                return
            self._start_json_import(data)
            return
        if dlg.result() == QDialog.DialogCode.Accepted:
            self._set_vu_style(dlg.vu_style())
            self._clock.set_clock_style(dlg.clock_style())
            self._mix_trax_volume = dlg.mix_trax_volume()
            self._overlay_engine.set_volume(self._mix_trax_volume)
            self._set_track_columns(dlg.track_columns())
            DB.set_settings({'vu_style': self._vu_style, 'clock_style': self._clock.clock_style,
                             'mix_trax_volume': str(self._mix_trax_volume),
                             'track_columns': '1' if self._track_columns_enabled else '0'})
            self._main_device  = dlg.main_device()
            self._cue_device   = dlg.cue_device()
            new_folder         = dlg.music_folder()
            self._engine.set_device(self._main_device)
            self._overlay_engine.set_device(self._main_device)
            self._cue_engine.set_device(self._cue_device)
            self._pre_engine.set_device(self._cue_device)
            self._sfx_engine.set_device(self._main_device)
            self._play_deck_engine.set_device(self._main_device)
            if new_folder != self._music_folder:
                global _MUSIC_FOLDER
                self._music_folder = new_folder
                _MUSIC_FOLDER      = new_folder
                self._refresh_search_btn()
                if self._search_dlg:
                    self._search_dlg.set_folder(new_folder)

    def _sfx_tab_style(self, active: bool) -> str:
        if active:
            return (f"QPushButton{{background:{C['accent']};color:#ffffff;"
                    f"border:none;border-radius:3px;"
                    f"font-size:8px;font-weight:bold;padding:0;}}"
                    f"QPushButton:hover{{background:{C['accent']};}}")
        return (f"QPushButton{{background:{C['panel2']};color:{C['text_dim']};"
                f"border:1px solid {C['border']};border-radius:3px;"
                f"font-size:8px;font-weight:bold;padding:0;}}"
                f"QPushButton:hover{{background:{C['hover']};color:{C['text']};}}")

    def _sfx_stop_all(self):
        self._sfx_restore_timer.stop()
        self._sfx_fade_timer.stop()
        prev = self._sfx_engine.active_idx
        self._sfx_engine.stop()
        if prev is not None:
            self._sfx_refresh_btn(prev)
        self._duck_release('sfx')

    def _open_sfx_volume_dialog(self):
        dlg = SFXVolumeDialog(self._sfx_volume, self._sfx_duck_level, parent=self)
        dlg.sig_sfx_volume.connect(self._on_sfx_volume_change)
        dlg.sig_duck_level.connect(self._on_sfx_duck_level_change)
        dlg.exec()
        DB.set_setting('sfx_volume', str(self._sfx_volume))
        DB.set_setting('sfx_duck_level', str(self._sfx_duck_level))

    def _on_sfx_volume_change(self, v: float):
        self._sfx_volume = v
        self._sfx_engine.set_volume(v)
        self._play_deck_engine.set_volume(v)

    def _on_sfx_duck_level_change(self, v: float):
        self._sfx_duck_level = v
        if self._duck_owners and not self._sfx_fade_timer.isActive() \
                and not self._pd_fade_timer.isActive():
            self._engine.set_volume(self._sfx_orig_vol * v)

    def _sfx_page_switch(self, page: int):
        self._sfx_page = page
        for i, tb in enumerate(self._sfx_tab_btns):
            tb.setStyleSheet(self._sfx_tab_style(i == page))
        for i in range(10):
            self._sfx_refresh_btn(page * 10 + i)

    def _sfx_btn_style(self, path: str | None, playing: bool = False, custom_color: str = '') -> str:
        if playing:
            bg, hover, border, fg = (
                ('#fde3df', '#fbd0c9', '#e6432a', '#c23a1e') if THEME_IS_LIGHT else
                ('#3a1a1a', '#4a2222', '#ff4422', '#ff6644')
            )
            return (
                f"QPushButton{{background:{bg};color:{fg};"
                f"border:2px solid {border};border-radius:4px;"
                f"font-size:9px;font-weight:bold;text-align:center;padding:2px;}}"
                f"QPushButton:hover{{background:{hover};border-color:{fg};}}"
            )
        if custom_color and path:
            col = QColor(custom_color)
            lum = 0.299 * col.redF() + 0.587 * col.greenF() + 0.114 * col.blueF()
            fg  = '#111111' if lum > 0.55 else '#ffffff'
            h, s, v, _ = col.getHsvF()
            hover  = QColor.fromHsvF(h, s, max(0.0, v - 0.08)).name()
            border = QColor.fromHsvF(h, min(1.0, s + 0.15), max(0.0, v - 0.2)).name()
            return (
                f"QPushButton{{background:{custom_color};color:{fg};"
                f"border:1px solid {border};border-radius:4px;"
                f"font-size:9px;font-weight:bold;text-align:center;padding:2px;}}"
                f"QPushButton:hover{{background:{hover};border-color:{border};}}"
            )
        if path:
            bg, hover, border, fg = (
                ('#e0f5e4', '#cceed2', '#2a8a3a', '#1a7a30') if THEME_IS_LIGHT else
                ('#1a3a1a', '#224422', '#2a5a2a', '#44dd88')
            )
            return (
                f"QPushButton{{background:{bg};color:{fg};"
                f"border:1px solid {border};border-radius:4px;"
                f"font-size:9px;font-weight:bold;text-align:center;padding:2px;}}"
                f"QPushButton:hover{{background:{hover};border-color:{fg};}}"
            )
        return (
            f"QPushButton{{background:{C['panel']};color:{C['text_dim']};"
            f"border:1px solid {C['border']};border-radius:4px;"
            f"font-size:9px;font-weight:bold;text-align:center;padding:2px;}}"
            f"QPushButton:hover{{background:{C['hover']};color:{C['text']};}}"
        )

    def _sfx_refresh_btn(self, abs_idx: int):
        page  = abs_idx // 10
        local = abs_idx % 10
        if page != self._sfx_page:
            return
        path         = self._sfx_engine.get_slot(abs_idx)
        playing      = (self._sfx_engine.active_idx == abs_idx)
        btn          = self._sfx_btns[local]
        custom_label = SFX_LABELS.get(abs_idx, '')
        custom_color = SFX_COLORS.get(abs_idx, '')
        name = (custom_label if custom_label else Path(path).stem) if path else '— vazio —'
        if len(name) > 14:
            name = name[:13] + '…'
        btn.setText(f'{(local+1)%10}\n{name}')
        btn.setStyleSheet(self._sfx_btn_style(path, playing, custom_color))

    def _sfx_ctx(self, local_idx: int, btn: QPushButton):
        abs_idx  = self._sfx_page * 10 + local_idx
        tab_lbl  = 'ABCDE'[self._sfx_page]
        slot_lbl = f'{tab_lbl}{(local_idx+1)%10}'
        menu = QMenu(self)
        menu.setStyleSheet(f"""
            QMenu{{background:{C['panel2']};border:1px solid {C['border2']};
                   color:{C['text']};padding:4px;}}
            QMenu::item{{padding:6px 18px;border-radius:3px;}}
            QMenu::item:selected{{background:{C['sel']};color:#ffffff;}}
            QMenu::item:disabled{{color:{C['text_dim']};opacity:0.5;}}
        """)
        current_path = self._sfx_engine.get_slot(abs_idx)
        a_set      = menu.addAction(f'Escolher arquivo para slot {slot_lbl}')
        a_edit     = menu.addAction('Editar In/Out')
        a_edit.setEnabled(bool(current_path))
        menu.addSeparator()
        has_label  = abs_idx in SFX_LABELS
        has_color  = abs_idx in SFX_COLORS
        a_rename   = menu.addAction('Renomear etiqueta...')
        a_rename.setEnabled(bool(current_path))
        a_color    = menu.addAction('Cor do botão...')
        a_color.setEnabled(bool(current_path))
        a_clr_lbl  = menu.addAction('Limpar etiqueta')
        a_clr_lbl.setEnabled(has_label)
        a_clr_col  = menu.addAction('Limpar cor')
        a_clr_col.setEnabled(has_color)
        menu.addSeparator()
        a_clear    = menu.addAction(f'✕  Limpar slot {slot_lbl}')
        pos = btn.mapToGlobal(btn.rect().topLeft())
        pos.setY(pos.y() - menu.sizeHint().height())
        action  = menu.exec(pos)
        if action == a_set:
            path, _ = QFileDialog.getOpenFileName(
                self, f'Escolher som para slot {slot_lbl}',
                self._music_folder or str(Path.home()), FORMATS_FILTER)
            if path:
                self._sfx_set_slot(abs_idx, path)
        elif action == a_edit:
            if current_path:
                SFXTrimDialog(current_path, self._sfx_trim_engine, self).exec()
        elif action == a_rename and current_path:
            cur_lbl = SFX_LABELS.get(abs_idx, '')
            text, ok = PlaylistPanel._ask_upper(self, 'Renomear etiqueta', 'Nova etiqueta:', cur_lbl)
            if ok:
                if text:
                    SFX_LABELS[abs_idx] = text
                else:
                    SFX_LABELS.pop(abs_idx, None)
                self._sfx_refresh_btn(abs_idx)
        elif action == a_color:
            from PyQt6.QtWidgets import QColorDialog
            initial = QColor(SFX_COLORS[abs_idx]) if has_color else QColor('#1a3a1a')
            color = QColorDialog.getColor(initial, self, f'Cor do slot {slot_lbl}')
            if color.isValid():
                SFX_COLORS[abs_idx] = color.name()
                self._sfx_refresh_btn(abs_idx)
        elif action == a_clr_lbl:
            SFX_LABELS.pop(abs_idx, None)
            self._sfx_refresh_btn(abs_idx)
        elif action == a_clr_col:
            SFX_COLORS.pop(abs_idx, None)
            self._sfx_refresh_btn(abs_idx)
        elif action == a_clear:
            self._sfx_set_slot(abs_idx, None)

    def _sfx_drop(self, local_idx: int, path: str):
        abs_idx = self._sfx_page * 10 + local_idx
        self._sfx_set_slot(abs_idx, path)

    def _sfx_set_slot(self, idx: int, path: str | None):
        self._sfx_engine.set_slot(idx, path)
        self._sfx_refresh_btn(idx)
        if self._search_dlg:
            names = list(self._search_dlg._sfx_names)
            names[idx] = display_name(path) if path else ''
            self._search_dlg.set_sfx_names(names)

    _SFX_FADE_OUT_STEPS =  8   # × 25 ms =  200 ms (duck rápido)
    _SFX_FADE_IN_STEPS  = 40   # × 25 ms = 1000 ms (restore suave)

    def _duck_acquire(self, owner: str):
        """Marca `owner` ('sfx' ou 'deck') como exigindo o abaixamento da
        música principal. Só captura o volume original na primeira vez."""
        if not self._duck_owners:
            self._sfx_orig_vol = self._engine._volume
        self._duck_owners.add(owner)

    def _duck_release(self, owner: str):
        """Libera `owner` do abaixamento; só restaura o volume da música
        principal quando nenhum dono restante (sfx/Play Deck) ainda precisa
        dela abaixada."""
        self._duck_owners.discard(owner)
        if not self._duck_owners:
            self._sfx_start_fade_in()

    def _play_sfx(self, local_idx: int):
        idx = self._sfx_page * 10 + local_idx
        if not self._sfx_engine.get_slot(idx):
            path, _ = QFileDialog.getOpenFileName(
                self, f'Escolher som para slot {idx + 1}',
                self._music_folder or str(Path.home()), FORMATS_FILTER)
            if path:
                self._sfx_set_slot(idx, path)
            return
        prev = self._sfx_engine.active_idx
        restart = prev == idx
        if restart and not self._btn_sfx_metralhadora.isChecked():
            self._sfx_stop_all()
            return
        # cancela fade/timer anteriores
        self._sfx_restore_timer.stop()
        self._sfx_fade_timer.stop()
        self._duck_acquire('sfx')
        # toca IMEDIATAMENTE — o duck da música principal roda em paralelo, via
        # timer, e não deve mais atrasar o início do efeito (antes o play só
        # disparava depois dos 200ms do fade-out, o que era sentido como atraso)
        dur = self._sfx_engine.play(idx, self._sfx_volume, restart=restart)
        if prev is not None and prev != idx:
            self._sfx_refresh_btn(prev)
        self._sfx_refresh_btn(idx)
        self._sfx_start_fade_out()
        if dur <= 0:
            self._duck_release('sfx')
            return
        self._sfx_restore_timer.start(int(dur * 1000) + 50)

    def _sfx_start_fade_out(self):
        cur    = self._engine._volume
        target = self._sfx_orig_vol * self._sfx_duck_level
        diff   = cur - target
        self._sfx_fade_target = target
        self._sfx_fade_step   = diff / self._SFX_FADE_OUT_STEPS if diff > 0 else 0
        self._sfx_fade_dir    = 'out'
        self._sfx_fade_timer.start()

    def _sfx_start_fade_in(self):
        cur    = self._engine._volume
        target = self._sfx_orig_vol
        diff   = target - cur
        self._sfx_fade_target = target
        self._sfx_fade_step   = diff / self._SFX_FADE_IN_STEPS if diff > 0 else 0
        self._sfx_fade_dir    = 'in'
        self._sfx_fade_timer.start()

    def _sfx_fade_tick(self):
        if self._sfx_fade_dir == 'out':
            new_vol = max(self._sfx_fade_target,
                          self._engine._volume - self._sfx_fade_step)
            self._engine.set_volume(new_vol)
            if new_vol <= self._sfx_fade_target + 0.001:
                self._sfx_fade_timer.stop()
                self._engine.set_volume(self._sfx_fade_target)
        elif self._sfx_fade_dir == 'in':
            new_vol = min(self._sfx_fade_target,
                          self._engine._volume + self._sfx_fade_step)
            self._engine.set_volume(new_vol)
            if new_vol >= self._sfx_fade_target - 0.001:
                self._sfx_fade_timer.stop()
                self._engine.set_volume(self._sfx_orig_vol)

    def _sfx_on_ended(self):
        """Chamado quando o SFX terminou naturalmente."""
        prev = self._sfx_engine.active_idx
        self._sfx_engine.stop()
        if prev is not None:
            self._sfx_refresh_btn(prev)
        self._duck_release('sfx')

    def _open_download_dialog(self):
        from spotify_download import SpotifyDownloadDialog
        if self._download_dlg is None:
            self._download_dlg = SpotifyDownloadDialog(self._music_folder, colors=C, parent=self)
            self._download_dlg.sig_add_to_playlist.connect(self._add_search_result)
        else:
            self._download_dlg.set_default_folder(self._music_folder)
            self._download_dlg.apply_colors(C)
        # atualiza nomes das playlists (podem ter sido renomeadas)
        all_panels = [p for pg in self._pages for p in pg.get_panels()]
        self._download_dlg.set_playlists([p._name for p in all_panels])
        self._download_dlg.show()
        self._download_dlg.raise_()
        self._download_dlg.activateWindow()

    def _refresh_search_btn(self):
        has_folder = bool(self._music_folder and Path(self._music_folder).is_dir())
        self._btn_search.setEnabled(has_folder)
        self._btn_search.setToolTip(
            'Buscar música na biblioteca' if has_folder
            else 'Configure a pasta de músicas em ⚙ CONFIG. para habilitar')

    def _open_search(self):
        if not self._search_dlg:
            self._search_dlg = MusicSearchDialog(self._music_folder, parent=self)
            self._search_dlg.sig_play.connect(self._play_from_search)
            self._search_dlg.sig_add.connect(self._add_search_result)
            self._search_dlg.sig_sfx.connect(
                lambda path, idx: self._sfx_set_slot(idx, path))
            self._search_dlg.sig_deck.connect(
                lambda path, idx: self._pd_set_slot(idx, path))
        # atualiza nomes das playlists (podem ter sido renomeadas)
        all_panels = [p for pg in self._pages for p in pg.get_panels()]
        self._search_dlg.set_playlists([p._name for p in all_panels])
        sfx_names = [
            display_name(self._sfx_engine.get_slot(i)) if self._sfx_engine.get_slot(i) else ''
            for i in range(50)
        ]
        self._search_dlg.set_sfx_names(sfx_names)
        deck_names = [
            display_name(self._play_deck_engine.get_slot(i)) if self._play_deck_engine.get_slot(i) else ''
            for i in range(128)
        ]
        self._search_dlg.set_deck_names(deck_names)
        self._search_dlg.show()
        self._search_dlg.raise_()
        self._search_dlg.activateWindow()

    def _add_search_result(self, path: str, panel_idx: int):
        all_panels = [p for pg in self._pages for p in pg.get_panels()]
        if 0 <= panel_idx < len(all_panels):
            all_panels[panel_idx].add_song(path)

    def _play_from_search(self, path: str):
        if self._transport_stack.currentIndex() == 1:
            self._play_pre(path)
        else:
            self._play(path)

    def _on_track_name_changed(self, path: str, name: str, source: PlaylistPanel):
        for page in self._pages:
            for panel in page.get_panels():
                if panel is not source and panel._model.contains(path):
                    panel._model.rename_path(path, name)
        if self._search_dlg is not None:
            self._search_dlg.set_track_name(path, name)

    def _set_track_columns(self, enabled: bool):
        self._track_columns_enabled = enabled
        for page in self._pages:
            page.set_track_columns(enabled, self._track_column_fraction)

    def _on_cue(self, path: str):
        self._cue_engine.set_device(self._cue_device)
        self._cue_window.load(path)
        self._cue_window.show()
        self._cue_window.raise_()

    # ── persistence ───────────────────────────────────────────────────────
    def _save(self) -> None:
        if not DB._conn:
            return
        try:
            # settings
            DB.set_settings({
                'main_device':  self._main_device,
                'cue_device':   self._cue_device,
                'music_folder': self._music_folder,
                'tab_layouts':  ','.join(f'{c}x{r}' for c, r in self._tab_layouts),
            })

            # playlists — flush all visible panels into cache, then save
            for i in range(8):
                self._flush_tab_to_cache(i)
            pages_data = [list(self._full_panel_data[i]) for i in range(8)]
            DB.save_playlists(pages_data)
            DB.save_cue_points(CUE_POINTS, CUE_FADEIN)
            DB.save_default_cues(CUE_DEFAULT_START)
            DB.save_sfx_slots([self._sfx_engine.get_slot(i) for i in range(50)])
            DB.save_play_deck_slots([self._play_deck_engine.get_slot(i) for i in range(128)])
            DB.save_sfx_trim(SFX_TRIM)
            DB.save_slot_labels('sfx',  SFX_LABELS,       SFX_COLORS)
            DB.save_slot_labels('deck', PLAY_DECK_LABELS,  PLAY_DECK_COLORS)
            DB.save_played_history(PLAYED_PATHS)

        except Exception as e:
            log.error('Erro ao salvar dados (_save):\n' + traceback.format_exc())
            print(f"save data: {e}")
            traceback.print_exc()

    def _load(self) -> None:
        # ── open database ──────────────────────────────────────────────────
        if not DB_FILE.exists() and DATA_FILE.exists():
            # One-time migration from legacy JSON
            log.info(f'Migrando playlists.json → library.db  (arquivo: {DATA_FILE})')
            splash = getattr(self, '_splash', None)
            if splash:
                splash.set_status('Migrando biblioteca para banco de dados...', 60)
            try:
                DB.migrate_from_json(DATA_FILE, splash=splash)
                log.info('Migração concluída com sucesso')
                try:
                    DATA_FILE.rename(DATA_FILE.with_suffix('.json.bak'))
                except Exception:
                    pass
            except Exception as _mig_err:
                log.error('Falha na migração do JSON:\n' + traceback.format_exc())
                print(f"[DJ Mix] Falha na migração do JSON: {_mig_err} — iniciando banco limpo.")
                try:
                    import datetime
                    _stamp = datetime.datetime.now().strftime('%Y%m%d_%H%M%S')
                    _err_name = DATA_FILE.with_name(f'playlists_erro_{_stamp}.json')
                    DATA_FILE.rename(_err_name)
                    log.info(f'JSON problemático renomeado para: {_err_name}')
                except Exception:
                    pass
                # Remove banco parcialmente criado para forçar início limpo
                try:
                    if DB_FILE.exists():
                        DB_FILE.unlink()
                        log.info('Banco parcial removido — próxima abertura será limpa')
                except Exception:
                    pass

        if not DB_FILE.exists():
            return

        try:
            # ── settings ───────────────────────────────────────────────────
            log.info('_load: carregando settings')
            settings = DB.get_settings()

            self._btn_sfx_metralhadora.setChecked(settings.get('sfx_metralhadora') == '1')
            try:
                self._vu_preferred_width = max(0, min(600, int(settings.get('vu_width', 0))))
            except (TypeError, ValueError):
                self._vu_preferred_width = 0
            self._clock.set_clock_style(settings.get('clock_style', 'seconds'))
            # A largura global usada pelos builds anteriores é o padrão de
            # uma playlist enquanto ela ainda não tem um ajuste próprio.
            self._track_column_fraction = Database.normalize_column_fraction(
                settings.get('track_column_fraction')) or 0.5
            self._track_columns_enabled = settings.get('track_columns') == '1'
            self._set_vu_style(settings.get('vu_style', 'analog'))
            try:
                branding = json.loads(settings.get('vu_branding') or '{}')
            except (ValueError, TypeError):
                branding = {}
            self._apply_vu_branding(branding if isinstance(branding, dict) else {})
            self._main_device  = settings.get('main_device', '')
            self._cue_device   = settings.get('cue_device', '')
            try:
                self._mix_trax_volume = max(0.0, min(1.0, float(settings.get('mix_trax_volume', 0.45))))
            except (TypeError, ValueError):
                self._mix_trax_volume = 0.45
            self._overlay_engine.set_volume(self._mix_trax_volume)
            self._overlay_engine.set_device(self._main_device)
            self._music_folder = settings.get('music_folder', '')
            global _MUSIC_FOLDER
            _MUSIC_FOLDER = self._music_folder
            log.info(f'_load: main_device={self._main_device!r}  cue_device={self._cue_device!r}')
            if self._main_device:
                log.info('_load: configurando dispositivo de saída principal')
                self._engine.set_device(self._main_device)
                self._sfx_engine.set_device(self._main_device)
                self._play_deck_engine.set_device(self._main_device)
            if self._cue_device:
                log.info('_load: configurando dispositivo de cue')
                self._cue_engine.set_device(self._cue_device)
                self._pre_engine.set_device(self._cue_device)
            self._refresh_search_btn()

            try:
                self._sfx_volume     = max(0.0, min(1.0, float(settings.get('sfx_volume', 1.0))))
                self._sfx_duck_level = max(0.0, min(1.0, float(settings.get('sfx_duck_level', 0.25))))
            except (TypeError, ValueError):
                pass

            self._active_profile = settings.get('active_profile') or _PROFILE_DEFAULT

            # ── cue points ─────────────────────────────────────────────────
            log.info('_load: carregando cue points')
            cue_pts, cue_fi = DB.load_cue_points()
            CUE_POINTS.update(cue_pts)
            CUE_FADEIN.update(cue_fi)
            CUE_DEFAULT_START.update(DB.load_default_cues())
            log.info(f'_load: {len(cue_pts)} cue points carregados')

            # ── slot labels / colors (antes de refreshar botões) ───────────
            log.info('_load: carregando labels de slots')
            sfx_lbl, sfx_col = DB.load_slot_labels('sfx')
            SFX_LABELS.update(sfx_lbl)
            SFX_COLORS.update(sfx_col)
            deck_lbl, deck_col = DB.load_slot_labels('deck')
            PLAY_DECK_LABELS.update(deck_lbl)
            PLAY_DECK_COLORS.update(deck_col)

            # ── sfx slots ──────────────────────────────────────────────────
            log.info('_load: carregando SFX slots')
            sfx_slots = DB.load_sfx_slots()
            for i, path in enumerate(sfx_slots):
                if path:
                    self._sfx_engine.set_slot(i, path)
                    self._sfx_refresh_btn(i)

            log.info('_load: carregando play deck slots')
            pd_slots = DB.load_play_deck_slots()
            for i, path in enumerate(pd_slots):
                if path:
                    self._play_deck_engine.set_slot(i, path)
                    if self._deck_panel:
                        self._deck_panel.refresh_btn(i, path)

            log.info('_load: carregando SFX trim / pruning cache')
            SFX_TRIM.update(DB.load_sfx_trim())
            _prune_sfx_cache()

            # ── played history ─────────────────────────────────────────────
            log.info('_load: carregando histórico de reprodução')
            PLAYED_PATHS.update(DB.load_played_history())
            log.info(f'_load: {len(PLAYED_PATHS)} faixas no histórico')

            # ── per-tab layouts ────────────────────────────────────────────
            log.info('_load: aplicando layouts de abas')
            saved_layouts_str = settings.get('tab_layouts', '')
            if saved_layouts_str:
                parsed: list[tuple[int, int]] = []
                for part in saved_layouts_str.split(','):
                    try:
                        c, r = part.strip().split('x')
                        parsed.append((max(1, int(c)), max(1, int(r))))
                    except Exception:
                        parsed.append((4, 2))
                while len(parsed) < 8:
                    parsed.append((4, 2))
                old_tab_layouts = list(self._tab_layouts)
                self._tab_layouts = parsed[:8]
                for i in range(8):
                    cols, rows = self._tab_layouts[i]
                    old_cols, old_rows = old_tab_layouts[i] if i < len(old_tab_layouts) else (4, 2)
                    if (cols, rows) != (old_cols, old_rows):
                        old_page = self._pages[i]
                        self._stack.removeWidget(old_page)
                        old_page.deleteLater()
                        page = TabPage(i, cols, rows)
                        page.sig_play.connect(self._play_from_playlist)
                        page.sig_play_pre.connect(self._play_pre)
                        page.sig_stop.connect(self._stop)
                        page.sig_cue.connect(self._on_cue)
                        page.sig_focus.connect(self._on_focus)
                        page.sig_activated.connect(self._set_active_panel)
                        page.sig_track_name.connect(self._on_track_name_changed)
                        self._pages[i] = page
                        self._stack.insertWidget(i, page)
                self._stack.setCurrentIndex(0)
                self._update_tab_btns(0)

            # ── playlists (no file I/O — reads from DB cache) ──────────────
            log.info('_load: consultando playlists no banco')
            pages_data = DB.load_playlists()
            _pl_count = sum(len(p) for p in pages_data)
            _song_count = sum(len(pn.get('songs', [])) for p in pages_data for pn in p)
            print(f'[LOAD] load_playlists retornou: {_pl_count} painéis, {_song_count} músicas')
            log.info('_load: consultando nomes de faixas')
            track_names = DB.get_track_names()
            log.info(f'_load: {len(track_names)} faixas encontradas — populando painéis')

            _all_panels = [
                (pi, panel_obj, (pages_data[pi] if pi < len(pages_data) else [])[pj]
                 if pj < len(pages_data[pi] if pi < len(pages_data) else []) else {})
                for pi, page in enumerate(self._pages)
                for pj, panel_obj in enumerate(page.get_panels())
            ]
            _total = len(_all_panels)
            _done = 0
            _songs_done = 0

            for page_idx, panel_obj, d in _all_panels:
                panel_obj._name = d.get('name', panel_obj._default_name)
                panel_obj._lbl.setText(panel_obj._name)
                panel_obj._repeat = int(d.get('repeat', 0)) % 3
                panel_obj._sequential = bool(d.get('sequential', True))
                panel_obj._overlay = bool(d.get('overlay', False))
                panel_obj.set_column_fraction(d.get('artist_column_fraction'))
                panel_obj._apply_repeat_style()
                if d.get('automix'):
                    panel_obj._automix = True
                    panel_obj._apply_automix_style()
                try:
                    fade = int(d.get('automix_fade_secs', 5))
                    if fade in (5, 10, 15):
                        panel_obj._automix_fade_secs = fade
                        panel_obj._btn_automix.setToolTip(
                            f'Auto Mix: crossfade automático de {fade}s entre músicas\n'
                            f'Clique direito para alterar a duração'
                        )
                except (TypeError, ValueError):
                    pass
                songs = d.get('songs', [])
                panel_obj.load_paths(songs, track_names)
                panel_obj._upd_count()
                _done += 1
                _songs_done += len(songs)
                _pct = 80 + int(19 * _done / max(_total, 1))
                self._splash_msg(
                    f'Carregando playlists... ({_done}/{_total} painéis'
                    f' · {_songs_done:,} músicas)'.replace(',', '.'),
                    _pct,
                )

            log.info(f'_load: {_done} painéis carregados, {_songs_done} músicas')
            self._set_track_columns(self._track_columns_enabled)

            # Populate full panel cache from DB so layout changes never lose data
            for i in range(8):
                page_panels = pages_data[i] if i < len(pages_data) else []
                self._full_panel_data[i] = list(page_panels)

        except Exception as e:
            log.error('Erro ao carregar dados (_load):\n' + traceback.format_exc())
            print(f"load data: {e}")
            traceback.print_exc()

    def _on_validation_done(self, exists_map: dict) -> None:
        missing = {p: not v for p, v in exists_map.items()}
        for page in self._pages:
            for panel in page.get_panels():
                panel._model.update_missing(missing)

    # ── Background metadata loading ───────────────────────────────────────
    def _start_metadata_loader(self) -> None:
        all_paths = list({
            p
            for page in self._pages
            for panel in page.get_panels()
            for p in panel._model.paths()
        })
        if not all_paths:
            return
        self._meta_loader = _MetadataLoader(all_paths, parent=self)
        self._meta_loader.sig_progress.connect(self._on_meta_progress)
        self._meta_loader.sig_done.connect(self._on_meta_done)
        self._meta_loader.start()

    def _on_meta_progress(self, done: int, total: int) -> None:
        if hasattr(self, '_lbl_meta'):
            self._lbl_meta.setVisible(True)
            self._lbl_meta.setText(f'metadados {done:,}/{total:,}'.replace(',', '.'))

    def _on_meta_done(self) -> None:
        if hasattr(self, '_lbl_meta'):
            self._lbl_meta.setVisible(False)
        log.info('_MetadataLoader: metadados carregados')
        if self._track_columns_enabled:
            for page in self._pages:
                for panel in page.get_panels():
                    if panel.isVisible():
                        panel._list.viewport().update()

    def closeEvent(self, ev):
        self._teardown()
        ev.accept()

    def _teardown(self):
        QApplication.instance().removeEventFilter(self)
        if hasattr(self, '_meta_loader') and self._meta_loader.isRunning():
            self._meta_loader.requestInterruption()
            self._meta_loader.wait(2000)
        _flush_artist_cache()   # persiste qualquer metadado lido on-demand
        self._save()
        self._engine.stop()
        self._engine._invalidate_stream(wait=True)
        self._pre_engine.stop()
        self._pre_engine._invalidate_stream(wait=True)
        self._overlay_engine.stop()
        self._overlay_engine._invalidate_stream(wait=True)
        self._xfade_engine.stop()
        self._xfade_engine._invalidate_stream(wait=True)
        self._cue_engine.stop()
        if HAS_PYGAME:
            pygame.quit()
        DB.close()

    def _restart_app(self):
        """Encerra tudo e reinicia o processo do zero (usado ao trocar de tema)."""
        self._teardown()
        exe = sys.executable
        if sys.platform == 'win32':
            import subprocess
            # os.execv no Windows cria o novo processo antes de encerrar o atual,
            # causando conflito no banco. cmd /c timeout garante que este processo
            # termina completamente antes do novo iniciar.
            subprocess.Popen(
                f'cmd /c timeout /t 1 /nobreak >nul && start "" "{exe}"',
                shell=True,
                creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW,
            )
            os._exit(0)
        else:
            os.execv(exe, [exe] + sys.argv)


# ── File Validator (background thread) ───────────────────────────────────────
class FileValidator(QThread):
    """Background thread: checks file existence and detects stale display_name cache."""
    sig_done = pyqtSignal(dict)   # {path: bool} — exists flag per path

    def __init__(self, db: 'Database', parent=None):
        super().__init__(parent)
        self._db       = db
        self._cancel   = False

    def cancel(self) -> None:
        self._cancel = True

    def run(self) -> None:
        _backends_ready.wait(timeout=30)  # garante mutagen disponível antes de re-ler nomes
        paths       = self._db.get_all_paths()
        flags:   dict[str, int] = {}
        updates: list[tuple[str, str, float]] = []

        for path in paths:
            if self._cancel:
                return
            try:
                mt = os.path.getmtime(path)
                flags[path] = 0
                stored_mt = 0.0
                # Re-read name if mtime changed
                cur = self._db._conn.execute("SELECT mtime FROM tracks WHERE path=?", (path,)).fetchone()
                if cur:
                    stored_mt = cur[0]
                if stored_mt != mt:
                    new_name = display_name(path)
                    updates.append((path, new_name, mt))
            except OSError:
                flags[path] = 1   # missing

        # Batch update
        self._db.update_missing_flags(flags)
        if updates:
            with self._db._conn:
                self._db._conn.executemany(
                    "UPDATE tracks SET display_name=CASE WHEN custom_name THEN display_name ELSE ? END, "
                    "mtime=? WHERE path=?",
                    [(name, mt, path) for path, name, mt in updates])

        # Emit {path: exists_bool} for UI update
        self.sig_done.emit({p: (v == 0) for p, v in flags.items()})


# ── Splash screen ─────────────────────────────────────────────────────────────
class _SplashScreen(QWidget):
    """Splash screen exibido durante a inicialização."""

    _W, _H = 540, 300

    def __init__(self, version: str, base_path: Path):
        super().__init__()
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint |
            Qt.WindowType.WindowStaysOnTopHint |
            Qt.WindowType.SplashScreen
        )
        self.setFixedSize(self._W, self._H)

        screen = QApplication.primaryScreen().geometry()
        self.move(
            (screen.width()  - self._W) // 2,
            (screen.height() - self._H) // 2,
        )

        self._build_ui(version, base_path)

    def _build_ui(self, version: str, base_path: Path) -> None:
        self._progress = 0

        root = QVBoxLayout(self)
        root.setContentsMargins(36, 28, 36, 26)
        root.setSpacing(0)

        # ── Top: title + icon ────────────────────────────────────────────────
        top = QHBoxLayout()
        top.setSpacing(0)

        left = QVBoxLayout()
        left.setSpacing(6)

        title = QLabel('DJ Mix Player')
        title.setStyleSheet(
            'color:#ffffff; font-size:28px; font-weight:bold; background:transparent;'
        )
        left.addWidget(title)

        ver_lbl = QLabel(f'v{version}')
        ver_lbl.setStyleSheet(
            'color:#888899; font-size:12px; background:transparent;'
        )
        left.addWidget(ver_lbl)
        left.addStretch()

        top.addLayout(left)
        top.addStretch()

        # App icon on the right — prefer PNG for crisp rendering
        icon_lbl = QLabel()
        icon_lbl.setStyleSheet('background:transparent;')
        for name in ('icon_256.png', 'icon_256.ico', 'icon.png', 'icon.ico'):
            icon_path = base_path / 'assets' / name
            if icon_path.exists():
                pix = QPixmap(str(icon_path)).scaled(
                    110, 110,
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
                if not pix.isNull():
                    icon_lbl.setPixmap(pix)
                    break
        top.addWidget(icon_lbl)

        root.addLayout(top)
        root.addStretch()

        # ── Status label (above the bottom bar) ──────────────────────────────
        self._status_lbl = QLabel('Iniciando...')
        self._status_lbl.setStyleSheet(
            'color:#aaaacc; font-size:11px; background:transparent;'
        )
        root.addWidget(self._status_lbl)

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)

        # Background gradient
        grad = QLinearGradient(0, 0, 0, self._H)
        grad.setColorAt(0.0, QColor('#0d0d14'))
        grad.setColorAt(1.0, QColor('#1c1c2e'))
        p.fillRect(self.rect(), grad)

        # Bottom bar: dark track + orange fill (progress)
        bar_h = 4
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor('#2a2a3e'))
        p.drawRect(0, self._H - bar_h, self._W, bar_h)
        fill_w = int(self._W * self._progress / 100)
        if fill_w > 0:
            p.setBrush(QColor('#f5a623'))
            p.drawRect(0, self._H - bar_h, fill_w, bar_h)

        p.end()

    def set_status(self, msg: str, progress: int = 0) -> None:
        self._status_lbl.setText(msg)
        self._progress = progress
        self.update()
        QApplication.processEvents()

    def finish(self, _win=None) -> None:
        self._progress = 100
        self.update()
        QApplication.processEvents()
        self.close()
        self.deleteLater()


# ── Background metadata loader ────────────────────────────────────────────────
class _MetadataLoader(QThread):
    """Lê metadados de artista em background para todos os caminhos não cacheados."""
    sig_progress = pyqtSignal(int, int)   # (feitos, total)
    sig_done     = pyqtSignal()

    def __init__(self, paths: list[str], parent=None):
        super().__init__(parent)
        self._paths = paths

    def run(self):
        _prime_artist_cache()   # carrega o que já está no banco
        uncached = [p for p in self._paths if p not in _ARTIST_CACHE]
        total = len(uncached)
        if total == 0:
            self.sig_done.emit()
            return
        batch: dict[str, str] = {}
        for i, path in enumerate(uncached):
            if self.isInterruptionRequested():
                break
            artist = ''
            if HAS_MUTAGEN:
                try:
                    f = MutagenFile(path, easy=True)
                    if f:
                        artist = (f.get('artist', [''])[0] or '').strip()
                except Exception:
                    pass
            _ARTIST_CACHE[path] = artist
            batch[path] = artist
            if len(batch) >= 200 or i == total - 1:
                try:
                    entries = [(p, a, _file_mtime(p)) for p, a in batch.items()]
                    DB.save_artist_cache(entries)
                except Exception:
                    pass
                batch.clear()
            if i % 50 == 0:
                self.sig_progress.emit(i + 1, total)
        self.sig_progress.emit(total, total)
        self.sig_done.emit()


# ── Modo de recuperação ───────────────────────────────────────────────────────
def _show_recovery_dialog() -> None:
    """Exibido quando o usuário segura SHIFT ao abrir o app."""
    from PyQt6.QtWidgets import QDialog, QVBoxLayout, QLabel, QPushButton, QHBoxLayout
    dlg = QDialog()
    dlg.setWindowTitle('DJ Mix Player — Modo de Recuperação')
    dlg.setMinimumWidth(460)
    lay = QVBoxLayout(dlg)
    lay.setSpacing(12)

    title = QLabel('<b style="font-size:14px">⚠ Modo de Recuperação</b>')
    title.setTextFormat(Qt.TextFormat.RichText)
    lay.addWidget(title)

    info = QLabel(
        'Você abriu o app segurando <b>SHIFT</b>.<br><br>'
        'O que deseja fazer?'
    )
    info.setTextFormat(Qt.TextFormat.RichText)
    info.setWordWrap(True)
    lay.addWidget(info)

    lay.addSpacing(4)

    btn_normal  = QPushButton('Continuar normalmente')
    btn_reset   = QPushButton('Resetar banco de dados (iniciar do zero)')
    btn_exit    = QPushButton('Sair')

    btn_reset.setToolTip(
        'Faz backup automático de library.db e playlists.json\n'
        f'na pasta: {DB_FILE.parent}\n'
        'e inicia o app com banco limpo.'
    )

    lay.addWidget(btn_normal)
    lay.addWidget(btn_reset)

    sep = QLabel(f'<small>Log em: {LOG_FILE}</small>')
    sep.setTextFormat(Qt.TextFormat.RichText)
    sep.setWordWrap(True)
    lay.addWidget(sep)

    lay.addWidget(btn_exit)

    result = {'action': 'normal'}

    def _do_normal():
        result['action'] = 'normal'
        dlg.accept()

    def _do_reset():
        result['action'] = 'reset'
        dlg.accept()

    def _do_exit():
        result['action'] = 'exit'
        dlg.reject()

    btn_normal.clicked.connect(_do_normal)
    btn_reset.clicked.connect(_do_reset)
    btn_exit.clicked.connect(_do_exit)

    dlg.exec()

    if result['action'] == 'exit':
        log.info('Usuário escolheu sair no modo de recuperação')
        sys.exit(0)
    elif result['action'] == 'reset':
        log.info('Usuário escolheu reset no modo de recuperação')
        if _reset_database():
            log.info('Reset concluído via modo de recuperação')
        else:
            QMessageBox.warning(
                None, 'Backup indisponível',
                'O reset foi interrompido porque não foi possível mover o banco para o backup.\n\n'
                f'Consulte o log em {LOG_FILE}.')


def _open_library() -> bool:
    while True:
        try:
            DB.open()
        except Exception as error:
            log.exception('Falha ao abrir banco de dados')
            if not _database_is_busy(error):
                QMessageBox.critical(
                    None, 'Erro ao abrir banco de dados',
                    f'Não foi possível abrir o banco de dados do DJ Mix Player.\n\n'
                    f'Detalhe: {error}\n\nLog: {LOG_FILE}')
                return False

            message = QMessageBox()
            message.setIcon(QMessageBox.Icon.Warning)
            message.setWindowTitle('Banco de dados em uso')
            message.setText('O banco está em uso. Suas playlists estão preservadas.')
            message.setInformativeText(
                'Feche as outras janelas do DJ Mix Player e clique em Tentar novamente.')
            retry = message.addButton('Tentar novamente', QMessageBox.ButtonRole.AcceptRole)
            message.addButton('Fechar', QMessageBox.ButtonRole.RejectRole)
            message.setDefaultButton(retry)
            message.exec()
            if message.clickedButton() is not retry:
                return False
        else:
            log.info('Banco de dados aberto com sucesso')
            return True


# ── Entry point ───────────────────────────────────────────────────────────────
def main():
    log.info('=' * 60)
    log.info(f'Iniciando {APP_NAME} v{APP_VERSION}')
    log.info(f'Python {sys.version}  |  plataforma: {sys.platform}')
    log.info(f'DB: {DB_FILE}')
    log.info(f'Log: {LOG_FILE}')

    # Autoteste de dependências (zotify/librespot/yt-dlp/ffmpeg) sem abrir
    # nenhuma janela — útil pra diagnosticar um build/instalação incompleta
    # numa máquina sem Python. Uso: DJMixPlayer.exe --selftest
    if '--selftest' in sys.argv:
        from spotify_download import run_import_selftest
        report = run_import_selftest(check_spotify_https='--check-spotify-https' in sys.argv)
        print(report)
        log.info('Autoteste de dependências:\n' + report)
        return

    if not HAS_PYGAME:
        log.warning('pygame não encontrado')
        print("AVISO: pygame não encontrado. Execute: pip install pygame")

    app = QApplication(sys.argv)
    app.setApplicationName('DJ Mix Player')
    # Wayland/GNOME: o app_id da janela tem que ser o nome do .desktop
    # (djmixplayer.desktop) — senão o dash e o Alt+Tab mostram ícone genérico.
    app.setDesktopFileName('djmixplayer')

    instance_lock = QLockFile(str(DB_FILE.with_name(f'{DB_FILE.name}.instance')))
    instance_lock.setStaleLockTime(0)
    if not instance_lock.tryLock(0):
        if instance_lock.error() == QLockFile.LockError.LockFailedError:
            QMessageBox.information(
                None, 'DJ Mix Player já está aberto',
                'Feche a outra janela do DJ Mix Player antes de abrir esta versão.')
        else:
            QMessageBox.critical(
                None, 'Não foi possível abrir o DJ Mix Player',
                f'A pasta da biblioteca está indisponível para gravação.\n\n'
                f'{DB_FILE.parent}')
        return

    if _CABLE_ENABLED:
        threading.Thread(target=_ensure_virtual_cable, daemon=True).start()

    _base = Path(sys._MEIPASS) if hasattr(sys, '_MEIPASS') else Path(__file__).parent

    # Traduz os textos padrão do Qt (botões Yes/No/OK/Cancel de QMessageBox,
    # QDialogButtonBox etc.) para Português do Brasil.
    from PyQt6.QtCore import QTranslator, QLibraryInfo
    _translator = QTranslator(app)
    _qm_name = 'qtbase_pt_BR'
    _loaded = _translator.load(_qm_name, QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath))
    if not _loaded:
        _loaded = _translator.load(_qm_name, str(_base / 'translations'))
    if _loaded:
        app.installTranslator(_translator)

    # ── Modo recuperação (SHIFT na inicialização) ──────────────────────────
    _shift_held = bool(
        QApplication.queryKeyboardModifiers() & Qt.KeyboardModifier.ShiftModifier
    )
    if _shift_held:
        log.info('SHIFT detectado — abrindo modo de recuperação')
        _show_recovery_dialog()

    if not _open_library():
        return
    _apply_theme(DB.get_settings().get('theme', 'bpm'))

    _icon_file = 'icon.ico' if sys.platform == 'win32' else 'icon_256.png'
    app.setWindowIcon(QIcon(str(_base / 'assets' / _icon_file)))

    splash = _SplashScreen(APP_VERSION, _base)
    splash.show()
    splash.set_status('Carregando fontes...', 5)

    _fonts_dir = _base / 'fonts' / 'static'
    for _ttf in _fonts_dir.glob('*.ttf'):
        QFontDatabase.addApplicationFont(str(_ttf))

    win = MainWindow(splash=splash)
    win.show()
    splash.finish()

    # Verifica e já baixa/aplica atualizações de yt-dlp/zotify sozinho, em
    # segundo plano — sem perguntar nada, só avisa com um toast se atualizou
    # algo (ver spotify_download.run_startup_update_check).
    try:
        from spotify_download import run_startup_update_check
        run_startup_update_check(win, C)
    except Exception:
        log.warning('Falha ao iniciar verificação de atualizações:\n' + traceback.format_exc())

    sys.exit(app.exec())


if __name__ == '__main__':
    main()
