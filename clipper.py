#!/usr/bin/env python3
"""TikTok-Clipper: YouTube-Video -> Highlights -> 9:16-Clips mit Untertiteln.

Ablauf pro Video:
  1. Download mit yt-dlp
  2. Transkript mit Wort-Zeitstempeln (faster-whisper)
  3. Highlight-Auswahl mit Claude (ohne API-Key: einfache Heuristik)
  4. Schnitt mit ffmpeg: 9:16 (unscharfer Hintergrund oder Mitten-Crop) + eingebrannte Untertitel

Nutzung:
  python clipper.py https://www.youtube.com/watch?v=...      # einzelne Videos
  python clipper.py --sources sources.txt                     # Kanaele/Playlists/Videos aus Datei
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent


# --------------------------------------------------------------------------- config

def load_config(path: Path) -> dict:
    defaults = {
        "clips_per_video": 3,
        "min_clip_seconds": 20,
        "max_clip_seconds": 60,
        "latest_per_source": 2,
        "max_video_minutes": 90,
        "whisper_model": "small",
        "language": None,
        "layout": "blur",
        "caption_words": 3,
        "caption_font_size": 72,
        "claude_model": "claude-opus-5-5",
        "topic": "GTA 6",
        "hashtags": "",
        "output_dir": "output",
        "work_dir": "work",
        "state_file": "processed.txt",
    }
    if path.exists():
        defaults.update(yaml.safe_load(path.read_text(encoding="utf-8")) or {})
    return defaults


def ytdlp() -> list[str]:
    """yt-dlp-Basisbefehl, optional mit Cookies (gegen YouTubes Bot-Sperre in der Cloud)."""
    cmd = ["yt-dlp"]
    cookies = os.environ.get("YTDLP_COOKIES_FILE")
    if cookies and Path(cookies).exists() and Path(cookies).stat().st_size > 0:
        cmd += ["--cookies", cookies]
    return cmd


def capture(cmd: list[str]) -> str:
    """Befehl ausfuehren und Ausgabe zurueckgeben; bei Fehler die echte Fehlermeldung zeigen."""
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        err = [l for l in res.stderr.splitlines() if "ERROR" in l] or res.stderr.splitlines()[-3:]
        raise RuntimeError(" | ".join(err) or f"{cmd[0]} fehlgeschlagen")
    return res.stdout


def run(cmd: list[str]) -> None:
    print("+", " ".join(cmd[:6]), "..." if len(cmd) > 6 else "", flush=True)
    subprocess.run(cmd, check=True)


# --------------------------------------------------------------------------- 1. sources + download

def expand_sources(sources: list[str], latest: int) -> list[str]:
    """Kanaele/Playlists zu den neuesten Video-URLs aufloesen."""
    urls: list[str] = []
    for src in sources:
        if "watch?v=" in src or "youtu.be/" in src or "/shorts/" in src:
            urls.append(src)
            continue
        target = src.rstrip("/")
        if "/@" in target and not target.endswith(("/videos", "/streams")):
            target += "/videos"
        out = capture([*ytdlp(), "--flat-playlist", "--playlist-end", str(latest), "--print", "url", target])
        urls += [u.strip() for u in out.splitlines() if u.strip()]
    return urls


def video_id(url: str) -> str:
    m = re.search(r"(?:v=|youtu\.be/|/shorts/)([\w-]{11})", url)
    if m:  # ID direkt aus der URL, spart eine YouTube-Anfrage
        return m.group(1)
    return capture([*ytdlp(), "--print", "id", "--skip-download", url]).strip().splitlines()[-1]


def download(url: str, vid: str, work: Path, max_minutes: int) -> tuple[Path, dict]:
    work.mkdir(parents=True, exist_ok=True)
    run([
        *ytdlp(), "-f", "bv*[height<=1080][ext=mp4]+ba[ext=m4a]/b[height<=1080]/b",
        "--merge-output-format", "mp4",
        "--match-filter", f"duration < {max_minutes * 60} & !is_live",
        "--write-info-json", "-o", str(work / "%(id)s.%(ext)s"), url,
    ])
    info_file = work / f"{vid}.info.json"
    if not info_file.exists():
        raise RuntimeError("Video wurde gefiltert (zu lang oder Livestream).")
    info = json.loads(info_file.read_text(encoding="utf-8"))
    info_file.unlink()
    video = work / f"{vid}.mp4"
    if not video.exists():
        raise RuntimeError("Download fehlgeschlagen.")
    return video, info


# --------------------------------------------------------------------------- 2. transcription

@dataclass
class Word:
    start: float
    end: float
    text: str


def transcribe(video: Path, model_name: str, language: str | None) -> list[Word]:
    from faster_whisper import WhisperModel

    model = WhisperModel(model_name, device="auto", compute_type="int8")
    segments, _ = model.transcribe(str(video), language=language, word_timestamps=True, vad_filter=True)
    words: list[Word] = []
    for seg in segments:
        for w in seg.words or []:
            if w.word.strip():
                words.append(Word(w.start, w.end, w.word.strip()))
    return words


def transcript_lines(words: list[Word], every: float = 5.0) -> str:
    """Transkript in Zeilen mit Zeitstempel fuer das LLM."""
    lines, cur, t0 = [], [], None
    for w in words:
        if t0 is None:
            t0 = w.start
        cur.append(w.text)
        if w.end - t0 >= every:
            lines.append(f"[{t0:.1f}-{w.end:.1f}] {' '.join(cur)}")
            cur, t0 = [], None
    if cur and t0 is not None:
        lines.append(f"[{t0:.1f}-{words[-1].end:.1f}] {' '.join(cur)}")
    return "\n".join(lines)


# --------------------------------------------------------------------------- 3. highlights

@dataclass
class Highlight:
    start: float
    end: float
    title: str
    hook: str = ""


HIGHLIGHT_SCHEMA = {
    "type": "object",
    "properties": {
        "clips": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "start": {"type": "number"},
                    "end": {"type": "number"},
                    "title": {"type": "string"},
                    "hook": {"type": "string"},
                },
                "required": ["start", "end", "title", "hook"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["clips"],
    "additionalProperties": False,
}


def pick_highlights_claude(transcript: str, info: dict, cfg: dict) -> list[Highlight]:
    import anthropic

    client = anthropic.Anthropic()
    prompt = (
        f"Du schneidest {cfg['topic']}-Videos zu TikTok-Highlights.\n"
        f"Videotitel: {info.get('title', '')}\n"
        f"Videolaenge: {info.get('duration', 0)} Sekunden\n\n"
        f"Waehle die {cfg['clips_per_video']} staerksten Momente fuer TikTok: neue Infos, "
        "Leaks, Trailer-Details, lustige oder ueberraschende Reaktionen, starke Aussagen. "
        f"Jeder Clip muss zwischen {cfg['min_clip_seconds']} und {cfg['max_clip_seconds']} Sekunden "
        "lang sein, mit einem Satzanfang beginnen und an einem natuerlichen Satzende aufhoeren. "
        "Clips duerfen sich nicht ueberschneiden. Nutze die Zeitstempel aus dem Transkript. "
        "title: kurzer TikTok-Titel mit 1-3 Hashtags. hook: Text-Overlay fuer die ersten Sekunden "
        "(max. 6 Woerter, in der Sprache des Videos).\n\n"
        f"Transkript:\n{transcript}"
    )
    response = client.beta.messages.create(
        model=cfg["claude_model"],
        max_tokens=16000,
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        output_config={"effort": "medium", "format": {"type": "json_schema", "schema": HIGHLIGHT_SCHEMA}},
        messages=[{"role": "user", "content": prompt}],
    )
    if response.stop_reason == "refusal":
        raise RuntimeError("Claude hat die Anfrage abgelehnt.")
    text = "".join(b.text for b in response.content if b.type == "text")
    data = json.loads(text)
    return [Highlight(c["start"], c["end"], c["title"], c["hook"]) for c in data["clips"]]


def pick_highlights_heuristic(words: list[Word], cfg: dict) -> list[Highlight]:
    """Fallback ohne API-Key: Fenster mit der hoechsten Sprechdichte und den meisten Ausrufen."""
    if not words:
        return []
    length = min((cfg["min_clip_seconds"] + cfg["max_clip_seconds"]) / 2, words[-1].end - words[0].start)
    scored = []
    t = words[0].start
    while t + length <= words[-1].end + 0.01:
        inside = [w for w in words if t <= w.start < t + length]
        score = len(inside) + 5 * sum(w.text.endswith(("!", "?")) for w in inside)
        scored.append((score, t))
        t += 5
    picked: list[Highlight] = []
    for _, start in sorted(scored, reverse=True):
        if all(start + length <= h.start or start >= h.end for h in picked):
            picked.append(Highlight(start, start + length, f"{cfg['topic']} Highlight #{len(picked) + 1}"))
        if len(picked) >= cfg["clips_per_video"]:
            break
    return sorted(picked, key=lambda h: h.start)


def snap_to_words(h: Highlight, words: list[Word], cfg: dict, duration: float) -> Highlight:
    """Grenzen auf Wortgrenzen legen und Laenge begrenzen."""
    starts = [w.start for w in words if w.start >= h.start - 1.5]
    start = max(0.0, (starts[0] if starts else h.start) - 0.2)
    end = min(h.end, start + cfg["max_clip_seconds"], duration)
    ends = [w.end for w in words if start < w.end <= end + 1.5]
    end = min((ends[-1] if ends else end) + 0.3, duration)
    if end - start < cfg["min_clip_seconds"]:
        end = min(start + cfg["min_clip_seconds"], duration)
    return Highlight(start, end, h.title, h.hook)


# --------------------------------------------------------------------------- 4. render

def ass_time(t: float) -> str:
    t = max(t, 0)
    return f"{int(t // 3600)}:{int(t % 3600 // 60):02d}:{t % 60:05.2f}"


def ass_escape(s: str) -> str:
    return s.replace("\\", "").replace("{", "(").replace("}", ")").replace("\n", " ")


def write_ass(words: list[Word], h: Highlight, path: Path, cfg: dict) -> None:
    fs = cfg["caption_font_size"]
    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Cap,DejaVu Sans,{fs},&H0000E5FF,&H00FFFFFF,&H00000000,&H64000000,-1,0,0,0,100,100,0,0,1,6,2,2,60,60,520,1
Style: Hook,DejaVu Sans,{int(fs * 0.9)},&H0000E5FF,&H0000E5FF,&H00000000,&H64000000,-1,0,0,0,100,100,0,0,1,7,2,8,60,60,260,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    lines = []
    if h.hook:
        lines.append(f"Dialogue: 1,{ass_time(0)},{ass_time(3.0)},Hook,,0,0,0,,{ass_escape(h.hook.upper())}")
    clip_words = [w for w in words if w.start >= h.start and w.end <= h.end + 0.3]
    n = max(1, cfg["caption_words"])
    for i in range(0, len(clip_words), n):
        chunk = clip_words[i:i + n]
        start = chunk[0].start - h.start
        end = (clip_words[i + n].start if i + n < len(clip_words) else chunk[-1].end) - h.start
        # Karaoke-Effekt: aktuelles Wort wird gelb
        parts = []
        for w in chunk:
            dur_cs = max(1, int(round((w.end - w.start) * 100)))
            parts.append(f"{{\\k{dur_cs}}}{ass_escape(w.text.upper())}")
        lines.append(f"Dialogue: 0,{ass_time(start)},{ass_time(end)},Cap,,0,0,0,,{' '.join(parts)}")
    path.write_text(header + "\n".join(lines) + "\n", encoding="utf-8")


def render(video: Path, h: Highlight, ass: Path, out: Path, layout: str) -> None:
    sub = "subtitles=" + str(ass).replace("\\", "/").replace(":", "\\:")
    if layout == "crop":
        vf = f"crop=ih*9/16:ih,scale=1080:1920,{sub}"
        filters = ["-vf", vf]
    else:  # blur: ganzes Bild in der Mitte, unscharfer Hintergrund
        fc = (
            "[0:v]split=2[bg][fg];"
            "[bg]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,boxblur=25:5[bgb];"
            "[fg]scale=1080:-2[fgs];"
            f"[bgb][fgs]overlay=(W-w)/2:(H-h)/2,{sub}[v]"
        )
        filters = ["-filter_complex", fc, "-map", "[v]", "-map", "0:a?"]
    run([
        "ffmpeg", "-y", "-loglevel", "error", "-ss", f"{h.start:.2f}", "-to", f"{h.end:.2f}",
        "-i", str(video), *filters,
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "160k", "-r", "30", "-movflags", "+faststart", str(out),
    ])


def slug(s: str) -> str:
    return re.sub(r"[^a-zA-Z0-9]+", "-", s).strip("-").lower()[:50] or "clip"


# --------------------------------------------------------------------------- main

def process(url: str, vid: str, cfg: dict) -> list[Path]:
    work = ROOT / cfg["work_dir"]
    video, info = download(url, vid, work, cfg["max_video_minutes"])
    print(f"Transkribiere: {info.get('title')}", flush=True)
    words = transcribe(video, cfg["whisper_model"], cfg["language"])
    if not words:
        video.unlink(missing_ok=True)
        raise RuntimeError("Keine Sprache im Video erkannt, Highlights brauchen ein Transkript.")
    duration = float(info.get("duration") or words[-1].end)

    if os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"):
        highlights = pick_highlights_claude(transcript_lines(words), info, cfg)
    else:
        print("Kein ANTHROPIC_API_KEY gesetzt, nutze einfache Heuristik.", flush=True)
        highlights = pick_highlights_heuristic(words, cfg)

    out_dir = ROOT / cfg["output_dir"] / f"{slug(info.get('title', ''))}-{info['id']}"
    out_dir.mkdir(parents=True, exist_ok=True)
    made, meta = [], []
    for i, h in enumerate(highlights[: cfg["clips_per_video"]], 1):
        h = snap_to_words(h, words, cfg, duration)
        for tag in cfg["hashtags"].split():
            if tag.lower() not in h.title.lower():
                h.title = f"{h.title} {tag}"
        ass = work / f"{info['id']}_{i}.ass"
        write_ass(words, h, ass, cfg)
        out = out_dir / f"{i:02d}-{slug(h.title)}.mp4"
        render(video, h, ass, out, cfg["layout"])
        made.append(out)
        meta.append({"file": out.name, "start": round(h.start, 2), "end": round(h.end, 2),
                     "title": h.title, "hook": h.hook, "source": info.get("webpage_url", url)})
    (out_dir / "clips.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    video.unlink(missing_ok=True)
    return made


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("urls", nargs="*", help="YouTube-Video-, Kanal- oder Playlist-URLs")
    ap.add_argument("--sources", type=Path, help="Datei mit einer URL pro Zeile")
    ap.add_argument("--config", type=Path, default=ROOT / "config.yaml")
    ap.add_argument("--force", action="store_true", help="auch bereits verarbeitete Videos clippen")
    args = ap.parse_args()
    cfg = load_config(args.config)

    sources = list(args.urls)
    if args.sources and args.sources.exists():
        sources += [l.strip() for l in args.sources.read_text(encoding="utf-8").splitlines()
                    if l.strip() and not l.strip().startswith("#")]
    if not sources:
        ap.error("Keine URLs angegeben (Argumente oder --sources).")

    state = ROOT / cfg["state_file"]
    done = set(state.read_text().split()) if state.exists() else set()
    failures = new = 0
    for url in expand_sources(sources, cfg["latest_per_source"]):
        try:
            vid = video_id(url)
            if vid in done and not args.force:
                print(f"Schon verarbeitet: {vid}")
                continue
            clips = process(url, vid, cfg)
            print(f"{len(clips)} Clips erstellt fuer {vid}", flush=True)
            done.add(vid)
            new += 1
            state.write_text("\n".join(sorted(done)) + "\n")
        except Exception as e:  # ein kaputtes Video soll nicht den ganzen Lauf stoppen
            failures += 1
            print(f"FEHLER bei {url}: {e}", file=sys.stderr, flush=True)
    return 1 if failures and not new else 0


if __name__ == "__main__":
    sys.exit(main())
