"""
Baixar músicas/playlists do Spotify (via spotdl: busca metadados no Spotify,
localiza o áudio no YouTube e baixa com os metadados/capa embutidos).

Os imports pesados do pacote spotdl só acontecem dentro das threads/handlers
abaixo (nunca no topo do módulo), para não atrasar a inicialização do app.
"""
import json
import sys
import threading
import time
import urllib.request
from pathlib import Path

from PyQt6.QtCore import Qt, QThread, pyqtSignal
from PyQt6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel, QLineEdit, QPushButton,
    QPlainTextEdit, QProgressBar, QFileDialog, QListWidget, QListWidgetItem,
    QMessageBox, QWidget,
)


def _parse_ver(v: str) -> tuple:
    """'2026.07.04' e '2026.7.4' precisam comparar iguais (PyPI normaliza zeros à
    esquerda) — por isso comparamos tuplas de inteiros, nunca a string crua."""
    try:
        return tuple(int(p) for p in v.split('.') if p.isdigit())
    except Exception:
        return ()


def _is_outdated(installed: str, latest: str) -> bool:
    if not installed or not latest:
        return False
    return _parse_ver(latest) > _parse_ver(installed)


def _installed_versions() -> tuple[str, str]:
    """Retorna (versão spotdl, versão yt-dlp) instaladas, ou '' se ausentes."""
    spotdl_ver = ytdlp_ver = ''
    try:
        import spotdl
        spotdl_ver = getattr(spotdl, '__version__', '')
    except Exception:
        pass
    try:
        import yt_dlp
        ytdlp_ver = getattr(yt_dlp.version, '__version__', '')
    except Exception:
        pass
    return spotdl_ver, ytdlp_ver


class _VersionCheckWorker(QThread):
    """Consulta o PyPI para saber se há versões mais novas de spotdl/yt-dlp."""
    sig_result = pyqtSignal(str, str, str, str)  # spotdl_ver, spotdl_latest, ytdlp_ver, ytdlp_latest

    def run(self) -> None:
        spotdl_ver, ytdlp_ver = _installed_versions()
        spotdl_latest = self._latest_on_pypi('spotdl')
        ytdlp_latest = self._latest_on_pypi('yt-dlp')
        self.sig_result.emit(spotdl_ver, spotdl_latest, ytdlp_ver, ytdlp_latest)

    @staticmethod
    def _latest_on_pypi(package: str) -> str:
        try:
            req = urllib.request.Request(
                f'https://pypi.org/pypi/{package}/json',
                headers={'User-Agent': 'DjMixPlayer-update-check'},
            )
            with urllib.request.urlopen(req, timeout=6) as resp:
                data = json.loads(resp.read().decode())
            return data.get('info', {}).get('version', '')
        except Exception:
            return ''


class _UpdateWorker(QThread):
    """Roda `pip install --upgrade spotdl` (que também atualiza o yt-dlp junto)."""
    sig_done = pyqtSignal(bool, str)  # ok, mensagem/log

    def run(self) -> None:
        import subprocess
        try:
            proc = subprocess.run(
                [sys.executable, '-m', 'pip', 'install', '--upgrade', 'spotdl'],
                capture_output=True, text=True, timeout=300,
            )
            ok = proc.returncode == 0
            log = (proc.stdout or '') + (proc.stderr or '')
            self.sig_done.emit(ok, log.strip()[-4000:])
        except Exception as exc:
            self.sig_done.emit(False, str(exc))


_spotify_client_lock = threading.Lock()


def _ensure_spotify_client(client_id: str, client_secret: str) -> None:
    """SpotifyClient é um singleton de processo — chamar .init() de novo levanta
    SpotifyError. Cada sessão de download cria um novo Downloader, mas o cliente
    Spotify em si só pode (e só precisa) ser inicializado uma vez por execução."""
    from spotdl.utils.spotify import SpotifyClient, SpotifyError
    with _spotify_client_lock:
        if SpotifyClient._instance is not None:
            return
        try:
            SpotifyClient.init(
                client_id=client_id,
                client_secret=client_secret,
                user_auth=False,
                cache_path=None,
                no_cache=False,
                headless=False,
                use_official_api=False,
            )
        except SpotifyError:
            pass  # já inicializado por outra sessão desta mesma execução


