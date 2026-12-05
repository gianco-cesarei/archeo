# 💧 Archeo Workspace

Ambiente dedicato e autonomo per **Archeo** — Music Curator, DJ Ingestion Engine & Audio Archivist ad alta fedeltà.

---

## 🎧 Come Usarlo in questo Workspace

Incolla semplicemente il link di un DJ Set, album o mix (YouTube / SoundCloud) o una lista di tracce all'agente Antigravity, ad esempio:

> *"Scarica e cura questo set: https://www.youtube.com/watch?v=... genere Deep House"*

Oppure da terminale:
```bash
# Esempio download completo con estrazione automatica tracklist e analisi Camelot/BPM
python3 archeo.py "https://www.youtube.com/watch?v=..." --genre "Minimal Techno"

# 🔥 Modalità DropSoul (Hi-Fi P2P + Spectrogram Quality Gate >20kHz)
python3 archeo.py "https://www.youtube.com/watch?v=..." --genre "Deep House" --mode dropsoul

# Ispezione Coda Cloud / Pending Hunts
python3 archeo.py --dropsoul-queue

# Con lista tracce custom fornita da file
python3 archeo.py "https://www.youtube.com/watch?v=..." --genre "Deep House" --tracks-file /path/to/tracks.txt
```

---

## ⬇️ Come scarica Archeo

Archeo usa lo stesso motore di download della piattaforma web Drops (`engine/`, copiato
dal backend: vedi `engine/WEB_SOURCE.md`). Ordine delle fonti per ogni brano:

1. **Soulseek**, se il demone slskd risponde (`docker compose -f docker-compose.dropsoul.yml up -d slskd`).
2. **SoundCloud**, poi **YouTube**, con gli stessi controlli del web (artista, titolo, remix, durata ±15 s).
3. Con un link **Spotify** la durata Spotify è un vincolo in più: un file fuori di ±15 s viene scartato.

Variabili utili: `ARCHEO_PARALLEL` (download insieme, default 3), `ARCHEO_SOULSEEK=0` (salta Soulseek),
`SLSKD_URL`, `SLSKD_API_KEY`, `ARCHEO_SLSKD_DOWNLOADS`. Serve il container bgutil su `127.0.0.1:4416`
per i token di YouTube.

Per riallineare il motore al web: `python scripts/web_diff.py --backend <percorso drops-web-backend>`.

## 📁 Struttura Cartelle
- `archeo.py`: Pipeline principale orchestrata (`--mode drops` vs `--mode dropsoul`).
- `dropsoul/`: Motore Hi-Fi P2P (client `slskd`, FFT `quality_verifier.py`, `queue_manager.py`, `engine.py`).
- `DROPSOUL_UX_SPEC.md`: Specifiche UX e componenti Frontend per la curation UI.
- `downloader.py`: Downloader yt-dlp / FFmpeg a 320k con artwork, tag e routing DropSoul.
- `enrichment/`: Arricchimento metadati con Discogs, Beatport e copertine HD.
- `harmonic_analyzer.py`: Rilevamento tonalità musicale, Camelot Wheel (8A, 11B) e BPM.
- `exporters/`: Generatore di CUE sheet, playlist m3u8, e formati Rekordbox/Traktor.
- `data/audio/`: Cartella di destinazione delle release curate.
