"""
Runtime hook: suprime janelas CMD que apareceriam ao spawnar subprocessos
(ffmpeg, yt-dlp, spotdl) num build windowed no Windows.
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
