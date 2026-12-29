from __future__ import annotations

import io
import ipaddress
import logging
import re
import socket
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

# Ensure pythonw.exe (silent background mode) has valid stdout/stderr before any logger initializes
if sys.stdout is None or sys.stderr is None:
    _log_dir = Path(__file__).resolve().parent.parent / "data"
    _log_dir.mkdir(parents=True, exist_ok=True)
    _log_fh = (_log_dir / "server.log").open("a", encoding="utf-8", buffering=1)
    if sys.stdout is None:
        sys.stdout = _log_fh
    if sys.stderr is None:
        sys.stderr = _log_fh
    for _h in logging.root.handlers:
        if hasattr(_h, "stream") and _h.stream is None:
            _h.stream = _log_fh

import segno
from bs4 import BeautifulSoup
from fastapi import BackgroundTasks, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from backend.config import (
    FRONTEND_DIR,
    load_config,
    load_taste_profile,
    resolve_global_proxy,
    save_config,
    save_taste_profile,
)
from backend.db import (
    get_bookmarked_items,
    get_daily_digest,
    get_item_by_id,
    get_last_run_log,
    init_db,
    update_item_state,
)
from backend.llm_editor import LocalQwenEditor
from backend.pipeline import PIPELINE_STATE, run_daily_pipeline
from backend.profile_builder import (
    import_bilibili_and_update_profile,
    import_qqmusic_and_update_profile,
)
from backend.screenshot import EXPORTS_DIR, capture_newspaper_screenshot
from backend.sources.base import make_async_client, normalize_image_url
from backend.tts_briefing import AUDIO_DIR

init_db()

app = FastAPI(title="DailyWeb · 私人晨报与 AI 主页", version="0.2.0")
app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR)), name="static")


@app.middleware("http")
async def lan_pin_guard(request: Request, call_next):
    """Optional PIN protection ONLY for non-localhost clients (phones on LAN/Tailscale)."""
    client_host = request.client.host if request.client else "127.0.0.1"
    if client_host in ("127.0.0.1", "::1", "localhost"):
        return await call_next(request)
    cfg = load_config()
    pin = str((cfg.get("server") or {}).get("access_pin") or "").strip()
    if not pin:
        return await call_next(request)
    path = request.url.path
    if path in ("/", "/manifest.json", "/sw.js", "/icon.svg", "/api/auth/verify") or path.startswith("/static/"):
        return await call_next(request)
    provided = request.cookies.get("dw_pin") or request.headers.get("X-Access-Pin") or request.query_params.get("pin") or ""
    if provided != pin:
        return JSONResponse({"ok": False, "pin_required": True, "detail": "需要访问口令"}, status_code=401)
    return await call_next(request)


class ItemStatePayload(BaseModel):
    bookmarked: int | None = None
    feedback: int | None = None


class BilibiliImportPayload(BaseModel):
    uid_or_url: str = ""
    raw_text: str = ""


class QQMusicImportPayload(BaseModel):
    playlist_url_or_id: str = ""
    raw_text: str = ""


class RefreshPayload(BaseModel):
    date: str | None = None


class ScreenshotPayload(BaseModel):
    date: str | None = None
    theme: str = "light"
    channel: str = "all"
    track: str = "all"
    scope: str = "full"
    width: int = 1480
    scale: float = 1.5


class CompanionChatPayload(BaseModel):
    question: str
    history: list[dict[str, str]] = []


class QuickLinksPayload(BaseModel):
    quick_links: list[dict[str, str]]


class PinVerifyPayload(BaseModel):
    pin: str


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(str(FRONTEND_DIR / "index.html"))


@app.get("/manifest.json")
async def pwa_manifest() -> FileResponse:
    return FileResponse(str(FRONTEND_DIR / "manifest.json"), media_type="application/manifest+json")


@app.get("/sw.js")
async def pwa_sw() -> FileResponse:
    return FileResponse(str(FRONTEND_DIR / "sw.js"), media_type="application/javascript")


@app.get("/icon.svg")
async def pwa_icon() -> FileResponse:
    return FileResponse(str(FRONTEND_DIR / "icon.svg"), media_type="image/svg+xml")


