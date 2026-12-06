# TikTok-Clipper

Macht aus YouTube-Videos automatisch TikTok-Highlights im Hochformat (9:16) mit Untertiteln, gedacht für GTA-6-Content.

**Ablauf pro Video:** yt-dlp lädt das Video, faster-whisper erstellt ein Transkript mit Wort-Zeitstempeln, Claude sucht die stärksten Momente aus und ffmpeg schneidet sie auf 9:16 mit eingebrannten Untertiteln im TikTok-Stil (Wort-für-Wort-Hervorhebung und Hook-Text am Anfang).

> ⚠️ Nutze nur Videos, für die du die Rechte oder eine Erlaubnis hast (eigene Videos, Creator mit Clipping-Erlaubnis). Sonst drohen Copyright-Strikes auf TikTok und YouTube.

## Einrichtung auf GitHub

1. **Quellen eintragen:** In `sources.txt` eine URL pro Zeile, also Kanäle (`https://www.youtube.com/@name`), Playlists oder einzelne Videos.
2. **Claude-API-Key hinterlegen (optional):** Unter *Settings → Secrets and variables → Actions → New repository secret* ein Secret `ANTHROPIC_API_KEY` anlegen (Key aus der [Claude Console](https://platform.claude.com)). Ohne Key nimmt der Clipper eine einfache Heuristik (Stellen mit viel Sprache und Ausrufen), die deutlich schlechter ist.
3. **YouTube-Cookies (falls nötig):** YouTube blockiert Downloads aus Rechenzentren oft mit „Sign in to confirm you're not a bot“. Dann mit einer Browser-Erweiterung wie „Get cookies.txt LOCALLY“ die Cookies von youtube.com exportieren (am besten mit einem Zweit-Account) und den Dateiinhalt als Secret `YT_COOKIES` speichern.
4. **Starten:** Der Workflow läuft täglich um 7 Uhr. Manuell geht es unter *Actions → TikTok-Clips erstellen → Run workflow*, optional mit einer einzelnen URL.
5. **Clips holen:** Im fertigen Lauf unten unter *Artifacts* die ZIP-Datei `tiktok-clips-…` herunterladen. Darin liegt pro Video ein Ordner mit den MP4s und einer `clips.json` mit Titelvorschlägen und Hashtags. Den Upload auf TikTok machst du selbst.

Bereits verarbeitete Videos merkt sich der Workflow in `processed.txt`, damit nichts doppelt geclippt wird.

## Einstellungen

Alles in `config.yaml`: Anzahl und Länge der Clips, Whisper-Modell, Sprache, Layout (`blur` = ganzes Bild mit unscharfem Hintergrund, gut für Gameplay; `crop` = Bildmitte ausschneiden, gut für Facecam-Videos), Untertitel-Größe.

## Lokal ausführen

Voraussetzungen: Python 3.10+, ffmpeg.

```bash
pip install -r requirements.txt
ant auth login            # oder: export ANTHROPIC_API_KEY=...
python clipper.py "https://www.youtube.com/watch?v=..."
python clipper.py --sources sources.txt
```

Die Clips landen in `output/`.

## YouTube-Upload (privat)

`upload_youtube.py` lädt neue Clips als **private** Shorts hoch. Du prüfst sie im YouTube Studio, stellst sie auf öffentlich und reichst den Link ein. Der tägliche Lauf startet den Upload automatisch, sobald die Einrichtung erledigt ist.

Einmalige Einrichtung (ca. 10 Minuten):
1. [console.cloud.google.com](https://console.cloud.google.com) öffnen, mit dem Google-Konto deines YouTube-Kanals anmelden und ein neues Projekt „tiktok-clipper“ anlegen.
2. *APIs & Dienste → Bibliothek*: „YouTube Data API v3“ suchen und **Aktivieren**.
3. *APIs & Dienste → OAuth-Zustimmungsbildschirm*: Typ „Extern“, App-Name „tiktok-clipper“, deine E-Mail eintragen. Unter *Testnutzer* deine eigene Google-Adresse hinzufügen.
4. *APIs & Dienste → Anmeldedaten → Anmeldedaten erstellen → OAuth-Client-ID*, Typ **Desktop-App**. Die JSON-Datei herunterladen, in `client_secret.json` umbenennen und in den Ordner `tiktok-clipper` legen.
5. Einmal im Terminal `.venv/bin/python upload_youtube.py` starten und im Browser zustimmen (Warnung „App nicht überprüft“ → *Weiter*).

Hinweis: Ohne Prüfung durch Google bleiben per API hochgeladene Videos privat, und das Tageskontingent reicht für ein paar Uploads am Tag. Im Testmodus muss der Login etwa alle 7 Tage erneuert werden (Schritt 5 wiederholen).
