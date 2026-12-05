"""Unit tests for download reliability improvements:
- Immediate DRM candidate discard without futile retries
- Provider cooldown on rate-limit / bot-check
- Format unavailable permissive fallback (bestaudio/best -> best)
- Candidate validation (remix, version, duration tolerance)
- Multi-source cascade fallback continuation and time budget limit
"""

import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yt_dlp

from engine import download_engine
from engine.download_engine import (
    DRMProtectedCandidateError,
    FormatUnavailableError,
    PROVIDER_COOLDOWNS,
    attempt_download,
    download_multi_source,
    validate_candidate_match,
)


def test_drm_candidate_discarded_immediately_without_retry(monkeypatch, tmp_path: Path):
    """When a candidate is DRM-protected, attempt_download must raise DRMProtectedCandidateError
    immediately without retrying."""
    calls = 0

    class FakeYoutubeDL:
        def __init__(self, options):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def extract_info(self, _url, download=True):
            nonlocal calls
            calls += 1
            raise yt_dlp.utils.DownloadError("This video is DRM protected")

    monkeypatch.setattr(download_engine.yt_dlp, "YoutubeDL", FakeYoutubeDL)
    monkeypatch.setattr(download_engine, "ytdlp_cookiefile", lambda: None)
    monkeypatch.setattr(download_engine, "ytdlp_extractor_args", lambda **kwargs: {})

    job_dir = tmp_path / "job"
    job_dir.mkdir()
    settings = SimpleNamespace(max_duration_seconds=900, max_file_bytes=100_000_000)

    with pytest.raises(DRMProtectedCandidateError, match="DRM protected"):
        attempt_download(
            job_dir,
            "https://soundcloud.com/test-artist/drm-track",
            "320",
            settings,
            time.monotonic(),
        )

    # Must NOT retry
    assert calls == 1


def test_multi_source_skips_drm_candidate_and_succeeds_on_fallback(monkeypatch, tmp_path: Path):
    """When strict SoundCloud candidate fails with DRM, multi-source cascade must continue
    to subsequent fallback candidates rather than failing the whole job."""
    attempted_urls = []

    def fake_attempt_download(job_dir, url, quality, settings, started, proxy=None, force_unauth=False):
        attempted_urls.append(url)
        if "drm-track" in url:
            raise DRMProtectedCandidateError("Candidate is DRM protected: stream encrypted")
        if "valid-track" in url:
            return {
                "title": "COZi - The Hunter",
                "artist": "COZi",
                "duration": 210,
                "webpage_url": url,
            }
        raise yt_dlp.utils.DownloadError("Generic candidate error")

    monkeypatch.setattr(download_engine, "attempt_download", fake_attempt_download)

    # Return DRM track for strict match, and valid track for non-strict fallback
    match_calls = 0
    def fake_find_soundcloud_match(*args, **kwargs):
        nonlocal match_calls
        match_calls += 1
        strict = kwargs.get("strict", False)
        if strict:
            return "https://soundcloud.com/artist/drm-track"
        return "https://soundcloud.com/artist/valid-track"

    monkeypatch.setattr(download_engine, "find_soundcloud_match", fake_find_soundcloud_match)

    job_dir = tmp_path / "job"
    job_dir.mkdir()
    settings = SimpleNamespace(max_duration_seconds=900, max_file_bytes=100_000_000)

    info, source = download_multi_source(
        job_dir=job_dir,
        job_id="test-drm-fallback",
        native_url="https://www.youtube.com/watch?v=problematic_drm",
        artist="COZi",
        title="The Hunter",
        duration=210,
        quality="320",
        settings=settings,
        started=time.monotonic(),
    )

    assert source == "soundcloud"
    assert info["title"] == "COZi - The Hunter"
    assert "https://soundcloud.com/artist/drm-track" in attempted_urls
    assert "https://soundcloud.com/artist/valid-track" in attempted_urls


