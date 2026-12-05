"""Archeo-only layer around the Drops web engine.

What happens for one track (see WEB_SOURCE.md for why each step differs from the web):

1. Reference: artist, title and (from Spotify) duration.
2. Already on disk? Same folder or anywhere in the library -> skip.
3. Soulseek first, if slskd answers (``engine.soulseek``).
4. Web engine ``download_multi_source``, unchanged. A text query is passed as
   a YouTube search URL so the engine validates every YouTube candidate.
5. Spotify duration guard on the real file.
6. Ranked pick: list YouTube results without downloading, keep the ones that
   pass ``validate_candidate_match``, download the best.
7. Save as "NN. Artist - Title.ext", wipe old tags, web tags + key/BPM/track no.
"""

from __future__ import annotations

import os
import re
import shutil
import ssl
import subprocess
import time
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable

import yt_dlp

from engine import media_core
from engine import download_engine as de
from engine import soulseek
from engine.resolver import clean_query_text, parse_artist_title as parse_text

# Same limits as the web (web_app.py settings).
SETTINGS = SimpleNamespace(max_duration_seconds=900, max_file_bytes=100_000_000)
TOLERANCE = de.DURATION_TOLERANCE_SECONDS
AUDIO_EXTS = {".mp3", ".flac", ".wav", ".aiff", ".aif", ".m4a", ".ogg", ".opus"}
RANKED_SEARCH_COUNT = 10
RANKED_QUERIES = 3
RANKED_DOWNLOADS = 3

Log = Callable[[str], None]


@dataclass
class TrackRef:
    artist: str | None
    title: str | None
    duration: int | None = None  # seconds
    source: str = "text"  # text | spotify | url
    url: str | None = None  # exact YouTube/SoundCloud link
    album: str | None = None
    year: int | None = None
    cover_url: str | None = None
    raw_title: str | None = None

    @property
    def label(self) -> str:
        return f"{self.artist or '?'} - {self.title or '?'}"


def ref_from_text(text: str) -> TrackRef:
    """Free text, parsed like the web (``dropsoul.resolver.parse_artist_title``)."""
    artist, title = parse_text(text)
    return TrackRef(artist=artist, title=title, raw_title=clean_query_text(text), source="text")


def ref_from_url(url: str) -> TrackRef:
    """An exact YouTube/SoundCloud link: the engine resolves the metadata itself."""
    return TrackRef(artist=None, title=None, url=url.strip(), source="url")


def ref_from_spotify(track: dict[str, Any]) -> TrackRef:
    """A track dict from ``spotify_resolver.resolve_spotify_entity``."""
    ms = track.get("duration_ms")
    year = track.get("year")
    return TrackRef(
        artist=track.get("artist"),
        title=track.get("title"),
        duration=int(round(ms / 1000)) if ms else None,
        source="spotify",
        album=track.get("album"),
        year=int(year) if year else None,
        cover_url=track.get("cover_url") or None,
    )


def native_url(ref: TrackRef) -> str:
    if ref.url:
        return ref.url
    query = f"{ref.artist or ''} {ref.title or ''}".strip() or (ref.raw_title or "")
    return "https://www.youtube.com/results?search_query=" + urllib.parse.quote_plus(query)


# ---------------------------------------------------------------- files

def audio_duration(path: Path | str) -> float | None:
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
            capture_output=True, text=True, timeout=30,
        ).stdout.strip()
        return float(out) if out else None
    except Exception:
        return None


def pick_output(workdir: Path) -> Path | None:
    files = [
        p for p in workdir.iterdir()
        if p.is_file() and p.suffix.lower() in AUDIO_EXTS and p.stat().st_size > 0
    ] if workdir.is_dir() else []
    return max(files, key=lambda p: p.stat().st_size) if files else None


def duration_guard(ref: TrackRef, path: Path) -> tuple[bool, str]:
    """Only for Spotify references: the real file must be within the web tolerance."""
    if ref.source != "spotify" or not ref.duration:
        return True, "ok"
    actual = audio_duration(path)
    if actual is None:
        return True, "durata non misurabile"
    gap = abs(actual - ref.duration)
    if gap > TOLERANCE:
        return False, f"durata {actual:.0f}s, Spotify {ref.duration}s (scarto {gap:.0f}s > {TOLERANCE}s)"
    return True, "ok"


def _norm(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (value or "").lower()).strip()


