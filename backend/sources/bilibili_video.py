from __future__ import annotations

import asyncio
import logging
import re
from datetime import datetime
from typing import Any

import feedparser

from backend.config import resolve_global_proxy
from backend.sources.base import RawItem, clean_html, make_async_client, normalize_image_url

logger = logging.getLogger(__name__)

# Bilibili public unlogged endpoints (strictly NO cookies for public track!)
BILI_HEADERS = {
    "Referer": "https://www.bilibili.com/",
    "Origin": "https://www.bilibili.com",
}

# Curated public YouTube science/humanities channels (optional, fetched via proxy if available)
YOUTUBE_PUBLIC_CHANNELS = [
    ("Kurzgesagt · 科普", "https://www.youtube.com/feeds/videos.xml?channel_id=UCsXVk37bltHxD1rDPwtNM8Q"),
    ("Veritasium · 物理科普", "https://www.youtube.com/feeds/videos.xml?channel_id=UCHnyfMqiRRG1u-2MsSQLbXA"),
    ("3Blue1Brown · 数学", "https://www.youtube.com/feeds/videos.xml?channel_id=UCYO_jab_esuFRV4b17AJtAw"),
]


def _format_duration(seconds: int | str) -> str:
    try:
        sec = int(seconds)
    except Exception:
        return ""
    if sec <= 0:
        return ""
    m, s = divmod(sec, 60)
    h, m = divmod(m, 60)
    if h:
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m}:{s:02d}"


def _format_views(num: int | None) -> str:
    if not num:
        return ""
    if num >= 10000:
        return f"{num / 10000:.1f}万"
    return str(num)


async def _fetch_bili_popular(timeout: float) -> list[RawItem]:
    """Bilibili all-site unlogged popular feed (fresh device view)."""
    url = "https://api.bilibili.com/x/web-interface/popular?ps=15&pn=1"
    items: list[RawItem] = []
    try:
        async with make_async_client(timeout=timeout, proxy=None, headers=BILI_HEADERS) as client:
            resp = await client.get(url)
            resp.raise_for_status()
            payload = resp.json()
        for v in (payload.get("data") or {}).get("list", [])[:12]:
            bvid = v.get("bvid") or ""
            title = clean_html(v.get("title") or "", max_len=150)
            if not bvid or not title:
                continue
            stat = v.get("stat") or {}
            owner = v.get("owner") or {}
            pub_ts = v.get("pubdate") or 0
            pub_str = datetime.fromtimestamp(pub_ts).strftime("%Y-%m-%d %H:%M") if pub_ts else ""
            desc = clean_html(v.get("desc") or "", max_len=300)
            tname = v.get("tname") or "热门"
            pic = normalize_image_url(v.get("pic") or "")
            items.append(
                RawItem(
                    channel="video",
                    track="public",
                    source_name=f"B站热门 · {tname}",
                    title=title,
                    url=f"https://www.bilibili.com/video/{bvid}",
                    author=owner.get("name") or "",
                    published_at=pub_str,
                    raw_snippet=desc or f"分区：{tname}；播放 {_format_views(stat.get('view'))}",
                    extra={
                        "bvid": bvid,
                        "duration": _format_duration(v.get("duration", 0)),
                        "views": _format_views(stat.get("view")),
                        "likes": _format_views(stat.get("like")),
                        "tname": tname,
                        "image_url": pic,
                        "video_embed_url": f"https://player.bilibili.com/player.html?bvid={bvid}&high_quality=1&danmaku=0",
                        "full_excerpt": clean_html(v.get("desc") or "", max_len=1200),
                    },
                )
            )
    except Exception as exc:
        logger.warning("[video] Bilibili popular failed: %s", exc)
    return items


