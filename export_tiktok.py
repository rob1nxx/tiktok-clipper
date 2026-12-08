#!/usr/bin/env python3
"""TikTok-Captions neben die Clips legen (zum Posten am Computer ueber tiktok.com/upload).

Pro freigegebenem Clip entsteht eine gleichnamige .txt neben der MP4 mit Titel,
Beschreibung und TikTok-Hashtags. Gesperrte Clips (skip in clips.json) werden in
den Unterordner "nicht-posten" verschoben, damit sie nicht versehentlich gepostet werden.

Schon auf TikTok gepostet? Clip im Finder in den Unterordner "gepostet" seines
Videoordners ziehen. Beim naechsten Lauf wird er als gepostet markiert und steht nicht
mehr in der Sammeldatei TIKTOK-CAPTIONS.txt. Die Sammeldatei ist ein Posting-Plan: hoechstens
3 Clips pro Tag zu festen Uhrzeiten (tiktok_post_times in config.yaml), gehypteste zuerst,
Serien-Teile nacheinander am selben Tag. Viele Clips auf einmal stuft TikTok als Spam ein.

Nutzung:
  python export_tiktok.py
"""
from __future__ import annotations

import json
import re
import sys
from datetime import datetime, timedelta
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent
TIKTOK_TAGS = "#TJR #trading #daytrading #fyp"
BLOCKED_DIR = "nicht-posten"
POSTED_DIR = "gepostet"  # hierhin zieht Robin Clips, die schon auf TikTok sind
HYPE_MARK = 60  # ab diesem Hype-Wert (0-100) wird ein Clip in der Sammeldatei markiert
SUMMARY = "TIKTOK-CAPTIONS.txt"  # Sammeldatei: Posting-Plan mit Captions
POST_TIMES = ["12:00", "17:00", "21:00"]  # Standard-Uhrzeiten, ueberschreibbar per tiktok_post_times
WEEKDAYS = ["Mo", "Di", "Mi", "Do", "Fr", "Sa", "So"]


def strip_tags(s: str) -> str:
    s = re.sub(r"\s*#shorts\b", "", s, flags=re.IGNORECASE)
    return re.sub(r"(\s*#\w+)+\s*$", "", s).strip()  # Hashtags am Ende, kommen einheitlich unten


def caption(clip: dict) -> str:
    parts = [strip_tags(clip.get("title", ""))]
    desc = strip_tags(clip.get("description", ""))
    if desc:
        parts += ["", desc]
    if clip.get("series_id") and clip.get("part", 0) < clip.get("parts", 0):
        parts += ["", f"Part {clip['part'] + 1} drops later today, follow so you don't miss it"]
    parts += ["", TIKTOK_TAGS]
    return "\n".join(parts) + "\n"


def slots(times: list[str], start: datetime):
    """Endlose Folge der naechsten Posting-Zeitpunkte ab jetzt."""
    day = start.replace(hour=0, minute=0, second=0, microsecond=0)
    while True:
        for t in sorted(times):
            h, m = (int(x) for x in t.split(":"))
            slot = day.replace(hour=h, minute=m)
            if slot > start:
                yield slot
        day += timedelta(days=1)


