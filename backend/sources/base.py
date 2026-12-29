from __future__ import annotations

import re
import warnings
from dataclasses import dataclass, field
from typing import Any

import httpx
from bs4 import BeautifulSoup, MarkupResemblesLocatorWarning

warnings.filterwarnings("ignore", category=MarkupResemblesLocatorWarning)

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
}


@dataclass
class RawItem:
    channel: str  # news_world | news_cn | academic | video | social
    track: str  # public | personal
    source_name: str
    title: str
    url: str
    author: str = ""
    published_at: str = ""
    raw_snippet: str = ""
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "channel": self.channel,
            "track": self.track,
            "source_name": self.source_name,
            "title": self.title.strip(),
            "url": self.url.strip(),
            "author": self.author.strip(),
            "published_at": self.published_at.strip(),
            "raw_snippet": self.raw_snippet.strip(),
            "extra": self.extra,
        }


def clean_html(text: str, max_len: int = 420) -> str:
    if not text:
        return ""
    soup = BeautifulSoup(text, "html.parser")
    plain = soup.get_text(" ", strip=True)
    plain = re.sub(r"\s+", " ", plain).strip()
    if len(plain) > max_len:
        return plain[: max_len - 1] + "…"
    return plain


def normalize_image_url(url: str) -> str:
    u = (url or "").strip()
    if not u:
        return ""
    if u.startswith("//"):
        u = "https:" + u
    elif u.startswith("http://"):
        # Upgrade common CDN links to HTTPS
        if any(dom in u for dom in ("hdslb.com", "ytimg.com", "sinaimg.cn", "zhimg.com", "mzstatic.com")):
            u = "https://" + u[len("http://") :]
    if not u.startswith(("http://", "https://")):
        return ""
    return u


def extract_feed_image(entry: Any) -> str:
    """Extract best cover image URL from a feedparser entry (media_content, thumbnail, enclosure, or HTML img)."""
    for key in ("media_content", "media_thumbnail"):
        media = entry.get(key)
        if isinstance(media, list):
            for m in media:
                url = normalize_image_url(m.get("url", ""))
                if url and not url.endswith((".svg", ".ico")):
                    return url

    for enc in entry.get("enclosures") or []:
        t = str(enc.get("type") or "")
        href = normalize_image_url(enc.get("href") or enc.get("url") or "")
        if href and ("image" in t or re.search(r"\.(jpg|jpeg|png|webp)(\?|$)", href, re.I)):
            return href

    for lnk in entry.get("links") or []:
        t = str(lnk.get("type") or "")
        href = normalize_image_url(lnk.get("href") or "")
        if href and "image" in t:
            return href

    # Fallback: first <img> inside HTML content/summary
    html_blobs = []
    if entry.get("content") and isinstance(entry.get("content"), list):
        html_blobs.extend(str(c.get("value") or "") for c in entry["content"])
    html_blobs.append(str(entry.get("summary") or entry.get("description") or ""))
    for blob in html_blobs:
        if "<img" not in blob.lower():
            continue
        soup = BeautifulSoup(blob, "html.parser")
        for img in soup.find_all("img"):
            src = normalize_image_url(img.get("src") or img.get("data-src") or "")
            if src and not any(skip in src.lower() for skip in ("pixel", "tracker", "1x1", ".svg", "avatar")):
                return src
    return ""


def make_async_client(
    timeout: float = 18.0,
    proxy: str | None = None,
    headers: dict[str, str] | None = None,
) -> httpx.AsyncClient:
    merged_headers = dict(DEFAULT_HEADERS)
    if headers:
        merged_headers.update(headers)
    # Explicitly control proxy & never leak cookies across public requests
    return httpx.AsyncClient(
        timeout=httpx.Timeout(timeout),
        headers=merged_headers,
        proxy=proxy if proxy else None,
        trust_env=False,
        follow_redirects=True,
    )