def test_rate_limit_sets_provider_cooldown(monkeypatch, tmp_path: Path):
    """When a provider hits HTTP 429 or rate limit, provider cooldown must be set."""
    class FakeYoutubeDL:
        def __init__(self, options):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def extract_info(self, _url, download=True):
            raise yt_dlp.utils.DownloadError("HTTP Error 429: Too Many Requests")

    monkeypatch.setattr(download_engine.yt_dlp, "YoutubeDL", FakeYoutubeDL)
    monkeypatch.setattr(download_engine, "ytdlp_cookiefile", lambda: None)
    monkeypatch.setattr(download_engine, "ytdlp_extractor_args", lambda **kwargs: {})

    job_dir = tmp_path / "job"
    job_dir.mkdir()
    settings = SimpleNamespace(max_duration_seconds=900, max_file_bytes=100_000_000)

    assert not PROVIDER_COOLDOWNS.is_cooled_down("youtube")

    with pytest.raises(yt_dlp.utils.DownloadError, match="429"):
        attempt_download(
            job_dir,
            "https://www.youtube.com/watch?v=abc12345",
            "320",
            settings,
            time.monotonic(),
        )

    assert PROVIDER_COOLDOWNS.is_cooled_down("youtube")


def test_cooled_down_provider_fails_fast_in_attempt_download(tmp_path: Path):
    """When a provider is in cooldown, attempt_download fails fast without entering YoutubeDL."""
    PROVIDER_COOLDOWNS.set_cooldown("youtube", duration_seconds=60.0)
    assert PROVIDER_COOLDOWNS.is_cooled_down("youtube")

    job_dir = tmp_path / "job"
    job_dir.mkdir()
    settings = SimpleNamespace(max_duration_seconds=900, max_file_bytes=100_000_000)

    with pytest.raises(yt_dlp.utils.DownloadError, match="rate-limited|cooldown"):
        attempt_download(
            job_dir,
            "https://www.youtube.com/watch?v=abc12345",
            "320",
            settings,
            time.monotonic(),
        )


def test_multi_source_skips_cooled_down_youtube_to_fallback(monkeypatch, tmp_path: Path):
    """When YouTube is in cooldown, multi-source cascade must skip trying native YouTube
    and fast-track to alternative sources like SoundCloud."""
    attempted_urls = []

    def fake_attempt_download(job_dir, url, quality, settings, started, proxy=None, force_unauth=False):
        attempted_urls.append(url)
        if "soundcloud" in url:
            return {"title": "Artist - Title", "duration": 200, "webpage_url": url}
        raise yt_dlp.utils.DownloadError("YouTube shouldn't have been called")

    monkeypatch.setattr(download_engine, "attempt_download", fake_attempt_download)
    monkeypatch.setattr(
        download_engine,
        "find_soundcloud_match",
        lambda *args, **kwargs: "https://soundcloud.com/artist/title",
    )

    PROVIDER_COOLDOWNS.set_cooldown("youtube", duration_seconds=60.0)

    job_dir = tmp_path / "job"
    job_dir.mkdir()
    settings = SimpleNamespace(max_duration_seconds=900, max_file_bytes=100_000_000)

    info, source = download_multi_source(
        job_dir=job_dir,
        job_id="test-cooldown-skip",
        native_url="https://www.youtube.com/watch?v=exact_vid",
        artist="Artist",
        title="Title",
        duration=200,
        quality="320",
        settings=settings,
        started=time.monotonic(),
    )

    assert source == "soundcloud"
    # YouTube was NOT attempted due to cooldown
    assert "https://www.youtube.com/watch?v=exact_vid" not in attempted_urls
    assert "https://soundcloud.com/artist/title" in attempted_urls


def test_format_unavailable_permissive_fallback(monkeypatch, tmp_path: Path):
    """When requested format is not available, attempt_download must try permissive formats
    (bestaudio/best, then best) before giving up."""
    formats_seen = []

    class FakeYoutubeDL:
        def __init__(self, options):
            formats_seen.append(options.get("format"))

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def extract_info(self, _url, download=True):
            if len(formats_seen) == 1:
                raise yt_dlp.utils.DownloadError("Requested format is not available")
            return {"title": "Permissive Audio Track", "duration": 180}

    monkeypatch.setattr(download_engine.yt_dlp, "YoutubeDL", FakeYoutubeDL)
    monkeypatch.setattr(download_engine, "ytdlp_cookiefile", lambda: None)
    monkeypatch.setattr(download_engine, "ytdlp_extractor_args", lambda **kwargs: {})

    job_dir = tmp_path / "job"
    job_dir.mkdir()
    settings = SimpleNamespace(max_duration_seconds=900, max_file_bytes=100_000_000)

    # For SoundCloud track with rigid initial format:
    info = attempt_download(
        job_dir,
        "https://soundcloud.com/artist/track",
        "320",
        settings,
        time.monotonic(),
    )

    assert info["title"] == "Permissive Audio Track"
    assert len(formats_seen) == 2
    # First attempt had rigid format, second had permissive bestaudio/best
    assert "bestaudio[acodec=mp3]" in formats_seen[0]
    assert formats_seen[1] == "bestaudio/best"