def file_key(path: Path | str) -> str:
    stem = re.sub(r"^\d{1,3}\.?\s+", "", Path(path).stem)
    return _norm(stem)


def track_key(artist: str | None, title: str | None) -> str:
    return _norm(f"{artist or ''} {title or ''}")


class Library:
    """Index of the audio files already on disk, to avoid downloading a track twice."""

    def __init__(self, root: Path | str | None):
        self.root = Path(root).expanduser() if root else None
        self._index: dict[str, list[Path]] | None = None

    def _build(self) -> dict[str, list[Path]]:
        index: dict[str, list[Path]] = {}
        if self.root and self.root.is_dir():
            for p in self.root.rglob("*"):
                if p.is_file() and p.suffix.lower() in AUDIO_EXTS and "/.archeo_tmp/" not in str(p):
                    index.setdefault(file_key(p), []).append(p)
        return index

    def find(self, artist: str | None, title: str | None, duration: int | None, exclude_dir: Path | None = None) -> Path | None:
        if self._index is None:
            self._index = self._build()
        for p in self._index.get(track_key(artist, title), []):
            if exclude_dir and p.parent == exclude_dir:
                continue
            if not p.exists() or p.stat().st_size < 100_000:
                continue
            if duration:
                d = audio_duration(p)
                if d is not None and abs(d - duration) > TOLERANCE:
                    continue
            return p
        return None


# ---------------------------------------------------------------- download

def list_youtube_candidates(ref: TrackRef, log: Log = print) -> list[tuple[float, float, str, dict]]:
    """List YouTube results without downloading and rank the valid ones."""
    queries = de.build_search_queries(ref.artist, ref.title, raw_title=ref.raw_title)[:RANKED_QUERIES]
    seen: set[str] = set()
    ranked: list[tuple[float, float, str, dict]] = []
    opts = {"quiet": True, "no_warnings": True, "extract_flat": "in_playlist", "skip_download": True, "socket_timeout": 20}
    for q in queries:
        if de.PROVIDER_COOLDOWNS.is_cooled_down("youtube"):
            break
        if not media_core.YTDLP_LOCK.acquire(timeout=120):
            break
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(f"ytsearch{RANKED_SEARCH_COUNT}:{q}", download=False) or {}
        except Exception as exc:
            log(f"ricerca '{q}' fallita: {str(exc)[:120]}")
            continue
        finally:
            media_core.YTDLP_LOCK.release()
        for e in info.get("entries") or []:
            if not e or not e.get("id"):
                continue
            url = e.get("url") if str(e.get("url", "")).startswith("http") else f"https://www.youtube.com/watch?v={e['id']}"
            if url in seen:
                continue
            seen.add(url)
            e.setdefault("uploader", e.get("channel"))
            ok, score, _reason = de.validate_candidate_match(ref.artist, ref.title, ref.duration, e, strict=False)
            if not ok:
                continue
            gap = abs(float(e.get("duration") or 0) - ref.duration) if ref.duration and e.get("duration") else 0.0
            ranked.append((score, gap, url, e))
    ranked.sort(key=lambda item: (-round(item[0], 2), item[1]))
    return ranked


def ranked_pick(ref: TrackRef, workdir: Path, quality: str, log: Log = print) -> tuple[Path, str, dict] | None:
    candidates = list_youtube_candidates(ref, log)
    if not candidates:
        log("confronto risultati: nessun candidato valido")
        return None
    for score, gap, url, entry in candidates[:RANKED_DOWNLOADS]:
        log(f"confronto risultati: provo '{entry.get('title')}' (punteggio {score:.2f}, scarto {gap:.0f}s)")
        try:
            info = de.attempt_download(workdir, url, quality, SETTINGS, time.monotonic())
        except Exception as exc:
            log(f"  fallito: {str(exc)[:120]}")
            de._clear_job_dir(workdir)
            continue
        path = pick_output(workdir)
        if not path:
            continue
        ok, why = duration_guard(ref, path)
        if ok:
            return path, "youtube", info
        log(f"  scartato: {why}")
        de._clear_job_dir(workdir)
    return None


