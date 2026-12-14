#!/usr/bin/env bash
# Installs Clipper for the current user (Linux). Only missing system packages need sudo.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
appdir="$HOME/.local/share/clipper"

if command -v dnf >/dev/null; then
  pm=(sudo dnf install -y); ffmpeg_pkg=ffmpeg-free; tk_pkg=python3-tkinter
  player_pkg=pipewire-utils; venv_pkg=""
elif command -v apt-get >/dev/null; then
  pm=(sudo apt-get install -y); ffmpeg_pkg=ffmpeg; tk_pkg=python3-tk
  player_pkg=pulseaudio-utils; venv_pkg=python3-venv
else
  pm=(); ffmpeg_pkg=ffmpeg; tk_pkg="tkinter for python3"; player_pkg="pw-play/paplay"; venv_pkg=""
fi

need=()
command -v ffmpeg >/dev/null || need+=("$ffmpeg_pkg")
command -v pw-play >/dev/null || command -v paplay >/dev/null || \
  command -v aplay >/dev/null || need+=("$player_pkg")
python3 -c "import tkinter" 2>/dev/null || need+=("$tk_pkg")
[[ -n "$venv_pkg" ]] && ! python3 -c "import ensurepip" 2>/dev/null && need+=("$venv_pkg")
# native file dialog: kdialog on KDE, zenity everywhere else
if [[ "${XDG_CURRENT_DESKTOP:-}" == *KDE* ]]; then
  command -v kdialog >/dev/null || need+=(kdialog)
else
  command -v zenity >/dev/null || need+=(zenity)
fi
if ((${#need[@]})); then
  if ((${#pm[@]})); then
    echo "Installing system packages: ${need[*]}"
    "${pm[@]}" "${need[@]}"
  else
    echo "Please install: ${need[*]}" >&2; exit 1
  fi
fi

mkdir -p "$appdir"
install -m644 "$here/clipper.py" "$appdir/clipper.py"

# private Python env for drag & drop (tkinterdnd2); the app still works without it
[[ -x "$appdir/venv/bin/python" ]] || python3 -m venv --system-site-packages "$appdir/venv"
if "$appdir/venv/bin/pip" install -q --upgrade -r "$here/requirements.txt"; then
  echo "Drag & drop enabled."
else
  echo "Warning: couldn't install tkinterdnd2 - drag & drop disabled, everything else works."
fi

mkdir -p "$HOME/.local/bin"
cat > "$HOME/.local/bin/clipper" <<EOF
#!/usr/bin/env bash
exec "$appdir/venv/bin/python" "$appdir/clipper.py" "\$@"
EOF
chmod +x "$HOME/.local/bin/clipper"

mkdir -p "$HOME/.local/share/applications"
cat > "$HOME/.local/share/applications/clipper.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=Clipper
GenericName=Audio Clip Trimmer
Comment=Trim video/audio and export MP3 clips (Discord soundboard ready)
Exec=$HOME/.local/bin/clipper %f
Icon=audio-x-generic
Terminal=false
Categories=AudioVideo;Audio;AudioVideoEditing;
MimeType=video/mp4;video/x-matroska;video/webm;video/quicktime;audio/mpeg;audio/mp4;audio/x-wav;audio/ogg;audio/flac;
StartupWMClass=Clipper
EOF
update-desktop-database "$HOME/.local/share/applications" 2>/dev/null || true

echo "Done. Launch 'Clipper' from your app menu, run 'clipper [file]',"
echo "or right-click a video > Open With > Clipper."