def main() -> int:
    cfg = yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8")) or {}
    out_dir = Path(cfg.get("output_dir", "output"))
    out_dir = out_dir if out_dir.is_absolute() else ROOT / out_dir

    written = blocked = posted = 0
    summary: list[dict] = []
    # versehentlich mit verschobene clips.json zurueckholen (sonst findet der Upload die Clips nicht)
    for stray in out_dir.glob(f"*/{POSTED_DIR}/clips.json"):
        home = stray.parent.parent / "clips.json"
        if not home.exists():
            stray.replace(home)
            print(f"clips.json in {home.parent.name} zurueckgelegt (nur .mp4/.txt verschieben).")
    for meta_file in sorted(out_dir.glob("*/clips.json")):
        meta = json.loads(meta_file.read_text(encoding="utf-8"))
        changed = False
        (meta_file.parent / POSTED_DIR).mkdir(exist_ok=True)
        for clip in meta:
            src = meta_file.parent / clip["file"]
            moved = meta_file.parent / POSTED_DIR / src.name
            if not clip.get("skip") and not clip.get("tiktok_posted") and moved.exists():
                old_txt = src.with_suffix(".txt")
                if old_txt.exists():
                    old_txt.replace(moved.with_suffix(".txt"))
                clip["file"] = f"{POSTED_DIR}/{src.name}"
                clip["tiktok_posted"] = True
                src, changed = moved, True
                posted += 1
            if clip.get("skip"):
                if src.exists() and src.parent.name != BLOCKED_DIR:
                    dest = meta_file.parent / BLOCKED_DIR / src.name
                    dest.parent.mkdir(exist_ok=True)
                    src.replace(dest)
                    src.with_suffix(".txt").unlink(missing_ok=True)
                    clip["file"] = f"{BLOCKED_DIR}/{src.name}"
                    changed = True
                    blocked += 1
                continue
            txt = src.with_suffix(".txt")
            if src.exists() and not txt.exists():
                txt.write_text(caption(clip), encoding="utf-8")
                written += 1
            if src.exists() and not clip.get("tiktok_posted"):
                tags = []
                if clip.get("hype", 0) >= HYPE_MARK:
                    tags.append(f"HYPE {clip['hype']}")
                if clip.get("series_id"):
                    tags.append(f"SERIE Part {clip.get('part')}/{clip.get('parts')}, in Reihenfolge posten")
                head = f"[{' | '.join(tags)}] " if tags else ""
                summary.append({"group": f"{meta_file.parent.name}/{clip.get('series_id') or src.name}",
                                "key": f"{meta_file.parent.name}/{src.name}", "part": clip.get("part", 0),
                                "hype": clip.get("hype", 0), "mtime": src.stat().st_mtime,
                                "block": f"{head}{meta_file.parent.name} / {src.name}\n\n{caption(clip)}"})
        if changed:
            meta_file.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    # Gruppen (Serie = eine Gruppe) nach Hype, dann neueste zuerst; Teile in Reihenfolge
    groups: dict[str, list[dict]] = {}
    for item in summary:
        groups.setdefault(item["group"], []).append(item)
    order = sorted(groups.values(), key=lambda g: (-max(i["hype"] for i in g), -max(i["mtime"] for i in g)))
    times = cfg.get("tiktok_post_times") or POST_TIMES
    per_day = len(times)
    lines = [f"TikTok-Posting-Plan: {len(summary)} noch nicht gepostete Clips, hoechstens {per_day} pro Tag.",
             "Nicht alle auf einmal posten: TikTok zeigt pro Schwung nur die ersten paar Videos.",
             "Am einfachsten alle beim Hochladen mit 'Zeitplan' auf die angegebene Uhrzeit einplanen.",
             "Clip in tiktok.com/upload ziehen, Text darunter in die Beschreibung kopieren.",
             f"Danach nur die .mp4 und .txt in den Unterordner '{POSTED_DIR}' seines Ordners ziehen.",
             "In der ersten Stunde nach dem Posten auf Kommentare antworten.\n"]
    gen, day = slots(times, datetime.now()), None
    for g in order:
        g.sort(key=lambda i: (i["part"], i["key"]))
        for item in g:
            slot = next(gen)
            # eine Serie nicht ueber Mitternacht reissen: lieber am naechsten Tag komplett
            if item is g[0] and len(g) > 1:
                while True:
                    probe = [slot]
                    tmp = slots(times, slot)
                    probe += [next(tmp) for _ in range(len(g) - 1)]
                    if probe[-1].date() == slot.date() or len(g) > per_day:
                        break
                    slot = next(gen)
            d = f"{WEEKDAYS[slot.weekday()]} {slot:%d.%m.}"
            if d != day:
                lines += ["", f"######## POSTEN AM {d} ########", ""]
                day = d
            lines += ["=" * 60, f"UM {slot:%H:%M} UHR", item["block"]]
    (out_dir / SUMMARY).write_text("\n".join(lines), encoding="utf-8")
    print(f"TikTok-Captions: {written} neu, {posted} als gepostet markiert, {blocked} gesperrte Clips nach '{BLOCKED_DIR}' verschoben.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
