#!/usr/bin/env python3
"""
Spotify Resolver & Parallel Ingestion Engine for Archeo.
Resolves Spotify Tracks, Albums, and Playlists (zero credentials needed),
extracts official metadata (Artist, Title, Album, HQ Cover Art),
downloads 320kbps MP3 audio streams in parallel,
computes Camelot Key (1A-12B) and BPM, and exports for Pioneer Rekordbox.
"""

import os
import sys
import re
import json
import ssl
import urllib.request
import urllib.parse
import subprocess
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import List, Dict, Optional, Any

# Internal imports
sys.path.insert(0, os.path.dirname(__file__))
from playlist_ingester import DEFAULT_AUDIO_ROOT

SSL_CTX = ssl._create_unverified_context()
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
}


def sanitize_filename(name: str) -> str:
    """Removes invalid filesystem characters."""
    clean = re.sub(r'[\\/*?:"<>|]', "", name)
    return clean.strip()


def parse_spotify_url(url: str) -> Dict[str, str]:
    """Extracts entity type ('track', 'album', 'playlist') and ID from Spotify URL."""
    clean = url.split("?")[0].strip()
    match = re.search(r"spotify\.com/(track|album|playlist)/([a-zA-Z0-9]+)", clean)
    if match:
        return {"type": match.group(1), "id": match.group(2), "clean_url": clean}
    return {"type": "unknown", "id": "", "clean_url": clean}


def resolve_spotify_entity(url: str) -> Optional[Dict[str, Any]]:
    """
    Fetches full metadata and tracklist for any Spotify URL (Track, Album, Playlist)
    using Spotify's public embed data.
    """
    parsed = parse_spotify_url(url)
    etype = parsed.get("type")
    eid = parsed.get("id")

    if not etype or not eid:
        print(f"[Spotify Resolver] ❌ Invalid Spotify URL: {url}")
        return None

    embed_url = f"https://open.spotify.com/embed/{etype}/{eid}"
    req = urllib.request.Request(embed_url, headers=HEADERS)

    try:
        with urllib.request.urlopen(req, context=SSL_CTX, timeout=12) as resp:
            html = resp.read().decode("utf-8")
    except Exception as e:
        print(f"[Spotify Resolver] ❌ Error fetching Spotify embed: {e}")
        return None

    m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', html, re.DOTALL)
    if not m:
        print("[Spotify Resolver] ❌ Could not extract Next.js payload from Spotify.")
        return None

    try:
        data = json.loads(m.group(1))
        entity = data.get("props", {}).get("pageProps", {}).get("state", {}).get("data", {}).get("entity", {})
    except Exception as e:
        print(f"[Spotify Resolver] ❌ Error parsing JSON payload: {e}")
        return None

    if not entity:
        print("[Spotify Resolver] ❌ Entity payload empty.")
        return None

    title = entity.get("title") or entity.get("name") or "Spotify Release"
    subtitle = entity.get("subtitle") or ""
    
    # Cover art URL
    cover_url = ""
    cover_art = entity.get("coverArt", {})
    sources = cover_art.get("sources", [])
    if sources:
        cover_url = sources[0].get("url", "")

    # Release year only from Spotify's own release date (never the YouTube upload date).
    # The embed gives it for single tracks; albums and playlists leave it empty.
    iso = ((entity.get("releaseDate") or {}).get("isoString") or "")
    year = int(iso[:4]) if iso[:4].isdigit() else None

    tracks_data = []

    if etype == "track":
        artists = [a.get("name") for a in entity.get("artists", []) if a.get("name")]
        artist_str = ", ".join(artists) if artists else subtitle or "Various Artists"
        tracks_data.append({
            "index": 1,
            "title": title,
            "artist": artist_str,
            "album": title,
            "cover_url": cover_url,
            "duration_ms": entity.get("duration"),
            "year": year,
            "query": f"{artist_str} - {title} Official Audio"
        })
    else:
        # Album or Playlist
        raw_tracks = entity.get("trackList", [])
        for idx, t in enumerate(raw_tracks, 1):
            t_title = t.get("title", f"Track {idx}")
            # Spotify separates artists with non-breaking spaces (\xa0); normalize them.
            t_artist = t.get("subtitle", subtitle or "Various Artists").replace("\xa0", " ")
            tracks_data.append({
                "index": idx,
                "title": t_title,
                "artist": t_artist,
                "album": title,
                "cover_url": cover_url,
                "duration_ms": t.get("duration"),
                "query": f"{t_artist} - {t_title} Audio"
            })

    return {
        "title": title,
        "type": etype,
        "cover_url": cover_url,
        "tracks": tracks_data
    }


# Max gap (seconds) between the Spotify duration and the downloaded audio.
# Avoids picking hour-long DJ sets, short edits or previews instead of the track.
DURATION_TOLERANCE_S = float(os.environ.get("ARCHEO_DURATION_TOLERANCE", "15"))


