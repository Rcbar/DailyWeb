from __future__ import annotations

import math
import re
from difflib import SequenceMatcher
from typing import Any
from urllib.parse import urlparse, urlunparse


def normalize_url(url: str) -> str:
    url = (url or "").strip()
    if not url:
        return ""
    try:
        p = urlparse(url)
        # Keep query for search/video links that rely on params, strip common tracking
        clean_path = p.path.rstrip("/")
        return urlunparse((p.scheme.lower(), p.netloc.lower(), clean_path, "", p.query, ""))
    except Exception:
        return url


def normalize_title(title: str) -> str:
    t = (title or "").lower().strip()
    t = re.sub(r"[\s\-_|:：,，.。!！?？【】\[\]()（）《》\"'“”]+", "", t)
    return t


def is_similar_title(a: str, b: str, threshold: float = 0.72) -> bool:
    if not a or not b:
        return False
    if a == b:
        return True
    if len(a) > 8 and len(b) > 8 and (a in b or b in a):
        return True
    return SequenceMatcher(None, a, b).ratio() >= threshold


def dedupe_raw_items(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """
    Deduplicate by URL and high title similarity.
    Prefer keeping 'public' track over 'personal' if the exact same item appears in both,
    preserving the strict neutral public baseline.
    """
    ordered = sorted(items, key=lambda x: (0 if x.get("track") == "public" else 1))
    seen_urls: set[str] = set()
    seen_titles: list[str] = []
    kept: list[dict[str, Any]] = []

    for item in ordered:
        n_url = normalize_url(item.get("url", ""))
        n_title = normalize_title(item.get("title", ""))
        if not n_url or not n_title:
            continue
        if n_url in seen_urls:
            continue
        if any(is_similar_title(n_title, prev) for prev in seen_titles):
            continue
        seen_urls.add(n_url)
        seen_titles.append(n_title)
        kept.append(item)
    return kept


def filter_candidates_for_llm(
    items: list[dict[str, Any]],
    channel_limits: dict[str, int],
    blocked_keywords: list[str],
    max_per_channel: int = 36,
) -> list[dict[str, Any]]:
    """
    Pre-filter raw items before feeding to Qwen3.5-4B:
    - Blocked keywords apply ONLY to personal track (public track stays unlogged/neutral!)
    - Cap candidate count per channel & track so 4B runs quickly within 07:00-08:00.
    """
    deduped = dedupe_raw_items(items)
    blocked = [kw.strip().lower() for kw in blocked_keywords if kw.strip()]

    grouped: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for it in deduped:
        ch = it["channel"]
        tr = it["track"]
        if tr == "personal" and blocked:
            haystack = f"{it.get('title', '')} {it.get('raw_snippet', '')}".lower()
            if any(b in haystack for b in blocked):
                continue
        grouped.setdefault((ch, tr), []).append(it)

    out: list[dict[str, Any]] = []
    for ch, limit in channel_limits.items():
        pub_cap = max(limit * 2, int(max_per_channel * 0.72))
        per_cap = max(max(4, limit), int(max_per_channel * 0.38))
        out.extend(grouped.get((ch, "public"), [])[:pub_cap])
        out.extend(grouped.get((ch, "personal"), [])[:per_cap])
    return out


def mix_by_quota(
    scored_items: list[dict[str, Any]],
    channel_limits: dict[str, int],
    public_ratio: float = 0.75,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """
    Assemble final daily items per channel adhering strictly to ~75% public / ~25% personal quota.
    """
    by_channel: dict[str, dict[str, list[dict[str, Any]]]] = {}
    for it in scored_items:
        ch = it["channel"]
        tr = it["track"]
        by_channel.setdefault(ch, {"public": [], "personal": []})[tr].append(it)

    final_items: list[dict[str, Any]] = []
    channel_stats: dict[str, dict[str, int]] = {}
    total_pub = 0
    total_per = 0

    for ch, total_limit in channel_limits.items():
        pub_pool = sorted(
            by_channel.get(ch, {}).get("public", []),
            key=lambda x: float(x.get("score", 0.0)),
            reverse=True,
        )
        per_pool = sorted(
            by_channel.get(ch, {}).get("personal", []),
            key=lambda x: float(x.get("score", 0.0)),
            reverse=True,
        )

        # Target 75% public, 25% personal (e.g., for 8 -> 6 public + 2 personal; for 12 -> 9 + 3)
        target_pub = max(1, int(round(total_limit * public_ratio)))
        target_per = max(0, total_limit - target_pub)

        picked_pub = pub_pool[:target_pub]
        picked_per = per_pool[:target_per]

        # If personal pool is short, backfill with public (never exceed personal ratio cap!)
        shortfall = total_limit - (len(picked_pub) + len(picked_per))
        if shortfall > 0 and len(pub_pool) > len(picked_pub):
            extra_pub = pub_pool[len(picked_pub) : len(picked_pub) + shortfall]
            picked_pub.extend(extra_pub)

        # Interleave naturally: 3 public then 1 personal
        interleaved: list[dict[str, Any]] = []
        pi = 0
        qi = 0
        while pi < len(picked_pub) or qi < len(picked_per):
            for _ in range(3):
                if pi < len(picked_pub):
                    interleaved.append(picked_pub[pi])
                    pi += 1
            if qi < len(picked_per):
                interleaved.append(picked_per[qi])
                qi += 1

        final_items.extend(interleaved)
        channel_stats[ch] = {
            "public": len(picked_pub),
            "personal": len(picked_per),
            "total": len(interleaved),
        }
        total_pub += len(picked_pub)
        total_per += len(picked_per)

    total = total_pub + total_per
    stats = {
        "total": total,
        "public_count": total_pub,
        "personal_count": total_per,
        "public_pct": round((total_pub / total) * 100, 1) if total else 0.0,
        "personal_pct": round((total_per / total) * 100, 1) if total else 0.0,
        "channels": channel_stats,
    }
    return final_items, stats