def test_format_unavailable_exhaustion_raises_format_unavailable_error(monkeypatch, tmp_path: Path):
    """When even permissive formats fail with format unavailable, FormatUnavailableError is raised."""
    class FakeYoutubeDL:
        def __init__(self, options):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def extract_info(self, _url, download=True):
            raise yt_dlp.utils.DownloadError("Requested format is not available")

    monkeypatch.setattr(download_engine.yt_dlp, "YoutubeDL", FakeYoutubeDL)
    monkeypatch.setattr(download_engine, "ytdlp_cookiefile", lambda: None)
    monkeypatch.setattr(download_engine, "ytdlp_extractor_args", lambda **kwargs: {})

    job_dir = tmp_path / "job"
    job_dir.mkdir()
    settings = SimpleNamespace(max_duration_seconds=900, max_file_bytes=100_000_000)

    with pytest.raises(FormatUnavailableError, match="Requested format not available"):
        attempt_download(
            job_dir,
            "https://www.youtube.com/watch?v=unusable_track",
            "320",
            settings,
            time.monotonic(),
        )


def test_candidate_validation_version_remix_duration():
    """validate_candidate_match must reject wrong remixes, unwanted versions, and out-of-tolerance durations."""
    # 1. Matching candidate
    ref_artist = "COZi"
    ref_title = "The Hunter"
    ref_duration = 210

    ok, score, reason = validate_candidate_match(
        ref_artist,
        ref_title,
        ref_duration,
        {"title": "COZi - The Hunter (Original Mix)", "duration": 210},
        strict=False,
    )
    assert ok is True
    assert reason == "accepted"

    # 2. Unexpected remix: reference is original, candidate is Dub / Remix
    ok, score, reason = validate_candidate_match(
        ref_artist,
        ref_title,
        ref_duration,
        {"title": "COZi - The Hunter (DJ Shadow Remix)", "duration": 210},
        strict=False,
    )
    assert ok is False
    assert reason == "unexpected_remix"

    # 3. Unexpected version type: VIP
    ok, score, reason = validate_candidate_match(
        ref_artist,
        ref_title,
        ref_duration,
        {"title": "COZi - The Hunter (VIP)", "duration": 210},
        strict=False,
    )
    assert ok is False
    assert reason == "unexpected_version_type"

    # 4. Duration discrepancy > 15 seconds
    ok, score, reason = validate_candidate_match(
        ref_artist,
        ref_title,
        ref_duration,
        {"title": "COZi - The Hunter", "duration": 250},
        strict=False,
    )
    assert ok is False
    assert reason == "duration_mismatch"

    # 5. Duration within tolerance (<= 15 seconds)
    ok, score, reason = validate_candidate_match(
        ref_artist,
        ref_title,
        ref_duration,
        {"title": "COZi - The Hunter", "duration": 215},
        strict=False,
    )
    assert ok is True
    assert reason == "accepted"


def test_download_multi_source_budget_exhaustion(monkeypatch, tmp_path: Path):
    """When the time budget is exhausted, download_multi_source stops candidate cascade and raises."""
    attempts = []

    def fake_attempt_download(*args, **kwargs):
        attempts.append(True)
        raise yt_dlp.utils.DownloadError("Candidate failed")

    monkeypatch.setattr(download_engine, "attempt_download", fake_attempt_download)
    monkeypatch.setattr(download_engine, "find_soundcloud_match", lambda *args, **kwargs: None)

    job_dir = tmp_path / "job"
    job_dir.mkdir()
    settings = SimpleNamespace(max_duration_seconds=900, max_file_bytes=100_000_000)

    # Budget already elapsed before start
    past_started = time.monotonic() - 200.0

    with pytest.raises(RuntimeError, match="All download candidates failed"):
        download_multi_source(
            job_dir=job_dir,
            job_id="test-budget-exhaustion",
            native_url="https://www.youtube.com/watch?v=sample",
            artist="Artist",
            title="Title",
            duration=180,
            quality="320",
            settings=settings,
            started=past_started,
            budget_seconds=180.0,
        )

    # Because budget was already exhausted, no candidate downloads should be initiated
    assert len(attempts) == 0


