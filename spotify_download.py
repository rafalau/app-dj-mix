"""
Baixar músicas/playlists de duas fontes:
- Spotify (via zotify: login com a conta Spotify do usuário e baixa o áudio
  original direto do Spotify, com metadados/capa embutidos — ao contrário do
  spotdl, não depende de achar a música equivalente no YouTube);
- YouTube/YouTube Music direto (via yt-dlp, sem depender do Spotify: os
  metadados vêm do próprio vídeo).

O login no Spotify usa OAuth (abre o navegador do usuário na página oficial
de login do Spotify) — a senha do usuário nunca passa pelo app. As
credenciais obtidas ficam salvas (~/AppData/Roaming/Zotify/credentials.json)
pra não pedir login de novo nas próximas vezes.

Busca e metadados (nome da música, álbum, capa, listagem de playlist etc.)
usam, opcionalmente, um client_id/client_secret próprios do usuário (fluxo
"Client Credentials" da Spotify, sem login — só dados públicos) em vez do
client_id compartilhado embutido no zotify/librespot, que a Spotify vem
limitando globalmente (rate limit) por ser usado por todo mundo que usa
zotify no mundo. O download do áudio em si sempre usa a sessão logada (só
ela tem acesso ao stream de áudio). Ver _install_client_credentials_patch.

Os imports pesados (zotify, librespot, yt_dlp) só acontecem dentro das
threads/handlers abaixo (nunca no topo do módulo), para não atrasar a
inicialização do app.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import types
import urllib.request
from http.server import BaseHTTPRequestHandler as _BaseHTTPRequestHandler, HTTPServer as _HTTPServer
from pathlib import Path
from urllib.parse import urlparse as _urlparse, parse_qs as _parse_qs

from PyQt6.QtCore import Qt, QSize, QThread, QTimer, QUrl, pyqtSignal
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import (
    QComboBox, QDialog, QVBoxLayout, QHBoxLayout, QLabel, QLineEdit,
    QPushButton, QPlainTextEdit, QProgressBar, QFileDialog, QListWidget,
    QListWidgetItem, QMessageBox, QTabWidget, QWidget,
)


def _short_exc(exc: BaseException, limit: int = 160) -> str:
    """Resumo de uma linha pra exceção — mensagens do yt-dlp/librespot podem vir
    com vários parágrafos (dicas de troubleshooting etc.); isso não cabe numa
    label da interface, então guarda só a primeira linha, truncada."""
    text = str(exc).strip().splitlines()[0] if str(exc).strip() else exc.__class__.__name__
    return text if len(text) <= limit else text[:limit - 1] + '…'


def _short_api_exc(exc: BaseException, limit: int = 200) -> str:
    """Como _short_exc, mas antes tenta achar um {"error": {...}} embutido no
    texto da exceção — funções do zotify (ex.: get_song_info) embutem a
    resposta crua da Spotify inteira dentro da mensagem de erro (depois de um
    '\\n'), então só a primeira linha (o que _short_exc mostra) vem sempre
    genérica ('Invalid response from TRACKS_URL:') e esconde o motivo real."""
    text = str(exc)
    try:
        idx = text.index('{')
        data = json.loads(text[idx:])
        err = data.get('error') if isinstance(data, dict) else None
        if isinstance(err, dict) and err.get('message'):
            status = err.get('status', '')
            msg = f'Spotify {status}: {err["message"]}' if status else f'Spotify: {err["message"]}'
            return msg if len(msg) <= limit else msg[:limit - 1] + '…'
    except Exception:
        pass
    return _short_exc(exc, limit)


_SPOTIFY_URL_PREFIX_RE = re.compile(
    r'(open\.spotify\.com)/(?:intl-[a-z]{2,3}/)?(?:embed/)?', re.IGNORECASE)


def _normalize_spotify_url(q: str) -> str:
    """Normaliza um link do Spotify antes de reconhecer o tipo (faixa/álbum/
    playlist/artista): o regex do zotify (ancorado ^...$) só reconhece
    'open.spotify.com/track/...' na cara — links copiados do app/site vêm às
    vezes com prefixo de localização ('open.spotify.com/intl-pt/track/...')
    ou de embed ('open.spotify.com/embed/track/...'), que fariam o link
    parecer "não reconhecido" sem esse ajuste."""
    return _SPOTIFY_URL_PREFIX_RE.sub(r'\1/', q.strip())


# ── credenciais próprias pra busca/metadados (Client Credentials) ──────────
# O client_id embutido no zotify/librespot é compartilhado por todo mundo que
# usa o zotify — a Spotify vem limitando (429) esse client_id globalmente.
# Um client_id/secret próprios (grátis, criados em developer.spotify.com)
# dão uma cota de uso isolada, só do usuário, evitando esse rate limit.
def _spotify_api_creds_path() -> Path:
    return Path.home() / '.djmixplayer' / 'spotify_api_credentials.json'


def _load_spotify_api_creds() -> tuple[str, str]:
    try:
        with open(_spotify_api_creds_path(), encoding='utf-8') as f:
            data = json.load(f)
        return data.get('client_id', '').strip(), data.get('client_secret', '').strip()
    except Exception:
        return '', ''


def _save_spotify_api_creds(client_id: str, client_secret: str) -> None:
    path = _spotify_api_creds_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, 'w', encoding='utf-8') as f:
        json.dump({'client_id': client_id.strip(), 'client_secret': client_secret.strip()}, f)


class _ClientCredentialsToken:
    """Cache (por processo) do token de app da Spotify — evita pedir um token
    novo a cada request; um único token serve por até ~1h (expires_in)."""
    _lock = threading.Lock()
    _token = ''
    _expires_at = 0.0
    _client_id = ''

    @classmethod
    def get(cls, client_id: str, client_secret: str) -> str:
        with cls._lock:
            if cls._token and cls._client_id == client_id and time.time() < cls._expires_at - 30:
                return cls._token
            import requests
            resp = requests.post(
                'https://accounts.spotify.com/api/token',
                data={'grant_type': 'client_credentials'},
                auth=(client_id, client_secret), timeout=15)
            resp.raise_for_status()
            data = resp.json()
            cls._token = data['access_token']
            cls._expires_at = time.time() + data.get('expires_in', 3600)
            cls._client_id = client_id
            return cls._token


# ── autorização de usuário pra playlists ────────────────────────────────────
# A Spotify bloqueia "faixas de playlist" (/v1/playlists/{id}/tracks) pra
# qualquer app sem um usuário de verdade autorizado — nem Client Credentials
# (nossas chaves, app-only) nem o client_id compartilhado do zotify/librespot
# (sujeito a rate limit global) servem, mesmo pra playlists públicas oficiais
# da própria Spotify. É um bloqueio deliberado da Spotify, não um bug daqui —
# confirmado testando contra "Today's Top Hits" (playlist oficial): 403 em
# ambos os casos. A única forma de ler isso é um token de USUÁRIO de verdade
# (Authorization Code), pedido com as mesmas chaves (Client ID/Secret) que o
# usuário já configura em _SpotifyApiKeysDialog — dá cota isolada (evita o
# rate limit compartilhado) e permissão de verdade (evita o 403).
_PLAYLIST_OAUTH_REDIRECT_URI = 'http://127.0.0.1:8888/callback'
_PLAYLIST_OAUTH_SCOPE = 'playlist-read-private playlist-read-collaborative'


def _playlist_oauth_path() -> Path:
    return Path.home() / '.djmixplayer' / 'spotify_playlist_oauth.json'


def _save_playlist_oauth_tokens(data: dict) -> None:
    """Salva access_token/refresh_token — a Spotify só manda refresh_token na
    primeira autorização; se um refresh não devolver um novo, preserva o
    antigo (senão perderíamos a capacidade de renovar no futuro)."""
    path = _playlist_oauth_path()
    payload = {
        'access_token': data.get('access_token', ''),
        'refresh_token': data.get('refresh_token') or '',
        'expires_at': time.time() + data.get('expires_in', 3600) - 30,
    }
    if not payload['refresh_token']:
        payload['refresh_token'] = _load_playlist_oauth_tokens().get('refresh_token', '')
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(payload, f)


def _load_playlist_oauth_tokens() -> dict:
    try:
        with open(_playlist_oauth_path(), encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        return {}


def _has_playlist_authorization() -> bool:
    return bool(_load_playlist_oauth_tokens().get('refresh_token'))


def _revoke_playlist_authorization() -> None:
    try:
        _playlist_oauth_path().unlink(missing_ok=True)
    except Exception:
        pass


def _get_playlist_user_token(client_id: str, client_secret: str) -> str | None:
    """Token de usuário (escopo de playlists) com cache/refresh automático.
    None se o usuário nunca autorizou (aí quem chama cai pro Client
    Credentials, que funciona pra tudo de playlist EXCETO a lista de
    faixas)."""
    import requests
    tokens = _load_playlist_oauth_tokens()
    if not tokens.get('refresh_token'):
        return None
    if tokens.get('access_token') and time.time() < tokens.get('expires_at', 0):
        return tokens['access_token']
    try:
        resp = requests.post(
            'https://accounts.spotify.com/api/token',
            data={'grant_type': 'refresh_token', 'refresh_token': tokens['refresh_token']},
            auth=(client_id, client_secret), timeout=15)
        resp.raise_for_status()
        data = resp.json()
    except Exception:
        return None
    _save_playlist_oauth_tokens(data)
    return data.get('access_token')


class _OAuthCallbackHandler(_BaseHTTPRequestHandler):
    """Handler mínimo pro redirect_uri local (127.0.0.1:8888/callback) —
    só captura ?code=/?state=/?error= e mostra uma página estática de
    confirmação; não serve mais nada além dessa única requisição."""

    def do_GET(self):
        query = _parse_qs(_urlparse(self.path).query)
        self.server.oauth_result = {
            'code': query.get('code', [None])[0],
            'state': query.get('state', [None])[0],
            'error': query.get('error', [None])[0],
        }
        ok = bool(self.server.oauth_result['code'])
        msg = ('Autorização concluída — pode fechar esta janela.' if ok else
               f"Falha na autorização: {self.server.oauth_result['error'] or 'desconhecida'}")
        body = f'<html><body style="font-family:sans-serif;padding:2em">' \
               f'<h2>{msg}</h2></body></html>'.encode('utf-8')
        self.send_response(200 if ok else 400)
        self.send_header('Content-Type', 'text/html; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format, *args):
        pass  # silencia o log padrão do http.server (iria pro console/nada)


def _run_oauth_callback_server(timeout: float = 180.0) -> dict:
    """Sobe um servidor HTTP local só pra essa autorização e espera o
    redirect da Spotify (com code=/error=) dentro do prazo total. Não
    desliga na primeira requisição que chegar: o navegador (ou uma extensão)
    pode bater em 127.0.0.1:8888 com algo irrelevante antes do redirect de
    verdade (ex.: um pré-carregamento) — um servidor "atende 1 e desliga"
    fecharia a porta bem na hora que o redirect real chegasse, dando
    ERR_CONNECTION_REFUSED no navegador (visto na prática)."""
    server = _HTTPServer(('127.0.0.1', 8888), _OAuthCallbackHandler)
    deadline = time.time() + timeout
    try:
        while time.time() < deadline:
            server.timeout = max(0.1, deadline - time.time())
            server.oauth_result = None
            server.handle_request()
            result = server.oauth_result
            if result and (result.get('code') or result.get('error')):
                return result
    finally:
        server.server_close()
    return {'code': None, 'state': None, 'error': 'timeout'}


class _PlaylistAuthWorker(QThread):
    """Login OAuth (Authorization Code, não Client Credentials) usando o
    Client ID/Secret que o usuário já configurou — pede escopo de leitura de
    playlists, algo que Client Credentials nunca pode ter (é um fluxo
    app-only, sem conceito de usuário)."""
    sig_auth_url = pyqtSignal(str)
    sig_done = pyqtSignal(bool, str)  # ok, erro

    def run(self) -> None:
        import secrets
        import urllib.parse
        try:
            client_id, client_secret = _load_spotify_api_creds()
            if not (client_id and client_secret):
                self.sig_done.emit(False, 'Configure Client ID/Secret primeiro (acima).')
                return
            state = secrets.token_urlsafe(16)
            auth_url = 'https://accounts.spotify.com/authorize?' + urllib.parse.urlencode({
                'response_type': 'code',
                'client_id': client_id,
                'scope': _PLAYLIST_OAUTH_SCOPE,
                'redirect_uri': _PLAYLIST_OAUTH_REDIRECT_URI,
                'state': state,
            })
            self.sig_auth_url.emit(auth_url)
            result = _run_oauth_callback_server()
            if not result.get('code'):
                self.sig_done.emit(False, result.get('error') or 'Login cancelado ou expirou.')
                return
            if result.get('state') != state:
                self.sig_done.emit(False, 'Resposta inesperada da Spotify (state não confere).')
                return
            import requests
            resp = requests.post(
                'https://accounts.spotify.com/api/token',
                data={'grant_type': 'authorization_code', 'code': result['code'],
                      'redirect_uri': _PLAYLIST_OAUTH_REDIRECT_URI},
                auth=(client_id, client_secret), timeout=15)
            resp.raise_for_status()
            _save_playlist_oauth_tokens(resp.json())
        except Exception as exc:
            self.sig_done.emit(False, _short_exc(exc))
            return
        self.sig_done.emit(True, '')


_TRACKS_BATCH_RE = re.compile(
    r'^(https://api\.spotify\.com/v1/tracks)\?ids=([^&,]+)(&.*)?$')

_PLAYLIST_TRACKS_RE = re.compile(
    r'^(https://api\.spotify\.com/v1/playlists/[^/?]+)/tracks((?:\?.*)?)$')


def _rewrite_playlist_tracks_endpoint(url: str) -> str:
    """'/v1/playlists/{id}/tracks' -> '/v1/playlists/{id}/items': a Spotify
    removeu de vez o endpoint /tracks (fevereiro de 2026) — hoje só existe
    /items, que também mudou o formato da resposta (chave 'item', não mais
    'track'; ver ajuste correspondente em _resolve_queries)."""
    m = _PLAYLIST_TRACKS_RE.match(url)
    if not m:
        return url
    return f'{m.group(1)}/items{m.group(2)}'


def _rewrite_single_track_batch(url: str) -> tuple[str, bool]:
    """'/v1/tracks?ids=<UM_ID>[&outros]' -> '/v1/tracks/<ID>[?outros]'.
    zotify sempre busca uma faixa pelo endpoint em lote (mesmo pedindo 1 id
    só) — esse endpoint exige "extended quota mode" da Spotify, que apps
    pessoais novos (Client Credentials) não têm por padrão e devolvem 403.
    O endpoint singular devolve o mesmo dado sem exigir isso; só precisa
    embrulhar a resposta de volta em {"tracks": [...]} depois (ver chamador)."""
    m = _TRACKS_BATCH_RE.match(url)
    if not m:
        return url, False
    base, track_id, rest = m.group(1), m.group(2), m.group(3) or ''
    return f'{base}/{track_id}{"?" + rest[1:] if rest else ""}', True


def _client_credentials_get(url: str, client_id: str, client_secret: str,
                             params: dict | None = None):
    import requests
    # "/v1/playlists/..." exige usuário de verdade (ver bloco de autorização
    # de playlists acima) — Client Credentials nem chega a tentar nesse caso
    # se já tiver token de usuário autorizado; senão cai no de sempre (que
    # ainda funciona pros METADADOS da playlist, só não pras faixas)
    token = None
    if '/playlists/' in url:
        token = _get_playlist_user_token(client_id, client_secret)
    if not token:
        token = _ClientCredentialsToken.get(client_id, client_secret)
    headers = {'Authorization': f'Bearer {token}', 'Accept': 'application/json'}
    # market=from_token só existe com um usuário logado (é a lógica de
    # "mercado do usuário") — sem sessão de usuário (Client Credentials), tem
    # que vir um mercado explícito, senão a Spotify rejeita o request
    url = url.replace('market=from_token', 'market=US')
    url, was_single_track_batch = _rewrite_single_track_batch(url)
    url = _rewrite_playlist_tracks_endpoint(url)
    r = requests.get(url, headers=headers, params=params, timeout=15)
    try:
        body = r.json()
    except ValueError:
        body = {}
    if r.status_code != 200 and 'error' not in body:
        body = {'error': {'status': r.status_code, 'message': r.text[:200] or r.reason}}
    if was_single_track_batch and 'error' not in body:
        body = {'tracks': [body]}
    return r.text, body


def _install_client_credentials_patch(client_id: str, client_secret: str):
    """Troca Zotify.invoke_url/invoke_url_with_params (que usam o token da
    sessão logada, tirado do client_id compartilhado e sujeito ao rate limit
    global) por versões que usam o client_id/secret próprios do usuário —
    só afeta busca/metadados. Retorna os originais, pra restaurar depois com
    _restore_invoke_url_patch (o download do áudio em si nunca passa por
    invoke_url, então não é afetado)."""
    from zotify.zotify import Zotify

    def _patched_invoke_url(cls, url, tryCount=0):
        return _client_credentials_get(url, client_id, client_secret)

    def _patched_invoke_url_with_params(cls, url, limit, offset, **kwargs):
        params = {'limit': limit, 'offset': offset}
        params.update(kwargs)
        _raw, body = _client_credentials_get(url, client_id, client_secret, params=params)
        return body

    orig_invoke_url = Zotify.invoke_url.__func__
    orig_invoke_url_with_params = Zotify.invoke_url_with_params.__func__
    Zotify.invoke_url = classmethod(_patched_invoke_url)
    Zotify.invoke_url_with_params = classmethod(_patched_invoke_url_with_params)
    return orig_invoke_url, orig_invoke_url_with_params


def _restore_invoke_url_patch(originals: tuple) -> None:
    from zotify.zotify import Zotify
    orig_invoke_url, orig_invoke_url_with_params = originals
    Zotify.invoke_url = classmethod(orig_invoke_url)
    Zotify.invoke_url_with_params = classmethod(orig_invoke_url_with_params)


# ── yt-dlp (binário standalone — não depende de Python instalado no PC do
# usuário, ao contrário do pacote Python 'yt_dlp' embutido no .exe, que não
# tem como se auto-atualizar em runtime) ───────────────────────────────────
_YTDLP_ASSET_BY_PLATFORM = {
    'win32': 'yt-dlp.exe',
    'linux': 'yt-dlp',
    'darwin': 'yt-dlp_macos',
}
_YTDLP_RELEASE_BASE = 'https://github.com/yt-dlp/yt-dlp/releases/latest/download'


def _subprocess_flags() -> dict:
    if sys.platform == 'win32':
        return {'creationflags': subprocess.CREATE_NO_WINDOW}
    return {}


def _ytdlp_bin_path() -> Path:
    name = _YTDLP_ASSET_BY_PLATFORM.get(sys.platform, 'yt-dlp')
    d = Path.home() / '.djmixplayer' / 'bin'
    d.mkdir(parents=True, exist_ok=True)
    return d / name


def _download_ytdlp_binary(dest: Path) -> bool:
    """Baixa o binário standalone oficial (release do GitHub) — sozinho, já
    contém tudo que precisa (não depende de Python)."""
    asset = _YTDLP_ASSET_BY_PLATFORM.get(sys.platform, 'yt-dlp')
    url = f'{_YTDLP_RELEASE_BASE}/{asset}'
    tmp = dest.with_name(dest.name + '.tmp')
    try:
        req = urllib.request.Request(url, headers={'User-Agent': 'DjMixPlayer'})
        with urllib.request.urlopen(req, timeout=60) as resp, open(tmp, 'wb') as f:
            shutil.copyfileobj(resp, f)
        if sys.platform != 'win32':
            tmp.chmod(tmp.stat().st_mode | 0o111)
        tmp.replace(dest)
        return True
    except Exception:
        try:
            tmp.unlink(missing_ok=True)
        except Exception:
            pass
        return False


def _ensure_ytdlp_binary() -> Path | None:
    """Garante um binário do yt-dlp em cache local, baixando na primeira vez
    que for preciso. Retorna o caminho, ou None se não achou/baixou nenhum."""
    path = _ytdlp_bin_path()
    if path.is_file():
        return path
    return path if _download_ytdlp_binary(path) else None


def _ytdlp_installed_version(path: Path) -> str:
    try:
        proc = subprocess.run([str(path), '--version'], capture_output=True,
                               text=True, timeout=15, **_subprocess_flags())
        return proc.stdout.strip()
    except Exception:
        return ''


def _ytdlp_self_update(path: Path) -> bool:
    """'yt-dlp -U': o próprio binário verifica e se substitui pela versão
    mais nova (assinada pelo projeto), sem precisar de Python/pip."""
    try:
        proc = subprocess.run([str(path), '-U'], capture_output=True, text=True,
                               timeout=60, **_subprocess_flags())
        return proc.returncode == 0
    except Exception:
        return False


# ── zotify (só atualizável de verdade rodando a partir do código-fonte — num
# build compilado ele já está fixo dentro do .exe, atualiza só numa nova
# versão do DJ Mix Player) ──────────────────────────────────────────────────
def _update_state_path() -> Path:
    return Path.home() / '.djmixplayer' / 'update_state.json'


def _latest_zotify_commit() -> str:
    try:
        req = urllib.request.Request(
            'https://api.github.com/repos/zotify-dev/zotify/commits/main',
            headers={'User-Agent': 'DjMixPlayer-update-check'})
        with urllib.request.urlopen(req, timeout=8) as resp:
            data = json.loads(resp.read().decode())
        return data.get('sha', '')
    except Exception:
        return ''


def _pip_install_upgrade(packages: list[str]) -> bool:
    try:
        proc = subprocess.run(
            [sys.executable, '-m', 'pip', 'install', '--upgrade', *packages],
            capture_output=True, text=True, timeout=300, **_subprocess_flags())
        return proc.returncode == 0
    except Exception:
        return False


def _zotify_update_if_needed() -> bool:
    """Só roda quando NÃO congelado (fonte/dev) — pip install --upgrade num
    build compilado não afeta o zotify já embutido no .exe, então nem vale a
    pena tentar (ver run_startup_update_check)."""
    latest = _latest_zotify_commit()
    if not latest:
        return False
    state_path = _update_state_path()
    try:
        with open(state_path, encoding='utf-8') as f:
            state = json.load(f)
    except Exception:
        state = {}
    if state.get('zotify_commit') == latest:
        return False
    if not _pip_install_upgrade(['git+https://github.com/zotify-dev/zotify.git']):
        return False
    state['zotify_commit'] = latest
    state_path.parent.mkdir(parents=True, exist_ok=True)
    with open(state_path, 'w', encoding='utf-8') as f:
        json.dump(state, f)
    return True


class _StartupUpdateWorker(QThread):
    """Roda uma vez, ao abrir o app: verifica e já baixa/aplica atualizações
    sozinho (sem perguntar nada) — yt-dlp sempre (binário próprio, não
    depende de Python), zotify só rodando a partir do código-fonte."""
    sig_done = pyqtSignal(str)  # mensagem pro toast, ou '' se nada mudou

    def run(self) -> None:
        updated = []
        try:
            path = _ensure_ytdlp_binary()
            if path:
                before = _ytdlp_installed_version(path)
                if _ytdlp_self_update(path):
                    after = _ytdlp_installed_version(path)
                    if after and after != before:
                        updated.append(f'yt-dlp {after}')
        except Exception:
            pass

        if not getattr(sys, 'frozen', False):
            try:
                if _zotify_update_if_needed():
                    updated.append('zotify')
            except Exception:
                pass

        self.sig_done.emit(f"Atualizado: {', '.join(updated)}." if updated else '')


class _Toast(QWidget):
    """Notificação temporária no canto da janela principal — aparece e some
    sozinha (sem clique nenhum), pro aviso de atualização não interromper o
    uso do app."""

    def __init__(self, text: str, anchor: QWidget, colors: dict, duration_ms: int = 5000):
        super().__init__(anchor.window() if anchor else None,
                          Qt.WindowType.FramelessWindowHint | Qt.WindowType.Tool)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)

        lbl = QLabel(f'✔  {text}')
        lbl.setWordWrap(True)
        lbl.setStyleSheet(f"""
            background:{colors['panel2']}; color:{colors['text']};
            border:1px solid {colors['accent_lt']}; border-radius:8px;
            padding:10px 14px; font-size:12px; font-weight:bold;
        """)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(lbl)
        self.setFixedWidth(300)
        self.adjustSize()
        self._reposition(anchor)
        self.show()
        QTimer.singleShot(duration_ms, self.close)

    def _reposition(self, anchor: QWidget) -> None:
        win = anchor.window() if anchor else None
        if win is None:
            return
        geo = win.geometry()
        x = geo.x() + geo.width() - self.width() - 24
        y = geo.y() + geo.height() - self.height() - 24
        self.move(max(x, 0), max(y, 0))


def run_startup_update_check(parent_widget: QWidget, colors: dict) -> None:
    """Chamar uma vez, ao abrir o app (depois da janela principal aparecer).
    Não bloqueia nada nem pergunta nada — só mostra um toast se atualizou
    algo de verdade."""
    worker = _StartupUpdateWorker(parent_widget)

    def _on_done(msg: str) -> None:
        if msg:
            _Toast(msg, parent_widget, colors)

    worker.sig_done.connect(_on_done)
    # mantém uma referência Python viva até o QThread realmente terminar —
    # sem isso o GC pode destruir o objeto com a thread OS ainda rodando
    parent_widget._djmix_startup_update_worker = worker
    worker.start()


def run_import_selftest(*, check_spotify_https: bool = False) -> str:
    """Verifica se cada dependência pesada (zotify, librespot, yt-dlp,
    ffmpeg etc.) importa e funciona de verdade — não só "importou sem
    erro", mas exercita um pedaço real de cada uma (ex.: instanciar um
    Session.Configuration, rodar 'yt-dlp --version', converter 1 byte com
    ffmpeg). Serve pra diagnosticar um build/instalação incompleta (ex.:
    módulo que não foi empacotado pro .exe) numa máquina limpa, sem
    precisar reproduzir o bug de verdade (login, download).

    Chamado via `DJMixPlayer.exe --selftest` (ou `py main.py --selftest`).
    Não abre nenhuma janela — imprime um relatório e retorna."""
    import traceback as _tb

    lines: list[str] = []

    def check(label: str, fn) -> None:
        try:
            fn()
            lines.append(f'OK      {label}')
        except Exception as exc:
            lines.append(f'FALHOU  {label}: {exc}')
            for ln in _tb.format_exc().splitlines():
                lines.append(f'          {ln}')

    def _check_zotify() -> None:
        from zotify.zotify import Zotify  # noqa: F401
        from zotify.config import Config  # noqa: F401
        from zotify.track import download_track  # noqa: F401

    def _check_librespot() -> None:
        from librespot.core import Session
        from librespot.audio.decoders import AudioQuality  # noqa: F401
        # instancia de verdade (sem rede) — já exercita protobuf/crypto
        Session.Configuration.Builder().build()

    def _check_crypto() -> None:
        from Cryptodome.Cipher import AES
        from Cryptodome.Random import get_random_bytes
        key = get_random_bytes(16)
        cipher = AES.new(key, AES.MODE_ECB)
        cipher.decrypt(cipher.encrypt(b'0123456789abcdef'))

    def _check_music_tag() -> None:
        import music_tag  # noqa: F401
        import ffmpy  # noqa: F401

    def _check_misc() -> None:
        import pwinput, tabulate, tqdm, zeroconf, websocket  # noqa: F401

    def _check_ffmpeg() -> None:
        import subprocess
        d = _ffmpeg_dir()
        if not d:
            raise RuntimeError('ffmpeg não encontrado (nem bundled nem via imageio-ffmpeg)')
        exe = os.path.join(d, 'ffmpeg.exe' if sys.platform == 'win32' else 'ffmpeg')
        proc = subprocess.run([exe, '-version'], capture_output=True, text=True,
                               timeout=15, **_subprocess_flags())
        if proc.returncode != 0:
            raise RuntimeError(f'ffmpeg -version saiu com código {proc.returncode}')

    def _check_ytdlp() -> None:
        path = _ensure_ytdlp_binary()
        if not path:
            raise RuntimeError('não foi possível obter/baixar o binário do yt-dlp')
        ver = _ytdlp_installed_version(path)
        if not ver:
            raise RuntimeError('yt-dlp --version não retornou nada')

    def _check_spotify_https() -> None:
        import requests
        from librespot.core import ApResolver
        response = requests.get(ApResolver.base_url, params={'type': 'accesspoint'}, timeout=10)
        response.raise_for_status()
        if not response.json().get('accesspoint'):
            raise RuntimeError('A resposta do Spotify não trouxe pontos de acesso.')

    check('zotify (import + submódulos)', _check_zotify)
    check('librespot (import + Session.Configuration)', _check_librespot)
    check('Cryptodome (cifra AES de teste)', _check_crypto)
    check('music_tag / ffmpy (import)', _check_music_tag)
    check('pwinput / tabulate / tqdm / zeroconf / websocket (import)', _check_misc)
    check('ffmpeg (binário, roda -version)', _check_ffmpeg)
    check('yt-dlp (binário, baixa se preciso, roda --version)', _check_ytdlp)
    if check_spotify_https:
        check('Spotify HTTPS (conexão sem credenciais)', _check_spotify_https)

    frozen = getattr(sys, 'frozen', False)
    header = (
        f'Autoteste de dependências — {"build compilado" if frozen else "código-fonte"}\n'
        f'Python {sys.version.split()[0]}  ·  plataforma {sys.platform}\n'
        + ('-' * 60)
    )
    report = header + '\n' + '\n'.join(lines)
    try:
        out_path = Path.home() / '.djmixplayer' / 'selftest.log'
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(report, encoding='utf-8')
        report += f'\n\n(salvo em {out_path})'
    except Exception:
        pass
    return report


# ── ffmpeg ─────────────────────────────────────────────────────────────────
_ffmpeg_dir_cache: str | None = None
_ffmpeg_dir_checked = False


def _ffmpeg_dir() -> str | None:
    """Diretório com um binário 'ffmpeg(.exe)' de nome padrão, pronto pra entrar
    no PATH. Prioridade: 1) bundled no _MEIPASS (build), 2) binário do pacote
    imageio-ffmpeg (source/dev), copiado uma vez pra um nome padrão — o zotify
    (via ffmpy) só sabe invocar o binário pelo nome literal 'ffmpeg', e o
    arquivo que o imageio-ffmpeg traz vem com um nome versionado (ex.:
    ffmpeg-win-x86_64-v7.1.exe), então não dá pra só apontar pro caminho dele."""
    global _ffmpeg_dir_cache, _ffmpeg_dir_checked
    if _ffmpeg_dir_checked:
        return _ffmpeg_dir_cache
    _ffmpeg_dir_checked = True
    exe_name = 'ffmpeg.exe' if sys.platform == 'win32' else 'ffmpeg'

    if getattr(sys, 'frozen', False):
        meipass = getattr(sys, '_MEIPASS', '')
        if meipass and os.path.isfile(os.path.join(meipass, exe_name)):
            _ffmpeg_dir_cache = meipass
            return _ffmpeg_dir_cache

    try:
        import imageio_ffmpeg
        src = Path(imageio_ffmpeg.get_ffmpeg_exe())
        cache_dir = Path.home() / '.cache' / 'djmixplayer' / 'ffmpeg'
        dst = cache_dir / exe_name
        if not dst.is_file() or dst.stat().st_size != src.stat().st_size:
            cache_dir.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
            if sys.platform != 'win32':
                dst.chmod(dst.stat().st_mode | 0o111)
        _ffmpeg_dir_cache = str(cache_dir)
    except Exception:
        _ffmpeg_dir_cache = None
    return _ffmpeg_dir_cache


def _ensure_ffmpeg_on_path() -> None:
    """zotify (ffmpy) só sabe chamar 'ffmpeg' resolvido via PATH — sem isso a
    conversão pro formato final (mp3) falha silenciosamente."""
    d = _ffmpeg_dir()
    if d and d not in os.environ.get('PATH', '').split(os.pathsep):
        os.environ['PATH'] = d + os.pathsep + os.environ.get('PATH', '')


# ── login no Spotify (OAuth — a senha nunca passa pelo app) ────────────────
def _build_zotify_args(output_dir: str | None = None, audio_format: str = 'mp3',
                        quality: str = 'auto') -> types.SimpleNamespace:
    ns = types.SimpleNamespace(
        no_splash=True,
        config_location=None,
        save_credentials=True,
        print_splash=False,
        print_progress_info=False,
    )
    if output_dir is not None:
        ns.output = '{artist} - {song_name}.{ext}'
        ns.root_path = str(output_dir)
        ns.download_format = audio_format
        ns.download_quality = quality
        ns.skip_existing = True
        ns.download_lyrics = False    # busca lyrics deixaria o download mais lento
        ns.bulk_wait_time = 0         # zotify por padrão espera 1s entre músicas
        ns.retry_attempts = 3
    return ns


_zotify_config_patched = False


def _patch_zotify_config_leniency() -> None:
    """Config.load() do zotify quebra (ValueError) se o config.json em disco
    tiver, pra uma chave do tipo int, um valor tipo '1.0' em vez de '1' —
    acontece com config.json deixado por outra instalação/versão do zotify
    (o formato mudou historicamente). Em vez de deixar isso derrubar login e
    download inteiros, arredonda pra int como um float faria, e só propaga o
    erro se nem isso resolver."""
    global _zotify_config_patched
    if _zotify_config_patched:
        return
    _zotify_config_patched = True
    from zotify.config import Config, CONFIG_VALUES
    orig_parse_arg_value = Config.parse_arg_value.__func__

    def _lenient_parse_arg_value(cls, key, value):
        try:
            return orig_parse_arg_value(cls, key, value)
        except ValueError:
            if CONFIG_VALUES.get(key, {}).get('type') is int:
                return int(float(value))
            raise

    Config.parse_arg_value = classmethod(_lenient_parse_arg_value)


def _zotify_load_config(output_dir: str | None = None, audio_format: str = 'mp3',
                         quality: str = 'auto') -> None:
    from zotify.config import Config
    _patch_zotify_config_leniency()
    Config.load(_build_zotify_args(output_dir, audio_format, quality))


def _zotify_try_stored_login() -> bool:
    """Tenta logar com credenciais já salvas de uma sessão anterior, sem abrir
    o navegador. True se conseguiu."""
    try:
        from librespot.core import Session
        from zotify.zotify import Zotify
        from zotify.config import Config
        cred = Config.get_credentials_location()
        if not Path(cred).is_file():
            return False
        conf = Session.Configuration.Builder().set_store_credentials(False).build()
        Zotify.SESSION = Session.Builder(conf).stored_file(str(cred)).create()
        return True
    except Exception:
        return False


def _zotify_logout() -> None:
    try:
        from zotify.zotify import Zotify
        from zotify.config import Config
        _zotify_load_config()
        cred = Config.get_credentials_location()
        Zotify.SESSION = None
        if Path(cred).is_file():
            Path(cred).unlink()
    except Exception:
        pass


def _zotify_whoami() -> str:
    """Nome de exibição da conta logada — decorativo (aparece só no rótulo de
    status), por isso qualquer falha (inclusive rate limit do client_id
    compartilhado, que não passa pelas chaves próprias do usuário porque
    /v1/me exige sessão de usuário) é silenciada em vez de aparecer no
    console."""
    try:
        from zotify.termoutput import Printer
        from zotify.zotify import Zotify
        orig_print = Printer.print
        Printer.print = staticmethod(lambda *a, **k: None)
        try:
            _, me = Zotify.invoke_url('https://api.spotify.com/v1/me')
        finally:
            Printer.print = orig_print
        return (me or {}).get('display_name') or (me or {}).get('id') or ''
    except Exception:
        return ''


class _ZotifySilentLoginWorker(QThread):
    """Verifica, sem abrir navegador, se já existe uma sessão logada (usada ao
    abrir o diálogo)."""
    sig_done = pyqtSignal(bool, str)  # ok, nome de exibição

    def run(self) -> None:
        try:
            from zotify.zotify import Zotify
            _zotify_load_config()
            ok = Zotify.SESSION is not None or _zotify_try_stored_login()
            name = _zotify_whoami() if ok else ''
            self.sig_done.emit(ok, name)
        except Exception:
            self.sig_done.emit(False, '')


class _ZotifyLoginWorker(QThread):
    """Login via OAuth: abre o navegador do usuário na página oficial do
    Spotify e espera a autorização (callback local em 127.0.0.1:5588)."""
    sig_auth_url = pyqtSignal(str)
    sig_done = pyqtSignal(bool, str, str)  # ok, erro (curto, pra label), nome de exibição
    sig_traceback = pyqtSignal(str)        # traceback completo, pro LOG (diagnóstico)

    def run(self) -> None:
        try:
            from librespot.core import Session
            from zotify.zotify import Zotify
            from zotify.config import Config
            _zotify_load_config()
            cred = str(Config.get_credentials_location())
            conf = Session.Configuration.Builder().set_stored_credential_file(cred).build()
            builder = Session.Builder(conf)
            builder.oauth(lambda url: self.sig_auth_url.emit(url))
            Zotify.SESSION = builder.create()
        except Exception as exc:
            import traceback as _tb
            self.sig_traceback.emit(_tb.format_exc())
            self.sig_done.emit(False, _short_exc(exc), '')
            return
        self.sig_done.emit(True, '', _zotify_whoami())


class _SpotifySearchWorker(QThread):
    """Busca ao vivo de faixas no Spotify (exige sessão já logada)."""
    sig_result = pyqtSignal(int, list)
    sig_error = pyqtSignal(int, str)

    def __init__(self, query: str, req_id: int, parent=None):
        super().__init__(parent)
        self._query = query
        self._req_id = req_id

    def run(self) -> None:
        try:
            client_id, client_secret = _load_spotify_api_creds()
            if client_id and client_secret:
                _raw, resp = _client_credentials_get(
                    'https://api.spotify.com/v1/search', client_id, client_secret,
                    params={'limit': 8, 'offset': 0, 'q': self._query, 'type': 'track'})
            else:
                from zotify.zotify import Zotify
                resp = Zotify.invoke_url_with_params(
                    'https://api.spotify.com/v1/search', limit=8, offset=0,
                    q=self._query, type='track')
            # nenhum dos dois caminhos checa status HTTP/corpo de erro sozinho
            # — sem isso, um 401/403/429 vira silenciosamente "nenhum
            # resultado" em vez de um erro visível
            if isinstance(resp, dict) and 'error' in resp:
                err = resp['error']
                msg = err.get('message') if isinstance(err, dict) else str(err)
                raise RuntimeError(f'Spotify: {msg}')
            items = ((resp or {}).get('tracks') or {}).get('items') or []
            results = []
            for t in items:
                if not t or not t.get('id'):
                    continue
                artists = ', '.join(a.get('name', '') for a in (t.get('artists') or []) if a)
                results.append({'id': t['id'], 'name': t.get('name', ''), 'artists': artists})
            self.sig_result.emit(self._req_id, results)
        except Exception as exc:
            self.sig_error.emit(self._req_id, _short_exc(exc))


class _ProgressProxy:
    """Substitui o tqdm real do zotify por um objeto mínimo que só repassa
    .update(n) pro callback de progresso da UI — não faz sentido desenhar uma
    barra em texto numa QThread sem console."""

    def __init__(self, total, on_update):
        self.total = total or 0
        self.n = 0
        self._on_update = on_update

    def update(self, n=1):
        self.n += n
        try:
            self._on_update(self.n, self.total)
        except Exception:
            pass
        return n

    def set_description(self, *_a, **_k):
        pass

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False


class _ZotifyDownloadWorker(QThread):
    """Resolve os links do Spotify (faixa/álbum/playlist/artista) e baixa cada
    música via zotify — áudio original do Spotify, não busca no YouTube."""
    MAX_ATTEMPTS = 3     # tentativa original + 2 retentativas antes de marcar como falha
    RETRY_DELAY_S = 3    # espera entre tentativas (falha pode ser instabilidade passageira)

    sig_status = pyqtSignal(str)                 # mensagem geral de status
    sig_search_done = pyqtSignal(list)            # nomes das músicas encontradas
    sig_song_progress = pyqtSignal(int, int, str)  # índice, percentual (0-100), mensagem
    sig_song_downloaded = pyqtSignal(int, str)    # índice, caminho final do arquivo
    sig_overall = pyqtSignal(int, int)            # concluídas, total
    sig_error = pyqtSignal(str)
    sig_finished = pyqtSignal(int, list)          # nº de sucessos, lista de falhas

    def __init__(self, queries: list[str], output_dir: str, quality: str = 'auto',
                 audio_format: str = 'mp3', parent=None):
        super().__init__(parent)
        self._queries = queries
        self._output_dir = output_dir
        self._quality = quality
        self._format = audio_format
        self._cancelled = False

    def cancel(self) -> None:
        self._cancelled = True

    def _resolve_queries(self, queries: list[str]) -> list[dict]:
        from zotify.utils import regex_input_for_urls
        from zotify.track import get_song_info
        from zotify.album import get_album_tracks, get_album_name, get_artist_albums
        from zotify.playlist import get_playlist_songs, get_playlist_info
        from zotify.const import TRACK, ID, NAME

        def _album_entries(album_id: str) -> list[dict]:
            artist, album_name = get_album_name(album_id)
            entries = []
            for n, t in enumerate(get_album_tracks(album_id), start=1):
                if not t or not t.get(ID):
                    continue
                entries.append({
                    'id': t[ID], 'mode': 'album',
                    'extra': {'album_num': str(n).zfill(2), 'artist': artist,
                              'album': album_name, 'album_id': album_id},
                    'display': f"{artist} - {t.get(NAME, t[ID])}",
                })
            return entries

        resolved: list[dict] = []
        for q in queries:
            if self._cancelled:
                break
            track_id, album_id, playlist_id, episode_id, show_id, artist_id = \
                regex_input_for_urls(_normalize_spotify_url(q))
            try:
                if track_id:
                    artists, _raw, _album, name = get_song_info(track_id)[:4]
                    resolved.append({'id': track_id, 'mode': 'single', 'extra': {},
                                      'display': f'{artists[0]} - {name}'})
                elif album_id:
                    resolved.extend(_album_entries(album_id))
                elif playlist_id:
                    pname, _owner = get_playlist_info(playlist_id)
                    enum = 1
                    for song in get_playlist_songs(playlist_id):
                        # a Spotify trocou /tracks (removido em fev/2026) por
                        # /items — resposta nova usa a chave 'item', não mais
                        # 'track' (ver _rewrite_playlist_tracks_endpoint)
                        tr = song.get('item') or song.get(TRACK)
                        if not tr or not tr.get(ID) or tr.get('type') == 'episode':
                            continue
                        resolved.append({
                            'id': tr[ID], 'mode': 'playlist',
                            'extra': {'playlist_song_name': tr.get(NAME, ''),
                                      'playlist': pname, 'playlist_num': str(enum).zfill(2),
                                      'playlist_id': playlist_id, 'playlist_track_id': tr[ID]},
                            'display': tr.get(NAME, tr[ID]),
                        })
                        enum += 1
                elif artist_id:
                    for alb_id in get_artist_albums(artist_id):
                        resolved.extend(_album_entries(alb_id))
                elif episode_id or show_id:
                    self.sig_status.emit(f'Link de podcast/episódio não suportado: "{q}"')
                else:
                    self.sig_status.emit(f'Link não reconhecido como Spotify: "{q}"')
            except Exception as exc:
                self.sig_status.emit(f'Falha ao resolver "{q}": {_short_api_exc(exc)}')
        return resolved

    def run(self) -> None:
        _ensure_ffmpeg_on_path()
        try:
            from zotify.zotify import Zotify
            from zotify.termoutput import Printer, PrintChannel
            from zotify.track import download_track
            from librespot.audio.decoders import AudioQuality
        except Exception as exc:
            import traceback as _tb
            self.sig_error.emit(
                f"Erro ao carregar zotify:\n{exc}\n\n{_tb.format_exc()[-800:]}"
            )
            return

        self.sig_status.emit('Configurando zotify...')
        try:
            Path(self._output_dir).mkdir(parents=True, exist_ok=True)
            _zotify_load_config(self._output_dir, self._format, self._quality)
        except Exception as exc:
            self.sig_error.emit(f'Falha ao configurar o zotify:\n{exc}')
            return

        if Zotify.SESSION is None and not _zotify_try_stored_login():
            self.sig_error.emit(
                'Não há login no Spotify. Clique em "Entrar com Spotify" e '
                'tente novamente.')
            return

        # busca/metadados usam o client_id próprio do usuário quando
        # configurado (ver módulo _install_client_credentials_patch) — evita
        # o rate limit do client_id compartilhado do zotify/librespot. O
        # download do áudio em si não passa por invoke_url, então não é
        # afetado por essa troca.
        client_id, client_secret = _load_spotify_api_creds()
        cc_patch = None
        if client_id and client_secret:
            try:
                cc_patch = _install_client_credentials_patch(client_id, client_secret)
            except Exception as exc:
                self.sig_status.emit(
                    f'Falha ao usar client_id próprio ({_short_exc(exc)}) — usando o padrão.')

        try:
            self._run_with_session(Zotify, download_track, Printer, PrintChannel, AudioQuality)
        finally:
            if cc_patch:
                _restore_invoke_url_patch(cc_patch)

    def _run_with_session(self, Zotify, download_track, Printer, PrintChannel, AudioQuality) -> None:
        try:
            quality_options = {
                'auto': AudioQuality.VERY_HIGH if Zotify.check_premium() else AudioQuality.HIGH,
                'normal': AudioQuality.NORMAL,
                'high': AudioQuality.HIGH,
                'very_high': AudioQuality.VERY_HIGH,
            }
            Zotify.DOWNLOAD_QUALITY = quality_options[self._quality]
        except Exception as exc:
            self.sig_error.emit(f'Falha ao verificar a conta do Spotify:\n{exc}')
            return

        self.sig_status.emit('Buscando informações no Spotify...')
        songs = self._resolve_queries(self._queries)
        if self._cancelled:
            return
        if not songs:
            self.sig_error.emit('Nenhuma música encontrada para essa URL.')
            return

        self.sig_search_done.emit([s['display'] for s in songs])

        # zotify imprime status/progresso via Printer (tqdm + prints em texto),
        # pensado pra CLI — substitui os dois métodos por versões que repassam
        # pra UI (sinais Qt) em vez de tentar escrever num console que não
        # existe (build windowed) e pra dar pra saber sucesso/falha por
        # música, já que download_track() nunca levanta/retorna erro.
        state = {'idx': -1, 'error': False, 'success': False, 'skip': False,
                  'last_error': '', 'filepath': None}
        # zotify não devolve o caminho final do arquivo em lugar nenhum — só
        # aparece embutido nessa mensagem de log (já sanitizado, com eventual
        # sufixo de colisão "_2" etc. resolvido); extrai dali pra dar pra
        # inserir a faixa na playlist depois
        _downloaded_re = re.compile(r'to "([^"]+)"')
        # já pulada (música já existia): a mensagem de SKIP não traz o
        # caminho, só o "song_name" (artista - título já sanitizado) — mas
        # nosso OUTPUT template é sempre '{artist} - {song_name}.{ext}',
        # exatamente esse song_name + extensão, então dá pra reconstruir
        # (só reconstrói se o arquivo realmente existir, por segurança)
        _skip_re = re.compile(r'SKIPPING: (.+?) \(SONG ALREADY')

        def _patched_print(channel, msg):
            if channel in (PrintChannel.ERRORS, PrintChannel.API_ERRORS):
                state['error'] = True
                lines = [ln.strip() for ln in str(msg).splitlines() if ln.strip()]
                if lines:
                    state['last_error'] = lines[-1]
            elif channel == PrintChannel.DOWNLOADS:
                state['success'] = True
                m = _downloaded_re.search(str(msg))
                if m:
                    state['filepath'] = str(Path(self._output_dir) / m.group(1))
            elif channel == PrintChannel.SKIPS:
                state['skip'] = True
                m = _skip_re.search(str(msg))
                if m:
                    candidate = Path(self._output_dir) / f'{m.group(1)}.{self._format}'
                    if candidate.is_file():
                        state['filepath'] = str(candidate)

        def _patched_progress(iterable=None, desc=None, total=None, unit='it',
                               disable=False, unit_scale=False, unit_divisor=1000):
            if iterable is not None:
                return iterable
            idx = state['idx']

            def _on_update(n, tot):
                pct = int(n * 100 / tot) if tot else 0
                self.sig_song_progress.emit(idx, min(pct, 99), 'Baixando')

            return _ProgressProxy(total, _on_update)

        orig_print, orig_progress = Printer.print, Printer.progress
        Printer.print = staticmethod(_patched_print)
        Printer.progress = staticmethod(_patched_progress)

        total = len(songs)
        ok = 0
        failed: list[str] = []
        try:
            for i, song in enumerate(songs):
                if self._cancelled:
                    break
                state.update(idx=i)
                success = False
                last_error = ''
                for attempt in range(1, self.MAX_ATTEMPTS + 1):
                    if self._cancelled:
                        break
                    if attempt > 1:
                        self.sig_song_progress.emit(
                            i, 0, f'Tentativa {attempt}/{self.MAX_ATTEMPTS}')
                        time.sleep(self.RETRY_DELAY_S)
                    state.update(error=False, success=False, skip=False,
                                 last_error='', filepath=None)
                    try:
                        download_track(song['mode'], song['id'],
                                        extra_keys=song['extra'], disable_progressbar=True)
                    except Exception as exc:
                        state['error'] = True
                        state['last_error'] = _short_exc(exc)
                    if state['success'] or state['skip']:
                        success = True
                        break
                    last_error = state['last_error']
                if self._cancelled:
                    break
                if success:
                    ok += 1
                    self.sig_song_progress.emit(i, 100, 'Done')
                    if state['filepath']:
                        self.sig_song_downloaded.emit(i, state['filepath'])
                else:
                    failed.append(f"{song['display']} ({last_error})" if last_error else song['display'])
                    self.sig_song_progress.emit(i, 100, 'Error')
                self.sig_overall.emit(i + 1, total)
        finally:
            Printer.print, Printer.progress = orig_print, orig_progress

        self.sig_finished.emit(ok, failed)


def _embed_thumbnail_mp3(filepath: str, thumbnail_url: str) -> bool:
    """Baixa a thumbnail e embute como capa via mutagen. Feito à mão (em vez de
    usar o EmbedThumbnail do yt-dlp) porque aquele depende de conversão via
    ffmpeg que falha silenciosamente pra alguns formatos de thumbnail (webp
    sem suporte, thumbnail ausente, etc.) — assim tem controle e visibilidade
    total sobre o resultado."""
    try:
        import io
        import urllib.request
        from mutagen.id3 import ID3, APIC, ID3NoHeaderError
        from PIL import Image

        req = urllib.request.Request(thumbnail_url, headers={'User-Agent': 'Mozilla/5.0'})
        with urllib.request.urlopen(req, timeout=15) as resp:
            raw = resp.read()

        # normaliza pra JPEG — a thumbnail pode vir em webp ou outro formato
        # que nem todo leitor de tags/players aceita bem dentro de um APIC
        img = Image.open(io.BytesIO(raw)).convert('RGB')
        buf = io.BytesIO()
        img.save(buf, format='JPEG', quality=90)
        data = buf.getvalue()

        try:
            tags = ID3(filepath)
        except ID3NoHeaderError:
            tags = ID3()
        tags.delall('APIC')
        tags.add(APIC(encoding=3, mime='image/jpeg', type=3, desc='Cover', data=data))
        tags.save(filepath)
        return True
    except Exception:
        return False


def _ytdlp_resolve_entries(ytdlp_path: Path, queries: list[str],
                            is_cancelled) -> list[dict]:
    """Resolve cada query numa lista plana de {'url','title'} — expande
    playlists, usa o vídeo direto quando a URL não é playlist, e trata texto
    livre (sem esquema de URL) como busca no YouTube (top 1 resultado) —
    o yt-dlp recusa texto puro sem o prefixo 'ytsearchN:'."""
    entries: list[dict] = []
    for q in queries:
        if is_cancelled():
            break
        target = q if re.match(r'^[a-zA-Z][a-zA-Z0-9+.\-]*://', q) else f'ytsearch1:{q}'
        try:
            proc = subprocess.run(
                [str(ytdlp_path), '--flat-playlist', '--skip-download',
                 '--dump-json', '--quiet', '--no-warnings', target],
                capture_output=True, text=True, timeout=120, **_subprocess_flags())
        except Exception:
            continue
        for line in proc.stdout.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                e = json.loads(line)
            except json.JSONDecodeError:
                continue
            vid = e.get('id')
            url = e.get('url') or e.get('webpage_url') or (
                f'https://www.youtube.com/watch?v={vid}' if vid else None)
            if url:
                entries.append({'url': url, 'title': e.get('title') or url})
    return entries


class _YtSearchWorker(QThread):
    """Busca no YouTube Music (manual — só ao clicar/Enter), no mesmo estilo
    da busca do Spotify: mostra resultados, clicar/dar Enter adiciona a URL
    escolhida na caixa de colar."""
    sig_result = pyqtSignal(int, list)
    sig_error = pyqtSignal(int, str)

    def __init__(self, query: str, req_id: int, parent=None):
        super().__init__(parent)
        self._query = query
        self._req_id = req_id

    def run(self) -> None:
        try:
            ytdlp_path = _ensure_ytdlp_binary()
            if not ytdlp_path:
                self.sig_error.emit(self._req_id, 'yt-dlp indisponível (sem internet?)')
                return
            proc = subprocess.run(
                [str(ytdlp_path), '--flat-playlist', '--skip-download', '--dump-json',
                 '--quiet', '--no-warnings', f'ytsearch8:{self._query}'],
                capture_output=True, text=True, timeout=30, **_subprocess_flags())
            results = []
            for line in proc.stdout.splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    e = json.loads(line)
                except json.JSONDecodeError:
                    continue
                vid = e.get('id')
                url = e.get('url') or e.get('webpage_url') or (
                    f'https://www.youtube.com/watch?v={vid}' if vid else None)
                if not url:
                    continue
                results.append({
                    'url': url, 'title': e.get('title') or url,
                    'channel': e.get('channel') or e.get('uploader') or '',
                })
            self.sig_result.emit(self._req_id, results)
        except Exception as exc:
            self.sig_error.emit(self._req_id, _short_exc(exc))


def _ytdlp_download_one(ytdlp_path: Path, url: str, output_dir: str, audio_format: str,
                         ffmpeg_dir: str | None, on_progress, is_cancelled) -> tuple[bool, str, dict]:
    """Baixa um vídeo via subprocess, repassando progresso ao vivo pra
    on_progress(percentual). Retorna (sucesso, erro, {'filepath','thumbnail'})."""
    out_tmpl = str(Path(output_dir) / '%(title)s.%(ext)s')
    cmd = [
        str(ytdlp_path),
        '-f', 'bestaudio/best',
        '-x', '--audio-format', audio_format, '--audio-quality', '0',
        '--add-metadata', '--no-playlist',
        '-o', out_tmpl,
        # sem --quiet: essa flag também suprime a saída de --progress-template
        # nesta versão do yt-dlp, não só a barra padrão — sem progress-template
        # nenhuma linha de progresso chega, e o download parece "travado" até
        # terminar. As linhas [youtube]/[download] que sobram (sem --quiet)
        # são ignoradas pelo parser abaixo (só reage às linhas DJMIX_*).
        '--newline', '--no-warnings',
        '--progress-template',
        'download:DJMIX_PROGRESS|%(progress.downloaded_bytes)s|'
        '%(progress.total_bytes,progress.total_bytes_estimate)s',
        # metadados finais via progress-template (tipo "postprocess"), não
        # --print: --print sozinho suprime TODA a saída normal do yt-dlp
        # nesta versão, inclusive as linhas de --progress-template "download"
        # acima — dá a impressão de "sem progresso" até o download acabar.
        # "postprocess" dispara uma vez por etapa de pós-processamento
        # (extração de áudio, metadados, etc.); a última linha tem o caminho
        # final correto (as anteriores ainda apontam pro arquivo intermediário).
        '--progress-template',
        'postprocess:DJMIX_POST|%(info.filepath)j|%(info.thumbnail)j',
    ]
    if ffmpeg_dir:
        cmd += ['--ffmpeg-location', ffmpeg_dir]
    cmd.append(url)

    result = {'filepath': None, 'thumbnail': None}
    try:
        # stderr mesclado no mesmo stream que stdout: ler só um dos dois
        # pipes enquanto o processo escreve bastante no outro (sem alguém
        # drenando) pode enchê-lo e travar o processo filho esperando espaço
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                 text=True, bufsize=1, **_subprocess_flags())
    except Exception as exc:
        return False, _short_exc(exc), result

    recent_lines: list[str] = []  # últimas linhas (não-DJMIX) pra diagnóstico em caso de erro
    try:
        for line in proc.stdout:
            if is_cancelled():
                proc.terminate()
                break
            line = line.rstrip('\n')
            if line.startswith('DJMIX_PROGRESS|'):
                parts = line.split('|')
                if len(parts) == 3:
                    try:
                        downloaded, total = int(parts[1]), int(parts[2])
                        pct = int(downloaded * 100 / total) if total else 0
                        on_progress(min(pct, 99))
                    except ValueError:
                        pass
            elif line.startswith('DJMIX_POST|'):
                # sobrescreve a cada etapa — a última ocorrência (fim do
                # processo) é a que reflete o arquivo final de verdade.
                # '|' não é um caractere válido em caminho no Windows, então
                # dá pra usar como separador sem risco de colidir com o JSON.
                try:
                    _, fp_json, thumb_json = line.split('|', 2)
                    result['filepath'] = json.loads(fp_json)
                    result['thumbnail'] = json.loads(thumb_json)
                except Exception:
                    pass
            elif line.strip():
                recent_lines.append(line.strip())
                del recent_lines[:-20]
        proc.wait(timeout=30)
    finally:
        proc.stdout.close()

    if is_cancelled():
        return False, 'cancelado', result
    if proc.returncode != 0:
        err = recent_lines[-1] if recent_lines else f'yt-dlp saiu com código {proc.returncode}'
        return False, err[:200], result
    return True, '', result


class _YtDlpWorker(QThread):
    """Baixa direto do YouTube/YouTube Music via yt-dlp, sem depender do Spotify.
    Usa o binário standalone do yt-dlp (baixado/cacheado em ~/.djmixplayer/bin
    — ver _ensure_ytdlp_binary) via subprocess, em vez do pacote Python: o
    binário não depende de Python instalado no PC do usuário e sabe se
    auto-atualizar sozinho (yt-dlp -U). Os metadados (título/artista/álbum/
    capa) vêm do próprio YouTube."""
    MAX_ATTEMPTS = 3
    RETRY_DELAY_S = 3

    sig_status = pyqtSignal(str)
    sig_search_done = pyqtSignal(list)
    sig_song_progress = pyqtSignal(int, int, str)
    sig_song_downloaded = pyqtSignal(int, str)    # índice, caminho final do arquivo
    sig_overall = pyqtSignal(int, int)
    sig_error = pyqtSignal(str)
    sig_finished = pyqtSignal(int, list)

    def __init__(self, queries: list[str], output_dir: str, audio_format: str = 'mp3', parent=None):
        super().__init__(parent)
        self._queries = queries
        self._output_dir = output_dir
        self._format = audio_format
        self._cancelled = False

    def cancel(self) -> None:
        self._cancelled = True

    def _is_cancelled(self) -> bool:
        return self._cancelled

    def run(self) -> None:
        _ensure_ffmpeg_on_path()
        ytdlp_path = _ensure_ytdlp_binary()
        if not ytdlp_path:
            self.sig_error.emit(
                'Não foi possível obter o yt-dlp (sem conexão com a internet '
                'na primeira vez que ele é necessário?). Tente novamente.'
            )
            return

        Path(self._output_dir).mkdir(parents=True, exist_ok=True)

        self.sig_status.emit('Obtendo lista de vídeos do YouTube...')
        entries = _ytdlp_resolve_entries(ytdlp_path, self._queries, self._is_cancelled)

        if self._cancelled:
            return
        if not entries:
            self.sig_error.emit('Nenhum vídeo encontrado para essa URL.')
            return

        self.sig_search_done.emit([e['title'] for e in entries])
        ffmpeg_dir = _ffmpeg_dir()

        total = len(entries)
        ok = 0
        failed: list[str] = []
        for i, entry in enumerate(entries):
            if self._cancelled:
                break

            success = False
            last_err = ''
            result: dict = {}
            for attempt in range(1, self.MAX_ATTEMPTS + 1):
                if self._cancelled:
                    break
                if attempt > 1:
                    self.sig_song_progress.emit(i, 0, f'Tentativa {attempt}/{self.MAX_ATTEMPTS}')
                    time.sleep(self.RETRY_DELAY_S)
                success, last_err, result = _ytdlp_download_one(
                    ytdlp_path, entry['url'], self._output_dir, self._format,
                    ffmpeg_dir, lambda pct, idx=i: self.sig_song_progress.emit(idx, pct, 'Baixando'),
                    self._is_cancelled)
                if success:
                    break

            if self._cancelled:
                break
            if success:
                filepath, thumb_url = result.get('filepath'), result.get('thumbnail')
                if filepath and thumb_url and self._format == 'mp3':
                    if not _embed_thumbnail_mp3(filepath, thumb_url):
                        self.sig_song_progress.emit(i, 99, 'Sem capa (thumbnail indisponível)')
                elif filepath and self._format == 'mp3':
                    self.sig_song_progress.emit(i, 99, 'Sem capa (vídeo sem thumbnail)')
                ok += 1
                self.sig_song_progress.emit(i, 100, 'Done')
                if filepath:
                    self.sig_song_downloaded.emit(i, filepath)
            else:
                failed.append(f"{entry['title']} ({last_err})" if last_err else entry['title'])
                self.sig_song_progress.emit(i, 100, 'Error')
            self.sig_overall.emit(i + 1, total)

        self.sig_finished.emit(ok, failed)


_FALLBACK_COLORS = {
    'bg': '#111111', 'panel': '#1a1a1a', 'panel2': '#202020',
    'border': '#2a2a2a', 'border2': '#383838', 'accent': '#1464b4',
    'accent_lt': '#1878d4', 'text': '#ffffff', 'text_dim': '#888888',
    'hover': '#1a2a3a', 'sel': '#1464b4',
}


def default_download_folder(music_folder: str) -> str:
    """Pasta padrão de download: subpasta 'DOWNLOADS' dentro da pasta de músicas
    configurada (criada se não existir). Sem pasta de músicas configurada, usa a home."""
    base = Path(music_folder) if music_folder and Path(music_folder).is_dir() else Path.home()
    target = base / 'DOWNLOADS'
    try:
        target.mkdir(parents=True, exist_ok=True)
    except OSError:
        return str(base)
    return str(target)


class _SpotifyApiKeysDialog(QDialog):
    """Diálogo pra colar o Client ID/Secret de um app criado em
    developer.spotify.com — usados só pra busca/metadados (fluxo Client
    Credentials, sem login), evitando o rate limit do client_id
    compartilhado do zotify/librespot."""

    def __init__(self, colors: dict, parent=None):
        super().__init__(parent)
        self.setWindowTitle('API do Spotify (busca/metadados)')
        self.setModal(True)
        C = colors

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(8)

        hint = QLabel(
            'Opcional, mas recomendado: dá uma cota de busca/metadados só sua, '
            'em vez de compartilhada com todo mundo que usa o zotify (o que '
            'costuma dar erro de rate limit).'
        )
        hint.setWordWrap(True)
        hint.setStyleSheet(f"color:{C['text_dim']};font-size:11px;")
        root.addWidget(hint)

        root.addWidget(QLabel('CLIENT ID'))
        self._id_edit = QLineEdit()
        self._id_edit.setFixedHeight(32)
        root.addWidget(self._id_edit)

        root.addWidget(QLabel('CLIENT SECRET'))
        self._secret_edit = QLineEdit()
        self._secret_edit.setFixedHeight(32)
        self._secret_edit.setEchoMode(QLineEdit.EchoMode.Password)
        root.addWidget(self._secret_edit)

        client_id, client_secret = _load_spotify_api_creds()
        self._id_edit.setText(client_id)
        self._secret_edit.setText(client_secret)

        root.addWidget(QLabel('COMO CONSEGUIR O CLIENT ID E O CLIENT SECRET'))
        howto = QPlainTextEdit(
            '1. Acesse developer.spotify.com/dashboard e faça login com sua conta Spotify.\n'
            '2. Clique em "Create app".\n'
            '3. Preencha Nome e Descrição com qualquer texto.\n'
            '4. Em "Redirect URI" (endereço de fallback), cole '
            'http://127.0.0.1:8888/callback e clique em "Add".\n'
            '5. Marque a caixinha "Web API" (as outras podem ficar desmarcadas).\n'
            '6. Aceite os termos e clique em "Save".\n'
            '7. Abra o app criado, clique em "Settings" — lá está o Client ID; em '
            '"View client secret" aparece o Client Secret. Cole os dois acima.'
        )
        howto.setReadOnly(True)
        # texto seleciona/copia normalmente mesmo somente-leitura — só não dá
        # pra editar; deixa selecionar as URLs (ex. Redirect URI) e colar
        howto.setFixedHeight(140)
        howto.setStyleSheet(f"color:{C['text_dim']};font-size:11px;")
        root.addWidget(howto)

        # ── autorização pra playlists ────────────────────────────────────
        # A Spotify bloqueia a leitura de faixas de playlist pra qualquer app
        # sem usuário autorizado — nem com essas chaves (Client Credentials,
        # que é "app-only"), nem com o login normal do app (client_id
        # compartilhado, sujeito a rate limit). Precisa desse passo a mais,
        # só pra playlists (álbuns e faixas avulsas já funcionam sem isso).
        root.addWidget(QLabel('PLAYLISTS (opcional)'))
        self._playlist_worker: _PlaylistAuthWorker | None = None
        self._playlist_status_lbl = QLabel('')
        self._playlist_status_lbl.setWordWrap(True)
        self._btn_playlist_auth = QPushButton()
        self._btn_playlist_auth.setFixedHeight(30)
        self._btn_playlist_auth.clicked.connect(self._on_playlist_auth_clicked)
        playlist_row = QHBoxLayout()
        playlist_row.addWidget(self._playlist_status_lbl, 1)
        playlist_row.addWidget(self._btn_playlist_auth)
        root.addLayout(playlist_row)
        self._refresh_playlist_auth_status()

        btn_row = QHBoxLayout()
        btn_row.addStretch()
        btn_clear = QPushButton('Remover')
        btn_clear.clicked.connect(self._on_clear)
        btn_cancel = QPushButton('Cancelar')
        btn_cancel.clicked.connect(self.reject)
        btn_save = QPushButton('Salvar')
        btn_save.clicked.connect(self._on_save)
        btn_row.addWidget(btn_clear)
        btn_row.addWidget(btn_cancel)
        btn_row.addWidget(btn_save)
        root.addLayout(btn_row)

        self.setStyleSheet(f"""
            QDialog{{background:{C['bg']};color:{C['text']};}}
            QLabel{{color:{C['text']};font-size:12px;}}
            QLineEdit, QPlainTextEdit{{
                background:{C['panel']};color:{C['text']};
                border:1px solid {C['border2']};border-radius:5px;padding:5px 8px;
            }}
            QPushButton{{
                background:{C['panel2']};color:{C['text']};
                border:1px solid {C['border2']};border-radius:5px;
                font-size:12px;padding:5px 16px;
            }}
            QPushButton:hover{{background:{C['hover']};border-color:{C['accent_lt']};}}
        """)
        self.setMinimumWidth(420)

    def _on_save(self) -> None:
        _save_spotify_api_creds(self._id_edit.text(), self._secret_edit.text())
        self.accept()

    def _on_clear(self) -> None:
        _save_spotify_api_creds('', '')
        self._id_edit.clear()
        self._secret_edit.clear()
        self.accept()

    # ── autorização pra playlists ────────────────────────────────────────
    def _refresh_playlist_auth_status(self) -> None:
        if _has_playlist_authorization():
            self._playlist_status_lbl.setText('✔ Playlists autorizadas.')
            self._btn_playlist_auth.setText('Trocar de conta')
        else:
            self._playlist_status_lbl.setText(
                'Sem autorização — baixar playlists (não álbuns/faixas) vai falhar.')
            self._btn_playlist_auth.setText('Autorizar playlists')

    def _on_playlist_auth_clicked(self) -> None:
        client_id, client_secret = self._id_edit.text().strip(), self._secret_edit.text().strip()
        if not (client_id and client_secret):
            QMessageBox.warning(self, 'Autorizar playlists',
                                 'Preencha e salve o Client ID/Secret primeiro.')
            return
        if client_id != _load_spotify_api_creds()[0]:
            _save_spotify_api_creds(client_id, client_secret)
        if _has_playlist_authorization():
            _revoke_playlist_authorization()
        self._btn_playlist_auth.setEnabled(False)
        self._playlist_status_lbl.setText('Abrindo o navegador para autorizar playlists...')
        self._playlist_worker = _PlaylistAuthWorker(self)
        self._playlist_worker.sig_auth_url.connect(self._on_playlist_auth_url)
        self._playlist_worker.sig_done.connect(self._on_playlist_auth_done)
        self._playlist_worker.start()

    def _on_playlist_auth_url(self, url: str) -> None:
        self._playlist_status_lbl.setText(
            'Autorize no navegador que abriu. Se não abriu sozinho, copie: ' + url)
        try:
            QDesktopServices.openUrl(QUrl(url))
        except Exception:
            pass

    def _on_playlist_auth_done(self, ok: bool, err: str) -> None:
        self._btn_playlist_auth.setEnabled(True)
        if ok:
            self._refresh_playlist_auth_status()
        else:
            self._playlist_status_lbl.setText(f'Falha: {err}' if err else 'Cancelado.')


class SpotifyDownloadDialog(QDialog):
    """Diálogo para baixar músicas/playlists do Spotify (via zotify) ou do YouTube (via yt-dlp)."""

    # (caminho do arquivo, índice plano do painel/playlist) — mesmo formato
    # de MusicSearchDialog.sig_add, pra reaproveitar o slot que já existe em
    # MainWindow._add_search_result
    sig_add_to_playlist = pyqtSignal(str, int)

    def __init__(self, default_folder: str = '', colors: dict | None = None, parent=None):
        super().__init__(parent)
        self.setWindowTitle('Baixar Música')
        self.setModal(False)
        # QDialog por padrão não ganha botão de minimizar em vários gerenciadores
        # de janela (é tratado como janela transiente) — como o download roda em
        # segundo plano numa QThread independente da janela, dá pra minimizar
        # sem parar nada; só precisa dos flags de uma janela "normal" pra isso.
        self.setWindowFlags(
            Qt.WindowType.Window
            | Qt.WindowType.WindowMinimizeButtonHint
            | Qt.WindowType.WindowMaximizeButtonHint
            | Qt.WindowType.WindowCloseButtonHint
        )
        self._worker: _ZotifyDownloadWorker | _YtDlpWorker | None = None
        self._active_url_edit: QPlainTextEdit | None = None  # aba que disparou o download em curso
        self._active_playlist_idx: int | None = None  # painel escolhido pra inserir automaticamente
        self._song_names: list[str] = []
        self._song_last_msg: dict[int, str] = {}
        self._silent_login_worker: _ZotifySilentLoginWorker | None = None
        self._login_worker: _ZotifyLoginWorker | None = None
        self._sp_search_worker: _SpotifySearchWorker | None = None
        self._sp_search_workers_alive: set = set()  # mantém threads em voo vivas até terminarem
        self._sp_search_req_id = 0
        self._yt_search_worker: _YtSearchWorker | None = None
        self._yt_search_workers_alive: set = set()
        self._yt_search_req_id = 0
        self._logged_in = False
        self._folder = default_download_folder(default_folder)
        self._C = dict(colors) if colors else dict(_FALLBACK_COLORS)
        self._ok_total = 0
        self._failed_total: list[str] = []

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 18)
        root.setSpacing(10)

        title = QLabel('BAIXAR MÚSICA')
        title.setObjectName('title')
        root.addWidget(title)

        self._tabs = QTabWidget()
        self._tabs.addTab(self._build_spotify_tab(), 'SPOTIFY')
        self._tabs.addTab(self._build_youtube_tab(), 'YOUTUBE MUSIC')
        root.addWidget(self._tabs)

        lbl_folder = QLabel('PASTA DE DESTINO')
        lbl_folder.setObjectName('section')
        root.addWidget(lbl_folder)
        folder_row = QHBoxLayout()
        folder_row.setSpacing(6)
        self._folder_edit = QLineEdit(self._folder)
        self._folder_edit.setReadOnly(True)
        self._folder_edit.setFixedHeight(34)
        btn_browse = QPushButton('···')
        btn_browse.setFixedSize(36, 34)
        btn_browse.setAutoDefault(False)
        btn_browse.clicked.connect(self._browse_folder)
        folder_row.addWidget(self._folder_edit, 1)
        folder_row.addWidget(btn_browse)
        root.addLayout(folder_row)

        self._status_lbl = QLabel('')
        self._status_lbl.setWordWrap(True)
        root.addWidget(self._status_lbl)

        overall_row = QHBoxLayout()
        overall_row.setSpacing(8)
        self._overall_bar = QProgressBar()
        self._overall_bar.setRange(0, 1)
        self._overall_bar.setValue(0)
        self._overall_bar.setTextVisible(False)
        self._overall_lbl = QLabel('')
        self._overall_lbl.setObjectName('hint')
        self._overall_lbl.setFixedWidth(90)
        self._overall_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        overall_row.addWidget(self._overall_bar, 1)
        overall_row.addWidget(self._overall_lbl)
        root.addLayout(overall_row)

        # músicas (resultado do download) e LOG lado a lado — mais fácil de
        # acompanhar os dois ao mesmo tempo numa janela mais larga
        results_col = QVBoxLayout()
        results_col.setSpacing(6)
        songs_lbl = QLabel('MÚSICAS')
        songs_lbl.setObjectName('hint')
        results_col.addWidget(songs_lbl)
        self._song_list = QListWidget()
        self._song_list.setSpacing(0)
        self._song_list.setMinimumHeight(90)
        results_col.addWidget(self._song_list, 1)

        log_col = QVBoxLayout()
        log_col.setSpacing(6)
        log_lbl = QLabel('LOG')
        log_lbl.setObjectName('hint')
        log_col.addWidget(log_lbl)
        self._log_edit = QPlainTextEdit()
        self._log_edit.setReadOnly(True)
        self._log_edit.setMaximumBlockCount(500)
        self._log_edit.setMinimumHeight(90)
        log_col.addWidget(self._log_edit, 1)

        results_log_row = QHBoxLayout()
        results_log_row.setSpacing(14)
        results_log_row.addLayout(results_col, 1)
        results_log_row.addLayout(log_col, 1)
        root.addLayout(results_log_row, 1)

        btn_row = QHBoxLayout()
        btn_row.addStretch()
        self._btn_cancel = QPushButton('Cancelar')
        self._btn_cancel.setObjectName('cancelBtn')
        self._btn_cancel.setAutoDefault(False)
        self._btn_cancel.clicked.connect(self._cancel_download)
        self._btn_cancel.setEnabled(False)
        self._btn_close = QPushButton('Fechar')
        self._btn_close.setAutoDefault(False)
        self._btn_close.clicked.connect(self.close)
        btn_row.addWidget(self._btn_cancel)
        btn_row.addWidget(self._btn_close)
        root.addLayout(btn_row)

        self.apply_colors(self._C)
        self._check_zotify_login()

        # O layout tem uma altura mínima real (soma de todos os campos de
        # altura fixa + espaçamentos). Declarar um mínimo menor do que isso
        # deixava a janela ser encolhida além do que o conteúdo suporta,
        # forçando os campos a se sobreporem uns aos outros.
        self.setMinimumSize(860, max(560, self.minimumSizeHint().height()))

    # ── aba Spotify ──────────────────────────────────────────────────────────
    def _build_spotify_tab(self) -> QWidget:
        tab = QWidget()
        lay = QVBoxLayout(tab)
        lay.setContentsMargins(0, 10, 0, 0)
        lay.setSpacing(10)

        # ── login no Spotify ──────────────────────────────────────────────
        login_row = QHBoxLayout()
        login_row.setSpacing(8)
        self._login_status_lbl = QLabel('Verificando login no Spotify...')
        self._login_status_lbl.setWordWrap(True)
        self._login_status_lbl.setObjectName('hint')
        self._btn_login = QPushButton('Entrar com Spotify')
        self._btn_login.setFixedHeight(30)
        self._btn_login.setAutoDefault(False)
        self._btn_login.clicked.connect(self._on_login_clicked)
        self._btn_api_keys = QPushButton('🔑 API')
        self._btn_api_keys.setFixedHeight(30)
        self._btn_api_keys.setAutoDefault(False)
        self._btn_api_keys.setToolTip(
            'Configurar Client ID/Secret próprios (developer.spotify.com) pra\n'
            'busca/metadados — evita o rate limit do client_id compartilhado.')
        self._btn_api_keys.clicked.connect(self._on_api_keys_clicked)
        login_row.addWidget(self._login_status_lbl, 1)
        login_row.addWidget(self._btn_api_keys)
        login_row.addWidget(self._btn_login)
        lay.addLayout(login_row)

        # ── busca no Spotify (manual — só busca ao clicar/Enter, não a cada
        # tecla, pra não gastar cota da API à toa) ─────────────────────────
        lbl_search = QLabel('BUSCAR')
        lbl_search.setObjectName('section')
        lay.addWidget(lbl_search)
        self._sp_search_edit = QLineEdit()
        self._sp_search_edit.setPlaceholderText('Nome da música ou artista (mín. 2 letras)...')
        self._sp_search_edit.setFixedHeight(34)
        self._sp_search_edit.returnPressed.connect(self._do_sp_search)
        self._sp_search_edit.installEventFilter(self)
        self._btn_sp_search = QPushButton('Buscar')
        self._btn_sp_search.setFixedHeight(34)
        self._btn_sp_search.setAutoDefault(False)
        self._btn_sp_search.clicked.connect(self._do_sp_search)
        sp_search_row = QHBoxLayout()
        sp_search_row.setSpacing(6)
        sp_search_row.addWidget(self._sp_search_edit, 1)
        sp_search_row.addWidget(self._btn_sp_search)
        lay.addLayout(sp_search_row)

        # resultados da busca e "colar link" lado a lado — a lista de
        # resultados fica sempre visível (mesmo vazia, com uma dica) em vez
        # de aparecer/sumir, pra não empurrar o resto do formulário
        sp_results_col = QVBoxLayout()
        sp_results_col.setSpacing(6)
        lbl_results = QLabel('RESULTADOS DA BUSCA')
        lbl_results.setObjectName('section')
        sp_results_col.addWidget(lbl_results)
        self._sp_results_list = QListWidget()
        self._sp_results_list.setFixedHeight(110)
        self._sp_results_list.itemActivated.connect(self._on_sp_result_activated)
        self._sp_results_list.itemDoubleClicked.connect(self._on_sp_result_activated)
        self._reset_sp_results_placeholder()
        sp_results_col.addWidget(self._sp_results_list)

        sp_paste_col = QVBoxLayout()
        sp_paste_col.setSpacing(6)
        lbl_paste = QLabel('OU COLE O LINK')
        lbl_paste.setObjectName('section')
        sp_paste_col.addWidget(lbl_paste)
        self._sp_url_edit = QPlainTextEdit()
        self._sp_url_edit.setPlaceholderText(
            'https://open.spotify.com/track/...\n'
            'https://open.spotify.com/album/...\n'
            'https://open.spotify.com/playlist/...'
        )
        self._sp_url_edit.setFixedHeight(110)
        sp_paste_col.addWidget(self._sp_url_edit)

        sp_results_paste_row = QHBoxLayout()
        sp_results_paste_row.setSpacing(14)
        sp_results_paste_row.addLayout(sp_results_col, 1)
        sp_results_paste_row.addLayout(sp_paste_col, 1)
        lay.addLayout(sp_results_paste_row)

        quality_col = QVBoxLayout()
        quality_col.setSpacing(6)
        lbl_quality = QLabel('QUALIDADE')
        lbl_quality.setObjectName('section')
        quality_col.addWidget(lbl_quality)
        self._quality_combo = QComboBox()
        self._quality_combo.setFixedHeight(32)
        self._quality_combo.addItem('Automática (recomendada)', 'auto')
        self._quality_combo.addItem('Alta — 320kbps (requer conta Premium)', 'very_high')
        self._quality_combo.addItem('Normal — 160kbps (Free ou Premium)', 'high')
        self._quality_combo.addItem('Baixa — 96kbps', 'normal')
        quality_col.addWidget(self._quality_combo)

        playlist_col = QVBoxLayout()
        playlist_col.setSpacing(6)
        lbl_playlist = QLabel('INSERIR AUTOMATICAMENTE NA PLAYLIST')
        lbl_playlist.setObjectName('section')
        playlist_col.addWidget(lbl_playlist)
        self._sp_playlist_combo = QComboBox()
        self._sp_playlist_combo.setFixedHeight(32)
        self._sp_playlist_combo.addItem('NENHUMA', None)
        playlist_col.addWidget(self._sp_playlist_combo)

        quality_playlist_row = QHBoxLayout()
        quality_playlist_row.setSpacing(14)
        quality_playlist_row.addLayout(quality_col, 1)
        quality_playlist_row.addLayout(playlist_col, 1)
        lay.addLayout(quality_playlist_row)

        lay.addSpacing(2)
        self._btn_sp_download = QPushButton('BAIXAR')
        self._btn_sp_download.setFixedHeight(38)
        self._btn_sp_download.setAutoDefault(False)
        self._btn_sp_download.clicked.connect(self._start_spotify_download)
        lay.addWidget(self._btn_sp_download)
        return tab

    # ── aba YouTube Music ────────────────────────────────────────────────────
    def _build_youtube_tab(self) -> QWidget:
        tab = QWidget()
        lay = QVBoxLayout(tab)
        lay.setContentsMargins(0, 10, 0, 0)
        lay.setSpacing(10)

        lbl_search = QLabel('BUSCAR')
        lbl_search.setObjectName('section')
        lay.addWidget(lbl_search)
        self._yt_search_edit = QLineEdit()
        self._yt_search_edit.setPlaceholderText('Nome da música ou artista (mín. 2 letras)...')
        self._yt_search_edit.setFixedHeight(34)
        self._yt_search_edit.returnPressed.connect(self._do_yt_search)
        self._yt_search_edit.installEventFilter(self)
        self._btn_yt_search = QPushButton('Buscar')
        self._btn_yt_search.setFixedHeight(34)
        self._btn_yt_search.setAutoDefault(False)
        self._btn_yt_search.clicked.connect(self._do_yt_search)
        yt_search_row = QHBoxLayout()
        yt_search_row.setSpacing(6)
        yt_search_row.addWidget(self._yt_search_edit, 1)
        yt_search_row.addWidget(self._btn_yt_search)
        lay.addLayout(yt_search_row)

        yt_results_col = QVBoxLayout()
        yt_results_col.setSpacing(6)
        lbl_results = QLabel('RESULTADOS DA BUSCA')
        lbl_results.setObjectName('section')
        yt_results_col.addWidget(lbl_results)
        self._yt_results_list = QListWidget()
        self._yt_results_list.setFixedHeight(110)
        self._yt_results_list.itemActivated.connect(self._on_yt_result_activated)
        self._yt_results_list.itemDoubleClicked.connect(self._on_yt_result_activated)
        self._reset_yt_results_placeholder()
        yt_results_col.addWidget(self._yt_results_list)

        yt_paste_col = QVBoxLayout()
        yt_paste_col.setSpacing(6)
        lbl_paste = QLabel('OU COLE O LINK')
        lbl_paste.setObjectName('section')
        yt_paste_col.addWidget(lbl_paste)
        self._yt_url_edit = QPlainTextEdit()
        self._yt_url_edit.setPlaceholderText(
            'https://music.youtube.com/watch?v=...\n'
            'https://www.youtube.com/watch?v=...\n'
            'ou o nome da música — uma por linha'
        )
        self._yt_url_edit.setFixedHeight(110)
        yt_paste_col.addWidget(self._yt_url_edit)

        yt_results_paste_row = QHBoxLayout()
        yt_results_paste_row.setSpacing(14)
        yt_results_paste_row.addLayout(yt_results_col, 1)
        yt_results_paste_row.addLayout(yt_paste_col, 1)
        lay.addLayout(yt_results_paste_row)

        lbl_playlist = QLabel('INSERIR AUTOMATICAMENTE NA PLAYLIST')
        lbl_playlist.setObjectName('section')
        lay.addWidget(lbl_playlist)
        self._yt_playlist_combo = QComboBox()
        self._yt_playlist_combo.setFixedHeight(32)
        self._yt_playlist_combo.addItem('NENHUMA', None)
        lay.addWidget(self._yt_playlist_combo)

        lay.addSpacing(2)
        self._btn_yt_download = QPushButton('BAIXAR')
        self._btn_yt_download.setFixedHeight(38)
        self._btn_yt_download.setAutoDefault(False)
        self._btn_yt_download.clicked.connect(self._start_youtube_download)
        lay.addWidget(self._btn_yt_download)
        return tab

    # ── tema ───────────────────────────────────────────────────────────────
    @staticmethod
    def _is_light(hex_color: str) -> bool:
        h = hex_color.lstrip('#')
        r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
        return (0.299 * r + 0.587 * g + 0.114 * b) > 150

    def apply_colors(self, colors: dict) -> None:
        """Aplica a paleta de cores do tema atual do app (chamado ao criar e ao reabrir)."""
        self._C = dict(colors)
        C = self._C
        light = self._is_light(C['bg'])
        # mesmos pares de cor usados no botão "RESET"/"Verificar Atualização" do
        # resto do app, pra esse diálogo não destoar visualmente
        cancel_bg, cancel_hover, cancel_border, cancel_fg = (
            ('#fdf0dc', '#fae6c2', '#cc9933', '#8a5a00') if light else
            ('#2a1e08', '#352510', '#664d00', '#ffaa22')
        )
        self.setStyleSheet(f"""
            QDialog{{background:{C['bg']};color:{C['text']};}}
            QLabel{{color:{C['text']};font-size:13px;}}
            QLabel#title{{font-size:14px;font-weight:bold;letter-spacing:1px;}}
            QLabel#hint{{color:{C['text_dim']};font-size:11px;}}
            QLabel#section{{color:{C['text_dim']};font-size:11px;font-weight:bold;letter-spacing:1px;}}
            QLineEdit, QPlainTextEdit{{
                background:{C['panel']};color:{C['text']};
                border:1px solid {C['border2']};border-radius:5px;padding:5px 8px;
            }}
            QLineEdit:read-only{{color:{C['text_dim']};}}
            QComboBox{{
                background:{C['panel']};color:{C['text']};
                border:1px solid {C['border2']};border-radius:5px;padding:4px 8px;
            }}
            QComboBox::drop-down{{border:none;}}
            QComboBox QAbstractItemView{{
                background:{C['panel2']};color:{C['text']};
                selection-background-color:{C['sel']};
            }}
            QListWidget{{
                background:{C['panel']};color:{C['text']};
                border:1px solid {C['border2']};border-radius:5px;
            }}
            QListWidget::item{{padding:1px 4px;}}
            QListWidget::item:selected{{background:{C['sel']};color:#ffffff;}}
            QScrollBar:vertical{{background:{C['panel']};width:12px;border-radius:4px;margin:2px;}}
            QScrollBar::handle:vertical{{background:{C['border2']};border-radius:4px;min-height:24px;}}
            QScrollBar::handle:vertical:hover{{background:{C['accent_lt']};}}
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical{{height:0;}}
            QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical{{background:none;}}
            QScrollBar:horizontal{{background:{C['panel']};height:12px;border-radius:4px;margin:2px;}}
            QScrollBar::handle:horizontal{{background:{C['border2']};border-radius:4px;min-width:24px;}}
            QScrollBar::handle:horizontal:hover{{background:{C['accent_lt']};}}
            QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal{{width:0;}}
            QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal{{background:none;}}
            QProgressBar{{
                background:{C['panel']};border:1px solid {C['border2']};
                border-radius:5px;height:16px;
            }}
            QProgressBar::chunk{{background:{C['accent']};border-radius:4px;}}
            QPushButton{{
                background:{C['panel2']};color:{C['text']};
                border:1px solid {C['border2']};border-radius:5px;
                font-size:12px;padding:5px 16px;
            }}
            QPushButton:hover{{background:{C['hover']};border-color:{C['accent_lt']};}}
            QPushButton:disabled{{color:{C['text_dim']};}}
            QPushButton#cancelBtn{{background:{cancel_bg};color:{cancel_fg};border-color:{cancel_border};}}
            QPushButton#cancelBtn:hover{{background:{cancel_hover};border-color:{cancel_fg};}}
            QPushButton#cancelBtn:disabled{{background:{C['panel2']};color:{C['text_dim']};border-color:{C['border2']};}}
            QMenu{{background:{C['panel2']};color:{C['text']};border:1px solid {C['border2']};}}
            QMenu::item{{padding:5px 18px;border-radius:3px;}}
            QMenu::item:selected{{background:{C['sel']};color:#ffffff;}}
            QMenu::item:disabled{{color:{C['text_dim']};}}
            QTabWidget::pane{{border:none;border-top:1px solid {C['border2']};top:-1px;}}
            QTabBar::tab{{
                background:{C['panel2']};color:{C['text_dim']};
                border:1px solid {C['border2']};border-bottom:none;
                border-top-left-radius:5px;border-top-right-radius:5px;
                padding:7px 16px;font-size:12px;font-weight:bold;letter-spacing:1px;
            }}
            QTabBar::tab:hover{{color:{C['text']};}}
            /* :first = aba Spotify (verde), :last = aba YouTube (vermelho) —
               só funciona porque são exatamente 2 abas, nessa ordem */
            QTabBar::tab:first{{color:#1DB954;}}
            QTabBar::tab:first:selected{{background:#1DB954;color:#ffffff;}}
            QTabBar::tab:last{{color:#e6231a;}}
            QTabBar::tab:last:selected{{background:#e6231a;color:#ffffff;}}
        """)
        self._btn_sp_download.setStyleSheet(f"""
            QPushButton{{background:{C['accent']};color:#ffffff;
                border:none;border-radius:5px;font-size:13px;font-weight:bold;}}
            QPushButton:hover{{background:{C['accent_lt']};}}
            QPushButton:disabled{{background:{C['panel2']};color:{C['text_dim']};}}
        """)
        self._btn_yt_download.setStyleSheet(self._btn_sp_download.styleSheet())
        self._refresh_login_status()

        # Reaplicar QSS num diálogo já visível (ao reabrir depois de trocar de
        # tema) não força sozinho um recálculo de layout em todos os filhos —
        # sem isso, alguns campos ficam com o tamanho antigo e acabam
        # sobrepondo o campo vizinho. Força o re-polish e o relayout completo.
        for child in self.findChildren(QWidget):
            child.style().unpolish(child)
            child.style().polish(child)
        self.style().unpolish(self)
        self.style().polish(self)
        if self.layout():
            self.layout().invalidate()
            self.layout().activate()
        self.updateGeometry()
        self.update()

    # ── client_id/secret próprios (busca/metadados) ──────────────────────
    def _on_api_keys_clicked(self) -> None:
        dlg = _SpotifyApiKeysDialog(self._C, parent=self)
        dlg.exec()

    # ── login no Spotify ──────────────────────────────────────────────────
    def _check_zotify_login(self) -> None:
        self._silent_login_worker = _ZotifySilentLoginWorker(self)
        self._silent_login_worker.sig_done.connect(self._on_silent_login_done)
        self._silent_login_worker.start()

    def _on_silent_login_done(self, ok: bool, name: str) -> None:
        self._logged_in = ok
        self._refresh_login_status(name)

    def _refresh_login_status(self, name: str = '') -> None:
        if self._logged_in:
            who = f' como {name}' if name else ''
            self._login_status_lbl.setText(f'✔ Conectado ao Spotify{who}.')
            self._login_status_lbl.setStyleSheet(
                f"color:{self._C['accent_lt']};font-size:11px;font-weight:bold;")
            self._btn_login.setText('Trocar de conta')
        else:
            self._login_status_lbl.setText(
                'Não conectado ao Spotify — clique em "Entrar com Spotify" '
                'para baixar músicas do Spotify.')
            self._login_status_lbl.setStyleSheet(f"color:{self._C['text_dim']};font-size:11px;")
            self._btn_login.setText('Entrar com Spotify')

    def _on_login_clicked(self) -> None:
        if self._logged_in:
            _zotify_logout()
            self._logged_in = False
        self._btn_login.setEnabled(False)
        self._login_status_lbl.setText('Abrindo o navegador para login no Spotify...')
        self._login_status_lbl.setStyleSheet(f"color:{self._C['text_dim']};font-size:11px;")
        self._login_worker = _ZotifyLoginWorker(self)
        self._login_worker.sig_auth_url.connect(self._on_login_auth_url)
        self._login_worker.sig_done.connect(self._on_login_done)
        self._login_worker.sig_traceback.connect(self._log)
        self._login_worker.start()

    def _on_login_auth_url(self, url: str) -> None:
        self._login_status_lbl.setText(
            'Autorize o DJ Mix Player no navegador que abriu. Se não abriu '
            f'sozinho, copie o link: {url}')
        try:
            QDesktopServices.openUrl(QUrl(url))
        except Exception:
            pass

    def _on_login_done(self, ok: bool, err: str, name: str) -> None:
        self._btn_login.setEnabled(True)
        self._logged_in = ok
        if ok:
            self._refresh_login_status(name)
        else:
            self._login_status_lbl.setText(
                f'Falha no login: {err} (veja o LOG abaixo para detalhes)' if err
                else 'Login cancelado ou não concluído.')
            self._login_status_lbl.setStyleSheet('color:#cc6633;font-size:11px;')

    # ── busca no Spotify ───────────────────────────────────────────────────
    def eventFilter(self, obj, event):
        if event.type() == event.Type.KeyPress and event.key() == Qt.Key.Key_Down:
            if obj is self._sp_search_edit and self._sp_results_list.count():
                self._sp_results_list.setFocus()
                self._sp_results_list.setCurrentRow(0)
                return True
            if obj is self._yt_search_edit and self._yt_results_list.count():
                self._yt_results_list.setFocus()
                self._yt_results_list.setCurrentRow(0)
                return True
        return super().eventFilter(obj, event)

    @staticmethod
    def _set_placeholder(list_widget: QListWidget, text: str) -> None:
        """Preenche a lista com um único item informativo, sem seleção nem
        clique — usado pro estado vazio/aguardando, já que a lista de
        resultados agora fica sempre visível (nunca escondida) pra não
        empurrar o resto do formulário de um jeito que parecia sobrepor."""
        list_widget.clear()
        item = QListWidgetItem(text)
        item.setFlags(Qt.ItemFlag.NoItemFlags)
        list_widget.addItem(item)

    def _reset_sp_results_placeholder(self) -> None:
        self._set_placeholder(self._sp_results_list, 'Os resultados da busca aparecem aqui.')

    def _reset_yt_results_placeholder(self) -> None:
        self._set_placeholder(self._yt_results_list, 'Os resultados da busca aparecem aqui.')

    def _do_sp_search(self) -> None:
        term = self._sp_search_edit.text().strip()
        if len(term) < 2:
            self._set_placeholder(self._sp_results_list, 'Digite ao menos 2 letras.')
            return
        if not self._logged_in:
            self._set_placeholder(self._sp_results_list,
                                   'Faça login no Spotify (botão acima) para buscar.')
            return
        self._set_placeholder(self._sp_results_list, 'Buscando...')
        self._sp_search_req_id += 1
        worker = _SpotifySearchWorker(term, self._sp_search_req_id, self)
        worker.sig_result.connect(self._on_sp_search_result)
        worker.sig_error.connect(self._on_sp_search_error)
        # digitar rápido dispara várias buscas em sequência — a antiga pode
        # ainda estar em voo (rede) quando a próxima começa; sem manter uma
        # referência Python viva pra cada uma até terminar, o GC destrói o
        # QThread com a thread OS ainda rodando ("QThread: Destroyed while
        # thread is still running")
        self._sp_search_workers_alive.add(worker)
        worker.finished.connect(lambda w=worker: self._sp_search_workers_alive.discard(w))
        self._sp_search_worker = worker
        worker.start()

    def _on_sp_search_result(self, req_id: int, results: list) -> None:
        if req_id != self._sp_search_req_id:
            return   # resposta de uma busca já superada por uma mais recente
        if not results:
            self._set_placeholder(self._sp_results_list, 'Nenhum resultado.')
            return
        self._sp_results_list.clear()
        for r in results:
            item = QListWidgetItem(f"{r['name']} — {r['artists']}")
            item.setData(Qt.ItemDataRole.UserRole, r['id'])
            self._sp_results_list.addItem(item)

    def _on_sp_search_error(self, req_id: int, msg: str) -> None:
        if req_id != self._sp_search_req_id:
            return
        self._set_placeholder(self._sp_results_list, f'Erro na busca: {msg}')

    def _on_sp_result_activated(self, item: QListWidgetItem | None) -> None:
        # itemActivated/itemDoubleClicked passam item=None quando o duplo
        # clique cai numa área vazia da lista (abaixo do último resultado)
        if item is None:
            return
        track_id = item.data(Qt.ItemDataRole.UserRole)
        if not track_id:
            return
        self._append_url(self._sp_url_edit, f'https://open.spotify.com/track/{track_id}')
        self._sp_search_edit.clear()
        self._reset_sp_results_placeholder()
        self._sp_search_edit.setFocus()

    # ── busca no YouTube Music (mesmo padrão da busca do Spotify) ──────────
    def _do_yt_search(self) -> None:
        term = self._yt_search_edit.text().strip()
        if len(term) < 2:
            self._set_placeholder(self._yt_results_list, 'Digite ao menos 2 letras.')
            return
        self._set_placeholder(self._yt_results_list, 'Buscando...')
        self._yt_search_req_id += 1
        worker = _YtSearchWorker(term, self._yt_search_req_id, self)
        worker.sig_result.connect(self._on_yt_search_result)
        worker.sig_error.connect(self._on_yt_search_error)
        self._yt_search_workers_alive.add(worker)
        worker.finished.connect(lambda w=worker: self._yt_search_workers_alive.discard(w))
        self._yt_search_worker = worker
        worker.start()

    def _on_yt_search_result(self, req_id: int, results: list) -> None:
        if req_id != self._yt_search_req_id:
            return
        if not results:
            self._set_placeholder(self._yt_results_list, 'Nenhum resultado.')
            return
        self._yt_results_list.clear()
        for r in results:
            label = f"{r['title']} — {r['channel']}" if r['channel'] else r['title']
            item = QListWidgetItem(label)
            item.setData(Qt.ItemDataRole.UserRole, r['url'])
            self._yt_results_list.addItem(item)

    def _on_yt_search_error(self, req_id: int, msg: str) -> None:
        if req_id != self._yt_search_req_id:
            return
        self._set_placeholder(self._yt_results_list, f'Erro na busca: {msg}')

    def _on_yt_result_activated(self, item: QListWidgetItem | None) -> None:
        if item is None:
            return
        url = item.data(Qt.ItemDataRole.UserRole)
        if not url:
            return
        self._append_url(self._yt_url_edit, url)
        self._yt_search_edit.clear()
        self._reset_yt_results_placeholder()
        self._yt_search_edit.setFocus()

    @staticmethod
    def _append_url(url_edit: QPlainTextEdit, url: str) -> None:
        current = url_edit.toPlainText()
        sep = '\n' if current.strip() else ''
        url_edit.setPlainText(current + sep + url)

    # ── pasta ──────────────────────────────────────────────────────────────
    def set_default_folder(self, music_folder: str) -> None:
        """Atualiza a pasta padrão (chamado ao reabrir, caso a config tenha mudado)."""
        if not (self._worker and self._worker.isRunning()):
            self._folder = default_download_folder(music_folder)
            self._folder_edit.setText(self._folder)

    def set_playlists(self, names: list[str]) -> None:
        """Popula os combos "inserir automaticamente na playlist" das duas
        abas — chamado pelo MainWindow ao abrir o diálogo (nomes podem ter
        mudado desde a última vez)."""
        for combo in (self._sp_playlist_combo, self._yt_playlist_combo):
            current = combo.currentText()
            combo.blockSignals(True)
            combo.clear()
            combo.addItem('NENHUMA', None)
            for i, name in enumerate(names):
                combo.addItem(name, i)
            idx = combo.findText(current)
            combo.setCurrentIndex(idx if idx >= 0 else 0)
            combo.blockSignals(False)

    def _browse_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, 'Pasta de destino', self._folder)
        if folder:
            self._folder = folder
            self._folder_edit.setText(folder)

    # ── log ────────────────────────────────────────────────────────────────
    def _log(self, msg: str) -> None:
        from datetime import datetime
        self._log_edit.appendPlainText(f'[{datetime.now():%H:%M:%S}] {msg}')

    # ── download ───────────────────────────────────────────────────────────
    def _reset_progress_ui(self) -> None:
        self._song_list.clear()
        self._log_edit.clear()
        self._song_last_msg = {}
        self._ok_total = 0
        self._failed_total = []
        self._status_lbl.setText('')
        self._overall_bar.setRange(0, 1)
        self._overall_bar.setValue(0)
        self._overall_lbl.setText('')
        self._btn_sp_download.setEnabled(False)
        self._btn_yt_download.setEnabled(False)
        self._btn_cancel.setEnabled(True)
        self._tabs.setEnabled(False)

    def _start_spotify_download(self) -> None:
        raw = self._sp_url_edit.toPlainText().strip()
        if not raw:
            QMessageBox.warning(self, 'Baixar Música', 'Cole ao menos um link do Spotify ou use a busca.')
            return
        if not self._logged_in:
            QMessageBox.warning(
                self, 'Baixar Música',
                'Faça login no Spotify (botão "Entrar com Spotify" acima) antes de baixar.')
            return
        queries = [line.strip() for line in raw.splitlines() if line.strip()]
        self._reset_progress_ui()
        self._active_url_edit = self._sp_url_edit
        self._active_playlist_idx = self._sp_playlist_combo.currentData()
        self._log(f'Iniciando Spotify: {len(queries)} link(s).')
        quality = self._quality_combo.currentData() or 'auto'
        self._launch_worker(_ZotifyDownloadWorker(queries, self._folder, quality=quality, parent=self))

    def _start_youtube_download(self) -> None:
        raw = self._yt_url_edit.toPlainText().strip()
        if not raw:
            QMessageBox.warning(self, 'Baixar Música', 'Cole ao menos um link do YouTube ou use a busca.')
            return
        queries = [line.strip() for line in raw.splitlines() if line.strip()]
        self._reset_progress_ui()
        self._active_url_edit = self._yt_url_edit
        self._active_playlist_idx = self._yt_playlist_combo.currentData()
        self._log(f'Iniciando YouTube Music: {len(queries)} link(s)/busca(s).')
        self._launch_worker(_YtDlpWorker(queries, self._folder, parent=self))

    def _launch_worker(self, worker: '_ZotifyDownloadWorker | _YtDlpWorker') -> None:
        self._worker = worker
        worker.sig_status.connect(self._status_lbl.setText)
        worker.sig_status.connect(self._log)
        worker.sig_search_done.connect(self._on_search_done)
        worker.sig_song_progress.connect(self._on_song_progress)
        worker.sig_song_downloaded.connect(self._on_song_downloaded)
        worker.sig_overall.connect(self._on_overall_progress)
        worker.sig_error.connect(self._on_error)
        worker.sig_finished.connect(self._on_finished)
        worker.start()

    def _on_song_downloaded(self, idx: int, filepath: str) -> None:
        """Chamado quando UMA música termina de baixar com sucesso (não em
        skip) — se o usuário escolheu uma playlist, insere já no final dela."""
        if self._active_playlist_idx is not None:
            self.sig_add_to_playlist.emit(filepath, self._active_playlist_idx)
            name = self._song_names[idx] if 0 <= idx < len(self._song_names) else filepath
            self._log(f'  → adicionada à playlist: {name}')

    def _cancel_download(self) -> None:
        if self._worker:
            self._worker.cancel()
        self._btn_cancel.setEnabled(False)
        self._status_lbl.setText('Cancelando... (a música atual termina antes de parar)')
        self._log('Cancelando...')

    def _on_search_done(self, names: list[str]) -> None:
        self._song_names = list(names)
        self._status_lbl.setText(f'{len(names)} música(s) encontrada(s). Baixando...')
        self._log(f'{len(names)} música(s) encontrada(s):')
        self._overall_bar.setRange(0, len(names))
        self._overall_lbl.setText(f'0 de {len(names)}')
        for name in names:
            item = QListWidgetItem(f'⏳ {name}')
            item.setSizeHint(QSize(0, 20))
            self._song_list.addItem(item)
            self._log(f'  · {name}')

    def _on_song_progress(self, idx: int, percent: int, message: str) -> None:
        name = self._song_names[idx] if 0 <= idx < len(self._song_names) else '?'
        if self._song_last_msg.get(idx) != message:
            self._song_last_msg[idx] = message
            self._log(f'{name}: {message} ({percent}%)')
        if 0 <= idx < self._song_list.count() and 0 <= idx < len(self._song_names):
            item = self._song_list.item(idx)
            icon = '✖' if message == 'Error' else ('✔' if percent >= 100 else '⏳')
            base_name = self._song_names[idx]
            item.setText(f'{icon} {base_name}  [{percent}%] {message}')

    def _on_overall_progress(self, done: int, total: int) -> None:
        self._overall_bar.setValue(done)
        self._overall_lbl.setText(f'{done} de {total}')

    def _reenable_controls(self) -> None:
        self._btn_sp_download.setEnabled(True)
        self._btn_yt_download.setEnabled(True)
        self._btn_cancel.setEnabled(False)
        self._tabs.setEnabled(True)

    def _on_error(self, message: str) -> None:
        self._reenable_controls()
        self._status_lbl.setText('Erro — veja o LOG para detalhes.')
        self._log(f'ERRO: {message}')
        QMessageBox.warning(self, 'Baixar Música', message.splitlines()[0][:200])

    def _on_finished(self, ok_count: int, failed: list[str]) -> None:
        self._ok_total += ok_count
        self._failed_total += failed
        self._reenable_controls()
        ok = self._ok_total
        fail = self._failed_total
        if fail:
            self._status_lbl.setText(
                f'Concluído: {ok} baixada(s), {len(fail)} falhou(aram) — veja o LOG.'
            )
            self._log(f'Concluído: {ok} baixada(s), {len(fail)} falhou(aram):')
            for name in fail:
                self._log(f'  ✖ {name}')
        else:
            self._status_lbl.setText(f'Concluído: {ok} música(s) baixada(s) com sucesso.')
            self._log(f'Concluído: {ok} música(s) baixada(s) com sucesso.')
            if self._active_url_edit:
                self._active_url_edit.clear()
            self._song_list.clear()
        self._active_url_edit = None

    def closeEvent(self, event) -> None:
        if self._worker and self._worker.isRunning():
            self._worker.cancel()
        self._song_list.clear()
        self._log_edit.clear()
        self._status_lbl.setText('')
        self._overall_lbl.setText('')
        self._overall_bar.setValue(0)
        super().closeEvent(event)
