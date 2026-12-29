from __future__ import annotations

import argparse
import asyncio
import logging
import sys
import time
from datetime import datetime
from typing import Any

from backend.config import load_config, load_taste_profile, save_taste_profile
from backend.db import (
    finish_run_log,
    get_recent_feedback_items,
    has_completed_run_for_date,
    init_db,
    save_daily_snapshot,
    start_run_log,
)
from backend.llm_editor import LocalQwenEditor
from backend.mixer import filter_candidates_for_llm, mix_by_quota
from backend.rsshub_manager import OnDemandRSSHub
from backend.sources.academic import collect_academic
from backend.sources.bilibili_video import collect_videos
from backend.sources.music import pick_daily_music_candidates, resolve_music_previews
from backend.sources.news import collect_news
from backend.sources.poetry import pick_daily_poetry
from backend.sources.social import collect_social
from backend.tts_briefing import generate_morning_audio

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("daily_pipeline")

# Live state shared with FastAPI for progress polling in browser UI
PIPELINE_STATE: dict[str, Any] = {
    "running": False,
    "stage": "idle",
    "progress": 0,
    "message": "",
    "digest_date": "",
    "last_error": "",
}


def _set_state(stage: str, progress: int, message: str, running: bool = True) -> None:
    PIPELINE_STATE["running"] = running
    PIPELINE_STATE["stage"] = stage
    PIPELINE_STATE["progress"] = progress
    PIPELINE_STATE["message"] = message
    logger.info("[%s%%] %s - %s", progress, stage, message)


