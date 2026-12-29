from __future__ import annotations

import asyncio
import json
import logging
import re
from datetime import datetime
from typing import Any

from backend.config import DATA_DIR, load_config, load_taste_profile, save_taste_profile
from backend.llm_editor import LocalQwenEditor
from backend.sources.base import make_async_client

logger = logging.getLogger(__name__)

BILI_HEADERS = {
    "Referer": "https://www.bilibili.com/",
    "Origin": "https://www.bilibili.com",
}


def _extract_bili_uid_or_fid(raw: str) -> tuple[int | None, int | None]:
    raw = (raw or "").strip()
    if not raw:
        return None, None
    # Pure numeric -> treat as UID
    if raw.isdigit():
        return int(raw), None
    uid = None
    fid = None
    m_uid = re.search(r"space\.bilibili\.com/(\d+)", raw)
    if m_uid:
        uid = int(m_uid.group(1))
    m_fid = re.search(r"[?&]fid=(\d+)", raw)
    if m_fid:
        fid = int(m_fid.group(1))
    m_ml = re.search(r"medialist/detail/ml(\d+)", raw)
    if m_ml:
        fid = int(m_ml.group(1))
    return uid, fid


async def fetch_bilibili_public_favorites(
    uid_or_url: str, max_videos: int = 10000
) -> dict[str, Any]:
    """
    Fetch ALL public Bilibili favorite folders (created + collected) & ALL pages of videos
    via documented public web APIs (no credential scraping or unauthorized access).
    """
    uid, fid = _extract_bili_uid_or_fid(uid_or_url)
    if not uid and not fid:
        return {"ok": False, "error": "未能识别 B站 UID 或收藏夹链接，请输入数字 UID 或 space.bilibili.com 链接。"}

    folder_items: list[dict[str, Any]] = []
    videos: list[dict[str, Any]] = []
    folder_stats: list[dict[str, Any]] = []
    seen_bvids: set[str] = set()

    async with make_async_client(timeout=20.0, proxy=None, headers=BILI_HEADERS) as client:
        # Obtain anonymous buvid3 session cookie first to avoid rapid rate-limiting
        try:
            await client.get("https://www.bilibili.com/")
        except Exception:
            pass

        if fid:
            folder_items.append({"id": fid, "title": "指定收藏夹", "media_count": 0})
        elif uid:
            resp = await client.get(
                "https://api.bilibili.com/x/v3/fav/folder/created/list-all",
                params={"up_mid": uid},
            )
            resp.raise_for_status()
            payload = resp.json()
            if payload.get("code") != 0:
                return {
                    "ok": False,
                    "error": f"B站接口返回错误：{payload.get('message') or payload.get('code')}（请确认收藏夹已设为公开）",
                }
            folders = (payload.get("data") or {}).get("list") or []
            for f in folders:
                folder_items.append(
                    {
                        "id": int(f["id"]),
                        "title": str(f.get("title") or "收藏夹"),
                        "media_count": int(f.get("media_count") or 0),
                    }
                )

            # Also check public collected/subscribed folders (if any)
            try:
                c_resp = await client.get(
                    "https://api.bilibili.com/x/v3/fav/folder/collected/list",
                    params={"up_mid": uid, "pn": 1, "ps": 40},
                )
                if c_resp.status_code == 200:
                    c_data = c_resp.json()
                    if c_data.get("code") == 0:
                        for cf in (c_data.get("data") or {}).get("list") or []:
                            cid = int(cf.get("id") or 0)
                            if cid and all(x["id"] != cid for x in folder_items):
                                folder_items.append(
                                    {
                                        "id": cid,
                                        "title": f"[订阅]{cf.get('title') or '合集'}",
                                        "media_count": int(cf.get("media_count") or 0),
                                    }
                                )
            except Exception as exc:
                logger.debug("[bilibili] collected folders skipped: %s", exc)

            if not folder_items:
                return {
                    "ok": False,
                    "error": "未找到公开收藏夹（该账号可能将收藏夹设为了仅自己可见，可改用粘贴视频标题列表或公开单个收藏夹）。",
                }

        for folder in folder_items:
            if len(videos) >= max_videos:
                break
            media_id = folder["id"]
            fname = folder["title"]
            expected = folder["media_count"]
            fetched_in_folder = 0
            page = 1
            max_pages = 100

            while page <= max_pages and len(videos) < max_videos:
                pdata = None
                for attempt in range(2):
                    try:
                        r = await client.get(
                            "https://api.bilibili.com/x/v3/fav/resource/list",
                            params={"media_id": media_id, "pn": page, "ps": 20, "platform": "web"},
                        )
                        if r.status_code == 200:
                            pdata = r.json()
                            if pdata.get("code") == 0:
                                break
                    except Exception:
                        pass
                    await asyncio.sleep(0.35 * (attempt + 1))

                if not pdata or pdata.get("code") != 0:
                    break
                data_obj = pdata.get("data") or {}
                medias = data_obj.get("medias") or []
                if not medias:
                    break

                for m in medias:
                    title = (m.get("title") or "").strip()
                    if not title or title == "已失效视频":
                        continue
                    bvid = (m.get("bvid") or "").strip()
                    dedupe_key = f"{media_id}:{bvid or title}"
                    if dedupe_key in seen_bvids:
                        continue
                    seen_bvids.add(dedupe_key)
                    videos.append(
                        {
                            "title": title,
                            "author": (m.get("upper") or {}).get("name") or "",
                            "tname": fname,
                            "bvid": bvid,
                            "intro": (m.get("intro") or "").strip()[:120],
                        }
                    )
                    fetched_in_folder += 1

                if not data_obj.get("has_more"):
                    break
                page += 1
                await asyncio.sleep(0.12)

            folder_stats.append(
                {
                    "title": fname,
                    "expected": expected,
                    "fetched": fetched_in_folder,
                }
            )
            await asyncio.sleep(0.08)

    if not videos:
        return {"ok": False, "error": "公开收藏夹中没有读取到有效视频。"}

    # Persist complete raw library locally for full transparency & future re-analysis
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    raw_cache_path = DATA_DIR / "bilibili_favorites_raw.json"
    with raw_cache_path.open("w", encoding="utf-8") as f:
        json.dump(
            {
                "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
                "folder_count": len(folder_stats),
                "video_count": len(videos),
                "folder_stats": folder_stats,
                "videos": videos,
            },
            f,
            ensure_ascii=False,
            indent=2,
        )

    return {
        "ok": True,
        "folder_count": len(folder_stats),
        "folders": [s["title"] for s in folder_stats],
        "folder_stats": folder_stats,
        "videos": videos[:max_videos],
    }