def test_cooldown_not_bypassed_by_force_unauth(monkeypatch, tmp_path: Path):
    """force_unauth=True must not bypass provider cooldown."""
    PROVIDER_COOLDOWNS.set_cooldown("youtube", duration_seconds=60.0)
    assert PROVIDER_COOLDOWNS.is_cooled_down("youtube")

    job_dir = tmp_path / "job"
    job_dir.mkdir()
    settings = SimpleNamespace(max_duration_seconds=900, max_file_bytes=100_000_000)

    # 1. attempt_download with force_unauth=True must still respect cooldown
    with pytest.raises(yt_dlp.utils.DownloadError, match="rate-limited|cooldown"):
        attempt_download(
            job_dir,
            "https://www.youtube.com/watch?v=exact_vid",
            "320",
            settings,
            time.monotonic(),
            force_unauth=True,
        )

    # 2. download_multi_source must not call unauthenticated YouTube fallbacks when YouTube is in cooldown
    attempted_urls = []
    def fake_attempt(job_dir, url, quality, settings, started, proxy=None, force_unauth=False, **kwargs):
        attempted_urls.append({"url": url, "force_unauth": force_unauth})
        raise yt_dlp.utils.DownloadError("Simulated candidate failure")

    monkeypatch.setattr(download_engine, "attempt_download", fake_attempt)
    monkeypatch.setattr(download_engine, "find_soundcloud_match", lambda *args, **kwargs: None)

    with pytest.raises(RuntimeError, match="All download candidates failed"):
        download_multi_source(
            job_dir=job_dir,
            job_id="test-cooldown-unauth-guard",
            native_url="https://www.youtube.com/watch?v=exact_vid",
            artist="Artist",
            title="Title",
            duration=180,
            quality="320",
            settings=settings,
            started=time.monotonic(),
        )

    # Neither authenticated nor unauthenticated YouTube attempts should have been made
    for att in attempted_urls:
        assert "youtube" not in att["url"]


def test_native_source_label_and_cooldown_for_search_providers():
    """_native_source_label must correctly categorize scsearch and ytsearch queries."""
    assert download_engine._native_source_label("scsearch5:COZi The Hunter") == "soundcloud"
    assert download_engine._native_source_label("scsearch:The Hunter") == "soundcloud"
    assert download_engine._native_source_label("ytsearch5:COZi The Hunter") == "youtube"
    assert download_engine._native_source_label("ytsearch:The Hunter") == "youtube"
    assert download_engine._native_source_label("https://soundcloud.com/cozi/the-hunter") == "soundcloud"
    assert download_engine._native_source_label("https://www.youtube.com/watch?v=123") == "youtube"

    # Rate limiting on scsearch sets cooldown for soundcloud, not youtube
    PROVIDER_COOLDOWNS.set_cooldown(download_engine._native_source_label("scsearch5:COZi The Hunter"), 60.0)
    assert PROVIDER_COOLDOWNS.is_cooled_down("soundcloud")
    assert not PROVIDER_COOLDOWNS.is_cooled_down("youtube")


def test_budget_deadline_enforced_during_execution(monkeypatch, tmp_path: Path):
    """Budget deadline must be enforced during active download (progress hook and lock wait)."""
    job_dir = tmp_path / "job"
    job_dir.mkdir()
    settings = SimpleNamespace(max_duration_seconds=900, max_file_bytes=100_000_000)

    # 1. Progress hook terminates when deadline is passed during transfer
    class FakeYoutubeDLWithProgress:
        def __init__(self, options):
            self.progress_hooks = options.get("progress_hooks", [])

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def extract_info(self, _url, download=True):
            # Simulate time passing during transfer beyond deadline
            monkeypatch.setattr(download_engine.time, "monotonic", lambda: 1000.0)
            for hook in self.progress_hooks:
                hook({"downloaded_bytes": 1024, "total_bytes": 4096})
            return {"title": "Slow Download", "duration": 180}

    monkeypatch.setattr(download_engine.yt_dlp, "YoutubeDL", FakeYoutubeDLWithProgress)
    monkeypatch.setattr(download_engine, "ytdlp_cookiefile", lambda: None)
    monkeypatch.setattr(download_engine, "ytdlp_extractor_args", lambda **kwargs: {})

    with pytest.raises(yt_dlp.utils.DownloadError, match="Download budget exceeded"):
        attempt_download(
            job_dir,
            "https://soundcloud.com/artist/slow-track",
            "320",
            settings,
            started=800.0,
            deadline=900.0,  # monotonic is mocked to return 1000.0 during progress
        )


