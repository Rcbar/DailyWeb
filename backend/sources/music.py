from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from difflib import SequenceMatcher
from typing import Any
from urllib.parse import quote

from backend.config import MUSIC_CATALOG_PATH, resolve_global_proxy
from backend.db import get_recent_music_titles
from backend.sources.base import make_async_client

logger = logging.getLogger(__name__)


def qq_music_search_url(title: str, artist: str) -> str:
    q = quote(f"{title} {artist}".strip())
    return f"https://y.qq.com/n/ryqq/search?w={q}&t=song"


def _name_match_score(target_title: str, target_artist: str, cand_title: str, cand_artist: str) -> float:
    tt = target_title.lower().strip()
    ta = target_artist.lower().strip()
    ct = cand_title.lower().strip()
    ca = cand_artist.lower().strip()
    t_sim = 1.0 if (tt in ct or ct in tt) else SequenceMatcher(None, tt, ct).ratio()
    a_sim = 1.0 if (ta and (ta in ca or ca in ta)) else SequenceMatcher(None, ta, ca).ratio()
    return t_sim * 0.65 + a_sim * 0.35


async def resolve_music_previews(
    music_list: list[dict[str, Any]],
    cfg: dict[str, Any],
    fallback_personal: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """
    Resolve official playable preview audio (.m4a) and 300x300 album cover art via iTunes Search API
    so the built-in homepage audio player can play every recommended song directly in-page.
    """
    proxy = resolve_global_proxy(cfg)
    timeout = float(cfg.get("network", {}).get("timeout_seconds", 15))

    async def lookup_one(song: dict[str, Any]) -> tuple[str, str, float]:
        title = (song.get("title") or "").strip()
        artist = (song.get("artist") or "").strip()
        if not title:
            return "", "", 0.0
        for country in ("HK", "US"):
            try:
                async with make_async_client(timeout=timeout, proxy=proxy) as client:
                    resp = await client.get(
                        "https://itunes.apple.com/search",
                        params={
                            "term": f"{title} {artist}".strip(),
                            "entity": "song",
                            "limit": 5,
                            "country": country,
                        },
                    )
                    if resp.status_code != 200:
                        continue
                    results = resp.json().get("results") or []
                best_score = 0.0
                best_preview = ""
                best_cover = ""
                for cand in results:
                    prev = (cand.get("previewUrl") or "").strip()
                    if not prev:
                        continue
                    sc = _name_match_score(
                        title,
                        artist,
                        cand.get("trackName") or "",
                        cand.get("artistName") or "",
                    )
                    if sc > best_score:
                        best_score = sc
                        best_preview = prev
                        art = (cand.get("artworkUrl100") or "").strip()
                        best_cover = art.replace("100x100bb", "300x300bb") if art else ""
                if best_preview and best_score >= 0.42:
                    return best_preview, best_cover, best_score
            except Exception as exc:
                logger.debug("[music] iTunes lookup failed for %s: %s", title, exc)
        return "", "", 0.0

    results = await asyncio.gather(*(lookup_one(m) for m in music_list), return_exceptions=True)
    enriched: list[dict[str, Any]] = []
    for song, res in zip(music_list, results):
        item = dict(song)
        preview_url, cover_url, score = res if isinstance(res, tuple) else ("", "", 0.0)
        # If an AI-suggested personal pick failed verification (possible hallucinated title), fall back to verified catalog song
        if item.get("track") == "personal" and not preview_url and fallback_personal:
            fb = dict(fallback_personal)
            fb_prev, fb_cov, _ = await lookup_one(fb)
            if fb_prev:
                fb["ai_note"] = item.get("ai_note") or f"结合你的音乐风格精选 · {fb.get('mood', '')}"
                fb["preview_url"] = fb_prev
                fb["cover_url"] = fb_cov
                enriched.append(fb)
                continue
        item["preview_url"] = preview_url
        item["cover_url"] = cover_url
        enriched.append(item)
    return enriched


def pick_daily_music_candidates(
    digest_date: str,
    profile: dict[str, Any],
    public_count: int = 3,
    personal_count: int = 1,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """
    Returns:
      - public_picks: neutral cross-genre high-reputation songs (75% discovery)
      - personal_seed: info used by Qwen3.5-4B or catalog matcher to pick 1 personalized song (25%)
    """
    with MUSIC_CATALOG_PATH.open("r", encoding="utf-8") as f:
        catalog: list[dict[str, Any]] = json.load(f)

    recent_titles = get_recent_music_titles(days=10)
    pool = [m for m in catalog if m["title"] not in recent_titles]
    if len(pool) < public_count + 2:
        pool = list(catalog)

    # Deterministic shuffle by date so re-running same day is stable
    def sort_key(item: dict[str, Any]) -> str:
        raw = f"{digest_date}:{item['title']}:{item['artist']}"
        return hashlib.md5(raw.encode("utf-8")).hexdigest()

    shuffled = sorted(pool, key=sort_key)

    # Ensure genre diversity in the 3 public picks
    public_picks: list[dict[str, Any]] = []
    used_genres: set[str] = set()
    for song in shuffled:
        if len(public_picks) >= public_count:
            break
        g = song.get("genre", "")
        if g in used_genres and len(shuffled) > public_count * 2:
            continue
        used_genres.add(g)
        item = dict(song)
        item["track"] = "public"
        item["url"] = qq_music_search_url(item["title"], item["artist"])
        public_picks.append(item)

    # Fallback fill if needed
    for song in shuffled:
        if len(public_picks) >= public_count:
            break
        if all(p["title"] != song["title"] for p in public_picks):
            item = dict(song)
            item["track"] = "public"
            item["url"] = qq_music_search_url(item["title"], item["artist"])
            public_picks.append(item)

    # Also find a fallback personal pick from remaining catalog matching genres/artists
    picked_titles = {p["title"] for p in public_picks}
    remaining = [m for m in shuffled if m["title"] not in picked_titles]
    user_genres = [g.lower() for g in (profile.get("music_genres") or [])]
    user_artists = [a.lower() for a in (profile.get("music_artists") or [])]
    user_moods = [m.lower() for m in (profile.get("music_moods") or [])]

    fallback_personal = None
    best_score = -1
    for song in remaining:
        score = 0
        s_genre = (song.get("genre") or "").lower()
        s_artist = (song.get("artist") or "").lower()
        s_mood = (song.get("mood") or "").lower()
        if any(a in s_artist or s_artist in a for a in user_artists if a):
            score += 5
        if any(g in s_genre or s_genre in g for g in user_genres if g):
            score += 3
        if any(m in s_mood or s_mood in m for m in user_moods if m):
            score += 1
        if score > best_score:
            best_score = score
            fallback_personal = song

    if not fallback_personal and remaining:
        fallback_personal = remaining[0]

    personal_seed = {
        "count": personal_count,
        "music_genres": profile.get("music_genres") or [],
        "music_artists": profile.get("music_artists") or [],
        "music_moods": profile.get("music_moods") or [],
        "sample_songs": (profile.get("music_sample_songs") or [])[:15],
        "fallback": (
            {
                **fallback_personal,
                "track": "personal",
                "url": qq_music_search_url(
                    fallback_personal["title"], fallback_personal["artist"]
                ),
            }
            if fallback_personal
            else None
        ),
        "exclude_titles": list(picked_titles | recent_titles),
    }

    return public_picks, personal_seed