def _extract_qq_playlist_id(raw: str) -> str | None:
    raw = (raw or "").strip()
    if raw.isdigit():
        return raw
    for pat in (
        r"/playlist/(\d+)",
        r"[?&]id=(\d+)",
        r"[?&]disstid=(\d+)",
        r"[?&]tid=(\d+)",
    ):
        m = re.search(pat, raw)
        if m:
            return m.group(1)
    return None


async def fetch_qqmusic_public_playlist(url_or_id: str) -> dict[str, Any]:
    """
    Resolve a QQ Music public playlist share URL (including c6.y.qq.com short links)
    or numeric playlist ID and extract track titles & artists.
    """
    raw = (url_or_id or "").strip()
    if not raw:
        return {"ok": False, "error": "请输入 QQ音乐歌单分享链接或歌单 ID。"}

    # Extract URL if user pasted full share text from QQ Music app
    m_url = re.search(r"https?://[^\s\"'<>]+", raw)
    target = m_url.group(0) if m_url else raw

    disstid = _extract_qq_playlist_id(target)
    qq_headers = {
        "Referer": "https://y.qq.com/",
        "Origin": "https://y.qq.com",
    }

    async with make_async_client(timeout=18.0, proxy=None, headers=qq_headers) as client:
        # Follow short link redirect if needed
        if not disstid and target.startswith("http"):
            try:
                resp = await client.get(target)
                final_url = str(resp.url)
                disstid = _extract_qq_playlist_id(final_url)
                if not disstid:
                    # Sometimes disstid appears in HTML meta / JS
                    m_html = re.search(r'"disstid"\s*:\s*"?(\d+)"?', resp.text) or re.search(
                        r"playlist/(\d+)", resp.text
                    )
                    if m_html:
                        disstid = m_html.group(1)
            except Exception as exc:
                return {"ok": False, "error": f"解析 QQ音乐分享链接失败：{exc}"}

        if not disstid:
            return {
                "ok": False,
                "error": "未能从链接中解析出歌单 ID，请确认粘贴的是 QQ音乐歌单分享链接（或在下方直接粘贴「歌名 - 歌手」列表）。",
            }

        songs: list[dict[str, str]] = []
        playlist_name = f"QQ音乐歌单 {disstid}"

        # Primary public endpoint for playlist details
        try:
            r = await client.get(
                "https://c.y.qq.com/qzone/fcg-bin/fcg_ucc_getcdinfo_byids_cp.fcg",
                params={
                    "type": 1,
                    "json": 1,
                    "utf8": 1,
                    "onlysong": 0,
                    "disstid": disstid,
                    "format": "json",
                    "inCharset": "utf8",
                    "outCharset": "utf-8",
                    "platform": "yqq.json",
                },
            )
            if r.status_code == 200:
                data = r.json()
                cdlist = data.get("cdlist") or []
                if cdlist:
                    cd = cdlist[0]
                    playlist_name = cd.get("dissname") or playlist_name
                    for s in cd.get("songlist") or []:
                        title = (s.get("songname") or s.get("name") or "").strip()
                        singers = [
                            sg.get("name", "")
                            for sg in (s.get("singer") or [])
                            if sg.get("name")
                        ]
                        if title:
                            songs.append(
                                {
                                    "title": title,
                                    "artist": " / ".join(singers),
                                    "album": (s.get("albumname") or "").strip(),
                                }
                            )
        except Exception as exc:
            logger.debug("[qqmusic] primary endpoint failed: %s", exc)

        # Fallback: parse embedded window.__INITIAL_DATA__ from public web page
        if not songs:
            try:
                page_r = await client.get(f"https://y.qq.com/n/ryqq/playlist/{disstid}")
                if page_r.status_code == 200:
                    for m in re.finditer(
                        r'"songname"\s*:\s*"([^"]+)"[^}]{0,300}"singer"\s*:\s*\[\{"id":\d+,"mid":"[^"]*","name":"([^"]+)"',
                        page_r.text,
                    ):
                        songs.append({"title": m.group(1), "artist": m.group(2), "album": ""})
            except Exception as exc:
                logger.debug("[qqmusic] HTML fallback failed: %s", exc)

    if not songs:
        return {
            "ok": False,
            "error": f"已解析歌单 ID ({disstid})，但未读取到公开曲目（可能是私密歌单）。请将歌单临时设为公开，或直接粘贴曲目清单文本导入。",
        }

    # Save complete raw song list locally
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    raw_music_path = DATA_DIR / "qqmusic_songs_raw.json"
    with raw_music_path.open("w", encoding="utf-8") as f:
        json.dump(
            {
                "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
                "playlist_id": disstid,
                "playlist_name": playlist_name,
                "song_count": len(songs),
                "songs": songs,
            },
            f,
            ensure_ascii=False,
            indent=2,
        )

    return {"ok": True, "playlist_name": playlist_name, "songs": songs[:5000]}


