from __future__ import annotations

import asyncio
import logging
from typing import Any
from urllib.parse import quote

import feedparser

from backend.config import resolve_global_proxy
from backend.sources.base import RawItem, clean_html, extract_feed_image, make_async_client

logger = logging.getLogger(__name__)

# Strict neutral public feeds (unlogged, mainstream world & domestic headlines)
WORLD_PUBLIC_FEEDS = [
    ("BBC World", "https://feeds.bbci.co.uk/news/world/rss.xml", True),
    ("NPR World", "https://feeds.npr.org/1004/rss.xml", True),
    ("Al Jazeera World", "https://www.aljazeera.com/xml/rss/all.xml", True),
    ("BBC 中文", "https://feeds.bbci.co.uk/zhongwen/simp/rss.xml", True),
    ("DW 德国之声中文", "https://rss.dw.com/xml/rss-chi-all", True),
]

CN_PUBLIC_FEEDS = [
    ("中新网 · 时政要闻", "https://www.chinanews.com.cn/rss/scroll-news.xml", False),
    ("少数派 · 首页", "https://sspai.com/feed", False),
    ("36氪 · 要闻", "https://36kr.com/feed", False),
    ("IT之家 · 资讯", "https://www.ithome.com/rss/", False),
    ("NYT 中文网", "https://cn.nytimes.com/rss/", True),
]

# Wider topical feeds for personalized recall (25% track)
WORLD_PERSONAL_FEEDS = [
    ("The Economist / Ars Tech", "https://feeds.arstechnica.com/arstechnica/index", True),
    ("MIT Technology Review", "https://www.technologyreview.com/feed/", True),
    ("Aeon Essays", "https://aeon.co/feed.rss", True),
    ("Quanta Magazine", "https://api.quantamagazine.org/feed/", True),
]

CN_PERSONAL_FEEDS = [
    ("机器之心", "https://www.jiqizhixin.com/rss", False),
    ("机核 GCORES", "https://www.gcores.com/rss", False),
    ("豆瓣书评/热门", "https://www.douban.com/feed/review/book", False),
]


async def _fetch_rss(
    source_name: str,
    url: str,
    channel: str,
    track: str,
    proxy: str | None,
    timeout: float,
    limit: int = 8,
) -> list[RawItem]:
    items: list[RawItem] = []
    try:
        async with make_async_client(timeout=timeout, proxy=proxy) as client:
            resp = await client.get(url)
            resp.raise_for_status()
            parsed = feedparser.parse(resp.content)
        for entry in parsed.entries[:limit]:
            title = clean_html(entry.get("title", ""), max_len=160)
            link = (entry.get("link") or "").strip()
            if not title or not link:
                continue
            raw_html = entry.get("summary") or entry.get("description") or ""
            if entry.get("content") and isinstance(entry.get("content"), list):
                raw_html = (entry["content"][0].get("value") or "") or raw_html
            snippet = clean_html(raw_html, max_len=360)
            full_excerpt = clean_html(raw_html, max_len=1400)
            image_url = extract_feed_image(entry)
            pub = str(entry.get("published") or entry.get("updated") or "")[:32]
            author = clean_html(entry.get("author", ""), max_len=40)
            extra: dict[str, Any] = {}
            if image_url:
                extra["image_url"] = image_url
            if full_excerpt and len(full_excerpt) > len(snippet):
                extra["full_excerpt"] = full_excerpt
            items.append(
                RawItem(
                    channel=channel,
                    track=track,
                    source_name=source_name,
                    title=title,
                    url=link,
                    author=author,
                    published_at=pub,
                    raw_snippet=snippet,
                    extra=extra,
                )
            )
    except Exception as exc:
        logger.warning("[news] %s failed: %s", source_name, exc)
    return items


async def _fetch_google_news_topic(
    topic: str,
    channel: str,
    proxy: str | None,
    timeout: float,
    lang_cn: bool = True,
) -> list[RawItem]:
    hl = "zh-CN" if lang_cn else "en-US"
    gl = "CN" if lang_cn else "US"
    ceid = "CN:zh-Hans" if lang_cn else "US:en"
    url = f"https://news.google.com/rss/search?q={quote(topic)}&hl={hl}&gl={gl}&ceid={ceid}"
    return await _fetch_rss(
        source_name=f"专题追踪 · {topic}",
        url=url,
        channel=channel,
        track="personal",
        proxy=proxy,
        timeout=timeout,
        limit=5,
    )


async def collect_news(
    cfg: dict[str, Any], profile: dict[str, Any]
) -> list[RawItem]:
    proxy = resolve_global_proxy(cfg)
    timeout = float(cfg.get("network", {}).get("timeout_seconds", 18))
    tasks = []

    for name, url, needs_proxy in WORLD_PUBLIC_FEEDS:
        tasks.append(
            _fetch_rss(
                name, url, "news_world", "public", proxy if needs_proxy else None, timeout, limit=7
            )
        )
    for name, url, needs_proxy in CN_PUBLIC_FEEDS:
        tasks.append(
            _fetch_rss(
                name, url, "news_cn", "public", proxy if needs_proxy else None, timeout, limit=7
            )
        )

    # Personal feeds
    for name, url, needs_proxy in WORLD_PERSONAL_FEEDS:
        tasks.append(
            _fetch_rss(
                name, url, "news_world", "personal", proxy if needs_proxy else None, timeout, limit=5
            )
        )
    for name, url, needs_proxy in CN_PERSONAL_FEEDS:
        tasks.append(
            _fetch_rss(
                name, url, "news_cn", "personal", proxy if needs_proxy else None, timeout, limit=5
            )
        )

    # Add up to 3 topic-specific Google News queries from user profile (via proxy)
    topics = [t.strip() for t in profile.get("topics", []) if t.strip()][:3]
    if proxy:
        for idx, topic in enumerate(topics):
            ch = "news_world" if idx % 2 == 0 else "news_cn"
            tasks.append(_fetch_google_news_topic(topic, ch, proxy, timeout, lang_cn=True))

    results = await asyncio.gather(*tasks, return_exceptions=True)
    out: list[RawItem] = []
    for res in results:
        if isinstance(res, list):
            out.extend(res)
    return out
