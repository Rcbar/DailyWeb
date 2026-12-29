from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = PROJECT_ROOT / "data"
FRONTEND_DIR = PROJECT_ROOT / "frontend"
CONFIG_PATH = PROJECT_ROOT / "config.json"
DB_PATH = DATA_DIR / "daily_hub.db"
TASTE_PROFILE_PATH = DATA_DIR / "taste_profile.json"
POETRY_CORPUS_PATH = DATA_DIR / "poetry_corpus.json"
MUSIC_CATALOG_PATH = DATA_DIR / "music_catalog.json"

DEFAULT_CONFIG: dict[str, Any] = {
    "server": {
        "host": "127.0.0.1",
        "port": 18765,
        "lan_access": True,
        "access_pin": "",
    },
    "ollama": {
        "base_url": "http://127.0.0.1:11434",
        "model": "qwen3.5:4b",
        "timeout_seconds": 90,
        "think_for_items": False,
        "think_for_briefing": False,
        "max_candidates_per_channel": 24,
    },
    "network": {
        "use_system_proxy_for_global": True,
        "proxy_url": "",
        "timeout_seconds": 18,
        "rsshub_url": "http://127.0.0.1:1200",
        "rsshub_auto_manage": True,
    },
    "tts": {
        "enabled": True,
        "voice": "zh-CN-XiaoxiaoNeural",
        "rate": "+4%",
    },
    "quotas": {
        "public_ratio": 0.75,
        "personal_ratio": 0.25,
        "channel_limits": {
            "news_world": 8,
            "news_cn": 8,
            "academic": 8,
            "video": 12,
            "social": 12,
        },
        "music_public_count": 3,
        "music_personal_count": 1,
    },
    "schedule": {
        "daily_time": "07:00",
        "catch_up_if_missed": True,
    },
    "quick_links": [
        {"name": "B站", "url": "https://www.bilibili.com", "icon": "📺"},
        {"name": "知乎", "url": "https://www.zhihu.com", "icon": "💡"},
        {"name": "GitHub", "url": "https://github.com", "icon": "🐙"},
        {"name": "QQ音乐", "url": "https://y.qq.com", "icon": "🎵"},
        {"name": "小红书", "url": "https://www.xiaohongshu.com", "icon": "📕"},
        {"name": "arXiv", "url": "https://arxiv.org", "icon": "📄"},
        {"name": "YouTube", "url": "https://www.youtube.com", "icon": "▶️"},
        {"name": "豆瓣", "url": "https://www.douban.com", "icon": "📚"},
    ],
}


def load_config() -> dict[str, Any]:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    if not CONFIG_PATH.exists():
        save_config(DEFAULT_CONFIG)
        return json.loads(json.dumps(DEFAULT_CONFIG))
    with CONFIG_PATH.open("r", encoding="utf-8") as f:
        user_cfg = json.load(f)
    merged = json.loads(json.dumps(DEFAULT_CONFIG))
    for section, values in user_cfg.items():
        if isinstance(values, dict) and isinstance(merged.get(section), dict):
            merged[section].update(values)
        else:
            merged[section] = values
    return merged


def save_config(cfg: dict[str, Any]) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with CONFIG_PATH.open("w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)


def resolve_global_proxy(cfg: dict[str, Any]) -> str | None:
    net = cfg.get("network", {})
    if not net.get("use_system_proxy_for_global", True):
        return None
    explicit = (net.get("proxy_url") or "").strip()
    if explicit:
        return explicit
    return os.environ.get("HTTPS_PROXY") or os.environ.get("HTTP_PROXY") or None


def load_taste_profile() -> dict[str, Any]:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    if not TASTE_PROFILE_PATH.exists():
        default_profile = {
            "summary": "对世界大事、自然科学科普、历史人文哲学、前沿科技与AI保持长期好奇，偏好有深度的原创长文与高质量视频，排斥低质标题党与营销水文。",
            "topics": ["人工智能与大模型", "硬核科普", "中国古代史", "哲学与思想史", "天文物理", "国际政治经济"],
            "academic_keywords": ["large language model", "agent", "physics", "neuroscience", "astronomy"],
            "video_keywords": ["科普", "历史", "哲学", "纪录片", "AI"],
            "bilibili_fav_ups": [],
            "bilibili_source_stats": {"imported": False, "video_count": 0, "updated_at": ""},
            "music_genres": ["独立民谣", "电影原声", "古典轻音乐", "华语流行精选", "爵士"],
            "music_artists": [],
            "music_moods": ["沉静专注", "温暖治愈", "史诗氛围"],
            "music_source_stats": {"imported": False, "song_count": 0, "updated_at": ""},
            "blocked_keywords": ["震惊", "不转不是", "营销号", "明星出轨", "热搜买榜"],
            "custom_notes": "保持 75% 公共无痕视野 + 25% 个人兴趣探索的平衡。",
        }
        save_taste_profile(default_profile)
        return default_profile
    with TASTE_PROFILE_PATH.open("r", encoding="utf-8") as f:
        return json.load(f)


def save_taste_profile(profile: dict[str, Any]) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with TASTE_PROFILE_PATH.open("w", encoding="utf-8") as f:
        json.dump(profile, f, ensure_ascii=False, indent=2)
