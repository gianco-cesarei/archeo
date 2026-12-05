# Changelog

## v0.2.0 — Archeo downloads like the Drops web

### Added
- `engine/`: the Drops web download engine, copied verbatim from the backend
  (`download_engine.py`, `media_core.py`, `dropsoul/resolver.py`, commit recorded
  in `engine/WEB_SOURCE.md`). Same cascade (SoundCloud, then YouTube `ytsearch5`),
  same candidate checks (artist, title, remix, duration ±15 s), same download
  (MP3 320 / FLAC "hq", bgutil PO token).
- `engine/local.py`: Archeo-only layer — saves to a local folder, Spotify duration
  guard, ranked pick of YouTube results before downloading, skip of tracks already
  in the library, on-screen log.
- `engine/soulseek.py`: Soulseek first when an slskd daemon answers
  (`ARCHEO_SOULSEEK=0` to turn it off).
- Parallel downloads: `ARCHEO_PARALLEL` yt-dlp slots (default 3; `1` = like the web).
- `scripts/web_diff.py`: function-by-function diff with the backend and `--sync`
  to copy it again.
- Web engine tests ported to `tests/engine/`, plus tests for the Archeo layer.

### Changed
- `spotify_resolver.py`, `downloader.py` (tracklists) and `playlist_ingester.py`
  (YouTube playlists) download through the engine. Commands and file names
  ("NN. Artist - Title") are unchanged.
- Tags: old tags from the source are wiped (video description, container brands,
  upload date); key goes to `TKEY` (read by rekordbox) and `TXXX:initialkey`;
  track number is `n/total`; the year is written only from real release data.
- Requirements: `yt-dlp-ejs`, `bgutil-ytdlp-pot-provider`, `certifi`.

### Fixed
- CUE frame rounding (`seconds_to_cue_time(1.5)` gave `00:01:37`).

### Removed
- `find_youtube_match` and the shell `yt-dlp --add-metadata` calls.