def test_candidate_validation_rejects_incompatible_artist_despite_identical_title():
    """Identical title must not compensate for an incompatible artist in validate_candidate_match."""
    # Defect reproduction:
    # Request: COZi / The Hunter / 210s
    # Candidate: title "The Hunter", uploader "Different Artist", duration 210s
    candidate = {
        "title": "The Hunter",
        "uploader": "Different Artist",
        "duration": 210,
    }
    ok, score, reason = validate_candidate_match("COZi", "The Hunter", 210, candidate, strict=False)
    assert ok is False
    assert reason == "artist_mismatch"
    assert score < 0.4  # Title match alone must not yield high score

    # Strict match must also reject
    ok_strict, score_strict, reason_strict = validate_candidate_match("COZi", "The Hunter", 210, candidate, strict=True)
    assert ok_strict is False
    assert reason_strict == "artist_mismatch"

    # Candidate with matching explicit artist metadata must be accepted
    candidate_valid_artist = {
        "title": "The Hunter",
        "artist": "COZi",
        "uploader": "Record Label Channel",
        "duration": 210,
    }
    ok_valid, score_valid, reason_valid = validate_candidate_match("COZi", "The Hunter", 210, candidate_valid_artist, strict=False)
    assert ok_valid is True
    assert reason_valid == "accepted"

    # Missing reference metadata (both artist and title None) must be rejected
    ok_empty, score_empty, reason_empty = validate_candidate_match(None, None, 210, candidate, strict=False)
    assert ok_empty is False
    assert reason_empty == "missing_reference_metadata"


def test_deadline_received_by_strict_and_nonstrict_soundcloud_searches(monkeypatch, tmp_path: Path):
    """find_soundcloud_match must receive deadline in both strict and non-strict fallback searches."""
    captured_searches = []

    def fake_find_sc_match(*args, **kwargs):
        captured_searches.append(kwargs)
        return None

    def fake_attempt(job_dir, url, quality, settings, started, proxy=None, force_unauth=False, **kwargs):
        raise yt_dlp.utils.DownloadError("Candidate failed")

    monkeypatch.setattr(download_engine, "find_soundcloud_match", fake_find_sc_match)
    monkeypatch.setattr(download_engine, "attempt_download", fake_attempt)

    job_dir = tmp_path / "job"
    job_dir.mkdir()
    settings = SimpleNamespace(max_duration_seconds=900, max_file_bytes=100_000_000)

    started_t = time.monotonic()
    budget_s = 75.0
    expected_deadline = started_t + budget_s

    with pytest.raises(Exception):
        download_multi_source(
            job_dir=job_dir,
            job_id="test-deadline-sc",
            native_url="https://www.youtube.com/watch?v=sample123",
            artist="Artist",
            title="Title",
            duration=180,
            quality="320",
            settings=settings,
            started=started_t,
            budget_seconds=budget_s,
        )

    # Must have performed both strict (step 3) and non-strict (step 4) soundcloud match searches
    assert len(captured_searches) >= 2
    strict_search = captured_searches[0]
    nonstrict_search = captured_searches[1]

    assert strict_search.get("strict") is True
    assert strict_search.get("deadline") is not None
    assert abs(strict_search["deadline"] - expected_deadline) < 1.0

    assert nonstrict_search.get("strict") is False
    assert nonstrict_search.get("deadline") is not None
    assert abs(nonstrict_search["deadline"] - expected_deadline) < 1.0


