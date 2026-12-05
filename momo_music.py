"""
momo_music.py - Momo plays music.
"""
import atexit
import ctypes
import glob
import os
import queue
import re
import sys
import tempfile
import threading

HERE = os.path.dirname(os.path.abspath(__file__))
LOCAL_DIR = os.path.join(HERE, "momo_songs")
MUSIC_DIR = os.path.join(tempfile.gettempdir(), "momo_music")
os.makedirs(LOCAL_DIR, exist_ok=True)
os.makedirs(MUSIC_DIR, exist_ok=True)

DUCK_LEVEL = 0.25
MAX_FILE_MB = 40
ALIAS = "momo_music"

winmm = ctypes.windll.winmm if sys.platform.startswith("win") else None

def _mci(cmd):
    if winmm is None: return -1
    return winmm.mciSendStringW(cmd, None, 0, 0)

def _mode():
    if winmm is None: return ""
    buf = ctypes.create_unicode_buffer(32)
    winmm.mciSendStringW(f"status {ALIAS} mode", buf, 32, 0)
    return buf.value

class MusicPlayer:
    def __init__(self):
        self.q = queue.Queue()
        self.base = 70
        self.ducked = False
        self.playing = False
        self.paused = False
        self.title = ""
        threading.Thread(target=self._worker, daemon=True).start()

    def play(self, path, title=""):
        self.title = title
        self.q.put(("play", path))
    def pause(self): self.q.put(("pause",))
    def resume(self): self.q.put(("resume",))
    def stop(self): self.q.put(("stop",))
    def change_volume(self, delta):
        self.base = max(10, min(100, self.base + delta))
        self.q.put(("vol",))
        return self.base
    def duck(self, on):
        self.ducked = on
        self.q.put(("vol",))
    def is_active(self): return self.playing

    def _apply_volume(self):
        level = self.base * (DUCK_LEVEL if self.ducked else 1.0)
        _mci(f"setaudio {ALIAS} volume to {int(level * 10)}")

    def _worker(self):
        while True:
            try: cmd = self.q.get(timeout=1)
            except queue.Empty:
                if self.playing and not self.paused and _mode() != "playing":
                    _mci(f"close {ALIAS}")
                    self.playing = False
                continue
            op = cmd[0]
            if op == "play":
                _mci(f"close {ALIAS}")
                if _mci(f'open "{cmd[1]}" type mpegvideo alias {ALIAS}') != 0:
                    self.playing = False; continue
                self._apply_volume(); _mci(f"play {ALIAS}")
                self.playing, self.paused = True, False
            elif op == "pause":
                _mci(f"pause {ALIAS}"); self.paused = True
            elif op == "resume":
                _mci(f"resume {ALIAS}"); self.paused = False
            elif op == "stop":
                _mci(f"stop {ALIAS}"); _mci(f"close {ALIAS}")
                self.playing = self.paused = False
            elif op == "vol": self._apply_volume()
            elif op == "quit":
                _mci(f"close {ALIAS}"); return

player = MusicPlayer()

def duck(on): player.duck(on)
def shutdown(): player.q.put(("quit",))

def clean_downloads():
    for f in glob.glob(os.path.join(MUSIC_DIR, "*")):
        try: os.remove(f)
        except OSError: pass

clean_downloads()
atexit.register(clean_downloads)

def find_song(query):
    try:
        import yt_dlp
        import imageio_ffmpeg
        ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
    except ImportError:
        raise RuntimeError("Please run: pip install yt-dlp imageio-ffmpeg")

    clean_downloads()
    opts = {
        "outtmpl": os.path.join(MUSIC_DIR, "%(id)s.%(ext)s"),
        "noplaylist": True, "quiet": True, "no_warnings": True,
        "socket_timeout": 20, "retries": 2, "max_filesize": MAX_FILE_MB * 1024 * 1024,
        "format": "bestaudio/best", "ffmpeg_location": ffmpeg,
        "postprocessors": [{"key": "FFmpegExtractAudio", "preferredcodec": "mp3", "preferredquality": "128"}]
    }
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(f"ytsearch1:{query}", download=True)
    entries = (info or {}).get("entries") or ([info] if info else [])
    if not entries or not entries[0]: raise RuntimeError("no result found")
    e = entries[0]
    files = glob.glob(os.path.join(MUSIC_DIR, e["id"] + "*"))
    files = [f for f in files if not f.endswith((".part", ".ytdl"))]
    if not files: raise RuntimeError("download failed")
    return files[0], e.get("title", query)
