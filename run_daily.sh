#!/bin/zsh
# Taeglicher lokaler Lauf (macOS): Repo aktualisieren und Clipper starten.
# ffmpeg-full zuerst im PATH, weil das normale Homebrew-ffmpeg kein libass (Untertitel) hat.
export PATH="$HOME/.local/bin:/opt/homebrew/opt/ffmpeg-full/bin:/opt/homebrew/bin:/opt/homebrew/sbin:/usr/bin:/bin:/usr/sbin:/sbin"
cd "$(dirname "$0")" || exit 1
echo "===== $(date '+%Y-%m-%d %H:%M:%S') ====="
git fetch --quiet --prune origin || echo "git fetch fehlgeschlagen"
# Feature-Branch schon in main gemergt (oder geloescht)? Dann zurueck auf main.
branch=$(git rev-parse --abbrev-ref HEAD)
if [ "$branch" != "main" ]; then
  upstream=$(git rev-parse --abbrev-ref --symbolic-full-name @{u} 2>/dev/null)
  if [ -z "$upstream" ] || ! git rev-parse --verify --quiet "$upstream" >/dev/null \
     || git merge-base --is-ancestor "$upstream" origin/main; then
    echo "Branch $branch ist in main gemergt, wechsle auf main"
    stashed=""
    if [ -n "$(git status --porcelain --untracked-files=no)" ]; then git stash --quiet && stashed=1; fi
    git checkout --quiet -B main origin/main || echo "Wechsel auf main fehlgeschlagen"
    [ -n "$stashed" ] && { git stash pop --quiet || echo "Lokale Aenderungen liegen noch im git stash"; }
  fi
fi
git pull --ff-only --autostash || echo "git pull fehlgeschlagen, laufe mit lokalem Stand weiter"
# Zuerst fertige Clips hochladen (privat, max. 6), damit die Uploads puenktlich kommen,
# nur wenn die Einrichtung erledigt ist
if [ -f client_secret.json ] && [ -f token.json ]; then
  .venv/bin/python upload_youtube.py --limit 6 || echo "YouTube-Upload fehlgeschlagen"
fi
# TikTok-Captions (.txt) neben die Clips legen, gesperrte Clips nach nicht-posten/ verschieben
.venv/bin/python export_tiktok.py || echo "TikTok-Export fehlgeschlagen"
# Danach neue Videos clippen (fuer den naechsten Tag)
.venv/bin/python clipper.py --sources sources.txt
# Captions auch fuer die eben geschnittenen Clips anlegen
.venv/bin/python export_tiktok.py || echo "TikTok-Export fehlgeschlagen"
