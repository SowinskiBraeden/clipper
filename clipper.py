#!/usr/bin/env python3
"""
Clipper - trim any video/audio file and export an MP3 (Discord soundboard ready).

Runs on Linux, Windows and macOS. Requires ffmpeg + ffprobe on PATH and Python 3
with tkinter. Preview audio uses pw-play / paplay / aplay on Linux, winsound on
Windows, afplay on macOS. Optional: tkinterdnd2 (drag & drop), zenity or
kdialog (native file dialogs on Linux).

Usage:   clipper.py [file]

Controls
  Drop a file on the window, or Ctrl+O
  Drag on waveform ........ select a region (drag the edges to adjust)
                            plays automatically when you let go
  Right-click ............. preview 3 s from that point
  Space ................... play / stop selection
  Mouse wheel ............. zoom at cursor      Shift+wheel ... scroll
  Left / Right ............ nudge start ±50 ms  (+Shift: nudge end)
  Z ....................... zoom to selection   F / Home ...... zoom to fit
  Ctrl+S export   Ctrl+A select all
"""

import array
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import tkinter as tk
import urllib.parse
from tkinter import filedialog, messagebox, ttk

DISCORD_MAX_SEC = 5.15       # Discord allows 5.2 s; MP3 padding adds ~30 ms
DISCORD_MAX_BYTES = 512 * 1000  # conservative: 512 kB
PEAK_RATE = 8000          # Hz used for waveform decoding
BUCKET = 40               # samples per peak bucket -> 200 buckets / second
BUCKETS_PER_SEC = PEAK_RATE / BUCKET
HANDLE_PX = 7
MEDIA_EXT = ("*.mp4 *.mkv *.webm *.mov *.avi *.m4v *.m4a *.mp3 *.wav *.ogg "
             "*.opus *.flac *.aac")

BG = "#1e1f22"
PANEL = "#2b2d31"
WAVE = "#6d6f78"
WAVE_SEL = "#8c9cff"
SEL_BG = "#33395e"
HANDLE = "#f0b232"
PLAYHEAD = "#57f287"
TEXT = "#dbdee1"
DIM = "#949ba4"
WARN = "#f23f43"
ACCENT = "#5865f2"

HELP = ("Drag to select (plays on release) · Space play/stop · right-click preview · "
        "wheel zoom · ←/→ nudge start (Shift = end)")


def fmt_time(t):
    t = max(0.0, t)
    m, s = divmod(t, 60)
    return f"{int(m)}:{s:06.3f}"


def parse_time(text):
    text = text.strip()
    if not text:
        raise ValueError("empty")
    total = 0.0
    for p in text.split(":"):
        total = total * 60 + float(p)
    return total


IS_WIN = sys.platform == "win32"
# stop every ffmpeg call from flashing a console window on Windows
NO_WINDOW = {"creationflags": 0x08000000} if IS_WIN else {}  # CREATE_NO_WINDOW


def run(cmd, **kw):
    return subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          **NO_WINDOW, **kw)


class WinsoundProc:
    """Popen-like wrapper around Windows' built-in winsound module."""

    def __init__(self, wav, length):
        import winsound
        self._ws = winsound
        winsound.PlaySound(wav, winsound.SND_FILENAME | winsound.SND_ASYNC)
        self._end = time.monotonic() + length + 0.05
        self._stopped = False

    def poll(self):
        return 0 if self._stopped or time.monotonic() >= self._end else None

    def terminate(self):
        self._ws.PlaySound(None, 0)
        self._stopped = True

    kill = terminate

    def wait(self, timeout=None):
        return 0


def find_player():
    """Pick a low-latency WAV player. Returns (argv | "winsound", latency_s)."""
    if IS_WIN:
        return "winsound", 0.02
    if sys.platform == "darwin" and shutil.which("afplay"):
        return ["afplay"], 0.05
    if shutil.which("pw-play"):
        return ["pw-play", "--latency=20ms"], 0.03
    if shutil.which("paplay"):
        return ["paplay", "--latency-msec=20"], 0.04
    if shutil.which("aplay"):
        return ["aplay", "-q"], 0.06
    if shutil.which("ffplay"):
        return ["ffplay", "-nodisp", "-autoexit", "-loglevel", "quiet"], 0.25
    return None, 0.0


