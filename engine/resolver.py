"""
Query Resolver and Text Normalizer for DropSoul.
Accurately separates Artist and Title from textual user queries (e.g. "amarcord di duoteque"),
cleans noise, and formats queries for Soulseek P2P and safe Web Fallback (ytsearch1:).
"""

from __future__ import annotations

import re
from typing import Dict, Optional, Tuple


NOISE_PATTERNS = [
    r"\b(?:official\s+video|official\s+audio|music\s+video|lyric\s+video|videoclip)\b",
    r"\b(?:hd|hq|4k|1080p|720p)\b",
    r"\b(?:free\s+download|free\s+dl|out\s+now|buy\s+now)\b",
    r"\b(?:premiere|exclusive|original\s+mix|extended\s+mix)\b",
    r"[\[\(\{](?:official|audio|video|lyrics|clip)[\]\)\}]",
]


def clean_query_text(text: str) -> str:
    """Removes common music release noise and cleans extra whitespace."""
    cleaned = text.strip()
    for pat in NOISE_PATTERNS:
        cleaned = re.sub(pat, " ", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\(\s*\)|\[\s*\]|\{\s*\}", " ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def is_web_url(text: str) -> bool:
    """Checks if the input string is an HTTP/HTTPS URL."""
    t = text.strip().lower()
    return t.startswith("http://") or t.startswith("https://") or t.startswith("www.")


def parse_artist_title(text: str) -> Tuple[Optional[str], Optional[str]]:
    """
    Parses artist and title from a query string.
    Supports formats:
      - "Title di Artist" (e.g. "amarcord di duoteque")
      - "Artist - Title" (e.g. "Duoteque - Amarcord")
      - "Artist : Title"
    """
    cleaned = clean_query_text(text)
    if not cleaned:
        return None, None

    # Pattern: "Artist - Title"
    if " - " in cleaned:
        parts = cleaned.split(" - ", 1)
        artist = parts[0].strip().title()
        title = parts[1].strip().title()
        return artist, title

    # Pattern: "Artist : Title"
    if " : " in cleaned:
        parts = cleaned.split(" : ", 1)
        artist = parts[0].strip().title()
        title = parts[1].strip().title()
        return artist, title

    # Pattern: "Title di Artist" or "Title by Artist"
    m_by = re.split(r"\s+(?:di|by)\s+", cleaned, maxsplit=1, flags=re.IGNORECASE)
    if len(m_by) == 2 and m_by[0] and m_by[1]:
        title = m_by[0].strip().title()
        artist = m_by[1].strip().title()
        return artist, title

    # Without a separator, preserve the complete title rather than guessing an artist.
    return None, cleaned.title()


def build_fallback_url(artist: Optional[str], title: Optional[str], raw: str) -> str:
    """
    Constructs a safe, non-scraping search query for yt-dlp backend.
    Uses 'ytsearch1:' which natively triggers YouTube API/search without loading HTML search pages.
    """
    if artist and title:
        query = f"{artist} {title}".strip()
    elif title:
        query = title.strip()
    else:
        query = clean_query_text(raw)

    return f"ytsearch1:{query}"
