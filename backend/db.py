from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator

from backend.config import DB_PATH


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS daily_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    digest_date TEXT NOT NULL,
    channel TEXT NOT NULL,
    track TEXT NOT NULL CHECK(track IN ('public', 'personal')),
    source_name TEXT NOT NULL,
    title TEXT NOT NULL,
    url TEXT NOT NULL,
    author TEXT DEFAULT '',
    published_at TEXT DEFAULT '',
    raw_snippet TEXT DEFAULT '',
    summary_zh TEXT DEFAULT '',
    reason_zh TEXT DEFAULT '',
    tags_json TEXT DEFAULT '[]',
    score REAL DEFAULT 0.0,
    extra_json TEXT DEFAULT '{}',
    bookmarked INTEGER DEFAULT 0,
    feedback INTEGER DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_items_date_channel ON daily_items(digest_date, channel, track);
CREATE UNIQUE INDEX IF NOT EXISTS idx_items_date_url ON daily_items(digest_date, url);

CREATE TABLE IF NOT EXISTS daily_briefings (
    digest_date TEXT PRIMARY KEY,
    briefing_md TEXT NOT NULL,
    highlights_json TEXT DEFAULT '[]',
    stats_json TEXT DEFAULT '{}',
    model_name TEXT DEFAULT '',
    audio_url TEXT DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS daily_poetry (
    digest_date TEXT PRIMARY KEY,
    poetry_id TEXT NOT NULL,
    title TEXT NOT NULL,
    author TEXT NOT NULL,
    dynasty TEXT NOT NULL,
    kind TEXT NOT NULL,
    track TEXT NOT NULL DEFAULT 'public',
    content TEXT NOT NULL,
    annotation TEXT DEFAULT '',
    ai_note TEXT DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS daily_music (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    digest_date TEXT NOT NULL,
    track TEXT NOT NULL CHECK(track IN ('public', 'personal')),
    title TEXT NOT NULL,
    artist TEXT NOT NULL,
    album TEXT DEFAULT '',
    genre TEXT DEFAULT '',
    mood TEXT DEFAULT '',
    url TEXT NOT NULL,
    preview_url TEXT DEFAULT '',
    cover_url TEXT DEFAULT '',
    ai_note TEXT DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_music_date ON daily_music(digest_date);

CREATE TABLE IF NOT EXISTS run_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    digest_date TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT DEFAULT '',
    status TEXT NOT NULL,
    total_fetched INTEGER DEFAULT 0,
    total_kept INTEGER DEFAULT 0,
    duration_seconds REAL DEFAULT 0.0,
    detail_json TEXT DEFAULT '{}'
);
"""


@contextmanager
def get_conn(db_path: Path = DB_PATH) -> Iterator[sqlite3.Connection]:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init_db(db_path: Path = DB_PATH) -> None:
    with get_conn(db_path) as conn:
        conn.executescript(SCHEMA_SQL)
        # Safe additive migration for existing daily_music table
        cols = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(daily_music)").fetchall()
        }
        if "preview_url" not in cols:
            conn.execute("ALTER TABLE daily_music ADD COLUMN preview_url TEXT DEFAULT ''")
        if "cover_url" not in cols:
            conn.execute("ALTER TABLE daily_music ADD COLUMN cover_url TEXT DEFAULT ''")
        b_cols = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(daily_briefings)").fetchall()
        }
        if "audio_url" not in b_cols:
            conn.execute("ALTER TABLE daily_briefings ADD COLUMN audio_url TEXT DEFAULT ''")


def save_daily_snapshot(
    digest_date: str,
    items: list[dict[str, Any]],
    briefing_md: str,
    highlights: list[str],
    stats: dict[str, Any],
    model_name: str,
    poetry: dict[str, Any] | None,
    music_list: list[dict[str, Any]],
    audio_url: str = "",
) -> None:
    now = datetime.now().isoformat(timespec="seconds")
    with get_conn() as conn:
        # Preserve bookmarks & feedback from same day if re-running
        existing_meta: dict[str, tuple[int, int]] = {}
        for row in conn.execute(
            "SELECT url, bookmarked, feedback FROM daily_items WHERE digest_date = ?",
            (digest_date,),
        ):
            existing_meta[row["url"]] = (row["bookmarked"], row["feedback"])

        conn.execute("DELETE FROM daily_items WHERE digest_date = ?", (digest_date,))
        for item in items:
            bm, fb = existing_meta.get(item["url"], (0, 0))
            conn.execute(
                """
                INSERT OR REPLACE INTO daily_items (
                    digest_date, channel, track, source_name, title, url, author,
                    published_at, raw_snippet, summary_zh, reason_zh, tags_json,
                    score, extra_json, bookmarked, feedback, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    digest_date,
                    item["channel"],
                    item["track"],
                    item["source_name"],
                    item["title"],
                    item["url"],
                    item.get("author", ""),
                    item.get("published_at", ""),
                    item.get("raw_snippet", ""),
                    item.get("summary_zh", ""),
                    item.get("reason_zh", ""),
                    json.dumps(item.get("tags", []), ensure_ascii=False),
                    float(item.get("score", 0.0)),
                    json.dumps(item.get("extra", {}), ensure_ascii=False),
                    bm,
                    fb,
                    now,
                ),
            )

        conn.execute(
            """
            INSERT OR REPLACE INTO daily_briefings (
                digest_date, briefing_md, highlights_json, stats_json, model_name, audio_url, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                digest_date,
                briefing_md,
                json.dumps(highlights, ensure_ascii=False),
                json.dumps(stats, ensure_ascii=False),
                model_name,
                audio_url,
                now,
            ),
        )

        if poetry:
            conn.execute(
                """
                INSERT OR REPLACE INTO daily_poetry (
                    digest_date, poetry_id, title, author, dynasty, kind, track,
                    content, annotation, ai_note, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    digest_date,
                    poetry["id"],
                    poetry["title"],
                    poetry["author"],
                    poetry["dynasty"],
                    poetry.get("kind", "诗词"),
                    poetry.get("track", "public"),
                    poetry["content"],
                    poetry.get("annotation", ""),
                    poetry.get("ai_note", ""),
                    now,
                ),
            )

        if music_list:
            conn.execute("DELETE FROM daily_music WHERE digest_date = ?", (digest_date,))
            for m in music_list:
                conn.execute(
                    """
                    INSERT INTO daily_music (
                        digest_date, track, title, artist, album, genre, mood,
                        url, preview_url, cover_url, ai_note, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        digest_date,
                        m["track"],
                        m["title"],
                        m["artist"],
                        m.get("album", ""),
                        m.get("genre", ""),
                        m.get("mood", ""),
                        m["url"],
                        m.get("preview_url", ""),
                        m.get("cover_url", ""),
                        m.get("ai_note", ""),
                        now,
                    ),
                )


def list_available_dates(limit: int = 30) -> list[str]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT digest_date FROM daily_briefings ORDER BY digest_date DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [r["digest_date"] for r in rows]


def has_completed_run_for_date(digest_date: str) -> bool:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT 1 FROM daily_briefings WHERE digest_date = ? LIMIT 1",
            (digest_date,),
        ).fetchone()
        return row is not None


def get_daily_digest(digest_date: str | None = None) -> dict[str, Any]:
    with get_conn() as conn:
        if not digest_date:
            row = conn.execute(
                "SELECT digest_date FROM daily_briefings ORDER BY digest_date DESC LIMIT 1"
            ).fetchone()
            if not row:
                return {
                    "digest_date": datetime.now().strftime("%Y-%m-%d"),
                    "has_data": False,
                    "briefing": None,
                    "poetry": None,
                    "music": [],
                    "items": [],
                    "available_dates": [],
                    "last_run": get_last_run_log(),
                }
            digest_date = row["digest_date"]

        briefing_row = conn.execute(
            "SELECT * FROM daily_briefings WHERE digest_date = ?", (digest_date,)
        ).fetchone()
        poetry_row = conn.execute(
            "SELECT * FROM daily_poetry WHERE digest_date = ?", (digest_date,)
        ).fetchone()
        music_rows = conn.execute(
            "SELECT * FROM daily_music WHERE digest_date = ? ORDER BY id ASC",
            (digest_date,),
        ).fetchall()
        item_rows = conn.execute(
            """
            SELECT * FROM daily_items
            WHERE digest_date = ?
            ORDER BY channel ASC, score DESC, id ASC
            """,
            (digest_date,),
        ).fetchall()

        items = []
        for r in item_rows:
            d = dict(r)
            d["tags"] = json.loads(d.pop("tags_json", "[]") or "[]")
            d["extra"] = json.loads(d.pop("extra_json", "{}") or "{}")
            items.append(d)

        briefing = None
        if briefing_row:
            b = dict(briefing_row)
            b["highlights"] = json.loads(b.pop("highlights_json", "[]") or "[]")
            b["stats"] = json.loads(b.pop("stats_json", "{}") or "{}")
            briefing = b

        return {
            "digest_date": digest_date,
            "has_data": briefing is not None or len(items) > 0,
            "briefing": briefing,
            "poetry": dict(poetry_row) if poetry_row else None,
            "music": [dict(m) for m in music_rows],
            "items": items,
            "available_dates": list_available_dates(),
            "last_run": get_last_run_log(),
        }


def get_item_by_id(item_id: int) -> dict[str, Any] | None:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM daily_items WHERE id = ?", (item_id,)).fetchone()
        if not row:
            return None
        d = dict(row)
        d["tags"] = json.loads(d.pop("tags_json", "[]") or "[]")
        d["extra"] = json.loads(d.pop("extra_json", "{}") or "{}")
        return d


def update_item_state(
    item_id: int, bookmarked: int | None = None, feedback: int | None = None
) -> dict[str, Any] | None:
    with get_conn() as conn:
        if bookmarked is not None:
            conn.execute(
                "UPDATE daily_items SET bookmarked = ? WHERE id = ?",
                (1 if bookmarked else 0, item_id),
            )
        if feedback is not None:
            val = 1 if feedback > 0 else (-1 if feedback < 0 else 0)
            conn.execute(
                "UPDATE daily_items SET feedback = ? WHERE id = ?", (val, item_id)
            )
        row = conn.execute("SELECT * FROM daily_items WHERE id = ?", (item_id,)).fetchone()
        if not row:
            return None
        d = dict(row)
        d["tags"] = json.loads(d.pop("tags_json", "[]") or "[]")
        d["extra"] = json.loads(d.pop("extra_json", "{}") or "{}")
        return d


def get_recent_feedback_items(limit: int = 30) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Return recent liked/bookmarked items and disliked items for gentle 25% personal track evolution."""
    with get_conn() as conn:
        liked_rows = conn.execute(
            """
            SELECT title, channel, source_name, tags_json, summary_zh
            FROM daily_items
            WHERE feedback = 1 OR bookmarked = 1
            ORDER BY digest_date DESC, id DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        disliked_rows = conn.execute(
            """
            SELECT title, channel, source_name, tags_json
            FROM daily_items
            WHERE feedback = -1
            ORDER BY digest_date DESC, id DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
    liked = [
        {
            "title": r["title"],
            "channel": r["channel"],
            "source": r["source_name"],
            "tags": json.loads(r["tags_json"] or "[]"),
        }
        for r in liked_rows
    ]
    disliked = [
        {
            "title": r["title"],
            "channel": r["channel"],
            "source": r["source_name"],
            "tags": json.loads(r["tags_json"] or "[]"),
        }
        for r in disliked_rows
    ]
    return liked, disliked


def get_bookmarked_items(limit: int = 100) -> list[dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT * FROM daily_items
            WHERE bookmarked = 1
            ORDER BY digest_date DESC, id DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["tags"] = json.loads(d.pop("tags_json", "[]") or "[]")
            d["extra"] = json.loads(d.pop("extra_json", "{}") or "{}")
            out.append(d)
        return out


def get_recent_poetry_ids(days: int = 30) -> set[str]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT poetry_id FROM daily_poetry ORDER BY digest_date DESC LIMIT ?",
            (days,),
        ).fetchall()
        return {r["poetry_id"] for r in rows}


def get_recent_music_titles(days: int = 14) -> set[str]:
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT title FROM daily_music
            ORDER BY digest_date DESC, id DESC
            LIMIT ?
            """,
            (days * 5,),
        ).fetchall()
        return {r["title"] for r in rows}


def start_run_log(digest_date: str) -> int:
    now = datetime.now().isoformat(timespec="seconds")
    with get_conn() as conn:
        cur = conn.execute(
            """
            INSERT INTO run_logs (digest_date, started_at, status)
            VALUES (?, ?, 'running')
            """,
            (digest_date, now),
        )
        return int(cur.lastrowid)


def finish_run_log(
    log_id: int,
    status: str,
    total_fetched: int,
    total_kept: int,
    duration_seconds: float,
    detail: dict[str, Any],
) -> None:
    now = datetime.now().isoformat(timespec="seconds")
    with get_conn() as conn:
        conn.execute(
            """
            UPDATE run_logs
            SET finished_at = ?, status = ?, total_fetched = ?, total_kept = ?,
                duration_seconds = ?, detail_json = ?
            WHERE id = ?
            """,
            (
                now,
                status,
                total_fetched,
                total_kept,
                round(duration_seconds, 2),
                json.dumps(detail, ensure_ascii=False),
                log_id,
            ),
        )


def get_last_run_log() -> dict[str, Any] | None:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM run_logs ORDER BY id DESC LIMIT 1"
        ).fetchone()
        if not row:
            return None
        d = dict(row)
        d["detail"] = json.loads(d.pop("detail_json", "{}") or "{}")
        return d