async def run_daily_pipeline(
    digest_date: str | None = None,
    skip_if_exists: bool = False,
) -> dict[str, Any]:
    init_db()
    target_date = digest_date or datetime.now().strftime("%Y-%m-%d")

    if skip_if_exists and has_completed_run_for_date(target_date):
        logger.info("Digest for %s already exists; skipping catch-up run.", target_date)
        return {"ok": True, "skipped": True, "digest_date": target_date}

    if PIPELINE_STATE["running"]:
        return {"ok": False, "error": "已有更新任务正在运行中，请稍候。"}

    PIPELINE_STATE["digest_date"] = target_date
    PIPELINE_STATE["last_error"] = ""
    t0 = time.perf_counter()
    log_id = start_run_log(target_date)

    cfg = load_config()
    profile = load_taste_profile()
    editor = LocalQwenEditor(cfg)
    quotas = cfg.get("quotas", {})
    channel_limits = quotas.get(
        "channel_limits",
        {"news_world": 8, "news_cn": 8, "academic": 8, "video": 12, "social": 12},
    )
    public_ratio = float(quotas.get("public_ratio", 0.75))
    max_cand = int(cfg.get("ollama", {}).get("max_candidates_per_channel", 36))

    try:
        # 1. Check / auto-start local Ollama daemon
        _set_state("check_llm", 5, f"检查并唤醒本地 Ollama 模型 {editor.model}…")
        health = await editor.ensure_running()
        if not health.get("ok"):
            logger.warning("Ollama unreachable (%s); will run with fallback summaries.", health.get("error"))

        # 1b. Gently evolve 25% personal track profile from recent 👍/🔖/👎 signals (NEVER touches 75% public track)
        liked_fb, disliked_fb = get_recent_feedback_items(limit=25)
        if health.get("ok") and (len(liked_fb) >= 2 or len(disliked_fb) >= 2):
            _set_state("evolve_profile", 10, "根据近期点赞/收藏温和微调 25% 个人兴趣画像…")
            profile = await editor.evolve_profile_from_feedback(profile, liked_fb, disliked_fb)
            save_taste_profile(profile)

        # 2. Collect all raw sources concurrently (waking on-demand RSSHub ONLY during collection, then auto-sleeping)
        _set_state("collecting", 15, "正在双轨采集新闻、学术、B站视频与热议广场（按需唤醒本地 RSSHub）…")
        async with OnDemandRSSHub(cfg) as live_rsshub_url:
            raw_groups = await asyncio.gather(
                collect_news(cfg, profile),
                collect_academic(cfg, profile),
                collect_videos(cfg, profile),
                collect_social(cfg, profile, active_rsshub_url=live_rsshub_url),
                return_exceptions=True,
            )
        raw_items: list[dict[str, Any]] = []
        for g in raw_groups:
            if isinstance(g, list):
                raw_items.extend([x.to_dict() for x in g])
            else:
                logger.warning("Collector error: %s", g)

        total_fetched = len(raw_items)
        _set_state("filtering", 30, f"采集完成（{total_fetched} 条），正在去重与双轨预筛…")

        candidates = filter_candidates_for_llm(
            raw_items,
            channel_limits=channel_limits,
            blocked_keywords=list(profile.get("blocked_keywords") or []),
            max_per_channel=max_cand,
        )

        # 3. Edit with local Qwen3.5:4B in small batches (3 items per batch), strictly separating tracks
        pub_cands = [c for c in candidates if c["track"] == "public"]
        per_cands = [c for c in candidates if c["track"] == "personal"]
        scored_items: list[dict[str, Any]] = []

        batch_size = 3
        total_batches = max(
            1,
            ((len(pub_cands) + batch_size - 1) // batch_size)
            + ((len(per_cands) + batch_size - 1) // batch_size),
        )
        done_batches = 0

        for i in range(0, len(pub_cands), batch_size):
            batch = pub_cands[i : i + batch_size]
            edited = await editor.edit_item_batch(batch, track="public", profile=None)
            scored_items.extend(edited)
            done_batches += 1
            pct = 32 + int((done_batches / total_batches) * 44)
            _set_state(
                "ai_editing",
                pct,
                f"Qwen3.5-4B 编辑公共无痕流（{done_batches}/{total_batches} 批）…",
            )

        for i in range(0, len(per_cands), batch_size):
            batch = per_cands[i : i + batch_size]
            edited = await editor.edit_item_batch(batch, track="personal", profile=profile)
            scored_items.extend(edited)
            done_batches += 1
            pct = 32 + int((done_batches / total_batches) * 44)
            _set_state(
                "ai_editing",
                pct,
                f"Qwen3.5-4B 匹配个人兴趣流（{done_batches}/{total_batches} 批）…",
            )

        # 4. Strict 75% Public / 25% Personal quota assembly
        _set_state("mixing", 80, "正在按 75% 公共无痕 / 25% 个性配额装配各板块…")
        final_items, mix_stats = mix_by_quota(
            scored_items, channel_limits=channel_limits, public_ratio=public_ratio
        )

        # 5. Daily Poetry + grounded AI note
        _set_state("poetry", 85, "正在准备今日古诗词/古文与导读…")
        poetry = pick_daily_poetry(target_date, profile)
        poetry["ai_note"] = await editor.generate_poetry_note(poetry)

        # 6. Daily Music (3 public discovery + 1 personal match + verified playable previews & covers)
        _set_state("music", 90, "正在准备今日音乐日推（3 公共破圈 + 1 个性推荐 + 音源匹配）…")
        pub_music, personal_seed = pick_daily_music_candidates(
            target_date,
            profile,
            public_count=int(quotas.get("music_public_count", 3)),
            personal_count=int(quotas.get("music_personal_count", 1)),
        )
        music_list = await editor.enrich_daily_music(pub_music, personal_seed)
        music_list = await resolve_music_previews(
            music_list, cfg, fallback_personal=personal_seed.get("fallback")
        )

        # 7. Morning Editorial Briefing + 3-min Neural TTS Audio Briefing
        _set_state("briefing", 93, "Qwen3.5-4B 正在撰写今日晨间综述…")
        top_for_briefing = sorted(
            final_items, key=lambda x: float(x.get("score", 0.0)), reverse=True
        )
        briefing_md, highlights = await editor.generate_morning_briefing(
            target_date, top_for_briefing
        )

        _set_state("tts_audio", 97, "正在合成今日 3 分钟中文语音早报 MP3…")
        tts_res = await generate_morning_audio(
            target_date, briefing_md, highlights, poetry, cfg
        )
        audio_url = tts_res.get("audio_url", "") if tts_res.get("ok") else ""

        # 8. Save snapshot to SQLite
        elapsed = time.perf_counter() - t0
        mix_stats["fetched_raw"] = total_fetched
        mix_stats["llm_candidates"] = len(candidates)
        mix_stats["duration_seconds"] = round(elapsed, 1)
        mix_stats["has_audio_briefing"] = bool(audio_url)

        save_daily_snapshot(
            digest_date=target_date,
            items=final_items,
            briefing_md=briefing_md,
            highlights=highlights,
            stats=mix_stats,
            model_name=editor.model,
            poetry=poetry,
            music_list=music_list,
            audio_url=audio_url,
        )
        finish_run_log(
            log_id=log_id,
            status="success",
            total_fetched=total_fetched,
            total_kept=len(final_items),
            duration_seconds=elapsed,
            detail=mix_stats,
        )
        _set_state(
            "done",
            100,
            f"今日更新完成：{len(final_items)} 条精选（公共 {mix_stats['public_pct']}% / 个性 {mix_stats['personal_pct']}%），耗时 {elapsed:.1f}s",
            running=False,
        )
        return {
            "ok": True,
            "digest_date": target_date,
            "stats": mix_stats,
            "duration_seconds": round(elapsed, 1),
        }

    except Exception as exc:
        elapsed = time.perf_counter() - t0
        logger.exception("Daily pipeline failed")
        PIPELINE_STATE["last_error"] = str(exc)
        finish_run_log(
            log_id=log_id,
            status="failed",
            total_fetched=0,
            total_kept=0,
            duration_seconds=elapsed,
            detail={"error": str(exc)},
        )
        _set_state("error", 0, f"更新失败：{exc}", running=False)
        return {"ok": False, "error": str(exc)}


def main() -> None:
    from backend.config import DATA_DIR

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    if sys.stdout is None or sys.stderr is None:
        log_fh = (DATA_DIR / "daily_run.log").open("a", encoding="utf-8", buffering=1)
        if sys.stdout is None:
            sys.stdout = log_fh
        if sys.stderr is None:
            sys.stderr = log_fh
        for h in logging.root.handlers:
            if hasattr(h, "stream") and h.stream is None:
                h.stream = log_fh

    parser = argparse.ArgumentParser(description="DailyWeb morning content pipeline")
    parser.add_argument("--date", default=None, help="Target date YYYY-MM-DD (default: today)")
    parser.add_argument(
        "--if-missing",
        action="store_true",
        help="Only run if today's digest does not yet exist (ideal for catch-up scheduler)",
    )
    args = parser.parse_args()
    result = asyncio.run(
        run_daily_pipeline(digest_date=args.date, skip_if_exists=args.if_missing)
    )
    if not result.get("ok"):
        sys.exit(1)


if __name__ == "__main__":
    main()