@app.post("/api/auth/verify")
async def api_auth_verify(body: PinVerifyPayload) -> JSONResponse:
    cfg = load_config()
    pin = str((cfg.get("server") or {}).get("access_pin") or "").strip()
    if not pin or body.pin.strip() == pin:
        resp = JSONResponse({"ok": True})
        if pin:
            resp.set_cookie("dw_pin", pin, max_age=86400 * 30, httponly=True, samesite="lax")
        return resp
    return JSONResponse({"ok": False, "error": "口令不正确"}, status_code=401)


@app.get("/api/digest")
async def api_get_digest(date: str | None = None) -> dict[str, Any]:
    return get_daily_digest(date)


@app.get("/api/bookmarks")
async def api_get_bookmarks() -> dict[str, Any]:
    return {"items": get_bookmarked_items()}


_PREVIEW_CACHE: dict[int, dict[str, Any]] = {}
_DOMESTIC_DOMAINS = (
    "bilibili.com",
    "hdslb.com",
    "zhihu.com",
    "zhimg.com",
    "weibo.com",
    "sinaimg.cn",
    "36kr.com",
    "ithome.com",
    "sspai.com",
    "gcores.com",
    "chinanews.com.cn",
    "douban.com",
    "qq.com",
)


def _is_safe_public_url(url: str) -> bool:
    try:
        p = urlparse(url)
        if p.scheme not in ("http", "https") or not p.hostname:
            return False
        host = p.hostname.lower()
        if host in ("localhost", "127.0.0.1", "::1", "0.0.0.0"):
            return False
        try:
            ip = ipaddress.ip_address(host)
            if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved:
                return False
        except ValueError:
            pass
        return True
    except Exception:
        return False


def _pick_proxy_for_url(url: str, cfg: dict[str, Any]) -> str | None:
    host = (urlparse(url).hostname or "").lower()
    if any(host.endswith(d) for d in _DOMESTIC_DOMAINS):
        return None
    return resolve_global_proxy(cfg)


@app.get("/api/items/{item_id}/preview")
async def api_item_preview(item_id: int) -> dict[str, Any]:
    if item_id in _PREVIEW_CACHE:
        return _PREVIEW_CACHE[item_id]

    item = get_item_by_id(item_id)
    if not item:
        raise HTTPException(status_code=404, detail="Item not found")

    extra = item.get("extra") or {}
    image_url = extra.get("image_url") or ""
    video_embed_url = extra.get("video_embed_url") or ""
    stored_excerpt = (extra.get("full_excerpt") or item.get("raw_snippet") or "").strip()
    paragraphs: list[str] = []

    # For video items, we already have the embedded player & full description
    url = item.get("url") or ""
    if not video_embed_url and _is_safe_public_url(url):
        cfg = load_config()
        proxy = _pick_proxy_for_url(url, cfg)
        try:
            async with make_async_client(timeout=10.0, proxy=proxy) as client:
                resp = await client.get(url)
                ctype = (resp.headers.get("content-type") or "").lower()
                if resp.status_code == 200 and "text/html" in ctype:
                    soup = BeautifulSoup(resp.text, "html.parser")
                    if not image_url:
                        og = soup.find("meta", property="og:image") or soup.find("meta", attrs={"name": "twitter:image"})
                        if og and og.get("content"):
                            image_url = normalize_image_url(og["content"])
                    for tag in soup(["script", "style", "nav", "header", "footer", "aside", "noscript", "form"]):
                        tag.decompose()
                    root = soup.find("article") or soup.find("main") or soup.body or soup
                    seen_p: set[str] = set()
                    for p_el in root.find_all("p"):
                        txt = re.sub(r"\s+", " ", p_el.get_text(" ", strip=True)).strip()
                        if len(txt) < 28 or txt in seen_p:
                            continue
                        if any(skip in txt.lower() for skip in ("cookie", "subscribe", "sign up", "all rights reserved", "copyright")):
                            continue
                        seen_p.add(txt)
                        paragraphs.append(txt)
                        if len(paragraphs) >= 7:
                            break
        except Exception:
            pass

    if not paragraphs and stored_excerpt:
        paragraphs = [p.strip() for p in re.split(r"\n+", stored_excerpt) if p.strip()]

    result = {
        "ok": True,
        "id": item_id,
        "title": item["title"],
        "url": url,
        "source_name": item["source_name"],
        "author": item.get("author", ""),
        "published_at": item.get("published_at", ""),
        "summary_zh": item.get("summary_zh", ""),
        "reason_zh": item.get("reason_zh", ""),
        "image_url": image_url,
        "video_embed_url": video_embed_url,
        "paragraphs": paragraphs[:8],
    }
    _PREVIEW_CACHE[item_id] = result
    return result