async def _fetch_bili_region_dynamic(
    rid: int, label: str, timeout: float, limit: int = 8
) -> list[RawItem]:
    """Bilibili unlogged region dynamic/popular videos (e.g. Science=201, Humanities/History=228, Knowledge=36)."""
    url = f"https://api.bilibili.com/x/web-interface/dynamic/region?rid={rid}&ps={limit}&pn=1"
    items: list[RawItem] = []
    try:
        async with make_async_client(timeout=timeout, proxy=None, headers=BILI_HEADERS) as client:
            resp = await client.get(url)
            resp.raise_for_status()
            payload = resp.json()
        for v in (payload.get("data") or {}).get("archives", [])[:limit]:
            bvid = v.get("bvid") or ""
            title = clean_html(v.get("title") or "", max_len=150)
            if not bvid or not title:
                continue
            stat = v.get("stat") or {}
            owner = v.get("owner") or {}
            pub_ts = v.get("pubdate") or 0
            pub_str = datetime.fromtimestamp(pub_ts).strftime("%Y-%m-%d %H:%M") if pub_ts else ""
            desc = clean_html(v.get("desc") or "", max_len=300)
            pic = normalize_image_url(v.get("pic") or "")
            items.append(
                RawItem(
                    channel="video",
                    track="public",
                    source_name=f"B站 · {label}",
                    title=title,
                    url=f"https://www.bilibili.com/video/{bvid}",
                    author=owner.get("name") or "",
                    published_at=pub_str,
                    raw_snippet=desc or f"B站{label}区视频",
                    extra={
                        "bvid": bvid,
                        "duration": _format_duration(v.get("duration", 0)),
                        "views": _format_views(stat.get("view")),
                        "likes": _format_views(stat.get("like")),
                        "tname": v.get("tname") or label,
                        "image_url": pic,
                        "video_embed_url": f"https://player.bilibili.com/player.html?bvid={bvid}&high_quality=1&danmaku=0",
                        "full_excerpt": clean_html(v.get("desc") or "", max_len=1200),
                    },
                )
            )
    except Exception as exc:
        logger.warning("[video] Bilibili region %s(%s) failed: %s", label, rid, exc)
    return items


async def _fetch_bili_personal_by_keywords(
    keywords: list[str], fav_ups: list[str], timeout: float
) -> list[RawItem]:
    """
    Personal 25% track: fetch candidates from Bilibili public search/region matching user's
    taste keywords or favorite UP names without needing sensitive login cookies.
    Uses Bilibili's public search-web endpoint (with fallback to knowledge regions filtered locally).
    """
    items: list[RawItem] = []
    queries = []
    for up in fav_ups[:3]:
        if up.strip():
            queries.append(up.strip())
    for kw in keywords[:4]:
        if kw.strip() and kw.strip() not in queries:
            queries.append(kw.strip())
    if not queries:
        queries = ["科普", "历史", "哲学"]

    try:
        async with make_async_client(timeout=timeout, proxy=None, headers=BILI_HEADERS) as client:
            # First get buvid3 cookie from bilibili homepage (anonymous session cookie, NOT user login)
            try:
                await client.get("https://www.bilibili.com/")
            except Exception:
                pass

            for q in queries[:4]:
                try:
                    resp = await client.get(
                        "https://api.bilibili.com/x/web-interface/search/type",
                        params={
                            "search_type": "video",
                            "keyword": q,
                            "order": "pubdate",
                            "page": 1,
                            "page_size": 5,
                        },
                    )
                    if resp.status_code != 200:
                        continue
                    data = resp.json()
                    if data.get("code") != 0:
                        continue
                    for v in (data.get("data") or {}).get("result", [])[:4]:
                        bvid = v.get("bvid") or ""
                        title = clean_html(v.get("title") or "", max_len=150)
                        if not bvid or not title:
                            continue
                        pub_ts = v.get("pubdate") or 0
                        pub_str = (
                            datetime.fromtimestamp(pub_ts).strftime("%Y-%m-%d %H:%M")
                            if pub_ts
                            else ""
                        )
                        desc = clean_html(v.get("description") or "", max_len=300)
                        pic = normalize_image_url(v.get("pic") or "")
                        items.append(
                            RawItem(
                                channel="video",
                                track="personal",
                                source_name=f"B站定制 · {q}",
                                title=title,
                                url=f"https://www.bilibili.com/video/{bvid}",
                                author=v.get("author") or "",
                                published_at=pub_str,
                                raw_snippet=desc or f"关键词「{q}」最新视频",
                                extra={
                                    "bvid": bvid,
                                    "duration": str(v.get("duration") or ""),
                                    "views": _format_views(v.get("play")),
                                    "tname": v.get("typename") or q,
                                    "image_url": pic,
                                    "video_embed_url": f"https://player.bilibili.com/player.html?bvid={bvid}&high_quality=1&danmaku=0",
                                    "full_excerpt": clean_html(v.get("description") or "", max_len=1200),
                                },
                            )
                        )
                except Exception as inner_exc:
                    logger.debug("[video] Bili search '%s' skipped: %s", q, inner_exc)
    except Exception as exc:
        logger.warning("[video] Bilibili personal search failed: %s", exc)
    return items


