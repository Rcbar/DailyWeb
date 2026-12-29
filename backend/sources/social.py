from __future__ import annotations

import asyncio
import logging
from typing import Any
from urllib.parse import quote

import feedparser

from backend.config import resolve_global_proxy
from backend.sources.base import RawItem, clean_html, extract_feed_image, make_async_client

logger = logging.getLogger(__name__)


async def _fetch_weibo_hot(timeout: float) -> list[RawItem]:
    """Unlogged public Weibo Hot Search list."""
    url = "https://weibo.com/ajax/side/hotSearch"
    items: list[RawItem] = []
    try:
        async with make_async_client(
            timeout=timeout,
            proxy=None,
            headers={"Referer": "https://weibo.com/"},
        ) as client:
            resp = await client.get(url)
            resp.raise_for_status()
            data = resp.json()
        realtime = (data.get("data") or {}).get("realtime", [])
        for entry in realtime[:15]:
            if entry.get("is_ad"):
                continue
            word = (entry.get("word") or entry.get("note") or "").strip()
            if not word:
                continue
            category = (entry.get("category") or "热搜").strip()
            hot_num = entry.get("num") or 0
            label = entry.get("label_name") or ""
            items.append(
                RawItem(
                    channel="social",
                    track="public",
                    source_name="微博热搜",
                    title=word,
                    url=f"https://s.weibo.com/weibo?q={quote('#' + word + '#')}",
                    author=category,
                    raw_snippet=f"微博热搜 · 分类：{category} · 热度：{hot_num} {label}".strip(),
                    extra={"hot": hot_num, "category": category, "badge": label},
                )
            )
    except Exception as exc:
        logger.warning("[social] Weibo hot failed: %s", exc)
    return items


async def _fetch_zhihu_hot(timeout: float) -> list[RawItem]:
    """Unlogged public Zhihu Hot List (using public JSON endpoint with fallback)."""
    items: list[RawItem] = []
    urls = [
        "https://api.zhihu.com/topstory/hot-list?limit=15&reverse_order=0",
        "https://www.zhihu.com/api/v3/feed/topstory/hot-lists/total?limit=15",
    ]
    for url in urls:
        try:
            async with make_async_client(
                timeout=timeout,
                proxy=None,
                headers={"Referer": "https://www.zhihu.com/hot"},
            ) as client:
                resp = await client.get(url)
                if resp.status_code != 200:
                    continue
                payload = resp.json()
            for entry in (payload.get("data") or [])[:12]:
                target = entry.get("target") or {}
                title = clean_html(target.get("title") or "", max_len=160)
                qid = target.get("id")
                link = target.get("url") or ""
                if link.startswith("https://api.zhihu.com/questions/"):
                    link = link.replace("https://api.zhihu.com/questions/", "https://www.zhihu.com/question/")
                elif qid and not link.startswith("http"):
                    link = f"https://www.zhihu.com/question/{qid}"
                if not title or not link:
                    continue
                excerpt = clean_html(target.get("excerpt") or "", max_len=340)
                detail_text = entry.get("detail_text") or ""
                thumb = ""
                children = entry.get("children") or []
                if children and isinstance(children[0], dict):
                    thumb = (children[0].get("thumbnail") or "").strip()
                extra_zh: dict[str, Any] = {"hot": detail_text}
                if thumb:
                    extra_zh["image_url"] = thumb
                items.append(
                    RawItem(
                        channel="social",
                        track="public",
                        source_name="知乎热榜",
                        title=title,
                        url=link,
                        raw_snippet=excerpt or f"知乎热榜讨论 · {detail_text}",
                        extra=extra_zh,
                    )
                )
            if items:
                break
        except Exception as exc:
            logger.debug("[social] Zhihu hot (%s) failed: %s", url, exc)
    return items


async def _fetch_hackernews(proxy: str | None, timeout: float) -> list[RawItem]:
    """Hacker News Top Stories (global tech & ideas public plaza)."""
    items: list[RawItem] = []
    try:
        async with make_async_client(timeout=timeout, proxy=proxy) as client:
            resp = await client.get("https://hn.algolia.com/api/v1/search?tags=front_page&hitsPerPage=12")
            resp.raise_for_status()
            hits = resp.json().get("hits") or []
        for h in hits[:10]:
            title = clean_html(h.get("title") or "", max_len=180)
            link = (h.get("url") or f"https://news.ycombinator.com/item?id={h.get('objectID')}").strip()
            if not title:
                continue
            points = h.get("points") or 0
            comments = h.get("num_comments") or 0
            items.append(
                RawItem(
                    channel="social",
                    track="public",
                    source_name="Hacker News",
                    title=title,
                    url=link,
                    author=h.get("author") or "",
                    published_at=str(h.get("created_at") or "")[:10],
                    raw_snippet=f"HN 首页热议 · {points} 赞 · {comments} 条评论",
                    extra={"points": points, "comments": comments},
                )
            )
    except Exception as exc:
        logger.warning("[social] Hacker News failed: %s", exc)
    return items


