"""Soulseek step for Archeo (not in the web engine: the web never downloads from Soulseek).

Uses the existing ``dropsoul.soulseek_client.SoulseekClient`` (slskd REST API)
to search, then picks a candidate with the web's ``validate_candidate_match``,
enqueues it and waits for slskd to finish. The finished file is looked up in
the slskd downloads folder (``ARCHEO_SLSKD_DOWNLOADS``, default
``data/slskd/downloads`` as in ``docker-compose.dropsoul.yml``).

Turned off with ``ARCHEO_SOULSEEK=0``. When slskd does not answer, the step is
skipped silently and the web cascade runs as usual.
"""

from __future__ import annotations

import json
import os
import shutil
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable

from engine.download_engine import validate_candidate_match

REPO_ROOT = Path(__file__).resolve().parent.parent
SEARCH_WAIT_SECONDS = 8
DEFAULT_BUDGET_SECONDS = 120.0
MAX_CANDIDATES = 2

_online_cache: dict[str, Any] = {"at": 0.0, "value": False}


def downloads_dir() -> Path:
    raw = os.environ.get("ARCHEO_SLSKD_DOWNLOADS", "").strip()
    return Path(raw).expanduser() if raw else REPO_ROOT / "data" / "slskd" / "downloads"


def _client():
    from dropsoul.soulseek_client import SoulseekClient
    return SoulseekClient()


def enabled(client=None) -> bool:
    if os.environ.get("ARCHEO_SOULSEEK", "1").strip().lower() in {"0", "false", "no", "off"}:
        return False
    now = time.monotonic()
    if client is None and now - _online_cache["at"] < 60:
        return bool(_online_cache["value"])
    client = client or _client()
    value = bool(client.is_online())
    _online_cache.update(at=now, value=value)
    return value


def candidate_entry(filename: str, length: int | None) -> dict[str, Any]:
    """Turn a Soulseek path into the dict shape the web's validators expect."""
    parts = [p for p in filename.replace("\\", "/").split("/") if p]
    stem = Path(parts[-1]).stem if parts else filename
    folders = " ".join(parts[-3:-1])
    return {"title": stem, "artist": folders, "uploader": folders, "duration": length}


def pick_candidates(client, artist: str | None, title: str | None, duration: int | None) -> list:
    results = client.search_track(artist or "", title or "", wait_for_results_sec=SEARCH_WAIT_SECONDS)
    picked = []
    for cand in results:
        entry = candidate_entry(cand.filename, (cand.raw_response or {}).get("length"))
        ok, score, _reason = validate_candidate_match(artist, title, duration, entry, strict=False)
        if ok:
            picked.append((score, cand))
    # keep the client's quality order among equally good matches
    picked.sort(key=lambda item: -round(item[0], 1))
    return [cand for _score, cand in picked[:MAX_CANDIDATES]]


def _transfer_state(client, username: str, filename: str) -> str:
    url = f"{client.base_url}/api/v0/transfers/downloads/{urllib.parse.quote(username)}"
    req = urllib.request.Request(url)
    if client.api_key:
        req.add_header("X-API-Key", client.api_key)
    with urllib.request.urlopen(req, timeout=5) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    for directory in data.get("directories", []):
        for f in directory.get("files", []):
            if f.get("filename") == filename:
                return str(f.get("state") or "")
    return ""


def _find_downloaded(filename: str) -> Path | None:
    base = filename.replace("\\", "/").split("/")[-1]
    root = downloads_dir()
    if not root.is_dir():
        return None
    matches = [p for p in root.rglob(base) if p.is_file() and p.stat().st_size > 0]
    return max(matches, key=lambda p: p.stat().st_mtime) if matches else None


def fetch(
    artist: str | None,
    title: str | None,
    duration: int | None,
    workdir: Path,
    *,
    log: Callable[[str], None] = print,
    budget_seconds: float = DEFAULT_BUDGET_SECONDS,
    client=None,
    poll_seconds: float = 2.0,
) -> Path | None:
    """Download the track from Soulseek into ``workdir``. Returns the file or None."""
    client = client or _client()
    deadline = time.monotonic() + budget_seconds
    candidates = pick_candidates(client, artist, title, duration)
    if not candidates:
        log("soulseek: nessun file valido")
        return None
    for cand in candidates:
        if time.monotonic() >= deadline:
            break
        log(f"soulseek: provo {cand.extension} {cand.bitrate_kbps or ''} da {cand.username}")
        if not client.enqueue_download(cand):
            continue
        while time.monotonic() < deadline:
            try:
                state = _transfer_state(client, cand.username, cand.filename)
            except Exception as exc:
                log(f"soulseek: stato non leggibile ({exc})")
                state = ""
            if "Succeeded" in state:
                found = _find_downloaded(cand.filename)
                if found:
                    workdir.mkdir(parents=True, exist_ok=True)
                    target = workdir / f"source{found.suffix.lower()}"
                    shutil.move(str(found), target)
                    return target
                log("soulseek: scaricato ma file non trovato nella cartella di slskd")
                break
            if "Completed" in state:  # Errored / Rejected / Cancelled / TimedOut
                log(f"soulseek: trasferimento fallito ({state})")
                break
            time.sleep(poll_seconds)
    log("soulseek: tempo scaduto, passo a SoundCloud/YouTube")
    return None
