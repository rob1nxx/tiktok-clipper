#!/usr/bin/env python3
"""Fertige Clips als YouTube-Shorts hochladen (privat oder oeffentlich, youtube_privacy in config.yaml).

Einmalige Einrichtung: siehe README, Abschnitt "YouTube-Upload".
  - client_secret.json (OAuth-Client vom Typ "Desktop-App") neben dieses Skript legen
  - beim ersten Start oeffnet sich der Browser zum Google-Login, danach wird token.json gespeichert

Nutzung:
  python upload_youtube.py            # alle noch nicht hochgeladenen Clips
  python upload_youtube.py --limit 3  # hoechstens 3 Clips
Standard ist privat (im YouTube Studio pruefen und selbst freischalten). Mit youtube_privacy: public
gehen sie direkt live: dann die Links innerhalb von 30 Minuten bei Content Rewards einreichen.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import yaml
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaFileUpload

ROOT = Path(__file__).resolve().parent
SCOPES = ["https://www.googleapis.com/auth/youtube.upload"]
SECRET = ROOT / "client_secret.json"
TOKEN = ROOT / "token.json"
STATE = ROOT / "uploaded_youtube.json"


def youtube():
    creds = Credentials.from_authorized_user_file(str(TOKEN), SCOPES) if TOKEN.exists() else None
    if creds and creds.expired and creds.refresh_token:
        try:
            creds.refresh(Request())
        except Exception:
            creds = None
    if not creds or not creds.valid:
        if not SECRET.exists():
            sys.exit(f"client_secret.json fehlt in {ROOT}. Siehe README, Abschnitt YouTube-Upload.")
        if not sys.stdin.isatty() and not TOKEN.exists():
            sys.exit("Erster Login muss einmal von Hand im Terminal laufen: python upload_youtube.py")
        creds = InstalledAppFlow.from_client_secrets_file(str(SECRET), SCOPES).run_local_server(port=0)
    TOKEN.write_text(creds.to_json())
    return build("youtube", "v3", credentials=creds)


def clip_key(path: Path) -> str:
    folder = path.parent
    if folder.name in ("gepostet", "nicht-posten"):
        folder = folder.parent
    return f"{folder.name}/{path.name}"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=6, help="max. Uploads pro Lauf (YouTube-Tageskontingent)")
    args = ap.parse_args()

    cfg = yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8")) or {}
    out_dir = Path(cfg.get("output_dir", "output"))
    out_dir = out_dir if out_dir.is_absolute() else ROOT / out_dir
    hashtags = cfg.get("hashtags", "")
    privacy = cfg.get("youtube_privacy", "private")
    if privacy not in ("private", "public", "unlisted"):
        privacy = "private"
    done: dict = json.loads(STATE.read_text()) if STATE.exists() else {}
    # Clips koennen in Unterordner (gepostet/) wandern: per "Videoordner/Dateiname" vergleichen
    done_keys = {clip_key(Path(k)) for k in done}

    todo = []
    for meta_file in sorted(out_dir.glob("*/clips.json")):
        for clip in json.loads(meta_file.read_text(encoding="utf-8")):
            path = meta_file.parent / clip["file"]
            if clip.get("skip"):  # z. B. Inhalte, die nicht zu den Kampagnenregeln passen
                continue
            if path.exists() and clip_key(path) not in done_keys:
                todo.append((path, clip))
    if not todo:
        print("Keine neuen Clips zum Hochladen.")
        return 0

    # Teile einer Storyline gehoeren zusammen: in Reihenfolge und am selben Tag hochladen
    groups: list[list] = []
    by_series: dict[str, list] = {}
    for item in todo:
        sid = item[1].get("series_id")
        if sid:
            key = f"{item[0].parent}/{sid}"
            if key not in by_series:
                by_series[key] = []
                groups.append(by_series[key])
            by_series[key].append(item)
        else:
            groups.append([item])
    todo = []
    for g in groups:
        g.sort(key=lambda it: it[1].get("part", 0))
        if len(todo) + len(g) <= args.limit or (not todo and len(g) > args.limit):
            todo += g  # eine Serie nur aufteilen, wenn sie allein groesser als das Limit ist

    yt = youtube()
    for path, clip in todo[: args.limit]:
        title = clip["title"] if "#shorts" in clip["title"].lower() else f"{clip['title']} #Shorts"
        body = {
            "snippet": {
                "title": title[:100],
                "description": (clip.get("description") or f"{clip['title']}\n\n{hashtags}").strip() + " #Shorts",
                "tags": [t.lstrip("#") for t in hashtags.split()],
                "categoryId": "22",
            },
            "status": {"privacyStatus": privacy, "selfDeclaredMadeForKids": False},
        }
        try:
            req = yt.videos().insert(part="snippet,status", body=body,
                                     media_body=MediaFileUpload(str(path), chunksize=-1, resumable=True))
            resp = None
            while resp is None:
                _, resp = req.next_chunk()
        except HttpError as e:
            if "quota" in str(e).lower() or "uploadLimitExceeded" in str(e):
                print("YouTube-Tageslimit erreicht, der Rest folgt beim naechsten Lauf.")
                break
            print(f"FEHLER bei {path.name}: {e}", file=sys.stderr)
            continue
        url = f"https://youtube.com/shorts/{resp['id']}"
        done[str(path)] = url
        done_keys.add(clip_key(path))
        STATE.write_text(json.dumps(done, indent=2))
        print(f"Hochgeladen ({privacy}): {path.name} -> {url}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
