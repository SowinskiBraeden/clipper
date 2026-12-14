# Clipper

A small desktop tool for cutting clips out of videos (or audio files) and saving them as MP3. Built for making Discord soundboard sounds, so it can enforce Discord's limits of 5.2 seconds and 512 KB.

![Clipper](docs/screenshot.png)

- Open or drag in an `mp4`, `mkv`, `webm`, `mov`, `mp3`, `wav`, `ogg` or `flac` file
- Drag on the waveform to select. The selection plays when you let go.
- Export an MP3, with optional loudness normalization, gain and anti-click fades
- **Discord mode** keeps clips at or under 5.2 s and 512 KB

Runs on Linux, Windows and macOS. It's a single Python file (`clipper.py`) that uses Tkinter and ffmpeg.

## Install

### Linux (Fedora, Ubuntu/Debian)

```bash
git clone <repo-url> clipper && cd clipper
./install.sh
```

The script installs any missing packages (ffmpeg, Tk, an audio player, zenity) with `dnf` or `apt` and puts Clipper in `~/.local/share/clipper`. It also adds Clipper to your app menu and to **Open With** for video files. Then launch it from the menu, or run `clipper [file]`.

> On Fedora, `ffmpeg-free` handles most files. If a video won't load, install the full `ffmpeg` from [RPM Fusion](https://rpmfusion.org/).

### Windows

```powershell
git clone <repo-url> clipper; cd clipper
powershell -ExecutionPolicy Bypass -File install.ps1
```

If ffmpeg or Python is missing, the script installs them with `winget` and asks you to run it again in a new terminal. It installs to `%LOCALAPPDATA%\Clipper` and adds a Start Menu shortcut.

### macOS / manual

You need Python 3 with Tkinter and ffmpeg on your `PATH` (`brew install ffmpeg python-tk`). Then:

```bash
pip install -r requirements.txt   # optional: drag & drop
python3 clipper.py
```

## Controls

| Action | How |
| --- | --- |
| Select | Drag on the waveform. Drag the yellow edges to adjust. |
| Play / stop selection | `Space` |
| Preview from a point | Right-click |
| Zoom / scroll | Mouse wheel / `Shift` + wheel |
| Nudge start / end by 50 ms | `←` `→` / `Shift` + `←` `→` |
| Zoom to selection / fit | `Z` / `F` |
| Open / export / select all | `Ctrl+O` / `Ctrl+S` / `Ctrl+A` |

You can also type exact times into the Start and End boxes.

## License

MIT
