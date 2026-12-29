from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import httpx

from backend.sources.music import qq_music_search_url

logger = logging.getLogger(__name__)


def _find_ollama_exe() -> str | None:
    found = shutil.which("ollama")
    if found:
        return found
    candidate = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Ollama" / "ollama.exe"
    if candidate.exists():
        return str(candidate)
    return None


def _extract_json(text: str) -> Any:
    text = (text or "").strip()
    if not text:
        return None
    # Strip markdown fences if present
    text = re.sub(r"^```(?:json)?\s*", "", text)
    text = re.sub(r"\s*```$", "", text)
    try:
        return json.loads(text)
    except Exception:
        pass
    # Try locating first { or [
    for open_ch, close_ch in (("{", "}"), ("[", "]")):
        start = text.find(open_ch)
        end = text.rfind(close_ch)
        if start != -1 and end > start:
            try:
                return json.loads(text[start : end + 1])
            except Exception:
                continue
    return None


class LocalQwenEditor:
    """
    AI Editor powered exclusively by local Ollama qwen3.5:4b.
    Designed specifically for 4B-class models:
    - Small batches (1-3 items) with strict JSON outputs
    - Disables CoT thinking on batch extraction for ~5x speedup & reliable JSON
    - Strictly separates neutral Public track (NO user taste injected) from Personal track
    - Never connects through system HTTP proxy when talking to localhost Ollama
    """

    def __init__(self, cfg: dict[str, Any]) -> None:
        ollama_cfg = cfg.get("ollama", {})
        self.base_url = (ollama_cfg.get("base_url") or "http://127.0.0.1:11434").rstrip("/")
        self.model = ollama_cfg.get("model") or "qwen3.5:4b"
        self.timeout = float(ollama_cfg.get("timeout_seconds", 90))
        self.think_items = bool(ollama_cfg.get("think_for_items", False))
        self.think_briefing = bool(ollama_cfg.get("think_for_briefing", False))

    async def check_health(self) -> dict[str, Any]:
        try:
            async with httpx.AsyncClient(timeout=6.0, trust_env=False) as client:
                resp = await client.get(f"{self.base_url}/api/tags")
                resp.raise_for_status()
                models = [m.get("name") for m in resp.json().get("models", [])]
                return {
                    "ok": True,
                    "model": self.model,
                    "available": any(self.model in (m or "") for m in models),
                    "installed_models": models,
                }
        except Exception as exc:
            return {"ok": False, "model": self.model, "error": str(exc)}

    async def ensure_running(self) -> dict[str, Any]:
        """If Ollama daemon isn't running yet (e.g. at 07:00 scheduled run), start `ollama serve` automatically."""
        health = await self.check_health()
        if health.get("ok"):
            return health
        exe = _find_ollama_exe()
        if not exe:
            return health
        try:
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(
                subprocess, "DETACHED_PROCESS", 0
            )
            subprocess.Popen(
                [exe, "serve"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=creationflags,
                close_fds=True,
            )
            logger.info("[qwen3.5:4b] Auto-started local Ollama daemon (%s serve).", exe)
            for _ in range(15):
                await asyncio.sleep(1.0)
                health = await self.check_health()
                if health.get("ok"):
                    return health
        except Exception as exc:
            logger.warning("[qwen3.5:4b] Failed to auto-start Ollama: %s", exc)
        return health

    async def _chat_json(
        self,
        system_prompt: str,
        user_prompt: str,
        think: bool = False,
        temperature: float = 0.2,
    ) -> Any:
        payload = {
            "model": self.model,
            "stream": False,
            "think": think,
            "format": "json",
            "options": {
                "temperature": temperature,
                "num_ctx": 4096,
            },
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        try:
            async with httpx.AsyncClient(timeout=self.timeout, trust_env=False) as client:
                resp = await client.post(f"{self.base_url}/api/chat", json=payload)
                resp.raise_for_status()
                data = resp.json()
            content = (data.get("message") or {}).get("content") or ""
            return _extract_json(content)
        except Exception as exc:
            logger.warning("[qwen3.5:4b] JSON call failed: %s", exc)
            return None

    async def edit_item_batch(
        self,
        items: list[dict[str, Any]],
        track: str,
        profile: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        """
        Process a small batch (up to 3 items) in one Ollama call.
        - If track == 'public': NEVER inject user taste profile. Evaluate purely on objective info value.
        - If track == 'personal': Inject concise user taste profile and return personalized reason.
        """
        if not items:
            return []

        compact_in = []
        for idx, it in enumerate(items):
            compact_in.append(
                {
                    "idx": idx,
                    "source": it.get("source_name", ""),
                    "title": it.get("title", ""),
                    "snippet": (it.get("raw_snippet") or "")[:260],
                }
            )

        if track == "public":
            system_prompt = (
                "你是一位客观中立的晨间新闻与内容编辑。你的任务是把输入的候选内容提炼为精炼中文要点，"
                "并按信息价值、客观性与可读性打分（1.0到5.0，标题党/广告/水文打1-2分，高质量资讯/科普/思想内容打4-5分）。"
                "严禁臆造原文未提及的事实。必须严格输出 JSON 对象，格式："
                '{"results":[{"idx":0,"score":4.2,"summary_zh":"1到2句精炼中文要点，英文内容需译成自然中文","tags":["标签1","标签2"]}]}'
            )
            user_prompt = f"请客观审核并提炼以下 {len(compact_in)} 条公共资讯：\n{json.dumps(compact_in, ensure_ascii=False)}"
        else:
            p = profile or {}
            taste_brief = {
                "summary": p.get("summary", ""),
                "topics": (p.get("topics") or [])[:10],
                "blocked": (p.get("blocked_keywords") or [])[:8],
            }
            system_prompt = (
                "你是一位私人定制内容编辑。请结合用户兴趣画像，为候选内容打分（1.0到5.0，越契合兴趣且有深度分越高，命中屏蔽词打1分），"
                "提炼1到2句精炼中文要点，并用一句话说明为何推荐给用户。"
                "严禁臆造事实。必须严格输出 JSON 对象，格式："
                '{"results":[{"idx":0,"score":4.5,"summary_zh":"1到2句中文要点","reason_zh":"15字以内推荐理由","tags":["标签1","标签2"]}]}'
            )
            user_prompt = (
                f"用户画像：{json.dumps(taste_brief, ensure_ascii=False)}\n"
                f"请评估并提炼以下 {len(compact_in)} 条内容：\n"
                f"{json.dumps(compact_in, ensure_ascii=False)}"
            )

        parsed = await self._chat_json(
            system_prompt, user_prompt, think=self.think_items, temperature=0.15
        )
        results_map: dict[int, dict[str, Any]] = {}
        if isinstance(parsed, dict) and isinstance(parsed.get("results"), list):
            for entry in parsed["results"]:
                if isinstance(entry, dict) and "idx" in entry:
                    try:
                        results_map[int(entry["idx"])] = entry
                    except Exception:
                        continue

        enriched: list[dict[str, Any]] = []
        for idx, orig in enumerate(items):
            item = dict(orig)
            ai = results_map.get(idx)
            if ai:
                try:
                    item["score"] = max(1.0, min(5.0, float(ai.get("score", 3.2))))
                except Exception:
                    item["score"] = 3.2
                summary = str(ai.get("summary_zh") or "").strip()
                item["summary_zh"] = summary or item.get("raw_snippet") or item["title"]
                item["reason_zh"] = (
                    str(ai.get("reason_zh") or "").strip() if track == "personal" else ""
                )
                tags = ai.get("tags")
                if isinstance(tags, list):
                    item["tags"] = [str(t).strip()[:16] for t in tags if str(t).strip()][:3]
                else:
                    item["tags"] = []
            else:
                # Safe deterministic fallback if LLM returned malformed item
                item["score"] = 3.0
                item["summary_zh"] = (item.get("raw_snippet") or item["title"])[:140]
                item["reason_zh"] = "匹配你的兴趣主题" if track == "personal" else ""
                item["tags"] = [item.get("source_name", "").split("·")[0].strip()[:12]]
            enriched.append(item)
        return enriched

    async def generate_morning_briefing(
        self, digest_date: str, top_items: list[dict[str, Any]]
    ) -> tuple[str, list[str]]:
        compact = [
            {
                "channel": it["channel"],
                "track": it["track"],
                "source": it["source_name"],
                "title": it["title"],
                "summary": it.get("summary_zh", "")[:120],
            }
            for it in top_items[:16]
        ]
        system_prompt = (
            "你是一位克制、专业的私人晨报总编。请基于今日已精选的各板块要点，写一段约180-240字的「今日晨间综述」"
            "（语气沉静优雅、信息密度高、不浮夸、不编造未给出的事实），并提炼5条最值得关注的单句要点。"
            '严格输出 JSON：{"briefing_md":"一段连贯的晨间综述","highlights":["要点1","要点2","要点3","要点4","要点5"]}'
        )
        user_prompt = f"日期：{digest_date}\n今日精选素材：\n{json.dumps(compact, ensure_ascii=False)}"

        parsed = await self._chat_json(
            system_prompt, user_prompt, think=self.think_briefing, temperature=0.3
        )
        if isinstance(parsed, dict):
            briefing_md = str(parsed.get("briefing_md") or "").strip()
            highlights = [
                str(h).strip()
                for h in (parsed.get("highlights") or [])
                if str(h).strip()
            ][:5]
            if briefing_md:
                return briefing_md, highlights

        fallback_highlights = [
            f"[{it['source_name']}] {it.get('summary_zh') or it['title']}"
            for it in top_items[:5]
        ]
        return (
            f"{digest_date} 晨间更新已完成，共整理世界与国内要闻、学术前沿、精选视频与广场讨论，"
            "按 75% 公共无痕视野与 25% 个人兴趣探索配比呈现。",
            fallback_highlights,
        )

    async def generate_poetry_note(self, poetry: dict[str, Any]) -> str:
        system_prompt = (
            "你是一位古典文学导读编辑。请严格依据提供的原诗/古文和注释，写一段80-120字的今日晨读导读，"
            "点出意境与当下阅读的共鸣。绝不能篡改原句或编造典故。"
            '严格输出 JSON：{"ai_note":"导读正文"}'
        )
        user_prompt = json.dumps(
            {
                "title": poetry["title"],
                "author": f"{poetry['dynasty']}·{poetry['author']}",
                "content": poetry["content"],
                "annotation": poetry.get("annotation", ""),
            },
            ensure_ascii=False,
        )
        parsed = await self._chat_json(system_prompt, user_prompt, think=False, temperature=0.35)
        if isinstance(parsed, dict) and str(parsed.get("ai_note") or "").strip():
            return str(parsed["ai_note"]).strip()
        return poetry.get("annotation", "")

    async def enrich_daily_music(
        self,
        public_picks: list[dict[str, Any]],
        personal_seed: dict[str, Any],
    ) -> list[dict[str, Any]]:
        """Generate crisp recommendation notes for the 3 public picks and select/write 1 personal pick."""
        system_prompt = (
            "你是一位克制而有品味的音乐专栏编辑。请完成两件事：\n"
            "1) 为给定的公共推荐曲目各写一句25-45字的中文推荐语（突出风格、乐器或聆听氛围）；\n"
            "2) 结合用户的音乐偏好（流派、常听歌手、情绪），额外推荐1首真实存在的经典或佳作歌曲"
            "（避开排除列表，不要编造不存在的歌名），并写一句推荐理由。\n"
            '严格输出 JSON：{"public_notes":[{"title":"原曲名","note":"推荐语"}],'
            '"personal_pick":{"title":"真实歌名","artist":"歌手","album":"专辑(可选)","genre":"风格","mood":"氛围","note":"为何推荐给你"}}'
        )
        user_prompt = json.dumps(
            {
                "public_picks": [
                    {
                        "title": p["title"],
                        "artist": p["artist"],
                        "genre": p.get("genre", ""),
                        "mood": p.get("mood", ""),
                    }
                    for p in public_picks
                ],
                "user_music_profile": {
                    "genres": personal_seed.get("music_genres", []),
                    "artists": personal_seed.get("music_artists", [])[:12],
                    "moods": personal_seed.get("music_moods", []),
                    "sample_songs": personal_seed.get("sample_songs", [])[:10],
                },
                "exclude_titles": personal_seed.get("exclude_titles", [])[:20],
            },
            ensure_ascii=False,
        )

        parsed = await self._chat_json(system_prompt, user_prompt, think=False, temperature=0.35)
        notes_map: dict[str, str] = {}
        if isinstance(parsed, dict) and isinstance(parsed.get("public_notes"), list):
            for entry in parsed["public_notes"]:
                if isinstance(entry, dict) and entry.get("title"):
                    notes_map[str(entry["title"]).strip()] = str(entry.get("note") or "").strip()

        final_list: list[dict[str, Any]] = []
        for p in public_picks:
            item = dict(p)
            item["ai_note"] = notes_map.get(p["title"]) or f"{p.get('genre', '精选')} · {p.get('mood', '晨间聆听')}"
            final_list.append(item)

        # Build personal pick (25% track)
        personal_item = None
        if isinstance(parsed, dict) and isinstance(parsed.get("personal_pick"), dict):
            pp = parsed["personal_pick"]
            title = str(pp.get("title") or "").strip()
            artist = str(pp.get("artist") or "").strip()
            if title and artist and title not in set(personal_seed.get("exclude_titles") or []):
                personal_item = {
                    "track": "personal",
                    "title": title,
                    "artist": artist,
                    "album": str(pp.get("album") or "").strip(),
                    "genre": str(pp.get("genre") or "个人定制").strip(),
                    "mood": str(pp.get("mood") or "契合口味").strip(),
                    "url": qq_music_search_url(title, artist),
                    "ai_note": str(pp.get("note") or "贴合你的 QQ 音乐收藏偏好").strip(),
                }

        if not personal_item and personal_seed.get("fallback"):
            fb = dict(personal_seed["fallback"])
            fb["ai_note"] = f"结合你的音乐风格偏好精选 · {fb.get('mood', '')}".strip(" ·")
            personal_item = fb

        if personal_item:
            final_list.append(personal_item)

        return final_list

    async def synthesize_taste_profile(
        self,
        existing_profile: dict[str, Any],
        bili_videos: list[dict[str, Any]] | None = None,
        qq_songs: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Use Qwen3.5-4B to distill imported Bilibili favorites & QQ Music playlists into taste_profile.json."""
        updated = json.loads(json.dumps(existing_profile))

        if bili_videos:
            # Group by folder across the ENTIRE library (100% of folders represented!)
            by_folder: dict[str, list[dict[str, Any]]] = {}
            up_counts: dict[str, int] = {}
            for v in bili_videos:
                fname = (v.get("tname") or "未分类").strip()
                by_folder.setdefault(fname, []).append(v)
                up = (v.get("author") or "").strip()
                if up and up not in ("账号已注销", "已注销"):
                    up_counts[up] = up_counts.get(up, 0) + 1

            top_ups = [
                k for k, _ in sorted(up_counts.items(), key=lambda x: x[1], reverse=True)[:20]
            ]

            # Build stratified summary across ALL folders sorted by size
            sorted_folders = sorted(by_folder.items(), key=lambda x: len(x[1]), reverse=True)
            folder_lines: list[str] = []
            for fname, vlist in sorted_folders:
                # Pick evenly spaced samples so big folders (e.g. 700 videos) show full diversity
                k = 5 if len(vlist) >= 80 else (3 if len(vlist) >= 20 else 2)
                step = max(1, len(vlist) // k)
                samples = [vlist[i]["title"][:42] for i in range(0, len(vlist), step)][:k]
                folder_lines.append(f"- 收藏夹「{fname}」({len(vlist)}条)：{' | '.join(samples)}")

            system_prompt = (
                "你是一位资深用户兴趣画像分析师。下方是用户 B站全部公开收藏夹的统计分布、各夹代表视频与高频 UP 主。"
                "请综合全部收藏夹的真实占比与兴趣广度（不要遗漏大收藏夹，也兼顾专业与人文兴趣），精准归纳用户画像。"
                '严格输出 JSON：{"summary":"80-130字精准兴趣总结","topics":["中文兴趣主题1",...最多10个],'
                '"video_keywords":["B站检索关键词",...最多8个],"academic_keywords":["英文学术检索词",...最多8个]}'
            )
            user_prompt = (
                f"总计：{len(sorted_folders)} 个收藏夹，{len(bili_videos)} 条有效视频。\n"
                f"高频收藏 UP 主 Top 20：{', '.join(top_ups)}\n"
                f"全部收藏夹分布与抽样：\n" + "\n".join(folder_lines)
            )
            parsed = await self._chat_json(
                system_prompt,
                user_prompt,
                think=False,
                temperature=0.2,
            )
            if isinstance(parsed, dict):
                if parsed.get("summary"):
                    updated["summary"] = str(parsed["summary"]).strip()
                if isinstance(parsed.get("topics"), list) and parsed["topics"]:
                    updated["topics"] = [str(x).strip() for x in parsed["topics"] if str(x).strip()][:10]
                if isinstance(parsed.get("video_keywords"), list) and parsed["video_keywords"]:
                    updated["video_keywords"] = [
                        str(x).strip() for x in parsed["video_keywords"] if str(x).strip()
                    ][:8]
                if isinstance(parsed.get("academic_keywords"), list) and parsed["academic_keywords"]:
                    updated["academic_keywords"] = [
                        str(x).strip() for x in parsed["academic_keywords"] if str(x).strip()
                    ][:8]
            updated["bilibili_fav_ups"] = top_ups

        if qq_songs:
            artist_counts: dict[str, int] = {}
            album_counts: dict[str, int] = {}
            all_songs_fmt: list[str] = []
            for s in qq_songs:
                title = (s.get("title") or "").strip()
                artist = (s.get("artist") or "").strip()
                album = (s.get("album") or "").strip()
                if artist:
                    for single_a in [x.strip() for x in artist.split("/") if x.strip()]:
                        artist_counts[single_a] = artist_counts.get(single_a, 0) + 1
                if album:
                    album_counts[album] = album_counts.get(album, 0) + 1
                if title:
                    all_songs_fmt.append(f"{title} - {artist}" if artist else title)

            top_artists = [
                k for k, _ in sorted(artist_counts.items(), key=lambda x: x[1], reverse=True)[:20]
            ]
            top_albums = [
                k for k, _ in sorted(album_counts.items(), key=lambda x: x[1], reverse=True)[:12]
            ]
            # Stratified evenly spaced sampling across the ENTIRE playlist
            k_sample = min(80, len(all_songs_fmt))
            step = max(1, len(all_songs_fmt) // max(1, k_sample))
            sampled_songs = [all_songs_fmt[i] for i in range(0, len(all_songs_fmt), step)][:k_sample]

            system_prompt = (
                "你是一位资深音乐品味分析师。请综合用户的完整 QQ音乐歌单（歌手分布、专辑分布、全歌单抽样），"
                "精准归纳其音乐流派与聆听氛围偏好。"
                '严格输出 JSON：{"music_genres":["曲风1",...最多6个],"music_moods":["氛围1",...最多5个]}'
            )
            parsed = await self._chat_json(
                system_prompt,
                f"用户歌单总计 {len(qq_songs)} 首。\n"
                f"高频音乐人 Top 20：{', '.join(top_artists)}\n"
                f"高频专辑/原声带：{', '.join(top_albums)}\n"
                f"全歌单均匀抽样（{len(sampled_songs)}首）：\n" + "\n".join(sampled_songs),
                think=False,
                temperature=0.2,
            )
            if isinstance(parsed, dict):
                if isinstance(parsed.get("music_genres"), list) and parsed["music_genres"]:
                    updated["music_genres"] = [
                        str(x).strip() for x in parsed["music_genres"] if str(x).strip()
                    ][:6]
                if isinstance(parsed.get("music_moods"), list) and parsed["music_moods"]:
                    updated["music_moods"] = [
                        str(x).strip() for x in parsed["music_moods"] if str(x).strip()
                    ][:5]
            updated["music_artists"] = top_artists
            updated["music_sample_songs"] = sampled_songs[:30]

        return updated

    async def evolve_profile_from_feedback(
        self,
        profile: dict[str, Any],
        liked_items: list[dict[str, Any]],
        disliked_items: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """Gently nudge ONLY the 25% personal track profile from recent 👍/🔖/👎 signals."""
        if not liked_items and not disliked_items:
            return profile
        await self.ensure_running()
        system_prompt = (
            "你是私人兴趣画像微调器。根据用户近期点赞/收藏和点踩的条目，对现有兴趣主题做温和增量微调"
            "（保留用户核心长期兴趣，最多新增2个新主题，最多新增2个屏蔽词）。"
            '严格输出 JSON：{"add_topics":["新主题"],"add_video_keywords":["新视频词"],"add_blocked":["新屏蔽词"]}'
        )
        user_prompt = json.dumps(
            {
                "current_topics": profile.get("topics", []),
                "liked_or_bookmarked": liked_items[:15],
                "disliked": disliked_items[:10],
            },
            ensure_ascii=False,
        )
        parsed = await self._chat_json(system_prompt, user_prompt, think=False, temperature=0.2)
        if not isinstance(parsed, dict):
            return profile
        updated = json.loads(json.dumps(profile))
        for field_key, dst_key, cap in (
            ("add_topics", "topics", 12),
            ("add_video_keywords", "video_keywords", 10),
            ("add_blocked", "blocked_keywords", 15),
        ):
            existing = list(updated.get(dst_key) or [])
            for val in (parsed.get(field_key) or [])[:2]:
                s = str(val).strip()
                if s and s not in existing:
                    existing.append(s)
            updated[dst_key] = existing[:cap]
        return updated

    async def stream_companion_chat(
        self,
        title: str,
        source_name: str,
        summary_zh: str,
        context_text: str,
        question: str,
        history: list[dict[str, str]] | None = None,
    ):
        """Async generator yielding live UTF-8 text chunks from local Ollama qwen3.5:4b for in-drawer Q&A."""
        await self.ensure_running()
        system_prompt = (
            "你是晨阅 DailyWeb 的私人伴读助手，运行在用户本地。"
            "请严格围绕当前阅读内容，用清晰、有洞察、通俗易懂的中文回答用户提问（控制在 250 字以内，必要时分点）。"
            "如果原文未提及某些细节，请坦诚说明，不要编造。"
        )
        doc_context = (
            f"【当前阅读材料】\n标题：{title}\n来源：{source_name}\n"
            f"AI 摘要：{summary_zh}\n原文节选/详情：\n{context_text[:2200]}"
        )
        messages: list[dict[str, str]] = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": doc_context},
            {"role": "assistant", "content": "已读完这篇材料，请问你想了解什么？"},
        ]
        for msg in (history or [])[-6:]:
            role = msg.get("role")
            content = (msg.get("content") or "").strip()
            if role in ("user", "assistant") and content:
                messages.append({"role": role, "content": content})
        messages.append({"role": "user", "content": question.strip()})

        payload = {
            "model": self.model,
            "stream": True,
            "think": False,
            "options": {"temperature": 0.35, "num_ctx": 4096},
            "messages": messages,
        }
        async with httpx.AsyncClient(timeout=self.timeout, trust_env=False) as client:
            async with client.stream("POST", f"{self.base_url}/api/chat", json=payload) as resp:
                resp.raise_for_status()
                async for line in resp.aiter_lines():
                    if not line:
                        continue
                    try:
                        chunk = json.loads(line)
                    except Exception:
                        continue
                    delta = (chunk.get("message") or {}).get("content") or ""
                    if delta:
                        yield delta
                    if chunk.get("done"):
                        break