_MEDIA_MEM_CACHE: dict[str, tuple[bytes, str]] = {}


@app.get("/api/media/proxy")
async def api_media_proxy(url: str, request: Request) -> Response:
    """Safe media proxy for iTunes audio previews (supports Range seeking) and remote cover images."""
    if not _is_safe_public_url(url):
        raise HTTPException(status_code=400, detail="Unsupported media URL")

    has_range = "range" in request.headers
    if not has_range and url in _MEDIA_MEM_CACHE:
        cached_bytes, cached_ctype = _MEDIA_MEM_CACHE[url]
        return Response(
            content=cached_bytes,
            status_code=200,
            media_type=cached_ctype,
            headers={"Cache-Control": "public, max-age=86400"},
        )

    cfg = load_config()
    primary_proxy = _pick_proxy_for_url(url, cfg)
    req_headers: dict[str, str] = {}
    if has_range:
        req_headers["Range"] = request.headers["range"]
    host = (urlparse(url).hostname or "").lower()
    if "hdslb.com" in host or "bilibili.com" in host:
        req_headers["Referer"] = "https://www.bilibili.com/"
    elif "doubanio.com" in host:
        req_headers["Referer"] = "https://book.douban.com/"
    elif "zhimg.com" in host:
        req_headers["Referer"] = "https://www.zhihu.com/"

    # Try primary routing first, fall back to alternate (direct vs proxy) on connect/timeout error
    alt_proxy = None if primary_proxy else resolve_global_proxy(cfg)
    proxy_candidates = [primary_proxy] + ([alt_proxy] if alt_proxy != primary_proxy else [])
    resp = None
    last_exc: Exception | None = None
    for pxy in proxy_candidates:
        try:
            async with make_async_client(timeout=10.0, proxy=pxy, headers=req_headers) as client:
                resp = await client.get(url)
            if resp.status_code in (200, 206):
                break
        except Exception as exc:
            last_exc = exc
            resp = None

    if resp is None:
        raise HTTPException(status_code=502, detail=f"Media fetch failed: {last_exc}")

    ctype = resp.headers.get("content-type", "application/octet-stream").split(";")[0].strip().lower()
    if not (ctype.startswith("image/") or ctype.startswith("audio/") or "mpeg" in ctype or "mp4" in ctype):
        raise HTTPException(status_code=415, detail="Not an image or audio media type")
    # Normalize Apple's audio/x-m4p & audio/x-m4a to standard audio/mp4 for universal Edge HTML5 playback
    if ctype in ("audio/x-m4p", "audio/x-m4a", "audio/m4a"):
        ctype = "audio/mp4"

    if not has_range and ctype.startswith("image/") and len(resp.content) <= 1_500_000:
        if len(_MEDIA_MEM_CACHE) > 120:
            _MEDIA_MEM_CACHE.clear()
        _MEDIA_MEM_CACHE[url] = (resp.content, ctype)

    out_headers = {"Cache-Control": "public, max-age=86400"}
    for h in ("content-range", "accept-ranges", "content-length"):
        if h in resp.headers:
            out_headers[h] = resp.headers[h]
    return Response(
        content=resp.content,
        status_code=resp.status_code,
        media_type=ctype,
        headers=out_headers,
    )


@app.post("/api/items/{item_id}/state")
async def api_update_item(item_id: int, body: ItemStatePayload) -> dict[str, Any]:
    updated = update_item_state(item_id, bookmarked=body.bookmarked, feedback=body.feedback)
    if not updated:
        raise HTTPException(status_code=404, detail="Item not found")
    return {"ok": True, "item": updated}


@app.get("/api/profile")
async def api_get_profile() -> dict[str, Any]:
    return load_taste_profile()


@app.put("/api/profile")
async def api_save_profile(profile: dict[str, Any]) -> dict[str, Any]:
    save_taste_profile(profile)
    return {"ok": True, "profile": profile}


@app.post("/api/profile/import/bilibili")
async def api_import_bilibili(body: BilibiliImportPayload) -> dict[str, Any]:
    return await import_bilibili_and_update_profile(
        uid_or_url=body.uid_or_url, raw_text=body.raw_text
    )


@app.post("/api/profile/import/qqmusic")
async def api_import_qqmusic(body: QQMusicImportPayload) -> dict[str, Any]:
    return await import_qqmusic_and_update_profile(
        playlist_url_or_id=body.playlist_url_or_id, raw_text=body.raw_text
    )