def audio_duration_s(path: str) -> Optional[float]:
    """Duration of a local audio file in seconds (ffprobe), or None."""
    try:
        r = subprocess.run(
            ["ffprobe", "-v", "quiet", "-show_entries", "format=duration", "-of", "csv=p=0", path],
            capture_output=True, text=True, timeout=30,
        )
        return float(r.stdout.strip())
    except Exception:
        return None


def download_single_spotify_track(
    track_info: Dict[str, Any],
    output_dir: str,
    total: int,
    genre: str = "Electronic",
    library: Optional[Any] = None,
) -> Optional[Dict[str, Any]]:
    """Download one Spotify track with the Drops web engine (engine/), analyze key & BPM, tag it.

    The Spotify duration is an extra constraint: a file more than
    DURATION_TOLERANCE_S away from it is discarded (engine.local.duration_guard).
    """
    from engine.local import download_track, ref_from_spotify

    ref = ref_from_spotify(track_info)
    return download_track(
        ref, output_dir, index=track_info.get("index", 1), total=total, genre=genre, library=library,
    )


def create_spotify_tracklist_md(target_dir: str, title: str, genre: str, tracks: List[Dict[str, Any]]):
    """Generates a clean TRACKLIST.md markdown file for the DJ."""
    md_path = os.path.join(target_dir, "TRACKLIST.md")
    lines = [
        f"# 🎵 {title}",
        f"**Source:** Spotify Ingestion Engine",
        f"**Genre:** {genre}",
        f"**Total Tracks:** {len(tracks)}\n",
        "| # | Camelot | Key | BPM | Artist | Title |",
        "|---|:---:|:---:|:---:|---|---|"
    ]
    for t in tracks:
        idx = t.get("index", 1)
        cam = t.get("camelot", "N/A")
        key = t.get("key", "N/A")
        bpm = t.get("bpm", 0.0)
        art = t.get("artist", "Unknown")
        tit = t.get("title", "Unknown")
        lines.append(f"| {idx:02d} | **{cam}** | {key} | {round(bpm, 1)} | {art} | {tit} |")

    with open(md_path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


def ingest_spotify_link(url: str, genre: str = "Electronic", workers: Optional[int] = None) -> Optional[Dict[str, Any]]:
    """Full parallel workflow to ingest any Spotify Link into Drops."""
    print("=" * 65)
    print(" 🟢 SPOTIFY INGESTION & REKORDBOX PREP ENGINE 🟢 ")
    print("=" * 65)

    entity = resolve_spotify_entity(url)
    if not entity or not entity.get("tracks"):
        print("[Spotify Resolver] ❌ Could not resolve tracks from Spotify URL.")
        return None

    title = entity.get("title", "Spotify Collection")
    tracks = entity.get("tracks", [])
    total_tracks = len(tracks)

    clean_folder_name = sanitize_filename(f"{title} ({genre})")
    target_dir = os.path.join(DEFAULT_AUDIO_ROOT, clean_folder_name)
    os.makedirs(target_dir, exist_ok=True)

    from engine import PARALLEL
    from engine.local import Library
    workers = workers or PARALLEL
    library = Library(DEFAULT_AUDIO_ROOT)

    print(f"🎵 Title: {title} ({entity.get('type').upper()})")
    print(f"📊 Total Tracks Found: {total_tracks}")
    print(f"📂 Output Folder: {target_dir}")
    print(f"⚡ Parallel Workers: {workers}")
    print("-" * 65)

    results = []
    with ThreadPoolExecutor(max_workers=workers) as executor:
        futures = {
            executor.submit(
                download_single_spotify_track,
                t,
                target_dir,
                total_tracks,
                genre,
                library,
            ): t for t in tracks
        }
        for future in as_completed(futures):
            res = future.result()
            if res:
                results.append(res)

    results.sort(key=lambda x: x.get("index", 0))

    if results:
        # DJ Exports
        print("\n[Spotify Engine] 🎛️ Generating Rekordbox XML & DJ files...")
        try:
            from exporters import export_all_dj_formats
            export_all_dj_formats(
                target_dir=target_dir,
                album_title=title,
                genre=genre,
                full_mix_filename=results[0]["filename"],
                tracks=results,
                performer=results[0]["artist"]
            )
        except Exception as e:
            print(f"[Spotify Ingest] DJ Export notice: {e}")

        create_spotify_tracklist_md(target_dir, title, genre, results)

        print("\n" + "=" * 65)
        print(f"🎉 SPOTIFY INGESTION COMPLETE! {len(results)}/{total_tracks} tracks ready for Pioneer CDJ.")
        print(f"📂 Location: {target_dir}")
        print("=" * 65)

    return {"target_dir": target_dir, "tracks": results}


if __name__ == "__main__":
    if len(sys.argv) > 1:
        test_url = sys.argv[1]
        ingest_spotify_link(test_url)
    else:
        print("Usage: python3 spotify_resolver.py <spotify_url>")
