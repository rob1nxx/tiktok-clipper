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
from dataclasses import dataclass, replace
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent


# --------------------------------------------------------------------------- config

def default_font() -> str:
    """Schrift, die auf dem jeweiligen System sicher installiert ist."""
    return "DejaVu Sans" if sys.platform.startswith("linux") else "Arial"


def load_config(path: Path) -> dict:
    defaults = {
        "clips_per_video": 3,
        "min_clip_seconds": 20,
        "max_clip_seconds": 60,
        "latest_per_source": 2,
        "max_video_minutes": 90,
        # Lange Videos (Kick-VODs, YouTube ueber max_video_minutes): nur einen Ausschnitt nehmen
        "long_video_max_minutes": 300,
        "long_video_section_start_minutes": 10,
        "long_video_section_minutes": 60,
        "score_weights": None,       # Gewichte fuers Highlight-Scoring, siehe DEFAULT_WEIGHTS
        "series_enabled": True,      # lange starke Strecken als mehrteilige Storyline schneiden
        "series_max_parts": 3,
        "series_per_video": 2,       # wie viele Storylines (Part 1/2/3) pro Video hoechstens
        "skip_title_words": [],      # Videos mit diesen Woertern im Titel nicht clippen
        "whisper_model": "small",
        "language": None,
        "layout": "blur",
        "caption_words": 3,
        "caption_font_size": 72,
        "caption_font": default_font(),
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
    cmd = [sys.executable, "-m", "yt_dlp"]  # funktioniert auch ohne aktivierte venv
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


def run(cmd: list[str], timeout: float | None = None) -> None:
    print("+", " ".join(map(str, cmd[:6])), "..." if len(cmd) > 6 else "", flush=True)
    subprocess.run(cmd, check=True, timeout=timeout)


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
        if is_kick(target) and "/videos" not in target:
            target += "/videos"  # Kanal -> VODs (der Kanal selbst ist nur der Livestream)
        out = capture([*ytdlp(), "--flat-playlist", "--playlist-end", str(latest), "--print", "url", target])
        # yt-dlp haengt bei Kick "#__youtubedl_smuggle=..." an, das brauchen wir nicht
        urls += [u.strip().split("#")[0] for u in out.splitlines() if u.strip()]
    return urls


def is_gambling(title: str, cfg: dict) -> bool:
    words = cfg.get("skip_title_words") or []
    t = title.lower()
    return any(w.lower() in t for w in words)


def is_kick(url: str) -> bool:
    return "kick.com/" in url


def video_id(url: str) -> str:
    k = re.search(r"kick\.com/[^/]+/videos/([0-9a-f-]{36})", url)
    if k:
        return "kick-" + k.group(1)
    m = re.search(r"(?:v=|youtu\.be/|/shorts/)([\w-]{11})", url)
    if m:  # ID direkt aus der URL, spart eine YouTube-Anfrage
        return m.group(1)
    return capture([*ytdlp(), "--print", "id", "--skip-download", url]).strip().splitlines()[-1]


def download(url: str, vid: str, work: Path, max_minutes: int,
             section: tuple[float, float] | None = None) -> tuple[Path, dict]:
    """Video laden; mit section=(start, ende) in Sekunden nur diesen Ausschnitt (lange Streams)."""
    work.mkdir(parents=True, exist_ok=True)
    if is_kick(url):
        return download_kick(url, vid, work, max_minutes, section)
    # Lange Videos: ganz laden (yt-dlps eigener Downloader ist schnell, --download-sections ueber
    # ffmpeg wird von YouTube stark gedrosselt), in 720p, und den Ausschnitt danach lokal schneiden.
    height = 720 if section else 1080
    name = f"{vid}.full" if section else vid
    run([
        *ytdlp(), "-f", f"bv*[height<={height}][ext=mp4]+ba[ext=m4a]/b[height<={height}]/b",
        "--merge-output-format", "mp4",
        "--match-filter", f"duration < {max_minutes * 60} & !is_live",
        "--write-info-json", "-o", str(work / f"{name}.%(ext)s"), url,
    ], timeout=45 * 60)  # nie laenger als 45 Minuten an einem Download haengen
    if section:
        full = work / f"{vid}.full.mp4"
        if full.exists():
            # -ss/-to vor -i: Zeiten beziehen sich auf das ganze Video
            run(["ffmpeg", "-y", "-loglevel", "error", "-ss", f"{section[0]:.0f}", "-to", f"{section[1]:.0f}",
                 "-i", str(full), "-c", "copy", "-avoid_negative_ts", "make_zero", str(work / f"{vid}.mp4")])
            full.unlink()
        fi = work / f"{vid}.full.info.json"
        if fi.exists():
            fi.replace(work / f"{vid}.info.json")
    info_file = work / f"{vid}.info.json"
    if not info_file.exists():
        raise RuntimeError("Video wurde gefiltert (zu lang oder Livestream).")
    info = json.loads(info_file.read_text(encoding="utf-8"))
    info_file.unlink()
    video = work / f"{vid}.mp4"
    if not video.exists():
        raise RuntimeError("Download fehlgeschlagen.")
    return video, info


def download_kick(url: str, vid: str, work: Path, max_minutes: int,
                  section: tuple[float, float] | None) -> tuple[Path, dict]:
    """Kick-VOD laden. Kicks Playlist ist vom Typ EVENT ohne ENDLIST, ffmpeg haelt sie fuer live
    und springt ans Ende. Daher eine eigene Playlist nur mit den gewuenschten Segmenten bauen."""
    import urllib.request

    info = json.loads(capture([*ytdlp(), "-j", "-f", "b[height<=1080]/b", url]))
    if info.get("is_live") or (info.get("duration") or 0) >= max_minutes * 60:
        raise RuntimeError("Video wurde gefiltert (zu lang oder Livestream).")
    req = urllib.request.Request(info["url"], headers={"User-Agent": "Mozilla/5.0"})
    playlist = urllib.request.urlopen(req, timeout=60).read().decode("utf-8")
    base = info["url"].rsplit("/", 1)[0] + "/"
    lo, hi = section or (0.0, float("inf"))
    out_lines = ["#EXTM3U", "#EXT-X-VERSION:3", "#EXT-X-PLAYLIST-TYPE:VOD", "#EXT-X-TARGETDURATION:15"]
    t, dur, n = 0.0, None, 0
    for line in playlist.splitlines():
        line = line.strip()
        if line.startswith("#EXTINF:"):
            dur = float(line[8:].split(",")[0])
        elif line and not line.startswith("#") and dur is not None:
            if t + dur > lo and t < hi:
                seg = line if line.startswith("http") else base + line
                out_lines += [f"#EXTINF:{dur:.3f},", seg]
                n += 1
            t += dur
            dur = None
    if not n:
        raise RuntimeError("Kick-VOD: keine Segmente im gewuenschten Ausschnitt.")
    m3u8 = work / f"{vid}.m3u8"
    m3u8.write_text("\n".join(out_lines + ["#EXT-X-ENDLIST", ""]), encoding="utf-8")
    video = work / f"{vid}.mp4"
    run(["ffmpeg", "-y", "-loglevel", "error", "-protocol_whitelist", "file,http,https,tcp,tls,crypto",
         "-i", str(m3u8), "-c", "copy", "-bsf:a", "aac_adtstoasc", "-movflags", "+faststart", str(video)])
    m3u8.unlink(missing_ok=True)
    info.setdefault("webpage_url", url)
    info["id"] = vid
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
    description: str = ""
    series_id: str = ""   # Teile einer Storyline teilen sich die ID
    part: int = 0
    parts: int = 0
    reason: str = ""      # warum der Moment gewaehlt wurde (Scoring)
    hype: int = 0         # 0-100: wie gehypt der Moment im Vergleich zum restlichen Video ist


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


# --------------------------------------------------------------------------- 3b. scoring (ohne API-Key)

EXCITED_WORDS = {"bro", "insane", "crazy", "lets", "let's", "go", "oh", "wow", "dude", "holy", "what",
                 "no", "yes", "boom", "huge", "massive", "unbelievable", "wild", "omg", "god"}
DEFAULT_WEIGHTS = {"heatmap": 4.0, "chat": 2.0, "audio": 2.5, "speech": 0.5, "excitement": 2.0}


def _robust_z(x):
    import numpy as np

    x = np.asarray(x, dtype=float)
    med = np.median(x)
    mad = np.median(np.abs(x - med)) * 1.4826
    if mad < 1e-9:
        mad = x.std() or 1.0
    return np.clip((x - med) / mad, -3, 5)


def _smooth(x, k: int):
    import numpy as np

    if k <= 1:
        return np.asarray(x, dtype=float)
    return np.convolve(x, np.ones(k) / k, mode="same")


def loudness_per_second(video: Path, n: int):
    """Lautheit (RMS in dB) pro Sekunde; Spitzen = Lachen, Schreien, Aufregung."""
    import numpy as np

    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(video), "-vn", "-ac", "1", "-ar", "8000",
                          "-f", "s16le", "-"], capture_output=True).stdout
    a = np.frombuffer(raw, dtype=np.int16).astype(np.float32)
    out = np.full(n, -90.0)
    for s in range(min(n, len(a) // 8000)):
        seg = a[s * 8000:(s + 1) * 8000]
        out[s] = 20 * np.log10(np.sqrt(np.mean(seg ** 2)) + 1e-6)
    return out


def heatmap_per_second(info: dict, n: int, offset: float):
    """YouTube 'Meistgesehen'-Kurve (info['heatmap']) auf Sekunden des geladenen Ausschnitts."""
    import numpy as np

    hm = info.get("heatmap") or []
    if not hm:
        return None
    out = np.zeros(n)
    for seg in hm:
        a, b = int(seg["start_time"] - offset), int(seg["end_time"] - offset) + 1
        a, b = max(a, 0), min(b, n)
        if a < b:
            out[a:b] = seg.get("value", 0)
    return out if out.any() else None


def kick_chat_per_second(info: dict, n: int, offset: float, step: int = 15):
    """Kick-Chat-Aktivitaet (Nachrichten pro Sekunde) waehrend des VODs, alle `step` Sekunden abgetastet."""
    import datetime as dt
    import urllib.request

    import numpy as np

    chan, ts = info.get("channel_id"), info.get("timestamp")
    if not chan or not ts:
        return None
    out = np.zeros(n)
    ua = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"
    for t in range(0, n, step):
        start = dt.datetime.fromtimestamp(ts + offset + t, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
        req = urllib.request.Request(f"https://kick.com/api/v2/channels/{chan}/messages?start_time={start}",
                                     headers={"User-Agent": ua, "Accept": "application/json"})
        try:
            msgs = json.loads(urllib.request.urlopen(req, timeout=10).read())["data"]["messages"]
        except Exception:
            return None if t == 0 else out  # ohne Chat weiter, wenn schon der erste Abruf scheitert
        if len(msgs) >= 2:
            times = [dt.datetime.fromisoformat(m["created_at"].replace("Z", "+00:00")).timestamp() for m in msgs]
            rate = len(msgs) / max(1.0, max(times) - min(times))
        else:
            rate = len(msgs) / step
        out[t:t + step] = rate
    return out


def speech_per_second(words: list[Word], n: int):
    import numpy as np

    wps, exc = np.zeros(n), np.zeros(n)
    for w in words:
        s = int(w.start)
        if 0 <= s < n:
            wps[s] += 1
            t = w.text.lower().strip(".,!?\"'")
            exc[s] += (2 if w.text.endswith("!") else 0) + (1 if w.text.endswith("?") else 0) + (1 if t in EXCITED_WORDS else 0)
    return wps, exc


def score_timeline(video: Path, words: list[Word], info: dict, offset: float, duration: float, cfg: dict):
    """Score pro Sekunde aus Heatmap, Chat, Lautheit, Sprechtempo und Ausrufen (gewichtet, robuste z-Werte)."""
    import numpy as np

    n = int(duration) + 1
    weights = {**DEFAULT_WEIGHTS, **(cfg.get("score_weights") or {})}
    wps, exc = speech_per_second(words, n)
    signals = {
        "heatmap": heatmap_per_second(info, n, offset),
        "chat": kick_chat_per_second(info, n, offset) if "kick.com" in str(info.get("webpage_url", "")) else None,
        "audio": _smooth(loudness_per_second(video, n), 3),
        "speech": _smooth(wps, 5),
        "excitement": _smooth(exc, 5),
    }
    parts = {k: weights[k] * _robust_z(v) for k, v in signals.items() if v is not None and weights.get(k)}
    total = sum(parts.values()) if parts else np.zeros(n)
    # Stille (keine Woerter in der Naehe) ist fuer Clips wertlos
    total = np.where(_smooth(wps, 7) < 0.3, total - 3, total)
    return total, parts


SIGNAL_LABELS = {"heatmap": "oft wiederholt (YouTube)", "chat": "Chat explodiert", "audio": "laut/aufgeregt",
                 "speech": "schnelles Reden", "excitement": "Ausrufe"}


def _reason(parts: dict, a: int, b: int) -> str:
    means = sorted(((float(v[a:b].mean()), k) for k, v in parts.items()), reverse=True)
    return ", ".join(f"{SIGNAL_LABELS[k]} ({m:+.1f})" for m, k in means[:2] if m > 0.2) or "solide"


def pick_highlights_scored(video: Path, words: list[Word], info: dict, offset: float, duration: float,
                           cfg: dict) -> list[Highlight]:
    """Beste Momente nach Score; optional eine mehrteilige Serie fuer laengere zusammenhaengende Strecken."""
    import math

    import numpy as np

    total, parts = score_timeline(video, words, info, offset, duration, cfg)
    n = len(total)
    L = int(min((cfg["min_clip_seconds"] + cfg["max_clip_seconds"]) / 2, n))
    if L < 5:
        return []
    win = np.convolve(total, np.ones(L) / L, mode="valid")  # win[t] = Mittel ueber [t, t+L)

    taken: list[tuple[int, int]] = []
    highlights: list[Highlight] = []
    slots = cfg["clips_per_video"]
    base, top = float(np.median(win)), float(win.max())

    def hype(a: int, b: int) -> int:
        """Hype 0-100: 100 = staerkster Moment des Videos, 0 = durchschnittliche Stelle."""
        m = float(total[a:b].mean())
        return int(round(100 * min(max((m - base) / max(top - base, 1e-6), 0.0), 1.0)))

    # Serien: um die gehyptesten Stellen herum eine Storyline bauen (Aufbau -> Hoehepunkt -> Reaktion)
    max_parts = int(cfg.get("series_max_parts", 3))
    if cfg.get("series_enabled", True) and max_parts >= 2:
        sm = _smooth(total, 15)
        peak_thr = np.quantile(sm, 0.80)   # nur echte Hype-Spitzen werden zur Serie
        keep_thr = np.quantile(sm, 0.55)   # solange es spannend bleibt, weiter mitnehmen
        min_len = max(2 * L, 2 * cfg["min_clip_seconds"])
        max_len = max_parts * cfg["max_clip_seconds"]
        used = np.zeros(n, dtype=bool)
        for _ in range(int(cfg.get("series_per_video", 1))):
            if slots <= 0:
                break
            masked = np.where(used, -np.inf, sm)
            peak = int(np.argmax(masked))
            if not np.isfinite(masked[peak]) or masked[peak] < peak_thr:
                break
            a, b = peak, peak + 1
            while b - a < max_len:
                left = sm[a - 1] if a > 0 and not used[a - 1] else -np.inf
                right = sm[b] if b < n and not used[b] else -np.inf
                if max(left, right) == -np.inf or (b - a >= min_len and max(left, right) < keep_thr):
                    break
                if left >= right:
                    a -= 1
                else:
                    b += 1
            if b - a < min_len:
                used[max(0, a - 30):b + 30] = True
                continue
            k = max(2, min(max_parts, math.ceil((b - a) / cfg["max_clip_seconds"])))
            step = (b - a) / k
            sid = f"s{a}"
            for p in range(k):
                s, e = a + p * step, a + (p + 1) * step
                highlights.append(Highlight(s, e, f"{cfg['topic']} Story", series_id=sid, part=p + 1, parts=k,
                                            reason=_reason(parts, int(s), int(e)), hype=hype(int(s), int(e))))
            taken.append((a, b))
            used[max(0, a - 30):b + 30] = True
            slots -= 1
            print(f"Serie {sid}: {k} Teile ab {a // 60}:{a % 60:02d}, Hype {hype(a, b)} ({_reason(parts, a, b)})",
                  flush=True)

    cands: list[Highlight] = []
    for t in np.argsort(win)[::-1]:
        if len(cands) >= max(8, slots * 3) or slots <= 0:
            break
        t = int(t)
        if any(t < e + 5 and t + L > s - 5 for s, e in taken):
            continue
        taken.append((t, t + L))
        cands.append(Highlight(t, t + L, f"{cfg['topic']} Highlight", reason=_reason(parts, t, t + L),
                               hype=hype(t, t + L)))
        print(f"Kandidat {t // 60}:{t % 60:02d} Hype {cands[-1].hype}: {cands[-1].reason}", flush=True)
    picked = select_with_claude_cli(cands, words, info, cfg, slots) if slots > 0 else []
    highlights += [cands[i] for i in picked] if picked else cands[:max(slots, 0)]
    return sorted(highlights, key=lambda h: h.start)


def select_with_claude_cli(cands: list[Highlight], words: list[Word], info: dict, cfg: dict,
                           k: int) -> list[int] | None:
    """Aus den Score-Kandidaten die besten k per lokalem Claude-CLI waehlen (falls angemeldet)."""
    import shutil

    exe = shutil.which("claude")
    if not exe or len(cands) <= k:
        return None
    lines = []
    for i, c in enumerate(cands):
        text = " ".join(w.text for w in words if c.start <= w.start < c.end)
        lines.append(f"[{i}] (hype {c.hype}/100: {c.reason}) {text[:1200]}")
    prompt = (f"Pick the {k} best moments for TikTok/Shorts clips from this {cfg['topic']} video "
              f"('{info.get('title', '')}'). Rules: {cfg['topic']} is in the clip, never shows {cfg['topic']} "
              "negatively, understandable on its own, strong first sentence, no slurs, no gambling. "
              "Prefer the most hyped moments (high hype score: replayed, loud, excited reactions).\n\n"
              + "\n\n".join(lines) + f"\n\nReturn ONLY a JSON list of {k} indices, best first, e.g. [3, 0, 5].")
    try:
        res = subprocess.run([exe, "-p", prompt, "--output-format", "json"], capture_output=True, text=True,
                             timeout=120, stdin=subprocess.DEVNULL)
        outer = json.loads(res.stdout)
        if outer.get("is_error"):
            return None
        raw = outer.get("result", "")
        idx = [int(i) for i in json.loads(raw[raw.index("["): raw.rindex("]") + 1])]
        idx = [i for i in dict.fromkeys(idx) if 0 <= i < len(cands)][:k]
        print(f"Claude hat Kandidaten {idx} gewaehlt.", flush=True)
        return idx or None
    except (subprocess.SubprocessError, ValueError, OSError):
        return None


def snap_to_words(h: Highlight, words: list[Word], cfg: dict, duration: float) -> Highlight:
    """Grenzen auf Wortgrenzen legen und Laenge begrenzen."""
    starts = [w.start for w in words if w.start >= h.start - 1.5]
    start = max(0.0, (starts[0] if starts else h.start) - 0.2)
    end = min(h.end, start + cfg["max_clip_seconds"], duration)
    ends = [w.end for w in words if start < w.end <= end + 1.5]
    end = min((ends[-1] if ends else end) + 0.3, duration)
    if end - start < cfg["min_clip_seconds"]:
        end = min(start + cfg["min_clip_seconds"], duration)
    return replace(h, start=start, end=end)


CAPTION_PROMPT = """You write TikTok/YouTube Shorts captions for an official {topic} clipping campaign.
Clip transcript (English):
<<<{text}>>>
Source video title: {source_title}

Return ONLY a JSON object with these keys:
- "title": catchy English title, max 90 characters, must end with "{tags} #Shorts"
- "hook": text overlay for the first 3 seconds, max 6 English words
- "description": 1-2 English sentences that end with a short, direct question to the viewer that
  invites comments (e.g. "Would you have sold here?"), then "{tags} #trading #daytrading"
Rules: no clickbait lies, never show {topic} in a negative light, no claims about profits
or earnings that are not said in the transcript, no financial advice."""


def strip_hashtags(s: str) -> str:
    return re.sub(r"(\s*#\w+)+\s*$", "", s).strip()


def captions_with_claude_cli(text: str, info: dict, cfg: dict) -> dict | None:
    """Ohne API-Key: Titel/Hook/Beschreibung ueber das lokal angemeldete Claude-Code-CLI erzeugen."""
    import shutil

    exe = shutil.which("claude")
    if not exe or not text.strip():
        return None
    tags = cfg.get("hashtags") or ""
    prompt = CAPTION_PROMPT.format(topic=cfg["topic"], text=text[:4000], tags=tags,
                                   source_title=info.get("title", ""))
    try:
        res = subprocess.run([exe, "-p", prompt, "--output-format", "json"], capture_output=True,
                             text=True, timeout=120, stdin=subprocess.DEVNULL)
        outer = json.loads(res.stdout)
        if outer.get("is_error"):
            print(f"Claude-CLI: {outer.get('result')}", flush=True)
            return None
        raw = outer.get("result", "")
        data = json.loads(raw[raw.index("{"): raw.rindex("}") + 1])
        title, hook, desc = (str(data.get(k, "")).strip() for k in ("title", "hook", "description"))
        if not title:
            return None
        if "#shorts" not in title.lower():
            title = f"{title} #Shorts"
        return {"title": title[:100], "hook": " ".join(hook.split()[:6]), "description": desc}
    except (subprocess.SubprocessError, ValueError, OSError) as e:
        print(f"Claude-CLI-Captions fehlgeschlagen: {e}", flush=True)
        return None


# --------------------------------------------------------------------------- 4. render

def ass_time(t: float) -> str:
    t = max(t, 0)
    return f"{int(t // 3600)}:{int(t % 3600 // 60):02d}:{t % 60:05.2f}"


def ass_escape(s: str) -> str:
    return s.replace("\\", "").replace("{", "(").replace("}", ")").replace("\n", " ")


def write_ass(words: list[Word], h: Highlight, path: Path, cfg: dict) -> None:
    fs = cfg["caption_font_size"]
    font = cfg.get("caption_font") or default_font()
    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Cap,{font},{fs},&H0000E5FF,&H00FFFFFF,&H00000000,&H64000000,-1,0,0,0,100,100,0,0,1,6,2,2,60,60,520,1
Style: Hook,{font},{int(fs * 0.9)},&H0000E5FF,&H0000E5FF,&H00000000,&H64000000,-1,0,0,0,100,100,0,0,1,7,2,8,60,60,260,1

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
    # Windows: C:\Users\x\a.ass -> 'C\:/Users/x/a.ass' (Doppelpunkt escapen, in Quotes fuer filter_complex)
    sub = "subtitles='" + str(ass.resolve()).replace("\\", "/").replace(":", "\\:") + "'"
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


def media_duration(path: Path) -> float | None:
    try:
        out = capture(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)])
        return float(out.strip())
    except (RuntimeError, ValueError, OSError):
        return None


def slug(s: str) -> str:
    return re.sub(r"[^a-zA-Z0-9]+", "-", s).strip("-").lower()[:50] or "clip"


# --------------------------------------------------------------------------- main

def process(url: str, vid: str, cfg: dict) -> list[Path]:
    work = ROOT / cfg["work_dir"]
    section = None
    max_minutes = cfg["max_video_minutes"]
    # alte kick_*-Schluessel aus frueheren config.yaml weiter beachten
    long_max = cfg.get("kick_max_video_minutes") or cfg["long_video_max_minutes"]
    sec_start = cfg.get("kick_section_start_minutes", cfg["long_video_section_start_minutes"])
    sec_len = cfg.get("kick_section_minutes", cfg["long_video_section_minutes"])
    long_video = is_kick(url)  # Kick-VODs sind immer lange Streams
    try:  # Gluecksspiel-Streams gar nicht erst laden (passen nicht zur Kampagne)
        title = capture([*ytdlp(), "--print", "title", "--skip-download", url]).strip().splitlines()[-1]
    except (RuntimeError, IndexError):
        title = ""
    if is_gambling(title, cfg):
        raise RuntimeError(f"Uebersprungen (Gluecksspiel): {title}")
    if not long_video:
        try:
            dur = float(capture([*ytdlp(), "--print", "duration", "--skip-download", url]).strip().splitlines()[-1])
            long_video = dur > max_minutes * 60
        except (RuntimeError, ValueError, IndexError):
            pass  # Dauer unbekannt (z. B. Livestream): der Filter beim Download entscheidet
    if long_video:  # nur einen Ausschnitt laden und transkribieren
        max_minutes = long_max
        if sec_len:
            s0 = float(sec_start or 0) * 60
            section = (s0, s0 + float(sec_len) * 60)
    video, info = download(url, vid, work, max_minutes, section)
    print(f"Transkribiere: {info.get('title')}", flush=True)
    words = transcribe(video, cfg["whisper_model"], cfg["language"])
    if not words:
        video.unlink(missing_ok=True)
        raise RuntimeError("Keine Sprache im Video erkannt, Highlights brauchen ein Transkript.")
    duration = media_duration(video) or float(info.get("duration") or words[-1].end)
    offset = section[0] if section else 0.0  # Clip-Zeiten relativ zum geladenen Ausschnitt

    use_api = bool(os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"))
    if use_api:
        highlights = pick_highlights_claude(transcript_lines(words), info, cfg)
    else:
        print("Kein ANTHROPIC_API_KEY: Highlights per Score (Heatmap, Chat, Lautheit, Sprache).", flush=True)
        try:
            highlights = pick_highlights_scored(video, words, info, offset, duration, cfg)
        except Exception as e:  # Scoring darf den Lauf nie stoppen
            print(f"Scoring fehlgeschlagen ({e}), nutze einfache Heuristik.", flush=True)
            highlights = pick_highlights_heuristic(words, cfg)

    out_dir = ROOT / cfg["output_dir"] / f"{slug(info.get('title', ''))}-{info['id']}"
    out_dir.mkdir(parents=True, exist_ok=True)
    made, meta = [], []
    if use_api:
        highlights = highlights[: cfg["clips_per_video"]]
    series_caps: dict[str, dict | None] = {}
    series_end: dict[str, float] = {}
    for i, h in enumerate(highlights, 1):
        h = snap_to_words(h, words, cfg, duration)
        if h.series_id in series_end:  # Teile duerfen sich nicht wiederholen: direkt anschliessen
            h = replace(h, start=max(h.start, series_end[h.series_id]))
        if h.series_id:
            series_end[h.series_id] = h.end
        text = " ".join(w.text for w in words if w.start >= h.start and w.end <= h.end + 0.3)
        if h.series_id:
            if h.series_id not in series_caps:  # eine Caption fuer die ganze Storyline
                span = [x for x in highlights if x.series_id == h.series_id]
                full = " ".join(w.text for w in words if span[0].start <= w.start < span[-1].end)
                series_caps[h.series_id] = None if use_api else captions_with_claude_cli(full, info, cfg)
            cap = series_caps[h.series_id]
            base = strip_hashtags(cap["title"]) if cap else h.title
            h.title = f"{base} (Part {h.part}/{h.parts})"
            h.description = cap["description"] if cap else ""
            if h.part == 1:  # Teil 1 endet mit Spannung, die anderen starten mit "PART n"
                h.hook = f"{cap['hook']}..." if cap and cap.get("hook") else f"PART 1/{h.parts}"
            else:
                h.hook = f"PART {h.part}"
        elif not use_api:
            cap = captions_with_claude_cli(text, info, cfg)
            if cap:
                h.title, h.hook, h.description = cap["title"], cap["hook"], cap["description"]
            elif h.title == f"{cfg['topic']} Highlight":
                h.title = f"{cfg['topic']} Highlight #{i}"
        for tag in cfg["hashtags"].split():
            if tag.lower() not in h.title.lower():
                h.title = f"{h.title} {tag}"
        ass = work / f"{info['id']}_{i}.ass"
        write_ass(words, h, ass, cfg)
        out = out_dir / f"{i:02d}-{slug(h.title)}.mp4"
        render(video, h, ass, out, cfg["layout"])
        made.append(out)
        meta.append({"file": out.name, "start": round(h.start, 2), "end": round(h.end, 2),
                     "source_start": round(h.start + offset, 2),
                     "title": h.title, "hook": h.hook, "description": h.description,
                     "text": text, "reason": h.reason, "hype": h.hype, "series_id": h.series_id, "part": h.part,
                     "parts": h.parts, "source": info.get("webpage_url", url)})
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
