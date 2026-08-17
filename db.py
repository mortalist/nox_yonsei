"""SQLite 기반 큐 시스템.

테이블:
- seen_items: 중복 방지 (이미 처리한 아이템 ID)
- post_queue: 처리된 아이템 큐 (pending → notified → approved/rejected → posted)
- posted:     포스팅 완료 기록

status 흐름:
    pending   : 수집·분석·이미지생성 완료, 승인 대기
    notified  : Discord 로 승인 요청 알림을 보낸 상태
    approved  : 운영자가 승인 → 게시 대기
    rejected  : 운영자가 거절 → 게시 안 함
    posted    : 인스타그램 게시 완료
"""
import json
import re
import sqlite3
import secrets
from datetime import datetime, timedelta
from difflib import SequenceMatcher
from pathlib import Path

DB_PATH = Path(__file__).parent / "nox.db"


def get_conn():
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    # WAL: cron writer 들과 상시 봇 polling 이 서로 블로킹하지 않도록.
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=30000")
    return conn


def init_db():
    with get_conn() as conn:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS seen_items (
                id TEXT PRIMARY KEY,
                source TEXT NOT NULL,
                seen_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS post_queue (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                item_id TEXT UNIQUE NOT NULL,
                source TEXT NOT NULL,
                source_url TEXT,
                title TEXT,
                summary TEXT,
                original_image_url TEXT,
                generated_image_path TEXT,
                card_image_path TEXT,
                imagen_prompt TEXT,
                caption TEXT,
                importance INTEGER DEFAULT 5,
                post_type TEXT DEFAULT 'feed',
                status TEXT DEFAULT 'pending',
                notified INTEGER DEFAULT 0,
                approve_token TEXT,
                approved_by TEXT,
                dedup_key TEXT,
                extra_sources TEXT,
                discord_message_id TEXT,
                needs_update INTEGER DEFAULT 0,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS posted (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                queue_id INTEGER,
                instagram_post_id TEXT,
                backend TEXT,
                posted_at TEXT NOT NULL,
                post_type TEXT
            );

            CREATE INDEX IF NOT EXISTS idx_queue_status ON post_queue(status);
        """)
        # 마이그레이션: 기존 DB 에 누락된 컬럼 추가
        cols = {r[1] for r in conn.execute("PRAGMA table_info(post_queue)")}
        for col, ddl in {
            "imagen_prompt": "TEXT",
            "dedup_key": "TEXT",
            "extra_sources": "TEXT",
            "discord_message_id": "TEXT",
            "needs_update": "INTEGER DEFAULT 0",
            "reject_reason": "TEXT",
        }.items():
            if col not in cols:
                conn.execute(f"ALTER TABLE post_queue ADD COLUMN {col} {ddl}")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_queue_dedup ON post_queue(dedup_key)")


def is_seen(item_id: str) -> bool:
    with get_conn() as conn:
        return conn.execute(
            "SELECT 1 FROM seen_items WHERE id = ?", (item_id,)
        ).fetchone() is not None


def mark_seen(item_id: str, source: str):
    with get_conn() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO seen_items (id, source, seen_at) VALUES (?, ?, ?)",
            (item_id, source, datetime.now().isoformat())
        )


def enqueue(item: dict) -> int:
    """post_queue 에 pending 항목 추가. approve_token 자동 생성. lastrowid 반환."""
    token = secrets.token_urlsafe(16)
    with get_conn() as conn:
        cur = conn.execute("""
            INSERT OR IGNORE INTO post_queue
            (item_id, source, source_url, title, summary, original_image_url,
             generated_image_path, card_image_path, imagen_prompt, caption,
             importance, post_type, status, notified, approve_token, dedup_key,
             created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', 0, ?, ?, ?)
        """, (
            item["item_id"], item["source"], item.get("source_url"),
            item.get("title"), item.get("summary"), item.get("original_image_url"),
            item.get("generated_image_path"), item.get("card_image_path"),
            item.get("imagen_prompt"), item.get("caption"), item.get("importance", 5),
            item.get("post_type", "feed"), token, item.get("dedup_key"),
            datetime.now().isoformat()
        ))
        return cur.lastrowid


def record_media(queue_id: int, generated_image_path: str | None, card_image_path: str | None):
    """승인 후 생성한 이미지/카드 경로를 기록."""
    with get_conn() as conn:
        conn.execute(
            "UPDATE post_queue SET generated_image_path = ?, card_image_path = ? WHERE id = ?",
            (generated_image_path, card_image_path, queue_id)
        )


# ---------- 내용 중복제거 / 출처 병합 ----------

def find_active_duplicate(dedup_key: str, within_days: int = 7) -> dict | None:
    """같은 dedup_key 를 가진 '살아있는' 큐 항목 1건 반환 (없으면 None).

    - pending/notified/approved/posted 상태만 대상 (rejected 는 무시 → 재수집 허용).
    - posted/approved 는 within_days(기본 7일) 이내만 → 오래된 사건은 재게시 허용.
    - pending/notified 는 기간 무관(아직 큐에 남아있으면 병합 대상).
    """
    if not dedup_key:
        return None
    cutoff = (datetime.now() - timedelta(days=within_days)).isoformat()
    with get_conn() as conn:
        row = conn.execute("""
            SELECT * FROM post_queue
            WHERE dedup_key = ?
              AND (
                    status IN ('pending', 'notified')
                 OR (status IN ('approved', 'posted') AND created_at >= ?)
              )
            ORDER BY
              CASE status WHEN 'posted' THEN 0 WHEN 'approved' THEN 1
                          WHEN 'notified' THEN 2 ELSE 3 END,
              created_at DESC
            LIMIT 1
        """, (dedup_key, cutoff)).fetchone()
        return dict(row) if row else None


def _norm_for_similarity(title: str) -> str:
    return re.sub(r"\s+", " ", (title or "").strip().lower())


def find_similar_open(title: str, within_hours: int = 12,
                       threshold: float = 0.72) -> dict | None:
    """dedup_key 완전 일치를 놓친 비슷한 제목의 미승인 항목을 퍼지 매칭으로 찾는다.

    - pending/notified 상태만 대상(이미 승인/게시된 건 완전 일치만 신뢰).
    - within_hours 이내 생성된 항목만 비교(오탐 축소).
    - SequenceMatcher 유사도가 threshold 이상인 것 중 가장 유사한 1건 반환.
    """
    norm_title = _norm_for_similarity(title)
    if not norm_title:
        return None
    cutoff = (datetime.now() - timedelta(hours=within_hours)).isoformat()
    with get_conn() as conn:
        rows = conn.execute("""
            SELECT * FROM post_queue
            WHERE status IN ('pending', 'notified') AND created_at >= ?
        """, (cutoff,)).fetchall()
    best, best_ratio = None, threshold
    for row in rows:
        ratio = SequenceMatcher(None, norm_title, _norm_for_similarity(row["title"])).ratio()
        if ratio >= best_ratio:
            best, best_ratio = row, ratio
    return dict(best) if best else None


def supersede(queue_id: int):
    """퍼지 매칭으로 더 최신 뉴스에 병합된 이전 항목을 자동 거절 처리.

    Discord 갱신 루프(needs_update)가 이 상태 변화를 감지해 메시지를 편집하도록
    needs_update=1 도 함께 세팅한다.
    """
    with get_conn() as conn:
        conn.execute("""
            UPDATE post_queue
            SET status = 'rejected', reject_reason = 'superseded', needs_update = 1
            WHERE id = ?
        """, (queue_id,))


def get_sources(item: dict) -> list[dict]:
    """항목의 모든 출처 목록 [{source, url}] 반환 (원본 + 병합된 extra_sources)."""
    sources = []
    if item.get("source_url"):
        sources.append({"source": item.get("source") or "", "url": item["source_url"]})
    raw = item.get("extra_sources")
    if raw:
        try:
            for s in json.loads(raw):
                if s.get("url"):
                    sources.append({"source": s.get("source", ""), "url": s["url"]})
        except (json.JSONDecodeError, TypeError):
            pass
    return sources


def append_source(queue_id: int, source: str, url: str) -> bool:
    """중복 사건의 추가 출처를 기존 큐 항목에 덧붙인다. needs_update=1 설정.

    이미 기록된 URL 이면 아무것도 안 하고 False 반환.
    """
    if not url:
        return False
    with get_conn() as conn:
        row = conn.execute(
            "SELECT source_url, extra_sources, status FROM post_queue WHERE id = ?",
            (queue_id,)).fetchone()
        if row is None:
            return False
        known = {row["source_url"]} if row["source_url"] else set()
        extras = []
        if row["extra_sources"]:
            try:
                extras = json.loads(row["extra_sources"])
                known.update(s.get("url") for s in extras)
            except (json.JSONDecodeError, TypeError):
                extras = []
        if url in known:
            return False
        extras.append({"source": source, "url": url})
        conn.execute(
            "UPDATE post_queue SET extra_sources = ?, needs_update = 1 WHERE id = ?",
            (json.dumps(extras, ensure_ascii=False), queue_id))
        return True


def set_message_id(queue_id: int, message_id: str | int):
    """승인 메시지 전송 후 discord 메시지 id 기록 (병합 시 메시지 수정용)."""
    with get_conn() as conn:
        conn.execute("UPDATE post_queue SET discord_message_id = ? WHERE id = ?",
                     (str(message_id), queue_id))


def get_pending_updates(limit: int = 10) -> list:
    """출처가 덧붙어 메시지 갱신이 필요한(needs_update=1) 항목들 반환.

    이미 전송된(discord_message_id 있는) 것만 — 봇이 메시지를 편집한다.
    """
    with get_conn() as conn:
        rows = conn.execute("""
            SELECT * FROM post_queue
            WHERE needs_update = 1 AND discord_message_id IS NOT NULL
            ORDER BY created_at ASC
            LIMIT ?
        """, (limit,)).fetchall()
        return [dict(r) for r in rows]


def clear_update(queue_id: int):
    with get_conn() as conn:
        conn.execute("UPDATE post_queue SET needs_update = 0 WHERE id = ?", (queue_id,))


def get_pending(limit: int = 5) -> list:
    with get_conn() as conn:
        rows = conn.execute("""
            SELECT * FROM post_queue
            WHERE status = 'pending'
            ORDER BY importance DESC, created_at ASC
            LIMIT ?
        """, (limit,)).fetchall()
        return [dict(r) for r in rows]


def get_unnotified_pending(limit: int = 5) -> list:
    """Discord 봇이 폴링해서 아직 알림 안 보낸 pending 항목 조회."""
    with get_conn() as conn:
        rows = conn.execute("""
            SELECT * FROM post_queue
            WHERE status = 'pending' AND notified = 0
            ORDER BY importance DESC, created_at ASC
            LIMIT ?
        """, (limit,)).fetchall()
        return [dict(r) for r in rows]


def mark_notified(queue_id: int):
    with get_conn() as conn:
        conn.execute(
            "UPDATE post_queue SET status = 'notified', notified = 1 WHERE id = ?",
            (queue_id,)
        )


def get_by_id(queue_id: int) -> dict | None:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM post_queue WHERE id = ?", (queue_id,)).fetchone()
        return dict(row) if row else None


def update_status(queue_id: int, status: str):
    with get_conn() as conn:
        conn.execute("UPDATE post_queue SET status = ? WHERE id = ?", (status, queue_id))


def set_status(queue_id: int, status: str, approved_by: str | None = None):
    """Discord 버튼 콜백용: 상태 갱신 + 승인자 기록."""
    with get_conn() as conn:
        conn.execute(
            "UPDATE post_queue SET status = ?, approved_by = ? WHERE id = ?",
            (status, approved_by, queue_id)
        )


def get_approved(limit: int = 3) -> list:
    with get_conn() as conn:
        rows = conn.execute("""
            SELECT * FROM post_queue
            WHERE status = 'approved'
            ORDER BY importance DESC, created_at ASC
            LIMIT ?
        """, (limit,)).fetchall()
        return [dict(r) for r in rows]


def mark_posted(queue_id: int, instagram_post_id: str, post_type: str, backend: str = "graph"):
    with get_conn() as conn:
        conn.execute("UPDATE post_queue SET status = 'posted' WHERE id = ?", (queue_id,))
        conn.execute("""
            INSERT INTO posted (queue_id, instagram_post_id, backend, posted_at, post_type)
            VALUES (?, ?, ?, ?, ?)
        """, (queue_id, instagram_post_id, backend, datetime.now().isoformat(), post_type))


def get_today_posted_count(post_type: str = "feed") -> int:
    today = datetime.now().strftime("%Y-%m-%d")
    with get_conn() as conn:
        row = conn.execute("""
            SELECT COUNT(*) FROM posted WHERE posted_at LIKE ? AND post_type = ?
        """, (f"{today}%", post_type)).fetchone()
        return row[0]


if __name__ == "__main__":
    init_db()
    print(f"DB initialized at {DB_PATH}")
    with get_conn() as conn:
        mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
        tables = [r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
    print(f"journal_mode = {mode}")
    print(f"tables = {tables}")
