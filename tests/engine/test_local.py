"""Archeo-only layer: Spotify duration guard, ranked pick, text-as-search, tags, library, Soulseek."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from engine import download_engine as de
from engine import local, soulseek
from engine.local import TrackRef


def make_audio(path: Path, seconds: int, metadata: dict[str, str] | None = None) -> Path:
    cmd = ["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}",
           "-ac", "2", "-b:a", "128k"]
    for k, v in (metadata or {}).items():
        cmd += ["-metadata", f"{k}={v}"]
    subprocess.run(cmd + [str(path)], check=True)
    return path


# ------------------------------------------------------------ reference

def test_text_query_becomes_search_url_so_first_result_is_never_taken_blindly():
    ref = local.ref_from_text("Moodymann - Shades of Jae")
    url = local.native_url(ref)
    assert url.startswith("https://www.youtube.com/results?search_query=")
    # the engine treats it as a search page: no direct "native" download
    assert "search_query" in url


def test_text_search_runs_validated_cascade_and_rejects_wrong_first_result(monkeypatch, tmp_path):
    """Web bug reproduced: with ytsearch1 the first result is downloaded unchecked.
    With the search URL every YouTube candidate goes through validate_candidate_match."""
    calls = []

    def fake_attempt(job_dir, url, quality, settings, started, **kw):
        calls.append(url)
        (job_dir / "source.mp3").write_bytes(b"x" * 10)
        if url.startswith("ytsearch"):
            return {"title": "Totally Different Song", "uploader": "Someone", "duration": 200}
        return {"title": "Moodymann - Shades of Jae", "uploader": "Moodymann", "duration": 400}

    monkeypatch.setattr(de, "attempt_download", fake_attempt)
    monkeypatch.setattr(de, "find_soundcloud_match", lambda *a, **k: None)

    ref = TrackRef(artist="Moodymann", title="Shades of Jae")
    with pytest.raises(RuntimeError):
        de.download_multi_source(tmp_path, "t", local.native_url(ref), ref.artist, ref.title, None,
                                 "320", local.SETTINGS, 0.0)
    assert calls and all(u.startswith("ytsearch5:") for u in calls)

    # same input the web uses today: the unchecked native step accepts the wrong song
    calls.clear()
    info, source = de.download_multi_source(tmp_path, "t", "ytsearch1:Moodymann Shades of Jae", ref.artist, ref.title,
                                            None, "320", local.SETTINGS, 0.0)
    assert calls[0].startswith("ytsearch1:") and info["title"] == "Totally Different Song"


def test_spotify_ref_keeps_duration_in_seconds_and_year():
    ref = local.ref_from_spotify({"artist": "A", "title": "T", "duration_ms": 401_600, "album": "Al", "year": 1997})
    assert ref.duration == 402 and ref.year == 1997 and ref.source == "spotify"


# ------------------------------------------------------------ Spotify duration guard

def test_duration_guard_rejects_file_outside_tolerance(tmp_path):
    audio = make_audio(tmp_path / "a.mp3", 40)
    ok, why = local.duration_guard(TrackRef("A", "T", duration=70, source="spotify"), audio)
    assert not ok and "Spotify 70s" in why


def test_duration_guard_accepts_within_tolerance(tmp_path):
    audio = make_audio(tmp_path / "a.mp3", 40)
    assert local.duration_guard(TrackRef("A", "T", duration=52, source="spotify"), audio)[0]


def test_duration_guard_ignored_without_spotify(tmp_path):
    audio = make_audio(tmp_path / "a.mp3", 40)
    assert local.duration_guard(TrackRef("A", "T", duration=300, source="text"), audio)[0]


def test_engine_result_with_wrong_spotify_duration_goes_to_ranked_pick(monkeypatch, tmp_path):
    monkeypatch.setattr(local.soulseek, "enabled", lambda: False)

    def fake_multi(job_dir, *a, **k):
        make_audio(job_dir / "source.mp3", 20)
        return {"title": "x"}, "soundcloud"

    picked = {}

    def fake_ranked(ref, workdir, quality, log):
        picked["called"] = True
        return make_audio(workdir / "source.mp3", 60), "youtube", {}

    monkeypatch.setattr(de, "download_multi_source", fake_multi)
    monkeypatch.setattr(local, "ranked_pick", fake_ranked)
    got = local.fetch_audio(TrackRef("A", "T", duration=60, source="spotify"), tmp_path / "w", log=lambda m: None)
    assert picked["called"] and got[1] == "youtube"


# ------------------------------------------------------------ ranked pick

class FakeYDL:
    entries: list = []

    def __init__(self, opts):
        self.opts = opts

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def extract_info(self, url, download=False):
        assert download is False and self.opts["extract_flat"]
        return {"entries": list(self.entries)}


def test_ranked_pick_compares_all_results_before_downloading(monkeypatch):
    FakeYDL.entries = [
        {"id": "a", "title": "Artist - Track (Someone Remix)", "channel": "Artist", "duration": 300},
        {"id": "b", "title": "Artist - Track", "channel": "Artist", "duration": 240},   # 60 s off
        {"id": "c", "title": "Artist - Track", "channel": "Artist", "duration": 302},   # the one
        {"id": "d", "title": "Other - Song", "channel": "Other", "duration": 300},
    ]
    monkeypatch.setattr(local.yt_dlp, "YoutubeDL", FakeYDL)
    ranked = local.list_youtube_candidates(TrackRef("Artist", "Track", duration=300, source="spotify"), log=lambda m: None)
    urls = [u for _s, _g, u, _e in ranked]
    assert urls[0].endswith("v=c")
    assert not any(u.endswith(("v=a", "v=b", "v=d")) for u in urls)


def test_ranked_pick_downloads_best_and_rechecks_duration(monkeypatch, tmp_path):
    monkeypatch.setattr(local, "list_youtube_candidates", lambda ref, log: [
        (0.9, 0.0, "https://www.youtube.com/watch?v=bad", {"title": "bad"}),
        (0.8, 1.0, "https://www.youtube.com/watch?v=good", {"title": "good"}),
    ])
    lengths = {"bad": 10, "good": 60}

    def fake_attempt(job_dir, url, *a, **k):
        make_audio(job_dir / "source.mp3", lengths[url.split("=")[-1]])
        return {"title": url}

    monkeypatch.setattr(de, "attempt_download", fake_attempt)
    tmp_path.mkdir(exist_ok=True)
    path, source, info = local.ranked_pick(TrackRef("A", "T", duration=60, source="spotify"), tmp_path, "320", lambda m: None)
    assert info["title"].endswith("good") and source == "youtube"


# ------------------------------------------------------------ tags

def _id3(path):
    from mutagen.id3 import ID3
    return ID3(path)


def test_tags_wipe_junk_and_write_tkey_track_total(tmp_path, monkeypatch):
    audio = make_audio(tmp_path / "t.mp3", 5, {
        "major_brand": "dash", "compatible_brands": "iso6mp41", "minor_version": "0",
        "description": "Subscribe to my channel!", "synopsis": "video text", "date": "20230115",
    })
    monkeypatch.setattr(local, "fetch_cover", lambda url: None)
    ref = TrackRef("Artist", "Track", source="spotify", album="Album")
    local.tag_track(audio, ref, genre="Jazz", track_no=3, total=30, camelot="8A", key_name="A minor", bpm=121.6)
    tags = _id3(audio)
    keys = set(tags.keys())
    assert str(tags["TKEY"]) == "8A"
    assert str(tags["TXXX:initialkey"]) == "8A"
    assert str(tags["TRCK"]) == "3/30"
    assert str(tags["TBPM"]) == "122"
    assert str(tags["TIT2"]) == "Track" and str(tags["TPE1"]) == "Artist"
    assert not any(k.startswith(("TDRC", "TYER", "TDAT")) for k in keys), keys  # no year without real data
    junk = [k for k in keys if k.startswith("TXXX") and k != "TXXX:initialkey"]
    assert junk == [], junk


def test_tags_write_real_release_year(tmp_path, monkeypatch):
    audio = make_audio(tmp_path / "t.mp3", 3)
    monkeypatch.setattr(local, "fetch_cover", lambda url: None)
    local.tag_track(audio, TrackRef("A", "T", year=1997), genre=None, track_no=1, total=2,
                    camelot=None, key_name=None, bpm=None)
    tags = _id3(audio)
    assert "1997" in str(tags.get("TDRC") or tags.get("TYER"))


def test_playlist_tag_audio_key_bpm_writes_tkey(tmp_path):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from playlist_ingester import tag_audio_key_bpm
    audio = make_audio(tmp_path / "t.mp3", 3)
    tag_audio_key_bpm(str(audio), "A minor", "8A", 124.2)
    tags = _id3(audio)
    assert str(tags["TKEY"]) == "8A" and str(tags["TBPM"]) == "124"


# ------------------------------------------------------------ library / file names

def test_file_stem_keeps_existing_numbering():
    ref = TrackRef("Art/ist", "Ti:tle")
    assert local.file_stem(ref, 3, 30) == "03. Artist - Title"
    assert local.file_stem(ref, 3, 120) == "003. Artist - Title"
    assert local.file_stem(ref, 3, 30, width=3) == "003. Artist - Title"


def test_library_finds_track_in_another_folder_and_checks_duration(tmp_path):
    other = tmp_path / "[SET] DigG"
    other.mkdir()
    make_audio(other / "07. Moodymann - Shades of Jae.mp3", 30)
    lib = local.Library(tmp_path)
    assert lib.find("Moodymann", "Shades Of Jae", None)
    assert lib.find("Moodymann", "Shades of Jae", 31)
    assert lib.find("Moodymann", "Shades of Jae", 200) is None
    assert lib.find("Moodymann", "Shades of Jae", None, exclude_dir=other) is None


def test_download_track_skips_file_already_in_library(tmp_path, monkeypatch):
    other = tmp_path / "old"
    other.mkdir()
    make_audio(other / "01. A - T.mp3", 40)
    monkeypatch.setattr(local, "_analyze", lambda p: ("A minor", "8A", 120.0))
    monkeypatch.setattr(local, "fetch_audio", lambda *a, **k: pytest.fail("must not download"))
    res = local.download_track(TrackRef("A", "T", duration=40, source="spotify"), tmp_path / "new",
                               index=1, total=1, library=local.Library(tmp_path), log=lambda m: None)
    assert res["source"] == "library" and res["filename"].startswith("../old/")


def test_download_track_saves_numbered_file_and_tags(tmp_path, monkeypatch):
    monkeypatch.setattr(local, "_analyze", lambda p: ("A minor", "8A", 120.0))
    monkeypatch.setattr(local, "fetch_cover", lambda url: None)
    monkeypatch.setattr(local, "fetch_audio",
                        lambda ref, workdir, **k: (make_audio(workdir / "source.mp3", 3) if workdir.mkdir(parents=True) is None else None, "soundcloud", {}))
    res = local.download_track(TrackRef("A", "T"), tmp_path, index=2, total=10, log=lambda m: None)
    assert res["filename"] == "02. A - T.mp3" and res["source"] == "soundcloud"
    assert str(_id3(tmp_path / "02. A - T.mp3")["TRCK"]) == "2/10"
    assert not (tmp_path / ".archeo_tmp").exists()


# ------------------------------------------------------------ parallel downloads

def test_parallel_slots_follow_env():
    code = "import engine.media_core as m, engine.download_engine as d; " \
           "print(d.YTDLP_LOCK._value, d.YTDLP_LOCK is m.YTDLP_LOCK)"
    root = Path(__file__).resolve().parents[2]
    out = subprocess.run([sys.executable, "-c", code], cwd=root, capture_output=True, text=True,
                         env={**os.environ, "ARCHEO_PARALLEL": "4"}).stdout.split()
    assert out == ["4", "True"]


# ------------------------------------------------------------ Soulseek

def _result(filename, ext="flac", length=300, bitrate=None):
    return SimpleNamespace(filename=filename, extension=ext, bitrate_kbps=bitrate, username="peer",
                           raw_response={"length": length}, is_lossless=ext == "flac")


class FakeSlsk:
    base_url = "http://slskd"
    api_key = ""

    def __init__(self, results):
        self.results = results
        self.enqueued = []

    def is_online(self):
        return True

    def search_track(self, artist, title, wait_for_results_sec=8):
        return self.results

    def enqueue_download(self, cand):
        self.enqueued.append(cand.filename)
        return True


def test_soulseek_validates_candidates_like_the_web():
    client = FakeSlsk([
        _result("Music\\Artist\\Album\\01 - Track (Someone Remix).flac"),
        _result("Music\\Artist\\Album\\02 - Track.flac", length=120),   # wrong duration
        _result("Music\\Artist\\Album\\03 - Track.flac"),
    ])
    picked = soulseek.pick_candidates(client, "Artist", "Track", 300)
    assert [c.filename.split("\\")[-1] for c in picked] == ["03 - Track.flac"]


def test_soulseek_fetch_waits_for_slskd_and_moves_file(tmp_path, monkeypatch):
    downloads = tmp_path / "slskd"
    (downloads / "Album").mkdir(parents=True)
    monkeypatch.setenv("ARCHEO_SLSKD_DOWNLOADS", str(downloads))
    client = FakeSlsk([_result("Music\\Artist\\Album\\03 - Track.flac")])
    states = iter(["Queued, Remotely", "InProgress", "Completed, Succeeded"])

    def fake_state(c, user, filename):
        s = next(states)
        if "Succeeded" in s:
            (downloads / "Album" / "03 - Track.flac").write_bytes(b"f" * 1000)
        return s

    monkeypatch.setattr(soulseek, "_transfer_state", fake_state)
    got = soulseek.fetch("Artist", "Track", 300, tmp_path / "w", client=client, poll_seconds=0, log=lambda m: None)
    assert got == tmp_path / "w" / "source.flac" and got.stat().st_size == 1000


def test_soulseek_off_by_env(monkeypatch):
    monkeypatch.setenv("ARCHEO_SOULSEEK", "0")
    assert soulseek.enabled(client=FakeSlsk([])) is False
