from __future__ import annotations

import hashlib
import json
from datetime import datetime
from typing import Any

from backend.config import POETRY_CORPUS_PATH
from backend.db import get_recent_poetry_ids


def _current_season(month: int) -> str:
    if month in (3, 4, 5):
        return "春"
    if month in (6, 7, 8):
        return "夏"
    if month in (9, 10, 11):
        return "秋"
    return "冬"


def pick_daily_poetry(
    digest_date: str, profile: dict[str, Any]
) -> dict[str, Any]:
    with POETRY_CORPUS_PATH.open("r", encoding="utf-8") as f:
        corpus: list[dict[str, Any]] = json.load(f)

    recent_ids = get_recent_poetry_ids(days=18)
    candidates = [p for p in corpus if p["id"] not in recent_ids] or corpus

    # Deterministic daily choice: ~25% of days bias toward user profile themes, 75% neutral classic rotation
    day_hash = int(hashlib.md5(digest_date.encode("utf-8")).hexdigest()[:8], 16)
    use_personal = (day_hash % 4) == 0

    month = int(digest_date.split("-")[1]) if "-" in digest_date else datetime.now().month
    season = _current_season(month)

    chosen = None
    track = "public"

    if use_personal:
        profile_text = " ".join(
            list(profile.get("topics") or [])
            + list(profile.get("video_keywords") or [])
            + [profile.get("summary") or ""]
        )
        scored = []
        for p in candidates:
            hit = sum(1 for t in p.get("themes", []) if t in profile_text)
            if p.get("season") == season:
                hit += 0.5
            scored.append((hit, p))
        scored.sort(key=lambda x: x[0], reverse=True)
        if scored and scored[0][0] > 0:
            chosen = dict(scored[0][1])
            track = "personal"

    if chosen is None:
        # Neutral classic rotation with gentle seasonal preference
        seasonal = [p for p in candidates if p.get("season") in (season, "四季")]
        pool = seasonal or candidates
        chosen = dict(pool[day_hash % len(pool)])
        track = "public"

    chosen["track"] = track
    return chosen