def test_budget_exhausted_while_waiting_for_lock(monkeypatch, tmp_path: Path):
    """When budget expires while waiting for YTDLP_LOCK or FFMPEG_SEMAPHORE, budget exceeded must be raised."""
    job_dir = tmp_path / "job"
    job_dir.mkdir()
    settings = SimpleNamespace(max_duration_seconds=900, max_file_bytes=100_000_000)

    start_time = 100.0
    deadline_time = 150.0

    class ExpiringLock:
        def acquire(self, timeout=None):
            # Monotonic advances beyond deadline while waiting for lock
            monkeypatch.setattr(download_engine.time, "monotonic", lambda: 160.0)
            return False

        def release(self):
            pass

    monkeypatch.setattr(download_engine.time, "monotonic", lambda: start_time)
    monkeypatch.setattr(download_engine, "YTDLP_LOCK", ExpiringLock())

    with pytest.raises(yt_dlp.utils.DownloadError, match="Download budget exceeded"):
        attempt_download(
            job_dir,
            "https://www.youtube.com/watch?v=lock_wait_timeout",
            "320",
            settings,
            started=start_time,
            deadline=deadline_time,
        )


def test_zero_soundcloud_queries_during_cooldown(monkeypatch):
    """find_soundcloud_match must not make any network/ydl calls when soundcloud is in cooldown."""
    PROVIDER_COOLDOWNS.set_cooldown("soundcloud", 60.0)
    assert PROVIDER_COOLDOWNS.is_cooled_down("soundcloud")

    ytdl_calls = 0

    class CountingYoutubeDL:
        def __init__(self, options):
            nonlocal ytdl_calls
            ytdl_calls += 1

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def extract_info(self, *args, **kwargs):
            return {}

    monkeypatch.setattr(download_engine.yt_dlp, "YoutubeDL", CountingYoutubeDL)

    res = download_engine.find_soundcloud_match("COZi", "The Hunter", 210)
    assert res is None
    assert ytdl_calls == 0


def test_rate_limit_in_search_aborts_subsequent_queries_and_sets_cooldown(monkeypatch):
    """When a query in find_soundcloud_match hits rate limit (429), it must apply cooldown and abort remaining queries."""
    ytdl_calls = 0

    class RateLimitedYoutubeDL:
        def __init__(self, options):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def extract_info(self, url, download=False):
            nonlocal ytdl_calls
            ytdl_calls += 1
            raise yt_dlp.utils.DownloadError("HTTP Error 429: Too Many Requests")

    monkeypatch.setattr(download_engine.yt_dlp, "YoutubeDL", RateLimitedYoutubeDL)

    assert not PROVIDER_COOLDOWNS.is_cooled_down("soundcloud")

    # Artist and title produces multiple candidate queries in build_search_queries
    res = download_engine.find_soundcloud_match("COZi", "The Hunter", 210, raw_title="COZi - The Hunter (Official)")
    assert res is None

    # Must abort immediately on first rate-limit without executing subsequent queries
    assert ytdl_calls == 1
    assert PROVIDER_COOLDOWNS.is_cooled_down("soundcloud")


def test_real_ytdlp_429_absorbed_by_ignoreerrors_sets_cooldown_and_aborts(monkeypatch):
    """Real yt-dlp absorbs ExtractorError when ignoreerrors is active, returning None.
    find_soundcloud_match must detect the 429 via logger capture or ignoreerrors=False,
    set soundcloud cooldown, and abort immediately without executing subsequent queries.
    """
    from yt_dlp.extractor.soundcloud import SoundcloudSearchIE
    from yt_dlp.utils import ExtractorError

    call_count = 0

    def fake_get_n_results(self, query, n):
        nonlocal call_count
        call_count += 1
        raise ExtractorError("HTTP Error 429: Too Many Requests", expected=True)

    monkeypatch.setattr(SoundcloudSearchIE, "_get_n_results", fake_get_n_results)
    PROVIDER_COOLDOWNS.clear()
    assert not PROVIDER_COOLDOWNS.is_cooled_down("soundcloud")

    # COZi with raw_title produces multiple candidate queries in build_search_queries
    res = download_engine.find_soundcloud_match("COZi", "The Hunter", 210, raw_title="COZi - The Hunter (Official)")
    assert res is None
    # Must stop on query 1: cooldown set, subsequent queries aborted!
    assert call_count == 1
    assert PROVIDER_COOLDOWNS.is_cooled_down("soundcloud")