async def _fetch_youtube_public(proxy: str | None, timeout: float) -> list[RawItem]:
    if not proxy:
        return []
    items: list[RawItem] = []
    async with make_async_client(timeout=timeout, proxy=proxy) as client:
        for name, url in YOUTUBE_PUBLIC_CHANNELS:
            try:
                resp = await client.get(url)
                resp.raise_for_status()
                parsed = feedparser.parse(resp.content)
                for entry in parsed.entries[:2]:
                    title = clean_html(entry.get("title") or "", max_len=150)
                    link = (entry.get("link") or "").strip()
                    if not title or not link:
                        continue
                    vid = entry.get("yt_videoid") or ""
                    if not vid:
                        m = re.search(r"[?&]v=([A-Za-z0-9_-]{6,})", link)
                        if m:
                            vid = m.group(1)
                    extra_yt: dict[str, Any] = {
                        "full_excerpt": clean_html(entry.get("summary") or "", max_len=1200),
                    }
                    if vid:
                        extra_yt["image_url"] = f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg"
                        extra_yt["video_embed_url"] = f"https://www.youtube.com/embed/{vid}"
                    items.append(
                        RawItem(
                            channel="video",
                            track="public",
                            source_name=f"YouTube · {name}",
                            title=title,
                            url=link,
                            author=clean_html(entry.get("author") or name, max_len=40),
                            published_at=str(entry.get("published") or "")[:10],
                            raw_snippet=clean_html(entry.get("summary") or "", max_len=300),
                            extra=extra_yt,
                        )
                    )
            except Exception as exc:
                logger.debug("[video] YouTube %s failed: %s", name, exc)
    return items


async def _enrich_bili_deep_context(items: list[RawItem], timeout: float) -> None:
    """
    For top Bilibili videos, fetch public video metadata (tags + full desc) and Top 3 hot comments
    so Qwen3.5-4B summarizes actual video substance and viewer takeaways rather than sparse 1-line intros.
    """
    bili_items = [it for it in items if (it.extra or {}).get("bvid")][:14]
    if not bili_items:
        return
    try:
        async with make_async_client(timeout=timeout, proxy=None, headers=BILI_HEADERS) as client:
            for it in bili_items:
                bvid = it.extra.get("bvid")
                if not bvid:
                    continue
                try:
                    vr = await client.get(
                        "https://api.bilibili.com/x/web-interface/view",
                        params={"bvid": bvid},
                    )
                    if vr.status_code != 200:
                        continue
                    vdata = (vr.json().get("data") or {})
                    aid = vdata.get("aid")
                    full_desc = clean_html(vdata.get("desc") or "", max_len=600)
                    hot_comments: list[str] = []
                    if aid:
                        cr = await client.get(
                            "https://api.bilibili.com/x/v2/reply/main",
                            params={"type": 1, "oid": aid, "mode": 3, "ps": 4},
                        )
                        if cr.status_code == 200:
                            cdata = (cr.json().get("data") or {})
                            for rep in (cdata.get("replies") or [])[:3]:
                                msg = clean_html((rep.get("content") or {}).get("message") or "", max_len=140)
                                if msg and len(msg) >= 12:
                                    hot_comments.append(msg)
                    if hot_comments:
                        it.extra["hot_comments"] = hot_comments
                        comments_blob = "；高赞观众评论：" + " | ".join(hot_comments[:2])
                        it.raw_snippet = ((full_desc or it.raw_snippet)[:220] + comments_blob)[:420]
                        it.extra["full_excerpt"] = (
                            (full_desc or it.raw_snippet)
                            + "\n\n【高赞热评看点】\n"
                            + "\n".join(f"• {c}" for c in hot_comments)
                        )
                    elif full_desc and len(full_desc) > len(it.raw_snippet):
                        it.raw_snippet = full_desc[:360]
                        it.extra["full_excerpt"] = full_desc
                except Exception:
                    continue
                await asyncio.sleep(0.08)
    except Exception as exc:
        logger.debug("[video] Bili deep enrichment skipped: %s", exc)


async def collect_videos(
    cfg: dict[str, Any], profile: dict[str, Any]
) -> list[RawItem]:
    proxy = resolve_global_proxy(cfg)
    timeout = float(cfg.get("network", {}).get("timeout_seconds", 18))

    # Public track: Popular + Science (201) + Humanities/History (228) + Society/Philosophy (124) + YouTube Science
    tasks = [
        _fetch_bili_popular(timeout),
        _fetch_bili_region_dynamic(201, "科学科普", timeout, limit=7),
        _fetch_bili_region_dynamic(228, "人文历史", timeout, limit=7),
        _fetch_bili_region_dynamic(124, "社科思辨", timeout, limit=5),
        _fetch_youtube_public(proxy, timeout),
        _fetch_bili_personal_by_keywords(
            list(profile.get("video_keywords") or profile.get("topics") or []),
            list(profile.get("bilibili_fav_ups") or []),
            timeout,
        ),
    ]

    results = await asyncio.gather(*tasks, return_exceptions=True)
    out: list[RawItem] = []
    for res in results:
        if isinstance(res, list):
            out.extend(res)

    await _enrich_bili_deep_context(out, timeout)
    return out
