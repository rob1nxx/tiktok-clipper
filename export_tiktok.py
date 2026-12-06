#!/usr/bin/env python3
"""TikTok-Captions neben die Clips legen (zum Posten am Computer ueber tiktok.com/upload).

Pro freigegebenem Clip entsteht eine gleichnamige .txt neben der MP4 mit Titel,
Beschreibung und TikTok-Hashtags. Gesperrte Clips (skip in clips.json) werden in
den Unterordner "nicht-posten" verschoben, damit sie nicht versehentlich gepostet werden.

Nutzung:
  python export_tiktok.py
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent
TIKTOK_TAGS = "#TJR #trading #daytrading #fyp"
BLOCKED_DIR = "nicht-posten"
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

    written = blocked = 0
    summary: list[tuple[float, str]] = []
    for meta_file in sorted(out_dir.glob("*/clips.json")):
        meta = json.loads(meta_file.read_text(encoding="utf-8"))
        changed = False
        for clip in meta:
            src = meta_file.parent / clip["file"]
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
            if src.exists():
                summary.append((src.stat().st_mtime,
                                f"{meta_file.parent.name} / {src.name}\n\n{caption(clip)}"))
        if changed:
            meta_file.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = [f"TikTok-Captions ({len(summary)} Clips, neueste oben). Clip in tiktok.com/upload ziehen, "
             "Text darunter in die Beschreibung kopieren.\n"]
    for _, block in sorted(summary, key=lambda x: (-x[0], x[1])):
        lines += ["=" * 60, block]
    (out_dir / SUMMARY).write_text("\n".join(lines), encoding="utf-8")
    print(f"TikTok-Captions: {written} neu, {blocked} gesperrte Clips nach '{BLOCKED_DIR}' verschoben.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
