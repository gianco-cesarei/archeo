"""Explicit fallback state, end to end:
- download_multi_source emits on_fallback_start only when an alternative source really starts
- the job keeps an active status and carries fallback_active=1 while the alternative runs
- the public API exposes fallback_active from the explicit flag only (never from words)
"""

import time
from pathlib import Path
from types import SimpleNamespace

import yt_dlp

from engine import download_engine
web_app = None  # web API not ported (see DROPPED_TESTS)
from engine.download_engine import download_multi_source

SETTINGS = SimpleNamespace(max_duration_seconds=900, max_file_bytes=100_000_000)


def _run(tmp_path: Path, native_url: str, events: list[str]):
    job_dir = tmp_path / "job"
    job_dir.mkdir(exist_ok=True)
    return download_multi_source(
        job_dir=job_dir, job_id="fb", native_url=native_url,
        artist="Artist", title="Title", duration=200, quality="320",
        settings=SETTINGS, started=time.monotonic(),
        on_fallback_start=lambda: events.append("fallback"),
    )


def test_exact_youtube_success_emits_no_fallback(monkeypatch, tmp_path: Path):
    events: list[str] = []
    monkeypatch.setattr(download_engine, "attempt_download",
                        lambda job_dir, url, *a, **k: {"title": "Artist - Title", "duration": 200})
    _, source = _run(tmp_path, "https://www.youtube.com/watch?v=exact", events)
    assert source == "youtube"
    assert events == []


def test_exact_youtube_failure_emits_fallback_once_before_alternative(monkeypatch, tmp_path: Path):
    events: list[str] = []

    def fake_attempt(job_dir, url, *a, **k):
        events.append(f"attempt:{url}")
        if "youtube.com/watch" in url:
            raise yt_dlp.utils.DownloadError("Video unavailable in this region")
        return {"title": "Artist - Title", "duration": 200, "artist": "Artist"}

    monkeypatch.setattr(download_engine, "attempt_download", fake_attempt)
    monkeypatch.setattr(download_engine, "find_soundcloud_match",
                        lambda *a, **k: "https://soundcloud.com/artist/title")
    _, source = _run(tmp_path, "https://www.youtube.com/watch?v=exact", events)
    assert source == "soundcloud"
    assert events.count("fallback") == 1
    # emitted after the primary failed and before the alternative attempt
    assert events.index("attempt:https://www.youtube.com/watch?v=exact") < events.index("fallback")
    assert events.index("fallback") < events.index("attempt:https://soundcloud.com/artist/title")


def test_primary_soundcloud_match_success_emits_no_fallback(monkeypatch, tmp_path: Path):
    """For search-based jobs the SoundCloud match IS the primary source: not a fallback."""
    events: list[str] = []
    monkeypatch.setattr(download_engine, "attempt_download",
                        lambda job_dir, url, *a, **k: {"title": "Artist - Title", "duration": 200, "artist": "Artist"})
    monkeypatch.setattr(download_engine, "find_soundcloud_match",
                        lambda *a, **k: "https://soundcloud.com/artist/title")
    _, source = _run(tmp_path, "https://soundcloud.com/search?q=Artist%20Title", events)
    assert source == "soundcloud"
    assert events == []


def test_primary_miss_emits_fallback_before_search_cascade(monkeypatch, tmp_path: Path):
    events: list[str] = []

    def fake_attempt(job_dir, url, *a, **k):
        events.append(f"attempt:{url[:9]}")
        return {"title": "Artist - Title", "duration": 200, "artist": "Artist"}

    monkeypatch.setattr(download_engine, "attempt_download", fake_attempt)
    monkeypatch.setattr(download_engine, "find_soundcloud_match", lambda *a, **k: None)
    _, source = _run(tmp_path, "https://soundcloud.com/search?q=Artist%20Title", events)
    assert source == "youtube"
    assert events[0] == "fallback"
    assert events[1] == "attempt:ytsearch5"