@app.get("/api/config")
async def api_get_config() -> dict[str, Any]:
    return load_config()


@app.put("/api/config")
async def api_save_config(cfg: dict[str, Any]) -> dict[str, Any]:
    save_config(cfg)
    return {"ok": True, "config": cfg}


@app.get("/api/status")
async def api_status() -> dict[str, Any]:
    cfg = load_config()
    editor = LocalQwenEditor(cfg)
    llm_health = await editor.check_health()
    return {
        "pipeline": PIPELINE_STATE,
        "ollama": llm_health,
        "last_run": get_last_run_log(),
    }


@app.post("/api/export/screenshot")
async def api_export_screenshot(body: ScreenshotPayload) -> dict[str, Any]:
    width = max(900, min(int(body.width or 1480), 2200))
    scale = max(1.0, min(float(body.scale or 1.5), 2.0))
    return await capture_newspaper_screenshot(
        digest_date=body.date,
        theme=body.theme,
        channel=body.channel,
        track=body.track,
        scope=body.scope,
        width=width,
        scale=scale,
    )


@app.get("/api/export/file/{filename}")
async def api_export_file(filename: str, inline: int = 0) -> FileResponse:
    safe_name = Path(filename).name
    if safe_name != filename or not safe_name.endswith(".png"):
        raise HTTPException(status_code=400, detail="Invalid filename")
    path = EXPORTS_DIR / safe_name
    if not path.exists():
        raise HTTPException(status_code=404, detail="Export file not found")
    disposition = "inline" if inline else "attachment"
    return FileResponse(
        path=str(path),
        media_type="image/png",
        headers={"Content-Disposition": f'{disposition}; filename="{safe_name}"'},
    )


@app.get("/api/audio/{filename}")
async def api_audio_file(filename: str) -> FileResponse:
    safe_name = Path(filename).name
    if safe_name != filename or not safe_name.endswith(".mp3"):
        raise HTTPException(status_code=400, detail="Invalid audio filename")
    path = AUDIO_DIR / safe_name
    if not path.exists():
        raise HTTPException(status_code=404, detail="Audio briefing not found")
    return FileResponse(
        path=str(path),
        media_type="audio/mpeg",
        headers={"Cache-Control": "public, max-age=86400"},
    )


@app.post("/api/items/{item_id}/chat")
async def api_item_chat(item_id: int, body: CompanionChatPayload) -> StreamingResponse:
    item = get_item_by_id(item_id)
    if not item:
        raise HTTPException(status_code=404, detail="Item not found")
    question = (body.question or "").strip()
    if not question:
        raise HTTPException(status_code=400, detail="Question is empty")

    # Gather best available context (cached preview paragraphs or stored full_excerpt)
    preview = _PREVIEW_CACHE.get(item_id)
    extra = item.get("extra") or {}
    if preview and preview.get("paragraphs"):
        ctx = "\n".join(preview["paragraphs"])
    else:
        ctx = extra.get("full_excerpt") or item.get("raw_snippet") or ""

    cfg = load_config()
    editor = LocalQwenEditor(cfg)

    async def token_stream():
        try:
            async for chunk in editor.stream_companion_chat(
                title=item["title"],
                source_name=item["source_name"],
                summary_zh=item.get("summary_zh", ""),
                context_text=ctx,
                question=question,
                history=body.history,
            ):
                yield chunk.encode("utf-8")
        except Exception as exc:
            yield f"\n[本地模型响应异常：{exc}]".encode("utf-8")

    return StreamingResponse(token_stream(), media_type="text/plain; charset=utf-8")


@app.post("/api/poetry/chat")
async def api_poetry_chat(body: CompanionChatPayload, date: str | None = None) -> StreamingResponse:
    digest = get_daily_digest(date)
    poetry = digest.get("poetry")
    if not poetry:
        raise HTTPException(status_code=404, detail="Poetry not found")
    cfg = load_config()
    editor = LocalQwenEditor(cfg)
    ctx = f"原文：\n{poetry['content']}\n\n背景注释：{poetry.get('annotation', '')}"

    async def token_stream():
        try:
            async for chunk in editor.stream_companion_chat(
                title=f"《{poetry['title']}》（{poetry['dynasty']}·{poetry['author']}）",
                source_name="每日一诗",
                summary_zh=poetry.get("ai_note", ""),
                context_text=ctx,
                question=body.question,
                history=body.history,
            ):
                yield chunk.encode("utf-8")
        except Exception as exc:
            yield f"\n[本地模型响应异常：{exc}]".encode("utf-8")

    return StreamingResponse(token_stream(), media_type="text/plain; charset=utf-8")


