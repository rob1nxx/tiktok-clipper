#!/usr/bin/env python3
"""TikTok-Captions neben die Clips legen (zum Posten am Computer ueber tiktok.com/upload).

Pro freigegebenem Clip entsteht eine gleichnamige .txt neben der MP4 mit Titel,
Beschreibung und TikTok-Hashtags. Gesperrte Clips (skip in clips.json) werden in
den Unterordner "nicht-posten" verschoben, damit sie nicht versehentlich gepostet werden.

Schon auf TikTok gepostet? Clip im Finder in den Unterordner "gepostet" seines
Videoordners ziehen. Beim naechsten Lauf wird er als gepostet markiert und steht nicht
mehr in der Sammeldatei TIKTOK-CAPTIONS.txt (die nur ungepostete Clips listet, neueste oben).

Nutzung:
  python export_tiktok.py
"""
from __future__ import annotations

import json
import re
import sys
from datetime import datetime
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent
TIKTOK_TAGS = "#TJR #trading #daytrading #fyp"
BLOCKED_DIR = "nicht-posten"
POSTED_DIR = "gepostet"  # hierhin zieht Robin Clips, die schon auf TikTok sind
HYPE_MARK = 60  # ab diesem Hype-Wert (0-100) wird ein Clip in der Sammeldatei markiert
SUMMARY = "TIKTOK-CAPTIONS.txt"  # Sammeldatei mit allen Captions, neueste oben


def strip_tags(s: str) -> str:
    s = re.sub(r"\s*#shorts\b", "", s, flags=re.IGNORECASE)
    return re.sub(r"(\s*#\w+)+\s*$", "", s).strip()  # Hashtags am Ende, kommen einheitlich unten


def caption(clip: dict) -> str:
    parts = [strip_tags(clip.get("title", ""))]
    desc = strip_tags(clip.get("description", ""))
    if desc:
        parts += ["", desc]
    parts += ["", TIKTOK_TAGS]
    return "\n".join(parts) + "\n"


def main() -> int:
    cfg = yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8")) or {}
    out_dir = Path(cfg.get("output_dir", "output"))
    out_dir = out_dir if out_dir.is_absolute() else ROOT / out_dir

    written = blocked = posted = 0
    summary: list[tuple[float, str, str]] = []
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
                summary.append((src.stat().st_mtime, f"{meta_file.parent.name}/{src.name}",
                                f"{head}{meta_file.parent.name} / {src.name}\n\n{caption(clip)}"))
        if changed:
            meta_file.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = [f"TikTok-Captions: {len(summary)} noch nicht gepostete Clips, neueste oben.",
             "Clip in tiktok.com/upload ziehen, Text darunter in die Beschreibung kopieren.",
             f"Danach den Clip in den Unterordner '{POSTED_DIR}' seines Ordners ziehen.\n"]
    day = None
    # neueste Tage oben; innerhalb eines Tages nach Ordner und Dateiname, damit Part 1 vor Part 2 steht
    for mtime, _, block in sorted(summary, key=lambda x: (-datetime.fromtimestamp(x[0]).toordinal(), x[1])):
        d = datetime.fromtimestamp(mtime).strftime("%d.%m.%Y")
        if d != day:
            lines += ["", f"######## NEU AM {d} ########", ""]
            day = d
        lines += ["=" * 60, block]
    (out_dir / SUMMARY).write_text("\n".join(lines), encoding="utf-8")
    print(f"TikTok-Captions: {written} neu, {posted} als gepostet markiert, {blocked} gesperrte Clips nach '{BLOCKED_DIR}' verschoben.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