def fetch_audio(ref: TrackRef, workdir: Path, quality: str = "320", log: Log = print, use_soulseek: bool = True) -> tuple[Path, str, dict] | None:
    """Get one audio file into ``workdir``. Returns (file, source, info) or None."""
    workdir.mkdir(parents=True, exist_ok=True)

    # 1. Soulseek (Archeo only)
    if use_soulseek and not ref.url and soulseek.enabled():
        try:
            path = soulseek.fetch(ref.artist, ref.title, ref.duration, workdir, log=log)
            if path:
                ok, why = duration_guard(ref, path)
                if ok:
                    return path, "soulseek", {}
                log(f"soulseek scartato: {why}")
                de._clear_job_dir(workdir)
        except Exception as exc:
            log(f"soulseek errore: {str(exc)[:120]}")
            de._clear_job_dir(workdir)

    # 2. Web engine, unchanged
    try:
        info, source = de.download_multi_source(
            workdir, uuid.uuid4().hex[:8], native_url(ref), ref.artist, ref.title, ref.duration,
            quality, SETTINGS, time.monotonic(), raw_title=ref.raw_title,
            on_fallback_start=lambda: log("cerco un'altra fonte..."),
        )
        path = pick_output(workdir)
        if path:
            ok, why = duration_guard(ref, path)
            if ok:
                return path, source, info or {}
            log(f"scartato ({source}): {why}")
        de._clear_job_dir(workdir)
    except Exception as exc:
        log(f"motore web: {str(exc)[:160]}")
        de._clear_job_dir(workdir)

    # 3. Ranked pick (needs a reference to compare against)
    if ref.artist or ref.title:
        return ranked_pick(ref, workdir, quality, log)
    return None


# ---------------------------------------------------------------- tags

def _ssl_context():
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()


def fetch_cover(url: str | None) -> bytes | None:
    if not url:
        return None
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, context=_ssl_context(), timeout=10) as resp:
            return resp.read()
    except Exception:
        return None


def wipe_tags(path: Path) -> None:
    """Remove every tag the source left behind (video description, container brands, upload date...)."""
    try:
        if path.suffix.lower() == ".flac":
            from mutagen.flac import FLAC
            audio = FLAC(path)
            audio.clear()
            audio.clear_pictures()
            audio.save()
        elif path.suffix.lower() == ".mp3":
            from mutagen.id3 import ID3, ID3NoHeaderError
            try:
                ID3(path).delete(path)
            except ID3NoHeaderError:
                pass
    except Exception:
        pass


def write_dj_tags(path: Path, *, camelot: str | None, key_name: str | None, bpm: float | None,
                  track_no: int | None, total: int | None) -> None:
    """Key where rekordbox reads it (TKEY) plus initialkey, BPM comment, track n/total."""
    key = camelot if camelot and camelot != "Unknown" else (key_name if key_name and key_name != "Unknown" else None)
    if path.suffix.lower() == ".flac":
        from mutagen.flac import FLAC
        audio = FLAC(path)
        if key:
            audio["initialkey"] = key
        if bpm:
            audio["bpm"] = str(int(round(float(bpm))))
        if track_no:
            audio["tracknumber"] = str(track_no)
            if total:
                audio["tracktotal"] = str(total)
        audio.save()
        return
    if path.suffix.lower() != ".mp3":
        return
    from mutagen.id3 import ID3, ID3NoHeaderError, TKEY, TXXX, TRCK, COMM
    try:
        tags = ID3(path)
    except ID3NoHeaderError:
        tags = ID3()
    if key:
        tags["TKEY"] = TKEY(encoding=3, text=key)
        tags.add(TXXX(encoding=3, desc="initialkey", text=key))
    if track_no:
        tags["TRCK"] = TRCK(encoding=3, text=f"{track_no}/{total}" if total else str(track_no))
    if key or bpm:
        bits = [f"Camelot: {camelot}" if camelot and camelot != "Unknown" else None,
                f"Key: {key_name}" if key_name and key_name != "Unknown" else None,
                f"{round(float(bpm), 1)} BPM" if bpm else None]
        tags.add(COMM(encoding=3, lang="eng", desc="", text=" | ".join(b for b in bits if b)))
    tags.save(path, v2_version=3)


def tag_track(path: Path, ref: TrackRef, *, genre: str | None, track_no: int | None, total: int | None,
              camelot: str | None, key_name: str | None, bpm: float | None) -> None:
    wipe_tags(path)
    media_core.tag_audio_file(
        path, title=ref.title, artist=ref.artist, album=ref.album, year=ref.year,
        genre=genre, bpm=bpm, cover_data=fetch_cover(ref.cover_url),
    )
    write_dj_tags(path, camelot=camelot, key_name=key_name, bpm=bpm, track_no=track_no, total=total)


