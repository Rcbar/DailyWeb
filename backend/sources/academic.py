from __future__ import annotations

import asyncio
import logging
from typing import Any
from urllib.parse import quote

import feedparser

from backend.config import resolve_global_proxy
from backend.sources.base import RawItem, clean_html, extract_feed_image, make_async_client

logger = logging.getLogger(__name__)

# Neutral public cross-disciplinary academic feeds
ACADEMIC_PUBLIC_FEEDS = [
    ("ScienceDaily Top", "https://www.sciencedaily.com/rss/top/science.xml", True),
    ("Phys.org Highlights", "https://phys.org/rss-feed/breaking/", True),
    ("Quanta Magazine · 科学", "https://www.quantamagazine.org/feed/", True),
    ("Live Science", "https://www.livescience.com/feeds/all", True),
]


async def _fetch_feed(
    source_name: str,
    url: str,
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
            title = clean_html(entry.get("title", ""), max_len=200)
            link = (entry.get("link") or "").strip()
            if not title or not link:
                continue
            raw_html = entry.get("summary") or ""
            snippet = clean_html(raw_html, max_len=420)
            full_excerpt = clean_html(raw_html, max_len=1600)
            image_url = extract_feed_image(entry)
            pub = str(entry.get("published") or entry.get("updated") or "")[:32]
            author = clean_html(entry.get("author", ""), max_len=60)
            extra: dict[str, Any] = {}
            if image_url:
                extra["image_url"] = image_url
            if full_excerpt:
                extra["full_excerpt"] = full_excerpt
            items.append(
                RawItem(
                    channel="academic",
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
        logger.warning("[academic] %s failed: %s", source_name, exc)
    return items


async def _fetch_hf_daily_papers(proxy: str | None, timeout: float) -> list[RawItem]:
    """HuggingFace Daily Papers public API (unlogged trending AI/ML papers)."""
    items: list[RawItem] = []
    url = "https://huggingface.co/api/daily_papers"
    try:
        async with make_async_client(timeout=timeout, proxy=proxy) as client:
            resp = await client.get(url)
            resp.raise_for_status()
            data = resp.json()
        for entry in data[:8]:
            paper = entry.get("paper") or {}
            pid = paper.get("id") or ""
            title = clean_html(entry.get("title") or paper.get("title") or "", max_len=200)
            if not title or not pid:
                continue
            abstract_raw = paper.get("summary") or entry.get("summary") or ""
            abstract = clean_html(abstract_raw, max_len=420)
            full_abstract = clean_html(abstract_raw, max_len=1600)
            thumb = entry.get("thumbnail") or ""
            upvotes = paper.get("upvotes", 0)
            authors = [a.get("name", "") for a in (paper.get("authors") or [])[:3] if a.get("name")]
            extra_hf: dict[str, Any] = {"upvotes": upvotes, "arxiv_id": pid, "full_excerpt": full_abstract}
            if thumb:
                extra_hf["image_url"] = thumb
            items.append(
                RawItem(
                    channel="academic",
                    track="public",
                    source_name="HF Daily Papers",
                    title=title,
                    url=f"https://huggingface.co/papers/{pid}",
                    author=", ".join(authors),
                    published_at=str(entry.get("publishedAt") or "")[:10],
                    raw_snippet=abstract,
                    extra=extra_hf,
                )
            )
    except Exception as exc:
        logger.warning("[academic] HF Daily Papers failed: %s", exc)
    return items


async def _fetch_arxiv_personal(
    keywords: list[str], proxy: str | None, timeout: float
) -> list[RawItem]:
    """Query arXiv Atom API using user's academic keywords (25% personal track)."""
    if not keywords:
        return []
    # Build clean OR query across up to 4 keywords
    cleaned = [kw.strip() for kw in keywords if kw.strip()][:4]
    query_parts = [f'all:"{kw}"' if " " in kw else f"all:{kw}" for kw in cleaned]
    search_query = quote(" OR ".join(query_parts))
    url = (
        f"https://export.arxiv.org/api/query?search_query={search_query}"
        "&sortBy=submittedDate&sortOrder=descending&max_results=10"
    )
    return await _fetch_feed(
        source_name="arXiv 定制论文",
        url=url,
        track="personal",
        proxy=proxy,
        timeout=timeout,
        limit=10,
    )


async def _fetch_openalex_personal(
    keywords: list[str], proxy: str | None, timeout: float
) -> list[RawItem]:
    """Query OpenAlex (fast, free, cross-disciplinary scholarly API) for user's academic keywords."""
    if not keywords:
        return []
    items: list[RawItem] = []
    async with make_async_client(timeout=timeout, proxy=proxy) as client:
        for kw in [k.strip() for k in keywords if k.strip()][:3]:
            try:
                resp = await client.get(
                    "https://api.openalex.org/works",
                    params={
                        "search": kw,
                        "sort": "publication_date:desc",
                        "per-page": 4,
                        "filter": "has_abstract:true",
                    },
                )
                if resp.status_code != 200:
                    continue
                for w in (resp.json().get("results") or [])[:3]:
                    title = clean_html(w.get("title") or "", max_len=200)
                    link = (
                        (w.get("primary_location") or {}).get("landing_page_url")
                        or w.get("doi")
                        or w.get("id")
                        or ""
                    ).strip()
                    if not title or not link:
                        continue
                    # Reconstruct short abstract from OpenAlex inverted index
                    inv = w.get("abstract_inverted_index") or {}
                    words_pos: list[tuple[int, str]] = []
                    for word, positions in inv.items():
                        for pos in positions:
                            if pos < 70:
                                words_pos.append((pos, word))
                    words_pos.sort(key=lambda x: x[0])
                    abstract = " ".join(w_str for _, w_str in words_pos)[:380]
                    authors = [
                        (a.get("author") or {}).get("display_name", "")
                        for a in (w.get("authorships") or [])[:3]
                    ]
                    items.append(
                        RawItem(
                            channel="academic",
                            track="personal",
                            source_name=f"OpenAlex · {kw}",
                            title=title,
                            url=link,
                            author=", ".join(a for a in authors if a),
                            published_at=str(w.get("publication_date") or "")[:10],
                            raw_snippet=abstract or f"最新学术研究（关键词：{kw}）",
                        )
                    )
            except Exception as exc:
                logger.debug("[academic] OpenAlex '%s' failed: %s", kw, exc)
    return items


async def _fetch_semantic_scholar_personal(
    keywords: list[str], proxy: str | None, timeout: float
) -> list[RawItem]:
    """Query Semantic Scholar public Graph API for user's academic keywords."""
    if not keywords:
        return []
    items: list[RawItem] = []
    async with make_async_client(timeout=timeout, proxy=proxy) as client:
        for kw in [k.strip() for k in keywords if k.strip()][:2]:
            try:
                resp = await client.get(
                    "https://api.semanticscholar.org/graph/v1/paper/search",
                    params={
                        "query": kw,
                        "limit": 4,
                        "fields": "title,url,abstract,year,authors,publicationDate",
                    },
                )
                if resp.status_code != 200:
                    continue
                for p in (resp.json().get("data") or [])[:3]:
                    title = clean_html(p.get("title") or "", max_len=200)
                    link = (p.get("url") or "").strip()
                    abstract = clean_html(p.get("abstract") or "", max_len=420)
                    if not title or not link:
                        continue
                    authors = [a.get("name", "") for a in (p.get("authors") or [])[:3] if a.get("name")]
                    items.append(
                        RawItem(
                            channel="academic",
                            track="personal",
                            source_name=f"Semantic Scholar · {kw}",
                            title=title,
                            url=link,
                            author=", ".join(authors),
                            published_at=str(p.get("publicationDate") or p.get("year") or "")[:10],
                            raw_snippet=abstract or f"Semantic Scholar 定制研究：{kw}",
                            extra={"full_excerpt": clean_html(p.get("abstract") or "", max_len=1600)},
                        )
                    )
            except Exception as exc:
                logger.debug("[academic] Semantic Scholar '%s' failed: %s", kw, exc)
    return items


async def collect_academic(
    cfg: dict[str, Any], profile: dict[str, Any]
) -> list[RawItem]:
    proxy = resolve_global_proxy(cfg)
    timeout = float(cfg.get("network", {}).get("timeout_seconds", 18))
    tasks = [
        _fetch_feed(name, url, "public", proxy if needs_proxy else None, timeout, limit=6)
        for name, url, needs_proxy in ACADEMIC_PUBLIC_FEEDS
    ]
    tasks.append(_fetch_hf_daily_papers(proxy, timeout))

    # Personal track keywords
    kw = list(profile.get("academic_keywords") or [])
    if not kw:
        kw = ["artificial intelligence", "physics", "history"]
    tasks.append(_fetch_openalex_personal(kw, proxy, timeout))
    tasks.append(_fetch_semantic_scholar_personal(kw, proxy, timeout))

    results = await asyncio.gather(*tasks, return_exceptions=True)
    out: list[RawItem] = []
    for res in results:
        if isinstance(res, list):
            out.extend(res)
    return out
