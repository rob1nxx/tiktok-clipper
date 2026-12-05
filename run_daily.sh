#!/bin/zsh
# Taeglicher lokaler Lauf (macOS): Repo aktualisieren und Clipper starten.
# ffmpeg-full zuerst im PATH, weil das normale Homebrew-ffmpeg kein libass (Untertitel) hat.
export PATH="/opt/homebrew/opt/ffmpeg-full/bin:/opt/homebrew/bin:/opt/homebrew/sbin:/usr/bin:/bin:/usr/sbin:/sbin"
cd "$(dirname "$0")" || exit 1
echo "===== $(date '+%Y-%m-%d %H:%M:%S') ====="
git pull --ff-only --autostash || echo "git pull fehlgeschlagen, laufe mit lokalem Stand weiter"
exec .venv/bin/python clipper.py --sources sources.txt