def test_lock_wait_consumes_almost_entire_budget_recalculates_socket_timeout(monkeypatch, tmp_path):
    """When lock acquisition consumes most of the budget, socket_timeout must be bounded by
    the newly recalculated remaining time (< 1.0s) rather than pre-lock budget or max(1, ...).
    """
    settings = SimpleNamespace(max_duration_seconds=180, max_file_bytes=100_000_000)
    job_dir = tmp_path / "job"
    job_dir.mkdir()

    recorded_options = []

    class CapturingYDL:
        def __init__(self, options):
            recorded_options.append(dict(options))

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def extract_info(self, url, download=True):
            return {"title": "Test Track", "id": "123"}

    monkeypatch.setattr(download_engine.yt_dlp, "YoutubeDL", CapturingYDL)

    t_start = 100.0
    current_time = t_start

    def fake_monotonic():
        return current_time

    class TimeConsumingLock:
        def acquire(self, timeout=-1):
            nonlocal current_time
            # Lock acquisition consumed 1.8s of the 2.0s budget
            current_time += 1.8
            return True

        def release(self):
            pass

    monkeypatch.setattr(download_engine.time, "monotonic", fake_monotonic)
    monkeypatch.setattr(download_engine, "YTDLP_LOCK", TimeConsumingLock())

    # budget_seconds = 2.0, started = 100.0 => deadline = 102.0
    # After lock wait, current_time = 101.8 => remaining budget is 0.2s
    info = download_engine.attempt_download(job_dir, "https://youtube.com/watch?v=abc", "320", settings, started=t_start, budget_seconds=2.0)
    assert info["title"] == "Test Track"
    assert len(recorded_options) == 1
    # socket_timeout must be strictly bounded by remaining time (~0.2s) and not clamped to 1.0s or 30s
    assert recorded_options[0]["socket_timeout"] <= 0.25
    assert recorded_options[0]["socket_timeout"] > 0.0


def test_lock_wait_exceeds_budget_raises_download_budget_exceeded(monkeypatch, tmp_path):
    """When lock acquisition wait takes longer than the remaining deadline, attempt_download
    must raise DownloadError('Download budget exceeded') immediately without invoking yt-dlp.
    """
    settings = SimpleNamespace(max_duration_seconds=180, max_file_bytes=100_000_000)
    job_dir = tmp_path / "job2"
    job_dir.mkdir()

    ydl_called = False

    class FailingYDL:
        def __init__(self, options):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def extract_info(self, url, download=True):
            nonlocal ydl_called
            ydl_called = True
            return {}

    monkeypatch.setattr(download_engine.yt_dlp, "YoutubeDL", FailingYDL)

    t_start = 200.0
    current_time = t_start

    def fake_monotonic():
        return current_time

    class OverBudgetLock:
        def acquire(self, timeout=-1):
            nonlocal current_time
            # Lock wait exceeded the deadline entirely
            current_time += 2.5
            return True

        def release(self):
            pass

    monkeypatch.setattr(download_engine.time, "monotonic", fake_monotonic)
    monkeypatch.setattr(download_engine, "YTDLP_LOCK", OverBudgetLock())

    with pytest.raises(yt_dlp.utils.DownloadError, match="Download budget exceeded"):
        download_engine.attempt_download(job_dir, "https://youtube.com/watch?v=abc", "320", settings, started=t_start, budget_seconds=2.0)

    assert not ydl_called


def test_metadata_resolution_bounded_near_deadline(monkeypatch):
    """Metadata resolution via _oembed and resolve_track must obey timeout/deadline and not block."""
    from engine import media_core

    # 1. Past deadline returns empty dict immediately without calling network
    past_deadline = time.monotonic() - 1.0
    res = media_core.resolve_track("https://youtube.com/watch?v=past", deadline=past_deadline)
    assert res == {"title": None, "artist": None, "raw_title": None, "cover_url": None, "duration": None}

    # 2. _oembed with timeout <= 0 returns None immediately
    res_oe = media_core._oembed("https://www.youtube.com/oembed", "https://youtube.com/watch?v=test", timeout=0.0)
    assert res_oe is None

    # 3. YTDLP_LOCK held by another thread: resolve_track with short deadline exits gracefully on lock timeout
    acquired = media_core.YTDLP_LOCK.acquire(timeout=1.0)
    assert acquired
    try:
        # url that bypasses oembed so it hits _resolve_via_ytdlp
        near_deadline = time.monotonic() + 0.1
        t_before = time.monotonic()
        res_lock = media_core.resolve_track("https://unknownhost.com/track", deadline=near_deadline)
        t_elapsed = time.monotonic() - t_before
        assert res_lock == {"title": None, "artist": None, "raw_title": None, "cover_url": None, "duration": None}
        # Must have timed out waiting for lock in ~0.1s without hanging
        assert t_elapsed < 0.5
    finally:
        media_core.YTDLP_LOCK.release()