class _DownloadWorker(QThread):
    """Busca as músicas no Spotify e baixa cada uma (áudio + metadados) via spotdl."""
    MAX_ATTEMPTS = 3     # tentativa original + 2 retentativas antes de marcar como falha
    RETRY_DELAY_S = 3    # espera entre tentativas (falha pode ser instabilidade passageira)

    sig_status = pyqtSignal(str)                 # mensagem geral de status
    sig_search_done = pyqtSignal(list)            # nomes das músicas encontradas
    sig_song_progress = pyqtSignal(int, int, str)  # índice, percentual (0-100), mensagem
    sig_overall = pyqtSignal(int, int)            # concluídas, total
    sig_error = pyqtSignal(str)
    sig_finished = pyqtSignal(int, list)          # nº de sucessos, lista de falhas

    def __init__(self, queries: list[str], output_dir: str, audio_format: str = 'mp3', parent=None):
        super().__init__(parent)
        self._queries = queries
        self._output_dir = output_dir
        self._format = audio_format
        self._cancelled = False
        self._song_index: dict[str, int] = {}

    def cancel(self) -> None:
        self._cancelled = True

    def run(self) -> None:
        try:
            from spotdl.download.downloader import Downloader
            from spotdl.utils.config import DEFAULT_CONFIG
            from spotdl.utils.search import parse_query
        except ImportError:
            self.sig_error.emit(
                "O pacote 'spotdl' não está instalado.\n"
                "Clique em “Atualizar componentes” para instalá-lo."
            )
            return

        self.sig_status.emit('Conectando ao Spotify...')
        try:
            _ensure_spotify_client(DEFAULT_CONFIG['client_id'], DEFAULT_CONFIG['client_secret'])
        except Exception as exc:
            self.sig_error.emit(f'Falha ao conectar ao Spotify:\n{exc}')
            return

        try:
            Path(self._output_dir).mkdir(parents=True, exist_ok=True)
            output_tmpl = str(Path(self._output_dir) / '{artists} - {title}.{output-ext}')
            downloader = Downloader(settings={
                'output': output_tmpl,
                'format': self._format,
                'overwrite': 'skip',
                'simple_tui': True,
            })
        except Exception as exc:
            self.sig_error.emit(f'Falha ao iniciar o spotdl:\n{exc}')
            return

        self.sig_status.emit('Buscando informações no Spotify...')
        try:
            songs = parse_query(
                query=self._queries,
                threads=downloader.settings['threads'],
                use_ytm_data=downloader.settings['ytm_data'],
                playlist_numbering=downloader.settings['playlist_numbering'],
                album_type=downloader.settings['album_type'],
                playlist_retain_track_cover=downloader.settings['playlist_retain_track_cover'],
            )
        except Exception as exc:
            self.sig_error.emit(f'Falha ao buscar no Spotify:\n{exc}')
            return

        if self._cancelled:
            return

        if not songs:
            self.sig_error.emit('Nenhuma música encontrada para essa URL/busca.')
            return

        self._song_index = {song.song_id: i for i, song in enumerate(songs)}
        self.sig_search_done.emit([song.display_name for song in songs])

        def _on_update(tracker, message):
            idx = self._song_index.get(tracker.song.song_id, -1)
            self.sig_song_progress.emit(idx, tracker.progress, message)

        downloader.progress_handler.update_callback = _on_update

        total = len(songs)
        ok = 0
        failed: list[str] = []
        for i, song in enumerate(songs):
            if self._cancelled:
                break
            path = None
            last_exc: Exception | None = None
            for attempt in range(1, self.MAX_ATTEMPTS + 1):
                if self._cancelled:
                    break
                if attempt > 1:
                    self.sig_song_progress.emit(
                        i, 0, f'Tentativa {attempt}/{self.MAX_ATTEMPTS}')
                    time.sleep(self.RETRY_DELAY_S)
                try:
                    _, path = downloader.download_song(song)
                except Exception as exc:
                    last_exc = exc
                    path = None
                if path:
                    break
            if self._cancelled:
                break
            if path:
                ok += 1
            else:
                failed.append(f'{song.display_name} ({last_exc})' if last_exc else song.display_name)
            self.sig_overall.emit(i + 1, total)

        self.sig_finished.emit(ok, failed)


_FALLBACK_COLORS = {
    'bg': '#111111', 'panel': '#1a1a1a', 'panel2': '#202020',
    'border': '#2a2a2a', 'border2': '#383838', 'accent': '#1464b4',
    'accent_lt': '#1878d4', 'text': '#ffffff', 'text_dim': '#888888',
    'hover': '#1a2a3a', 'sel': '#1464b4',
}