async def _fetch_v2ex_hot(proxy: str | None, timeout: float) -> list[RawItem]:
    items: list[RawItem] = []
    try:
        async with make_async_client(timeout=timeout, proxy=proxy) as client:
            resp = await client.get("https://www.v2ex.com/api/topics/hot.json")
            resp.raise_for_status()
            data = resp.json()
        for t in data[:8]:
            title = clean_html(t.get("title") or "", max_len=160)
            link = (t.get("url") or "").strip()
            if not title or not link:
                continue
            node = (t.get("node") or {}).get("title") or "V2EX"
            content = clean_html(t.get("content") or "", max_len=300)
            items.append(
                RawItem(
                    channel="social",
                    track="public",
                    source_name=f"V2EX · {node}",
                    title=title,
                    url=link,
                    author=(t.get("member") or {}).get("username") or "",
                    raw_snippet=content or f"V2EX 热门讨论（{t.get('replies', 0)} 回复）",
                )
            )
    except Exception as exc:
        logger.debug("[social] V2EX failed: %s", exc)
    return items


async def _fetch_rsshub_optional(
    rsshub_url: str, profile: dict[str, Any], timeout: float
) -> list[RawItem]:
    """
    Optional plug-in slot for local RSSHub (e.g. http://127.0.0.1:1200).
    When configured in config.json, unlocks X/Twitter, Xiaohongshu, and Zhihu columns automatically.
    """
    base = rsshub_url.rstrip("/")
    if not base:
        return []

    routes = [
        ("知乎每日精选", f"{base}/zhihu/daily", "public"),
        ("微博热搜(RSSHub)", f"{base}/weibo/search/hot", "public"),
        ("小红书热门(RSSHub)", f"{base}/xiaohongshu/explore", "public"),
        ("X 热门科技(RSSHub)", f"{base}/twitter/trending/global", "public"),
    ]
    for topic in list(profile.get("topics") or [])[:2]:
        routes.append((f"知乎专题 · {topic}", f"{base}/zhihu/search/{quote(topic)}", "personal"))
        routes.append((f"小红书 · {topic}", f"{base}/xiaohongshu/search/{quote(topic)}", "personal"))

    items: list[RawItem] = []
    async with make_async_client(timeout=timeout, proxy=None) as client:
        for name, url, track in routes:
            try:
                resp = await client.get(url)
                if resp.status_code != 200:
                    continue
                parsed = feedparser.parse(resp.content)
                for entry in parsed.entries[:6]:
                    title = clean_html(entry.get("title") or "", max_len=160)
                    link = (entry.get("link") or "").strip()
                    if not title or not link:
                        continue
                    img = extract_feed_image(entry)
                    extra_r: dict[str, Any] = {}
                    if img:
                        extra_r["image_url"] = img
                    items.append(
                        RawItem(
                            channel="social",
                            track=track,
                            source_name=name,
                            title=title,
                            url=link,
                            raw_snippet=clean_html(entry.get("summary") or "", max_len=320),
                            extra=extra_r,
                        )
                    )
            except Exception as exc:
                logger.debug("[social] RSSHub route %s failed: %s", name, exc)
    return items


async def _fetch_personal_community(
    profile: dict[str, Any], proxy: str | None, timeout: float
) -> list[RawItem]:
    """Personal 25% community recall: Hacker News Algolia keyword search + Zhihu/Reddit/Substack RSS."""
    items: list[RawItem] = []
    keywords = list(profile.get("academic_keywords") or [])[:2] + list(profile.get("topics") or [])[:2]
    async with make_async_client(timeout=timeout, proxy=proxy) as client:
        for kw in keywords[:3]:
            if not kw.strip():
                continue
            try:
                resp = await client.get(
                    f"https://hn.algolia.com/api/v1/search_by_date?query={quote(kw)}&tags=story&numericFilters=points>20&hitsPerPage=4"
                )
                if resp.status_code != 200:
                    continue
                for h in (resp.json().get("hits") or [])[:3]:
                    title = clean_html(h.get("title") or "", max_len=180)
                    link = (h.get("url") or f"https://news.ycombinator.com/item?id={h.get('objectID')}").strip()
                    if not title:
                        continue
                    items.append(
                        RawItem(
                            channel="social",
                            track="personal",
                            source_name=f"深度讨论 · {kw}",
                            title=title,
                            url=link,
                            author=h.get("author") or "",
                            published_at=str(h.get("created_at") or "")[:10],
                            raw_snippet=f"关键词「{kw}」高赞社区讨论 · {h.get('points', 0)} 赞",
                        )
                    )
            except Exception as exc:
                logger.debug("[social] personal HN '%s' failed: %s", kw, exc)
    return items


async def collect_social(
    cfg: dict[str, Any], profile: dict[str, Any], active_rsshub_url: str = ""
) -> list[RawItem]:
    proxy = resolve_global_proxy(cfg)
    timeout = float(cfg.get("network", {}).get("timeout_seconds", 18))
    rsshub_url = (active_rsshub_url or "").strip()

    tasks = [
        _fetch_weibo_hot(timeout),
        _fetch_zhihu_hot(timeout),
        _fetch_hackernews(proxy, timeout),
        _fetch_v2ex_hot(proxy, timeout),
        _fetch_personal_community(profile, proxy, timeout),
    ]
    if rsshub_url:
        tasks.append(_fetch_rsshub_optional(rsshub_url, profile, timeout))

    results = await asyncio.gather(*tasks, return_exceptions=True)
    out: list[RawItem] = []
    for res in results:
        if isinstance(res, list):
            out.extend(res)
    return out