def test_max_downloads_reached_success_with_file_and_correct_metadata(monkeypatch, tmp_path):
    """When MaxDownloadsReached is raised on search queries and the audio file is present,
    attempt_download must succeed, return correct metadata, and retain the file.
    """
    settings = SimpleNamespace(max_duration_seconds=900, max_file_bytes=100_000_000)
    job_dir = tmp_path / "job_max_dl_success"
    job_dir.mkdir()

    class MaxDLSuccessYDL:
        def __init__(self, options):
            self.options = options

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def extract_info(self, url, download=True):
            # Simulate progress hook firing for finished download
            hooks = self.options.get("progress_hooks", [])
            for h in hooks:
                h({
                    "status": "finished",
                    "info_dict": {
                        "id": "trk_999",
                        "title": "Lilac Melody",
                        "uploader": "Eoin Dj",
                        "duration": 215,
                        "ext": "mp3",
                    },
                })
            # Simulate audio file written to job_dir
            audio_file = job_dir / "trk_999.mp3"
            audio_file.write_bytes(b"dummy mp3 data 12345")
            raise yt_dlp.utils.MaxDownloadsReached("Maximum number of downloads reached, stopping due to --max-downloads")

    monkeypatch.setattr(download_engine.yt_dlp, "YoutubeDL", MaxDLSuccessYDL)

    info = download_engine.attempt_download(
        job_dir, "scsearch5:Eoin Dj Lilac Melody", "320", settings, started=time.monotonic(), budget_seconds=60.0,
    )
    # 1. Metadata must be correct and populated from downloaded_info
    assert info is not None
    assert info.get("title") == "Lilac Melody"
    assert info.get("uploader") == "Eoin Dj"
    assert info.get("duration") == 215

    # 2. Output file must be retained on disk
    audio_files = [f for f in job_dir.iterdir() if f.is_file()]
    assert len(audio_files) == 1
    assert audio_files[0].name == "trk_999.mp3"
    assert audio_files[0].stat().st_size > 0


def test_max_downloads_reached_rejects_false_success_when_file_absent(monkeypatch, tmp_path):
    """When MaxDownloadsReached is raised but NO audio file exists on disk,
    attempt_download must NOT report false success, but must raise an error.
    """
    settings = SimpleNamespace(max_duration_seconds=900, max_file_bytes=100_000_000)
    job_dir = tmp_path / "job_max_dl_missing"
    job_dir.mkdir()

    class MaxDLMissingFileYDL:
        def __init__(self, options):
            self.options = options

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def extract_info(self, url, download=True):
            # Hook fires, but NO file is created on disk (or download failed before saving)
            hooks = self.options.get("progress_hooks", [])
            for h in hooks:
                h({
                    "status": "finished",
                    "info_dict": {
                        "id": "ghost_123",
                        "title": "Ghost Track",
                        "uploader": "Ghost Artist",
                    },
                })
            # Zero files written to job_dir!
            raise yt_dlp.utils.MaxDownloadsReached("Maximum number of downloads reached, stopping due to --max-downloads")

    monkeypatch.setattr(download_engine.yt_dlp, "YoutubeDL", MaxDLMissingFileYDL)

    with pytest.raises((yt_dlp.utils.DownloadError, RuntimeError)):
        download_engine.attempt_download(
            job_dir, "scsearch5:Ghost Track", "320", settings, started=time.monotonic(), budget_seconds=2.0,
        )

    # Must have 0 files in job_dir (no phantom success)
    assert list(job_dir.iterdir()) == []