def default_download_folder(music_folder: str) -> str:
    """Pasta padrão de download: subpasta 'Downloads' dentro da pasta de músicas
    configurada (criada se não existir). Sem pasta de músicas configurada, usa a home."""
    base = Path(music_folder) if music_folder and Path(music_folder).is_dir() else Path.home()
    target = base / 'Downloads'
    try:
        target.mkdir(parents=True, exist_ok=True)
    except OSError:
        return str(base)
    return str(target)


class SpotifyDownloadDialog(QDialog):
    """Diálogo para baixar músicas/playlists do Spotify (áudio + metadados via spotdl)."""

    def __init__(self, default_folder: str = '', colors: dict | None = None, parent=None):
        super().__init__(parent)
        self.setWindowTitle('Baixar do Spotify')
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
        self._worker: _DownloadWorker | None = None
        self._song_names: list[str] = []
        self._song_last_msg: dict[int, str] = {}
        self._version_worker: _VersionCheckWorker | None = None
        self._update_worker: _UpdateWorker | None = None
        self._folder = default_download_folder(default_folder)
        self._C = dict(colors) if colors else dict(_FALLBACK_COLORS)

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 18)
        root.setSpacing(10)

        title = QLabel('BAIXAR DO SPOTIFY')
        title.setObjectName('title')
        root.addWidget(title)

        hint = QLabel(
            'Cole uma ou mais URLs do Spotify (música, playlist ou álbum), uma por linha.'
        )
        hint.setWordWrap(True)
        hint.setObjectName('hint')
        root.addWidget(hint)

        self._url_edit = QPlainTextEdit()
        self._url_edit.setPlaceholderText('https://open.spotify.com/playlist/...\nhttps://open.spotify.com/track/...')
        self._url_edit.setFixedHeight(80)
        root.addWidget(self._url_edit)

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
        btn_browse.clicked.connect(self._browse_folder)
        folder_row.addWidget(self._folder_edit, 1)
        folder_row.addWidget(btn_browse)
        root.addLayout(folder_row)

        # ── versões instaladas / atualização ─────────────────────────────
        ver_row = QHBoxLayout()
        self._ver_lbl = QLabel('Verificando versões instaladas...')
        self._ver_lbl.setObjectName('hint')
        self._btn_update = QPushButton('Atualizar componentes')
        self._btn_update.setObjectName('updateBtn')
        self._btn_update.setFixedHeight(30)
        self._btn_update.setToolTip(
            'Atualiza o spotdl e o yt-dlp (necessário reiniciar o app após atualizar,\n'
            'já que o YouTube muda com frequência e quebra versões antigas).'
        )
        self._btn_update.clicked.connect(self._do_update)
        ver_row.addWidget(self._ver_lbl, 1)
        ver_row.addWidget(self._btn_update)
        root.addLayout(ver_row)

        root.addSpacing(2)

        self._btn_download = QPushButton('BAIXAR')
        self._btn_download.setFixedHeight(38)
        self._btn_download.clicked.connect(self._start_download)
        root.addWidget(self._btn_download)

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

        self._song_list = QListWidget()
        self._song_list.setFixedHeight(90)
        root.addWidget(self._song_list)

        log_lbl = QLabel('LOG')
        log_lbl.setObjectName('hint')
        root.addWidget(log_lbl)
        self._log_edit = QPlainTextEdit()
        self._log_edit.setReadOnly(True)
        self._log_edit.setMaximumBlockCount(500)
        self._log_edit.setMinimumHeight(70)
        root.addWidget(self._log_edit, 1)

        btn_row = QHBoxLayout()
        btn_row.addStretch()
        self._btn_cancel = QPushButton('Cancelar')
        self._btn_cancel.setObjectName('cancelBtn')
        self._btn_cancel.clicked.connect(self._cancel_download)
        self._btn_cancel.setEnabled(False)
        self._btn_close = QPushButton('Fechar')
        self._btn_close.clicked.connect(self.close)
        btn_row.addWidget(self._btn_cancel)
        btn_row.addWidget(self._btn_close)
        root.addLayout(btn_row)

        self.apply_colors(self._C)
        self._check_versions()

        # O layout tem uma altura mínima real (soma de todos os campos de
        # altura fixa + espaçamentos). Declarar um mínimo menor do que isso
        # deixava a janela ser encolhida além do que o conteúdo suporta,
        # forçando os campos a se sobreporem uns aos outros.
        self.setMinimumSize(520, max(560, self.minimumSizeHint().height()))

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
        upd_bg, upd_hover, upd_border, upd_fg = (
            ('#efe3fb', '#e6d2f8', '#4d1a66', '#7a3fc4') if light else
            ('#1e0d2a', '#281035', '#4d1a66', '#aa66ff')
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
            QListWidget{{
                background:{C['panel']};color:{C['text']};
                border:1px solid {C['border2']};border-radius:5px;
            }}
            QListWidget::item{{padding:3px 4px;}}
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
            QPushButton#updateBtn{{background:{upd_bg};color:{upd_fg};border-color:{upd_border};font-weight:bold;}}
            QPushButton#updateBtn:hover{{background:{upd_hover};border-color:{upd_fg};}}
            QPushButton#updateBtn:disabled{{background:{C['panel2']};color:{C['text_dim']};border-color:{C['border2']};}}
            QMenu{{background:{C['panel2']};color:{C['text']};border:1px solid {C['border2']};}}
            QMenu::item{{padding:5px 18px;border-radius:3px;}}
            QMenu::item:selected{{background:{C['sel']};color:#ffffff;}}
            QMenu::item:disabled{{color:{C['text_dim']};}}
        """)
        self._btn_download.setStyleSheet(f"""
            QPushButton{{background:{C['accent']};color:#ffffff;
                border:none;border-radius:5px;font-size:13px;font-weight:bold;}}
            QPushButton:hover{{background:{C['accent_lt']};}}
            QPushButton:disabled{{background:{C['panel2']};color:{C['text_dim']};}}
        """)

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

    # ── versões ────────────────────────────────────────────────────────────
    def _check_versions(self) -> None:
        self._version_worker = _VersionCheckWorker(self)
        self._version_worker.sig_result.connect(self._on_versions_checked)
        self._version_worker.start()

    def _on_versions_checked(self, spotdl_ver, spotdl_latest, ytdlp_ver, ytdlp_latest):
        if not spotdl_ver:
            self._ver_lbl.setText('spotdl não instalado — clique em "Atualizar componentes".')
            self._ver_lbl.setStyleSheet('color:#cc6633;font-size:11px;font-weight:bold;')
            return

        versions_txt = f'spotdl {spotdl_ver} · yt-dlp {ytdlp_ver or "?"}'
        spotdl_outdated = _is_outdated(spotdl_ver, spotdl_latest)
        ytdlp_outdated = _is_outdated(ytdlp_ver, ytdlp_latest)
        # só sabemos dizer "atualizado" se de fato conseguimos consultar o PyPI de
        # cada um — sem isso, não dá pra afirmar nem que está em dia nem que não está
        checked_spotdl = bool(spotdl_latest)
        checked_ytdlp = bool(ytdlp_latest) or not ytdlp_ver

        if spotdl_outdated or ytdlp_outdated:
            bits = []
            if spotdl_outdated:
                bits.append(f'spotdl {spotdl_ver} → {spotdl_latest}')
            if ytdlp_outdated:
                bits.append(f'yt-dlp {ytdlp_ver} → {ytdlp_latest}')
            self._ver_lbl.setText('Atualização disponível: ' + ', '.join(bits))
            self._ver_lbl.setStyleSheet('color:#cc9933;font-size:11px;font-weight:bold;')
        elif checked_spotdl and checked_ytdlp:
            self._ver_lbl.setText(f'✔ Tudo atualizado  ({versions_txt})')
            self._ver_lbl.setStyleSheet(f"color:{self._C['text_dim']};font-size:11px;")
        else:
            self._ver_lbl.setText(f'Não foi possível verificar atualizações  ({versions_txt})')
            self._ver_lbl.setStyleSheet(f"color:{self._C['text_dim']};font-size:11px;")

    def _do_update(self) -> None:
        self._btn_update.setEnabled(False)
        self._ver_lbl.setText('Atualizando spotdl e yt-dlp...')
        self._update_worker = _UpdateWorker(self)
        self._update_worker.sig_done.connect(self._on_update_done)
        self._update_worker.start()

    def _on_update_done(self, ok: bool, log: str) -> None:
        self._btn_update.setEnabled(True)
        if ok:
            # Não faz sentido re-consultar as versões agora: o processo já tem
            # spotdl/yt-dlp importados em memória, então voltaríamos a ler a
            # versão antiga (o pip atualizou os arquivos em disco, não o módulo
            # já carregado). Só reflete de verdade após reiniciar o app.
            self._ver_lbl.setText('Atualizado — reinicie o programa para usar a nova versão.')
            self._ver_lbl.setStyleSheet(f"color:{self._C['accent_lt']};font-size:11px;font-weight:bold;")
            QMessageBox.information(
                self, 'Atualizar componentes',
                'spotdl e yt-dlp atualizados com sucesso.\n'
                'Reinicie o programa para usar a nova versão.'
            )
        else:
            QMessageBox.warning(
                self, 'Atualizar componentes',
                f'Não foi possível atualizar automaticamente:\n\n{log}'
            )
            self._check_versions()

    # ── pasta ──────────────────────────────────────────────────────────────
    def set_default_folder(self, music_folder: str) -> None:
        """Atualiza a pasta padrão (chamado ao reabrir, caso a config tenha mudado)."""
        if not (self._worker and self._worker.isRunning()):
            self._folder = default_download_folder(music_folder)
            self._folder_edit.setText(self._folder)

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
    def _start_download(self) -> None:
        raw = self._url_edit.toPlainText().strip()
        if not raw:
            QMessageBox.warning(self, 'Baixar do Spotify', 'Cole ao menos uma URL do Spotify.')
            return
        queries = [line.strip() for line in raw.splitlines() if line.strip()]

        self._song_list.clear()
        self._log_edit.clear()
        self._song_last_msg: dict[int, str] = {}
        self._status_lbl.setText('')
        self._overall_bar.setRange(0, 1)
        self._overall_bar.setValue(0)
        self._overall_lbl.setText('')
        self._btn_download.setEnabled(False)
        self._btn_cancel.setEnabled(True)
        self._url_edit.setEnabled(False)
        self._log(f'Iniciando: {len(queries)} link(s)/busca(s).')

        self._worker = _DownloadWorker(queries, self._folder, parent=self)
        self._worker.sig_status.connect(self._status_lbl.setText)
        self._worker.sig_status.connect(self._log)
        self._worker.sig_search_done.connect(self._on_search_done)
        self._worker.sig_song_progress.connect(self._on_song_progress)
        self._worker.sig_overall.connect(self._on_overall_progress)
        self._worker.sig_error.connect(self._on_error)
        self._worker.sig_finished.connect(self._on_finished)
        self._worker.start()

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
            self._song_list.addItem(item)
            self._log(f'  · {name}')

    def _on_song_progress(self, idx: int, percent: int, message: str) -> None:
        name = self._song_names[idx] if 0 <= idx < len(self._song_names) else '?'
        if self._song_last_msg.get(idx) != message:
            self._song_last_msg[idx] = message
            self._log(f'{name}: {message} ({percent}%)')
        if 0 <= idx < self._song_list.count() and 0 <= idx < len(self._song_names):
            item = self._song_list.item(idx)
            icon = '✔' if percent >= 100 else ('✖' if message == 'Error' else '⏳')
            base_name = self._song_names[idx]
            item.setText(f'{icon} {base_name}  [{percent}%] {message}')

    def _on_overall_progress(self, done: int, total: int) -> None:
        self._overall_bar.setValue(done)
        self._overall_lbl.setText(f'{done} de {total}')

    def _on_error(self, message: str) -> None:
        self._btn_download.setEnabled(True)
        self._btn_cancel.setEnabled(False)
        self._url_edit.setEnabled(True)
        self._status_lbl.setText('')
        self._log(f'ERRO: {message}')
        QMessageBox.warning(self, 'Baixar do Spotify', message)

    def _on_finished(self, ok_count: int, failed: list[str]) -> None:
        self._btn_download.setEnabled(True)
        self._btn_cancel.setEnabled(False)
        self._url_edit.setEnabled(True)
        if failed:
            self._status_lbl.setText(
                f'Concluído: {ok_count} baixada(s), {len(failed)} falhou(aram):\n' + '\n'.join(failed)
            )
            self._log(f'Concluído: {ok_count} baixada(s), {len(failed)} falhou(aram).')
        else:
            self._status_lbl.setText(f'Concluído: {ok_count} música(s) baixada(s) com sucesso.')
            self._log(f'Concluído: {ok_count} música(s) baixada(s) com sucesso.')

    def closeEvent(self, event) -> None:
        if self._worker and self._worker.isRunning():
            self._worker.cancel()
        super().closeEvent(event)
