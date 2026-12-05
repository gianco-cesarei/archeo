# Archeo engine = Drops web download engine

Backend commit: `c8bada4`

Archeo downloads exactly like the Drops web platform. The files below are
verbatim copies of the backend (`drops-web-backend`). The only change inside
them is the import rewrite done by `scripts/web_diff.py` (`from media_core
import` -> `from engine.media_core import`).

| Archeo | Backend |
|---|---|
| `engine/download_engine.py` | `backend/download_engine.py` |
| `engine/media_core.py` | `backend/media_core.py` |
| `engine/resolver.py` | `backend/dropsoul/resolver.py` |
| `tests/engine/test_download_reliability.py` | `backend/tests/test_download_reliability.py` |
| `tests/engine/test_explicit_fallback_state.py` | `backend/tests/test_explicit_fallback_state.py` (API test dropped) |
| `tests/engine/test_resolver.py` | `backend/tests/test_dropsoul_resolver.py` |

Never edit the copied files by hand. To update:

```bash
python scripts/web_diff.py --backend ../drops-web-backend          # what changed
python scripts/web_diff.py --backend ../drops-web-backend --sync   # copy again
```

## What Archeo does differently (all in `engine/__init__.py` and `engine/local.py`)

1. **Saves locally**: a folder on the Mac instead of R2 + database; on-screen log
   instead of the job store.
2. **Parallel downloads**: the web runs one yt-dlp call at a time
   (`YTDLP_LOCK`, small server). Archeo replaces that lock with a semaphore of
   `ARCHEO_PARALLEL` slots (default 3) before the engine is imported. Set
   `ARCHEO_PARALLEL=1` to behave exactly like the web.
3. **Text search as a search URL**: the web passes a text query as
   `ytsearch1:...`, which the engine does not treat as a search, so step 3
   downloads the first YouTube result without `validate_candidate_match`.
   Archeo passes `https://www.youtube.com/results?search_query=...`, which the
   engine already treats as a search: SoundCloud first, then the validated
   `ytsearch5` cascade. Same engine code, different input.
4. **Spotify duration guard**: when the reference comes from Spotify, the file
   must be within 15 s (`DURATION_TOLERANCE_SECONDS`) of the Spotify duration,
   otherwise it is discarded.
5. **Ranked pick (rescue)**: when the engine fails or the guard rejects its
   file, Archeo lists the YouTube results first (no download), keeps the ones
   that pass `validate_candidate_match`, sorts them by score and duration
   gap, and downloads the best one with the same `attempt_download`.
6. **Soulseek first** (optional): if an slskd daemon answers, Archeo tries
   Soulseek before the web cascade. The web never downloads from Soulseek.
7. **Tags**: the web's `tag_audio_file`, plus key in `TKEY` (rekordbox) and
   `TXXX:initialkey`, BPM, track number `n/total`, year only from real release
   metadata. Old tags are wiped first.