@app.get("/api/quick-links")
async def api_get_quick_links() -> dict[str, Any]:
    cfg = load_config()
    return {"quick_links": cfg.get("quick_links") or []}


@app.put("/api/quick-links")
async def api_save_quick_links(body: QuickLinksPayload) -> dict[str, Any]:
    cfg = load_config()
    cleaned = []
    for item in body.quick_links[:16]:
        name = (item.get("name") or "").strip()[:20]
        url = (item.get("url") or "").strip()
        icon = (item.get("icon") or "🔗").strip()[:4]
        if name and url.startswith(("http://", "https://")):
            cleaned.append({"name": name, "url": url, "icon": icon})
    cfg["quick_links"] = cleaned
    save_config(cfg)
    return {"ok": True, "quick_links": cleaned}


def _detect_local_ips() -> tuple[list[str], list[str]]:
    lan_ips: list[str] = []
    tailscale_ips: list[str] = []
    # Primary outbound LAN IP
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("223.5.5.5", 80))
        ip = s.getsockname()[0]
        s.close()
        if ip and not ip.startswith("127."):
            lan_ips.append(ip)
    except Exception:
        pass
    # Scan all host addresses for Tailscale (100.64.0.0/10) and additional LAN IPs
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if ip.startswith("127.") or ip.startswith("169.254."):
                continue
            try:
                addr = ipaddress.ip_address(ip)
                if addr in ipaddress.ip_network("100.64.0.0/10"):
                    if ip not in tailscale_ips:
                        tailscale_ips.append(ip)
                elif addr.is_private and ip not in lan_ips:
                    lan_ips.append(ip)
            except Exception:
                pass
    except Exception:
        pass
    return lan_ips, tailscale_ips


def _svg_qr(url: str) -> str:
    qr = segno.make(url, error="m")
    buf = io.BytesIO()
    qr.save(buf, kind="svg", scale=5, border=2, xmldecl=False)
    return buf.getvalue().decode("utf-8")


@app.get("/api/network/mobile-info")
async def api_mobile_info() -> dict[str, Any]:
    cfg = load_config()
    srv = cfg.get("server", {})
    port = int(srv.get("port", 18765))
    lan_enabled = bool(srv.get("lan_access", True))
    has_pin = bool(str(srv.get("access_pin") or "").strip())
    lan_ips, ts_ips = _detect_local_ips()

    endpoints = []
    for ip in lan_ips[:2]:
        u = f"http://{ip}:{port}"
        endpoints.append({"kind": "Wi-Fi 局域网直连（同网络免软件）", "url": u, "qr_svg": _svg_qr(u)})
    for ip in ts_ips[:2]:
        u = f"http://{ip}:{port}"
        endpoints.append({"kind": "Tailscale 远程私网（出门 4G/5G 可连）", "url": u, "qr_svg": _svg_qr(u)})

    return {
        "lan_access": lan_enabled,
        "has_pin": has_pin,
        "port": port,
        "endpoints": endpoints,
    }


@app.post("/api/refresh")
async def api_refresh(
    background_tasks: BackgroundTasks, body: RefreshPayload | None = None
) -> dict[str, Any]:
    if PIPELINE_STATE["running"]:
        return {"ok": True, "already_running": True, "pipeline": PIPELINE_STATE}
    target_date = body.date if body else None
    background_tasks.add_task(run_daily_pipeline, target_date, False)
    return {"ok": True, "started": True}


if __name__ == "__main__":
    import sys
    import uvicorn

    from backend.config import DATA_DIR

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    if sys.stdout is None or sys.stderr is None:
        log_fh = (DATA_DIR / "server.log").open("a", encoding="utf-8", buffering=1)
        if sys.stdout is None:
            sys.stdout = log_fh
        if sys.stderr is None:
            sys.stderr = log_fh

    cfg = load_config()
    srv = cfg.get("server", {})
    bind_host = "0.0.0.0" if srv.get("lan_access", True) else srv.get("host", "127.0.0.1")
    uvicorn.run(
        "backend.app:app",
        host=bind_host,
        port=int(srv.get("port", 18765)),
        reload=False,
        use_colors=False,
    )