# ---------------------------------------------------------------- one track, end to end

def safe_name(value: str) -> str:
    return re.sub(r'[\\/*?:"<>|]', "", value or "").strip()


def file_stem(ref: TrackRef, index: int | None, total: int | None, width: int | None = None) -> str:
    name = f"{safe_name(ref.artist or 'Unknown')} - {safe_name(ref.title or 'Unknown')}"
    if index is None:
        return name
    width = width or (3 if (total or 0) >= 100 else 2)
    return f"{index:0{width}d}. {name}"


def _existing(dest_dir: Path, stem: str) -> Path | None:
    for ext in (".mp3", ".flac", ".wav", ".aiff", ".m4a"):
        p = dest_dir / f"{stem}{ext}"
        if p.exists():
            return p
    return None


def _analyze(path: Path) -> tuple[str, str, float | None]:
    try:
        from harmonic_analyzer import estimate_bpm, estimate_key
        key_name, camelot = estimate_key(str(path))
        bpm = estimate_bpm(str(path))
        return key_name, camelot, float(bpm) if bpm is not None else None
    except Exception:
        return "Unknown", "Unknown", None


def download_track(
    ref: TrackRef,
    dest_dir: Path | str,
    *,
    index: int | None = None,
    total: int | None = None,
    genre: str | None = None,
    quality: str = "320",
    library: Library | None = None,
    log: Log | None = None,
    use_soulseek: bool = True,
    index_width: int | None = None,
) -> dict[str, Any] | None:
    """Download one track into ``dest_dir`` like the web does, tag it, return its info."""
    dest_dir = Path(dest_dir).expanduser()
    dest_dir.mkdir(parents=True, exist_ok=True)
    prefix = f"[{index}/{total}] " if index is not None and total else ""
    say: Log = log or (lambda msg: print(f"{prefix}{msg}", flush=True))

    def result(path: Path, source: str, key_name: str, camelot: str, bpm: float | None) -> dict[str, Any]:
        return {
            "index": index or 1, "filename": os.path.relpath(path, dest_dir), "artist": ref.artist,
            "title": ref.title, "key": key_name, "camelot": camelot, "bpm": bpm,
            "file_path": str(path), "source": source,
        }

    stem = file_stem(ref, index, total, index_width)
    existing = _existing(dest_dir, stem) if (ref.artist or ref.title) else None
    if existing and ref.source == "spotify" and ref.duration:
        ok, why = duration_guard(ref, existing)
        if not ok:
            say(f"versione sbagliata sul disco ({why}), riscarico: {existing.name}")
            existing.unlink()
            existing = None
    if existing and existing.stat().st_size > 100_000:
        say(f"gia' presente: {existing.name}")
        return result(existing, "disk", *_analyze(existing))

    if library is not None and (ref.artist or ref.title):
        elsewhere = library.find(ref.artist, ref.title, ref.duration if ref.source == "spotify" else None, exclude_dir=dest_dir)
        if elsewhere:
            say(f"gia' in libreria, non lo riscarico: {elsewhere}")
            return result(elsewhere, "library", *_analyze(elsewhere))

    say(f"scarico: {ref.label}")
    workdir = dest_dir / ".archeo_tmp" / uuid.uuid4().hex[:10]
    try:
        got = fetch_audio(ref, workdir, quality=quality, log=say, use_soulseek=use_soulseek)
        if not got:
            say(f"non trovato: {ref.label}")
            return None
        src, source, info = got
        if not ref.title and info:
            # exact link: name the file after what the engine downloaded
            artist, title = media_core.parse_artist_title(str(info.get("title") or ""), fallback_artist=info.get("uploader"))
            ref.artist, ref.title = ref.artist or artist, title or info.get("title")
            stem = file_stem(ref, index, total, index_width)
        final = dest_dir / f"{stem}{src.suffix.lower()}"
        shutil.move(str(src), final)
        key_name, camelot, bpm = _analyze(final)
        tag_track(final, ref, genre=genre, track_no=index, total=total, camelot=camelot, key_name=key_name, bpm=bpm)
        say(f"ok da {source}: {camelot} ({key_name}) {bpm or '?'} BPM -> {final.name}")
        return result(final, source, key_name, camelot, bpm)
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
        try:
            (dest_dir / ".archeo_tmp").rmdir()
        except OSError:
            pass
