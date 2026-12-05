"""Unit tests for DropSoul Resolver and Fallback Query Builder."""

from engine.resolver import (
    clean_query_text,
    is_web_url,
    parse_artist_title,
    build_fallback_url,
)


def test_is_web_url():
    assert is_web_url("https://www.youtube.com/watch?v=123") is True
    assert is_web_url("http://soundcloud.com/artist/track") is True
    assert is_web_url("www.youtube.com/watch?v=123") is True
    assert is_web_url("amarcord di duoteque") is False
    assert is_web_url("Duoteque - Amarcord") is False


def test_parse_artist_title_with_di():
    artist, title = parse_artist_title("amarcord di duoteque")
    assert artist == "Duoteque"
    assert title == "Amarcord"


def test_parse_artist_title_with_dash():
    artist, title = parse_artist_title("Kerri Chandler - Atmospheric Beats")
    assert artist == "Kerri Chandler"
    assert title == "Atmospheric Beats"


def test_parse_artist_title_noise_removal():
    artist, title = parse_artist_title("Duoteque - Amarcord (Official Video) [HQ]")
    assert artist == "Duoteque"
    assert title == "Amarcord"


def test_build_fallback_url():
    fallback = build_fallback_url("Duoteque", "Amarcord", "amarcord di duoteque")
    assert fallback == "ytsearch1:Duoteque Amarcord"

    fallback_no_artist = build_fallback_url(None, "Amarcord", "amarcord")
    assert fallback_no_artist == "ytsearch1:Amarcord"


def test_explicit_artist_separator_precedes_by_in_title():
    assert parse_artist_title("Kerri Chandler - Stand By Me") == ("Kerri Chandler", "Stand By Me")
    assert parse_artist_title("Artist : Stand By Me") == ("Artist", "Stand By Me")


def test_free_text_keeps_full_title_without_guessing_artist():
    assert parse_artist_title("atmospheric beats remix") == (None, "Atmospheric Beats Remix")


def test_empty_delimiters_removed_but_mix_details_preserved():
    assert clean_query_text("Title (Official Audio) [HQ] { }") == "Title"
    assert clean_query_text("Title (Club Remix)") == "Title (Club Remix)"
