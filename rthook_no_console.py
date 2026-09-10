"""
Runtime hook: corrige comportamentos de um build windowed (sem console) no
Windows que quebrariam bibliotecas de terceiros (ffmpeg, yt-dlp, zotify/
librespot) feitas pra rodar num terminal.
"""
import sys

if sys.platform == 'win32' and getattr(sys, 'frozen', False):
    import subprocess

    _orig_init = subprocess.Popen.__init__

    def _no_window_init(self, *args, **kwargs):
        kwargs.setdefault('creationflags', 0)
        kwargs['creationflags'] |= subprocess.CREATE_NO_WINDOW
        _orig_init(self, *args, **kwargs)

    subprocess.Popen.__init__ = _no_window_init

    # Build windowed não tem stdout/stderr real — ficam None, e qualquer
    # print() ou log (ex.: logging.lastResort, usado pelo librespot) que
    # tente escrever neles derruba a thread com AttributeError.
    import os
    if sys.stdout is None:
        sys.stdout = open(os.devnull, 'w')
    if sys.stderr is None:
        sys.stderr = open(os.devnull, 'w')