class Clipper:
    def __init__(self, root, path=None):
        self.root = root
        self.path = None
        self.duration = 0.0
        self.peaks_max = array.array("h")
        self.peaks_min = array.array("h")
        self.wave_scale = 1.0
        self.sel = [0.0, 0.0]
        self.view = [0.0, 1.0]
        self.drag = None          # "start" | "end" | ("new", anchor)
        self.last_dir = os.path.expanduser("~")
        self.dnd = False
        self._dialog_open = False

        # playback state
        self.player, self.player_latency = find_player()
        self.tmpdir = tempfile.mkdtemp(prefix="clipper-")
        self.play_proc = None
        self._token = 0
        self._pending = False
        self.play_from = self.play_len = self.play_t0 = 0.0

        # canvas item bookkeeping for cheap selection redraws
        self._wave_items = []
        self._wave_x = []
        self._sel_items = {}

        root.title("Clipper")
        root.geometry("1000x440")
        root.minsize(680, 380)
        root.configure(bg=BG)
        self._style()
        self._build()
        self._bind_keys()
        self._setup_dnd()

        if path:
            root.after(50, lambda: self.load(path))
        else:
            self._draw()

    # ------------------------------------------------------------------ UI
    def _style(self):
        s = ttk.Style()
        try:
            s.theme_use("clam")
        except tk.TclError:
            pass
        s.configure(".", background=BG, foreground=TEXT, fieldbackground=PANEL,
                    bordercolor=PANEL, lightcolor=PANEL, darkcolor=PANEL)
        s.configure("TButton", background=PANEL, padding=(10, 5))
        s.map("TButton", background=[("active", "#3a3c42")])
        s.configure("Accent.TButton", background=ACCENT, foreground="white")
        s.map("Accent.TButton", background=[("active", "#4752c4")])
        s.configure("TCheckbutton", background=BG)
        s.map("TCheckbutton", background=[("active", BG)])
        s.configure("TEntry", foreground=TEXT, insertcolor=TEXT)
        s.configure("Horizontal.TScrollbar", background="#4e5058", troughcolor=PANEL,
                    bordercolor=PANEL, lightcolor="#4e5058", darkcolor="#4e5058",
                    arrowcolor=TEXT, gripcount=0)
        s.map("Horizontal.TScrollbar", background=[("active", "#6d6f78")])
        s.configure("Dim.TLabel", foreground=DIM)

    def _build(self):
        top = ttk.Frame(self.root, padding=(10, 8))
        top.pack(fill="x")
        ttk.Button(top, text="Open…", command=self.open_dialog).pack(side="left")
        self.file_lbl = ttk.Label(top, text="No file loaded", style="Dim.TLabel")
        self.file_lbl.pack(side="left", padx=10)

        self.canvas = tk.Canvas(self.root, bg=BG, highlightthickness=2,
                                highlightbackground=BG, highlightcolor=BG,
                                height=200, cursor="crosshair")
        self.canvas.pack(fill="both", expand=True, padx=8)
        self.scroll = ttk.Scrollbar(self.root, orient="horizontal",
                                    command=self._on_scrollbar)
        self.scroll.pack(fill="x", padx=10)

        row = ttk.Frame(self.root, padding=(10, 8))
        row.pack(fill="x")
        ttk.Label(row, text="Start").pack(side="left")
        self.start_var = tk.StringVar(value=fmt_time(0))
        e1 = ttk.Entry(row, textvariable=self.start_var, width=10)
        e1.pack(side="left", padx=(4, 12))
        ttk.Label(row, text="End").pack(side="left")
        self.end_var = tk.StringVar(value=fmt_time(0))
        e2 = ttk.Entry(row, textvariable=self.end_var, width=10)
        e2.pack(side="left", padx=(4, 12))
        for e in (e1, e2):
            e.bind("<Return>", self._entries_changed)
            e.bind("<FocusOut>", self._entries_changed)
        self.len_lbl = ttk.Label(row, text="Length 0.000 s", width=15)
        self.len_lbl.pack(side="left", padx=(0, 10))

        self.play_btn = ttk.Button(row, text="▶ Play", width=8, command=self.toggle_play)
        self.play_btn.pack(side="left")
        ttk.Button(row, text="Zoom to selection", command=self.zoom_sel).pack(
            side="left", padx=6)
        ttk.Button(row, text="Fit", command=self.zoom_fit).pack(side="left")
        self.auto_play = tk.BooleanVar(value=True)
        ttk.Checkbutton(row, text="Play on release",
                        variable=self.auto_play).pack(side="left", padx=12)

        row2 = ttk.Frame(self.root, padding=(10, 0, 10, 10))
        row2.pack(fill="x")
        self.discord = tk.BooleanVar(value=True)
        self.normalize = tk.BooleanVar(value=False)
        self.fades = tk.BooleanVar(value=True)
        ttk.Checkbutton(row2, text="Discord mode (≤5.2 s, ≤512 KB)",
                        variable=self.discord, command=self._discord_toggled
                        ).pack(side="left")
        ttk.Checkbutton(row2, text="Normalize loudness",
                        variable=self.normalize).pack(side="left", padx=12)
        ttk.Checkbutton(row2, text="Anti-click fades",
                        variable=self.fades).pack(side="left")
        ttk.Label(row2, text="Gain dB").pack(side="left", padx=(12, 4))
        self.gain = tk.DoubleVar(value=0.0)
        ttk.Spinbox(row2, from_=-20, to=20, increment=1, width=5,
                    textvariable=self.gain).pack(side="left")
        ttk.Button(row2, text="Export MP3…", style="Accent.TButton",
                   command=self.export).pack(side="right")

        self.status = ttk.Label(self.root, style="Dim.TLabel", padding=(10, 0, 10, 8),
                                text=HELP)
        self.status.pack(fill="x")

        # keep keyboard focus off buttons so Space is only handled once
        for w in self._all_widgets(self.root):
            if isinstance(w, (ttk.Button, ttk.Checkbutton)):
                w.configure(takefocus=False)

        c = self.canvas
        c.bind("<Configure>", lambda e: self._draw())
        c.bind("<ButtonPress-1>", self._press)
        c.bind("<B1-Motion>", self._motion)
        c.bind("<ButtonRelease-1>", self._release)
        c.bind("<Motion>", self._hover)
        c.bind("<ButtonPress-3>", self._preview_at)
        c.bind("<MouseWheel>", self._wheel)
        c.bind("<Shift-MouseWheel>", lambda e: self._wheel(e, pan=True))
        c.bind("<Button-4>", lambda e: self._wheel(e, delta=1))
        c.bind("<Button-5>", lambda e: self._wheel(e, delta=-1))
        c.bind("<Shift-Button-4>", lambda e: self._wheel(e, delta=1, pan=True))
        c.bind("<Shift-Button-5>", lambda e: self._wheel(e, delta=-1, pan=True))

    def _all_widgets(self, w):
        for child in w.winfo_children():
            yield child
            yield from self._all_widgets(child)

    def _bind_keys(self):
        r = self.root
        r.bind("<Control-o>", lambda e: self.open_dialog())
        r.bind("<Control-s>", lambda e: self.export())
        r.bind("<Control-a>", lambda e: self._key_guard(e, self.select_all))
        r.bind("<space>", lambda e: self._key_guard(e, self.toggle_play))
        r.bind("<Left>", lambda e: self._key_guard(e, lambda: self.nudge(0, -0.05)))
        r.bind("<Right>", lambda e: self._key_guard(e, lambda: self.nudge(0, 0.05)))
        r.bind("<Shift-Left>", lambda e: self._key_guard(e, lambda: self.nudge(1, -0.05)))
        r.bind("<Shift-Right>", lambda e: self._key_guard(e, lambda: self.nudge(1, 0.05)))
        r.bind("<z>", lambda e: self._key_guard(e, self.zoom_sel))
        r.bind("<f>", lambda e: self._key_guard(e, self.zoom_fit))
        r.bind("<Home>", lambda e: self._key_guard(e, self.zoom_fit))
        r.protocol("WM_DELETE_WINDOW", self.quit)

    def _key_guard(self, event, fn):
        # don't hijack keys while typing in an entry
        if isinstance(event.widget, (ttk.Entry, tk.Entry, ttk.Spinbox)):
            return None
        fn()
        return "break"

    # ---------------------------------------------------------- drag & drop
    def _setup_dnd(self):
        if not hasattr(self.root, "drop_target_register"):
            return
        try:
            from tkinterdnd2 import DND_FILES
            for w in [self.root, *self._all_widgets(self.root)]:
                w.drop_target_register(DND_FILES)
                w.dnd_bind("<<DropEnter>>", self._drop_enter)
                w.dnd_bind("<<DropPosition>>", lambda e: e.action)
                w.dnd_bind("<<DropLeave>>", self._drop_leave)
                w.dnd_bind("<<Drop>>", self._drop)
            self.dnd = True
        except Exception:  # noqa: BLE001 - DnD is a nice-to-have
            self.dnd = False

    def _drop_enter(self, e):
        self.canvas.config(highlightbackground=ACCENT, highlightcolor=ACCENT)
        return e.action

    def _drop_leave(self, e):
        self.canvas.config(highlightbackground=BG, highlightcolor=BG)
        return e.action

    def _drop(self, e):
        self._drop_leave(e)
        items = self.root.tk.splitlist(e.data)
        for item in items:
            p = item
            if p.startswith("file://"):
                p = urllib.parse.unquote(urllib.parse.urlparse(p).path)
            if os.path.isfile(p):
                self.load(p)
                break
        else:
            self.status.config(text="That doesn't look like a file.")
        return e.action

    # ------------------------------------------------------------- dialogs
    def _native_dialog_cmd(self, save, initial):
        if IS_WIN or sys.platform == "darwin":
            return None
        desk = os.environ.get("XDG_CURRENT_DESKTOP", "").upper()
        if "KDE" in desk and shutil.which("kdialog"):
            if save:
                return ["kdialog", "--title", "Export MP3", "--getsavefilename",
                        initial, "MP3 audio (*.mp3)"]
            return ["kdialog", "--title", "Open video or audio", "--getopenfilename",
                    initial, f"Media files ({MEDIA_EXT})\nAll files (*)"]
        if shutil.which("zenity"):
            if save:
                return ["zenity", "--file-selection", "--save", "--title=Export MP3",
                        f"--filename={initial}", "--file-filter=MP3 audio | *.mp3"]
            return ["zenity", "--file-selection", "--title=Open video or audio",
                    f"--filename={initial.rstrip('/')}/",
                    f"--file-filter=Media files | {MEDIA_EXT}",
                    "--file-filter=All files | *"]
        return None

    def _tk_dialog(self, save, initial):
        if save:
            return filedialog.asksaveasfilename(
                title="Export MP3", initialdir=os.path.dirname(initial),
                initialfile=os.path.basename(initial), defaultextension=".mp3",
                filetypes=[("MP3", "*.mp3")])
        return filedialog.askopenfilename(
            initialdir=initial, title="Open video or audio",
            filetypes=[("Media files", MEDIA_EXT), ("All files", "*")])

    def ask_file(self, save, initial, callback):
        """Show the desktop's own file dialog (zenity/kdialog), else Tk's."""
        if self._dialog_open:
            return
        cmd = self._native_dialog_cmd(save, initial)
        if cmd is None:
            callback(self._tk_dialog(save, initial))
            return
        self._dialog_open = True

        def work():
            try:
                r = subprocess.run(cmd, stdout=subprocess.PIPE,
                                   stderr=subprocess.DEVNULL, text=True)
                ok = r.returncode in (0, 1)          # 1 = cancelled
                path = r.stdout.strip() if r.returncode == 0 else ""
            except OSError:
                ok, path = False, ""

            def done():
                self._dialog_open = False
                callback(path if ok else self._tk_dialog(save, initial))
            self.root.after(0, done)

        threading.Thread(target=work, daemon=True).start()

    # -------------------------------------------------------------- loading
    def open_dialog(self):
        self.ask_file(False, self.last_dir, lambda p: p and self.load(p))

    def load(self, path):
        if not os.path.isfile(path):
            messagebox.showerror("Clipper", f"File not found:\n{path}")
            return
        self.stop()
        self.last_dir = os.path.dirname(os.path.abspath(path))
        self.status.config(text="Reading audio…")
        self.file_lbl.config(text=os.path.basename(path))
        self.root.config(cursor="watch")

        def work():
            try:
                pr = run(["ffprobe", "-v", "error", "-select_streams", "a:0",
                          "-show_entries", "stream=index:format=duration",
                          "-of", "default=nw=1", path])
                out = pr.stdout.decode(errors="replace")
                if "index=" not in out:
                    raise RuntimeError("This file has no audio track.")
                dur = None
                for line in out.splitlines():
                    if line.startswith("duration="):
                        try:
                            dur = float(line.split("=", 1)[1])
                        except ValueError:
                            pass
                dec = run(["ffmpeg", "-v", "error", "-i", path, "-map", "a:0",
                           "-ac", "1", "-ar", str(PEAK_RATE), "-f", "s16le", "-"])
                if dec.returncode != 0:
                    raise RuntimeError(dec.stderr.decode(errors="replace")[-800:])
                samples = array.array("h")
                samples.frombytes(dec.stdout[: len(dec.stdout) // 2 * 2])
                if sys.byteorder == "big":
                    samples.byteswap()
                if not dur:
                    dur = len(samples) / PEAK_RATE
                pmax, pmin = array.array("h"), array.array("h")
                for i in range(0, len(samples), BUCKET):
                    chunk = samples[i:i + BUCKET]
                    pmax.append(max(chunk))
                    pmin.append(min(chunk))
                self.root.after(0, lambda: self._loaded(path, dur, pmax, pmin))
            except Exception as ex:  # noqa: BLE001
                msg = str(ex)
                self.root.after(0, lambda: self._load_failed(msg))

        threading.Thread(target=work, daemon=True).start()

    def _loaded(self, path, dur, pmax, pmin):
        self.root.config(cursor="")
        self.path = path
        self.duration = max(dur, 0.01)
        self.peaks_max, self.peaks_min = pmax, pmin
        peak = max(max(pmax, default=0), -min(pmin, default=0), 1)
        self.wave_scale = 32768.0 / peak if peak > 300 else 1.0
        self.view = [0.0, self.duration]
        end = min(self.duration, DISCORD_MAX_SEC) if self.discord.get() else self.duration
        self.sel = [0.0, end]
        self.root.title(f"Clipper — {os.path.basename(path)}")
        self.file_lbl.config(text=f"{os.path.basename(path)}  ·  {fmt_time(self.duration)}")
        self.status.config(text=HELP)
        self._sync_entries()
        self._draw()

    def _load_failed(self, msg):
        self.root.config(cursor="")
        self.status.config(text="Could not load file.")
        messagebox.showerror("Clipper", f"Could not read audio:\n\n{msg}")

    # --------------------------------------------------------- coordinates
    def _w(self):
        return max(self.canvas.winfo_width() - 4, 1)

    def _h(self):
        return max(self.canvas.winfo_height() - 4, 1)

    def t2x(self, t):
        v0, v1 = self.view
        return (t - v0) / (v1 - v0) * self._w()

    def x2t(self, x):
        v0, v1 = self.view
        t = v0 + x / self._w() * (v1 - v0)
        return min(max(t, 0.0), self.duration)

    # ------------------------------------------------------------- drawing
    def _draw(self):
        """Full redraw (load, zoom, scroll, resize)."""
        c = self.canvas
        c.delete("all")
        self._wave_items, self._wave_x = [], []
        w, h = self._w(), self._h()
        if not self.path:
            msg = ("Drop a video or audio file here\nor press Ctrl+O" if self.dnd
                   else "Open a video or audio file to start  (Ctrl+O)")
            c.create_text(w / 2, h / 2, fill=DIM, font=("TkDefaultFont", 13),
                          justify="center", text=msg)
            self.scroll.set(0, 1)
            return
        mid = h / 2
        v0, v1 = self.view
        span = v1 - v0
        self._sel_items["bg"] = c.create_rectangle(0, 0, 0, h, fill=SEL_BG, width=0)

        # time ruler
        step = next((s for s in (0.01, 0.05, 0.1, 0.25, 0.5, 1, 2, 5, 10, 15, 30,
                                 60, 120, 300, 600, 1200) if span / s <= 12), 3600)
        t = (v0 // step) * step
        while t <= v1:
            x = self.t2x(t)
            if x >= 0:
                c.create_line(x, 0, x, 8, fill="#4e5058")
                label = fmt_time(t) if step < 1 else fmt_time(t)[:-4]
                c.create_text(x + 3, 10, anchor="nw", fill="#80848e",
                              font=("TkDefaultFont", 8), text=label)
            t += step

        # waveform: one vertical line per pixel column
        n = len(self.peaks_max)
        scale = (h / 2 - 22) / 32768.0 * self.wave_scale
        for x in range(w):
            b0 = int((v0 + x / w * span) * BUCKETS_PER_SEC)
            b1 = max(b0 + 1, int((v0 + (x + 1) / w * span) * BUCKETS_PER_SEC))
            if b0 >= n:
                break
            if b0 < 0:
                continue
            hi = max(self.peaks_max[b0:b1])
            lo = min(self.peaks_min[b0:b1])
            item = c.create_line(x, mid - hi * scale, x, mid - lo * scale + 1, fill=WAVE)
            self._wave_items.append(item)
            self._wave_x.append(x)
        self._wave_cols = [WAVE] * len(self._wave_items)
        c.create_line(0, mid, w, mid, fill="#3f4147")

        for k in ("h0", "h1"):
            self._sel_items[k] = c.create_line(0, 0, 0, h, fill=HANDLE, width=2)
            self._sel_items[k + "t"] = c.create_rectangle(0, 0, 0, 0, fill=HANDLE, width=0)
        self._draw_sel()
        self.scroll.set(v0 / self.duration, v1 / self.duration)

    def _draw_sel(self):
        """Cheap update of the selection overlay only (used while dragging)."""
        if not self.path or "bg" not in self._sel_items:
            return
        c, h = self.canvas, self._h()
        xs0, xs1 = self.t2x(self.sel[0]), self.t2x(self.sel[1])
        c.coords(self._sel_items["bg"], xs0, 0, xs1, h)
        for k, x in (("h0", xs0), ("h1", xs1)):
            c.coords(self._sel_items[k], x, 0, x, h)
            c.coords(self._sel_items[k + "t"], x - 5, h - 14, x + 5, h)
        cols = self._wave_cols
        for i, x in enumerate(self._wave_x):
            col = WAVE_SEL if xs0 <= x <= xs1 else WAVE
            if cols[i] != col:
                c.itemconfigure(self._wave_items[i], fill=col)
                cols[i] = col
        c.tag_raise("playhead")

    def _sync_entries(self):
        s0, s1 = self.sel
        self.start_var.set(fmt_time(s0))
        self.end_var.set(fmt_time(s1))
        length = s1 - s0
        too_long = self.discord.get() and length > DISCORD_MAX_SEC + 1e-6
        self.len_lbl.config(text=f"Length {length:.3f} s",
                            foreground=WARN if too_long else TEXT)

    # ---------------------------------------------------------- selection
    def _clamp_sel(self, moving):
        s0, s1 = self.sel
        s0 = min(max(s0, 0.0), self.duration)
        s1 = min(max(s1, 0.0), self.duration)
        if s1 < s0:
            s0, s1 = s1, s0
        if self.discord.get() and s1 - s0 > DISCORD_MAX_SEC:
            if moving == "start":
                s0 = s1 - DISCORD_MAX_SEC
            else:
                s1 = s0 + DISCORD_MAX_SEC
        self.sel = [s0, s1]

    def _press(self, e):
        self.canvas.focus_set()
        if not self.path:
            self.open_dialog()
            return
        self.stop()
        xs0, xs1 = self.t2x(self.sel[0]), self.t2x(self.sel[1])
        if abs(e.x - xs0) <= HANDLE_PX:
            self.drag = "start"
        elif abs(e.x - xs1) <= HANDLE_PX:
            self.drag = "end"
        else:
            t = self.x2t(e.x)
            self.drag = ("new", t)
            self.sel = [t, t]
        self._draw_sel()
        self._sync_entries()

    def _motion(self, e):
        if not self.path or self.drag is None:
            return
        t = self.x2t(e.x)
        if self.drag == "start":
            self.sel[0] = t
            if self.sel[0] > self.sel[1]:
                self.sel.reverse()
                self.drag = "end"
            self._clamp_sel("start")
        elif self.drag == "end":
            self.sel[1] = t
            if self.sel[1] < self.sel[0]:
                self.sel.reverse()
                self.drag = "start"
            self._clamp_sel("end")
        else:
            anchor = self.drag[1]
            if t >= anchor:
                self.sel = [anchor, t]
                self._clamp_sel("end")
            else:
                self.sel = [t, anchor]
                self._clamp_sel("start")
        self._draw_sel()
        self._sync_entries()

    def _release(self, e):
        if self.drag is None:
            return
        self.drag = None
        if self.sel[1] - self.sel[0] < 0.01:
            # plain click: zero-length marker; Space plays from here
            self.sel = [self.sel[0], self.sel[0]]
        self._sync_entries()
        self._draw_sel()
        if self.auto_play.get() and self.sel[1] - self.sel[0] >= 0.05:
            self.play(self.sel[0], self.sel[1] - self.sel[0])

    def _hover(self, e):
        if not self.path:
            return
        xs0, xs1 = self.t2x(self.sel[0]), self.t2x(self.sel[1])
        near = abs(e.x - xs0) <= HANDLE_PX or abs(e.x - xs1) <= HANDLE_PX
        self.canvas.config(cursor="sb_h_double_arrow" if near else "crosshair")

    def _entries_changed(self, _e=None):
        if not self.path:
            return
        try:
            s0 = parse_time(self.start_var.get())
            s1 = parse_time(self.end_var.get())
        except ValueError:
            self._sync_entries()
            return
        if [s0, s1] == self.sel:
            return
        self.stop()
        self.sel = [s0, s1]
        self._clamp_sel("end")
        self._sync_entries()
        self._draw_sel()

    def nudge(self, which, dt):
        if not self.path:
            return
        self.stop()
        self.sel[which] += dt
        self._clamp_sel("start" if which == 0 else "end")
        self._sync_entries()
        self._draw_sel()

    def select_all(self):
        if not self.path:
            return
        self.stop()
        self.sel = [0.0, self.duration]
        if self.discord.get() and self.duration > DISCORD_MAX_SEC:
            self.discord.set(False)
            self.status.config(text="Discord mode turned off to select the whole file.")
        self._sync_entries()
        self._draw_sel()

    def _discord_toggled(self):
        if self.path:
            self._clamp_sel("end")
            self._sync_entries()
            self._draw_sel()

    # ---------------------------------------------------------------- view
    def _set_view(self, v0, v1):
        span = min(max(v1 - v0, 0.05), self.duration)
        v0 = min(max(v0, 0.0), self.duration - span)
        self.view = [v0, v0 + span]
        self._draw()

    def _wheel(self, e, delta=None, pan=False):
        if not self.path:
            return
        d = delta if delta is not None else (1 if e.delta > 0 else -1)
        v0, v1 = self.view
        span = v1 - v0
        if pan:
            shift = -d * span * 0.15
            self._set_view(v0 + shift, v1 + shift)
        else:
            t = self.x2t(e.x)
            f = 0.8 if d > 0 else 1.25
            new_span = span * f
            frac = (t - v0) / span
            self._set_view(t - frac * new_span, t + (1 - frac) * new_span)

    def _on_scrollbar(self, *args):
        if not self.path:
            return
        v0, v1 = self.view
        span = v1 - v0
        if args[0] == "moveto":
            start = float(args[1]) * self.duration
        else:
            n = int(args[1])
            start = v0 + n * span * (0.9 if args[2] == "pages" else 0.1)
        self._set_view(start, start + span)

    def zoom_sel(self):
        if not self.path:
            return
        s0, s1 = self.sel
        length = max(s1 - s0, 0.5)
        pad = length * 0.15
        self._set_view(s0 - pad, s0 + length + pad)

    def zoom_fit(self):
        if self.path:
            self._set_view(0, self.duration)

    # ------------------------------------------------------------- filters
    def _filters(self, length):
        f = []
        if self.fades.get() and length > 0.1:
            f.append("afade=t=in:st=0:d=0.015")
            f.append(f"afade=t=out:st={max(length - 0.03, 0):.3f}:d=0.03")
        if self.normalize.get():
            f.append("loudnorm=I=-14:TP=-1.5:LRA=11")
        try:
            g = float(self.gain.get())
        except (tk.TclError, ValueError):
            g = 0.0
        if abs(g) > 0.01:
            f.append(f"volume={g}dB")
        if f:
            # make timestamps start at 0 so the fades line up after seeking
            f.insert(0, "asetpts=PTS-STARTPTS")
        return ",".join(f)

    # ------------------------------------------------------------ playback
    # Preview = cut exactly the selection to a small WAV with ffmpeg (same
    # filters as the export), then play it with a lightweight system player.
    # Every play/stop bumps a token so stale decodes or players never linger.
    def is_playing(self):
        return self._pending or (self.play_proc is not None
                                 and self.play_proc.poll() is None)

    def toggle_play(self):
        if self.is_playing():
            self.stop()
            return
        if not self.path:
            return
        s0, s1 = self.sel
        if s1 - s0 < 0.01:
            self.play(s0, min(5.0, self.duration - s0), filters=False)
        else:
            self.play(s0, s1 - s0)

    def _preview_at(self, e):
        if self.path:
            t = self.x2t(e.x)
            self.play(t, min(3.0, self.duration - t), filters=False)

    def play(self, start, length, filters=True):
        self.stop()
        if not self.path or length <= 0.01:
            return
        if not self.player:
            messagebox.showerror("Clipper", "No audio player found for previews.\n\n"
                                 "Install pipewire-utils, pulseaudio-utils or alsa-utils.")
            return
        token = self._token
        self._pending = True
        self.play_btn.config(text="■ Stop")
        af = self._filters(length) if filters else ""
        wav = os.path.join(self.tmpdir, f"preview{token % 2}.wav")
        cmd = ["ffmpeg", "-v", "error", "-y", "-ss", f"{start:.3f}", "-i", self.path,
               "-t", f"{length:.3f}", "-map", "a:0", "-vn"]
        if af:
            cmd += ["-af", af]
        cmd += ["-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", wav]

        def work():
            r = run(cmd)
            self.root.after(0, lambda: self._start_player(token, wav, start, length, r))

        threading.Thread(target=work, daemon=True).start()

    def _start_player(self, token, wav, start, length, r):
        if token != self._token:
            return                      # stopped / replaced while decoding
        self._pending = False
        if r.returncode != 0:
            self.play_btn.config(text="▶ Play")
            err = r.stderr.decode(errors="replace").strip().splitlines()
            self.status.config(text="Preview failed: " + (err[-1] if err else "?"))
            return
        if self.player == "winsound":
            self.play_proc = WinsoundProc(wav, length)
        else:
            self.play_proc = subprocess.Popen(self.player + [wav],
                                              stdin=subprocess.DEVNULL,
                                              stdout=subprocess.DEVNULL,
                                              stderr=subprocess.DEVNULL, **NO_WINDOW)
        self.play_from, self.play_len = start, length
        self.play_t0 = time.monotonic() + self.player_latency
        self._tick(token)

    def _tick(self, token):
        if token != self._token:
            return
        proc = self.play_proc
        elapsed = time.monotonic() - self.play_t0
        rc = proc.poll() if proc else 0
        if rc is not None or elapsed > self.play_len + 0.75:
            if rc not in (None, 0, -15) and elapsed < 0.3:
                name = self.player if isinstance(self.player, str) else self.player[0]
                self.status.config(text=f"Audio player '{name}' failed "
                                        f"(exit {rc}).")
            self.stop()
            return
        c = self.canvas
        c.delete("playhead")
        px = self.t2x(self.play_from + min(max(elapsed, 0.0), self.play_len))
        c.create_line(px, 0, px, self._h(), fill=PLAYHEAD, width=2, tags="playhead")
        self.root.after(16, lambda: self._tick(token))

    def stop(self):
        self._token += 1
        self._pending = False
        proc, self.play_proc = self.play_proc, None
        if proc and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=1)
            except subprocess.TimeoutExpired:
                proc.kill()
        self.play_btn.config(text="▶ Play")
        self.canvas.delete("playhead")

    # -------------------------------------------------------------- export
    def _default_name(self):
        stem = os.path.splitext(os.path.basename(self.path))[0]
        base = os.path.join(self.last_dir, f"{stem}_clip")
        cand, i = base + ".mp3", 2
        while os.path.exists(cand):
            cand, i = f"{base}{i}.mp3", i + 1
        return cand

    def export(self, out_path=None, on_done=None):
        if not self.path:
            self.open_dialog()
            return
        s0, s1 = self.sel
        length = s1 - s0
        if length < 0.05:
            messagebox.showinfo("Clipper", "Select a region first (drag on the waveform).")
            return
        if out_path is None:
            self.ask_file(True, self._default_name(),
                          lambda p: p and self.export(p, on_done))
            return
        if not out_path.lower().endswith(".mp3"):
            out_path += ".mp3"
        self.last_dir = os.path.dirname(os.path.abspath(out_path))
        af = self._filters(length)
        discord = self.discord.get()
        self.status.config(text="Exporting…")

        def encode(bitrate):
            cmd = ["ffmpeg", "-y", "-v", "error", "-ss", f"{s0:.3f}", "-i", self.path,
                   "-t", f"{length:.3f}", "-map", "a:0", "-vn"]
            if af:
                cmd += ["-af", af]
            cmd += ["-ar", "48000" if bitrate >= 96 else "44100", "-ac", "2",
                    "-c:a", "libmp3lame", "-b:a", f"{bitrate}k", out_path]
            return run(cmd)

        def work():
            note, size = "", 0
            for br in ((192, 128, 96, 64) if discord else (192,)):
                r = encode(br)
                if r.returncode != 0:
                    err = r.stderr.decode(errors="replace")[-800:]
                    self.root.after(0, lambda: self._export_failed(err))
                    return
                size = os.path.getsize(out_path)
                if not discord or size <= DISCORD_MAX_BYTES:
                    if br != 192:
                        note = f" (reduced to {br} kbps to fit)"
                    break
            else:
                note = " — still over 512 KB!"
            msg = (f"Saved {os.path.basename(out_path)} · {length:.2f} s · "
                   f"{size / 1024:.0f} KB{note}")
            self.root.after(0, lambda: self._export_done(msg, out_path, on_done))

        threading.Thread(target=work, daemon=True).start()

    def _export_done(self, msg, out_path, on_done):
        self.status.config(text=msg)
        if on_done:
            on_done(out_path)

    def _export_failed(self, err):
        self.status.config(text="Export failed.")
        messagebox.showerror("Clipper", f"ffmpeg failed:\n\n{err}")

    def quit(self):
        self.stop()
        shutil.rmtree(self.tmpdir, ignore_errors=True)
        self.root.destroy()


def make_root():
    try:
        from tkinterdnd2 import TkinterDnD
        return TkinterDnD.Tk(className="Clipper")
    except Exception:  # noqa: BLE001 - fall back to plain Tk without drag & drop
        return tk.Tk(className="Clipper")


def main():
    missing = [b for b in ("ffmpeg", "ffprobe") if not shutil.which(b)]
    root = make_root()
    if missing:
        root.withdraw()
        hint = ("winget install Gyan.FFmpeg" if IS_WIN else
                "brew install ffmpeg" if sys.platform == "darwin" else
                "sudo dnf install ffmpeg-free  (or your distro's ffmpeg package)")
        messagebox.showerror("Clipper", "Missing: " + ", ".join(missing) +
                             "\n\nInstall with:  " + hint)
        return
    Clipper(root, sys.argv[1] if len(sys.argv) > 1 else None)
    root.mainloop()


if __name__ == "__main__":
    main()