def parse_plain_text_list(text: str, kind: str) -> list[dict[str, str]]:
    """Parse pasted plain text lines (titles or 'Song - Artist')."""
    out: list[dict[str, str]] = []
    for raw_line in (text or "").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        # Remove leading numbering like "1. " or "01、"
        line = re.sub(r"^\d+[\.\、\)\s]+", "", line).strip()
        if kind == "music":
            parts = re.split(r"\s*[-—–/｜|]\s*", line, maxsplit=1)
            title = parts[0].strip()
            artist = parts[1].strip() if len(parts) > 1 else ""
            if title:
                out.append({"title": title, "artist": artist})
        else:
            out.append({"title": line, "author": "", "tname": "手动导入"})
    return out


async def import_bilibili_and_update_profile(
    uid_or_url: str = "", raw_text: str = ""
) -> dict[str, Any]:
    videos: list[dict[str, Any]] = []
    folders: list[str] = []
    if uid_or_url.strip():
        res = await fetch_bilibili_public_favorites(uid_or_url.strip())
        if not res.get("ok"):
            return res
        videos = res["videos"]
        folders = res.get("folders", [])
    elif raw_text.strip():
        videos = parse_plain_text_list(raw_text, kind="video")
        if not videos:
            return {"ok": False, "error": "粘贴文本中未解析出视频标题。"}
    else:
        return {"ok": False, "error": "请提供 B站 UID/收藏夹链接，或粘贴视频标题列表。"}

    cfg = load_config()
    profile = load_taste_profile()
    editor = LocalQwenEditor(cfg)
    await editor.ensure_running()
    updated = await editor.synthesize_taste_profile(profile, bili_videos=videos)
    updated["bilibili_source_stats"] = {
        "imported": True,
        "folder_count": len(folders),
        "video_count": len(videos),
        "folders": folders,
        "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
    }
    save_taste_profile(updated)
    return {
        "ok": True,
        "folder_count": len(folders),
        "imported_count": len(videos),
        "folders": folders,
        "profile": updated,
    }


async def import_qqmusic_and_update_profile(
    playlist_url_or_id: str = "", raw_text: str = ""
) -> dict[str, Any]:
    songs: list[dict[str, str]] = []
    playlist_name = "手动导入歌单"
    if playlist_url_or_id.strip():
        res = await fetch_qqmusic_public_playlist(playlist_url_or_id.strip())
        if not res.get("ok"):
            return res
        songs = res["songs"]
        playlist_name = res.get("playlist_name", playlist_name)
    elif raw_text.strip():
        songs = parse_plain_text_list(raw_text, kind="music")
        if not songs:
            return {"ok": False, "error": "粘贴文本中未解析出歌曲名称。"}
    else:
        return {"ok": False, "error": "请提供 QQ音乐歌单分享链接，或粘贴「歌名 - 歌手」列表。"}

    cfg = load_config()
    profile = load_taste_profile()
    editor = LocalQwenEditor(cfg)
    await editor.ensure_running()
    updated = await editor.synthesize_taste_profile(profile, qq_songs=songs)
    updated["music_source_stats"] = {
        "imported": True,
        "song_count": len(songs),
        "playlist_name": playlist_name,
        "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
    }
    save_taste_profile(updated)
    return {
        "ok": True,
        "imported_count": len(songs),
        "playlist_name": playlist_name,
        "profile": updated,
    }
