from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any

import edge_tts

from backend.config import DATA_DIR

logger = logging.getLogger(__name__)

AUDIO_DIR = DATA_DIR / "audio"


def build_briefing_script(
    digest_date: str,
    briefing_md: str,
    highlights: list[str],
    poetry: dict[str, Any] | None = None,
) -> str:
    """Compose a natural, warm 2-3 minute Chinese radio script for morning listening."""
    parts: list[str] = [f"早上好，欢迎收听 {digest_date} 的晨阅早报。"]
    if briefing_md:
        clean_md = re.sub(r"[#*_`>]+", "", briefing_md).strip()
        parts.append(clean_md)

    if highlights:
        parts.append("接下来是今日五条核心看点。")
        ordinals = ["第一条，", "第二条，", "第三条，", "第四条，", "第五条，"]
        for idx, line in enumerate(highlights[:5]):
            prefix = ordinals[idx] if idx < len(ordinals) else f"第{idx + 1}条，"
            clean_line = re.sub(r"\[[^\]]+\]", "", line).strip()
            parts.append(f"{prefix}{clean_line}")

    if poetry and poetry.get("title") and poetry.get("content"):
        parts.append(
            f"最后，送上今日慢享古韵：{poetry.get('dynasty', '')}代{poetry.get('author', '')}的《{poetry['title']}》。"
        )
        parts.append(poetry["content"].replace("\n", " "))
        if poetry.get("ai_note"):
            parts.append(poetry["ai_note"])

    parts.append("以上就是今天的全部晨间播报，祝你今天充实愉快。")
    return "\n".join(p.strip() for p in parts if p and p.strip())


async def generate_morning_audio(
    digest_date: str,
    briefing_md: str,
    highlights: list[str],
    poetry: dict[str, Any] | None,
    cfg: dict[str, Any],
) -> dict[str, Any]:
    """Synthesize daily morning audio briefing MP3 using Microsoft Edge Neural TTS (free)."""
    tts_cfg = cfg.get("tts", {})
    if tts_cfg.get("enabled", True) is False:
        return {"ok": False, "skipped": True}

    voice = tts_cfg.get("voice") or "zh-CN-XiaoxiaoNeural"
    rate = tts_cfg.get("rate") or "+4%"

    AUDIO_DIR.mkdir(parents=True, exist_ok=True)
    filename = f"briefing_{digest_date}.mp3"
    out_path = AUDIO_DIR / filename
    script = build_briefing_script(digest_date, briefing_md, highlights, poetry)

    try:
        comm = edge_tts.Communicate(script, voice=voice, rate=rate)
        await comm.save(str(out_path))
        size_kb = round(out_path.stat().st_size / 1024, 1) if out_path.exists() else 0
        logger.info("[tts] Generated morning audio %s (%s KB, voice=%s)", filename, size_kb, voice)
        return {
            "ok": True,
            "filename": filename,
            "audio_url": f"/api/audio/{filename}",
            "voice": voice,
            "size_kb": size_kb,
            "script": script,
        }
    except Exception as exc:
        logger.warning("[tts] Failed to generate morning audio: %s", exc)
        return {"ok": False, "error": str(exc)}
