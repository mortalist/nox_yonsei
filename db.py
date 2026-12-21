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

            -- 소재 라이브러리: 사람이 Discord(/소재)로 올린 참조 이미지
            CREATE TABLE IF NOT EXISTS asset_library (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                tag TEXT NOT NULL,
                description TEXT,
                filename TEXT UNIQUE NOT NULL,
                public_url TEXT,
                local_path TEXT,
                created_at TEXT NOT NULL,
                last_used_at TEXT,
                use_count INTEGER DEFAULT 0,
                pinned INTEGER DEFAULT 0
            );
            CREATE INDEX IF NOT EXISTS idx_asset_tag ON asset_library(tag);

            -- 라이브러리 삭제 후보 묶음 (cleanup.py 가 작성 → 봇이 Discord 로 승인 요청)
            -- status: open(미전송) → sent → approved(삭제 대기) → done / held(보류)
            CREATE TABLE IF NOT EXISTS library_cleanup (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                asset_ids TEXT NOT NULL,
                status TEXT DEFAULT 'open',
                discord_message_id TEXT,
                created_at TEXT NOT NULL
            );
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
            # 소재 요청/라이브러리
            "material_note": "TEXT",          # 사용자가 🖼️ 버튼으로 남긴 요청 메모
            "material_asset_ids": "TEXT",     # 수동 연결된 asset_library id (콤마 구분)
            "reference_tags": "TEXT",         # 분석 AI 가 고른 라이브러리 태그 (JSON 배열)
            "material_hint": "TEXT",          # 분석 AI 의 소재 제안 한 줄
            "material_status": "TEXT DEFAULT 'none'",  # none/suggested/requested/provided/skipped
            # 캐러셀 본문 슬라이드 + 해시태그·인물 태그 캡션 (2026-12-21~)
            "slides_json": "TEXT",            # 본문 슬라이드 텍스트 (JSON 배열)
            "hashtags_json": "TEXT",          # 해시태그 (JSON 배열)
            "people_json": "TEXT",            # 관련 드라이버/팀 roster key (JSON 배열)
            "slide_image_paths": "TEXT",      # 렌더된 본문 슬라이드 이미지 경로 (JSON 배열)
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
             reference_tags, material_hint, material_status,
             slides_json, hashtags_json, people_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', 0, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            item["item_id"], item["source"], item.get("source_url"),
            item.get("title"), item.get("summary"), item.get("original_image_url"),
            item.get("generated_image_path"), item.get("card_image_path"),
            item.get("imagen_prompt"), item.get("caption"), item.get("importance", 5),
            item.get("post_type", "feed"), token, item.get("dedup_key"),
            item.get("reference_tags"), item.get("material_hint"),
            item.get("material_status", "none"),
            item.get("slides_json"), item.get("hashtags_json"), item.get("people_json"),
            datetime.now().isoformat()
        ))
        return cur.lastrowid


def record_media(queue_id: int, generated_image_path: str | None, card_image_path: str | None,
                 slide_image_paths: list[str] | None = None):
    """승인 후 생성한 이미지/카드(+본문 슬라이드) 경로를 기록."""
    import json
    slides = json.dumps(slide_image_paths, ensure_ascii=False) if slide_image_paths else None
    with get_conn() as conn:
        conn.execute(
            "UPDATE post_queue SET generated_image_path = ?, card_image_path = ?, "
            "slide_image_paths = ? WHERE id = ?",
            (generated_image_path, card_image_path, slides, queue_id)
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


# ---------- 소재 요청 / 라이브러리 ----------

def set_material_status(queue_id: int, status: str, note: str | None = None):
    """소재 상태 갱신(+요청 메모). 봇이 메시지 갱신하도록 needs_update=1 은 호출 측에서 결정."""
    with get_conn() as conn:
        if note is not None:
            conn.execute("UPDATE post_queue SET material_status = ?, material_note = ? WHERE id = ?",
                         (status, note, queue_id))
        else:
            conn.execute("UPDATE post_queue SET material_status = ? WHERE id = ?",
                         (status, queue_id))


def add_asset(tag: str, filename: str, local_path: str, public_url: str | None,
              description: str = "") -> int:
    with get_conn() as conn:
        cur = conn.execute("""
            INSERT INTO asset_library (tag, description, filename, public_url, local_path, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
        """, (tag, description, filename, public_url, local_path, datetime.now().isoformat()))
        return cur.lastrowid


def list_assets() -> list[dict]:
    with get_conn() as conn:
        rows = conn.execute("SELECT * FROM asset_library ORDER BY id").fetchall()
        return [dict(r) for r in rows]


def get_assets_by_ids(ids: list[int]) -> list[dict]:
    if not ids:
        return []
    with get_conn() as conn:
        q = ",".join("?" * len(ids))
        rows = conn.execute(f"SELECT * FROM asset_library WHERE id IN ({q})", ids).fetchall()
        return [dict(r) for r in rows]


def get_assets_by_tags(tags: list[str]) -> list[dict]:
    """태그(대소문자 무시)가 일치하는 소재들. 고정(pinned)·최근 사용 순."""
    tags = [t.strip().lower() for t in tags if t and t.strip()]
    if not tags:
        return []
    with get_conn() as conn:
        q = ",".join("?" * len(tags))
        rows = conn.execute(f"""
            SELECT * FROM asset_library WHERE lower(tag) IN ({q})
            ORDER BY pinned DESC, COALESCE(last_used_at, created_at) DESC
        """, tags).fetchall()
        return [dict(r) for r in rows]


def list_assets_for_prompt(limit: int = 50) -> list[dict]:
    """분석 AI 프롬프트에 넣을 태그 목록 [{tag, description}] — 태그별 1건.

    고정(pinned)·사용횟수·최근 사용 순으로 상위 limit 개만 (저장 개수와 분리).
    """
    with get_conn() as conn:
        rows = conn.execute("""
            SELECT tag,
                   MAX(COALESCE(description, '')) AS description,
                   MAX(pinned) AS pinned,
                   SUM(use_count) AS uses,
                   MAX(COALESCE(last_used_at, created_at)) AS recent
            FROM asset_library
            GROUP BY lower(tag)
            ORDER BY pinned DESC, uses DESC, recent DESC
            LIMIT ?
        """, (limit,)).fetchall()
        return [{"tag": r["tag"], "description": r["description"]} for r in rows]


def attach_asset(queue_id: int, asset_id: int):
    """큐 항목에 소재를 수동 연결 → material_status='provided', 봇이 메시지를 갱신하도록 표시."""
    with get_conn() as conn:
        row = conn.execute("SELECT material_asset_ids FROM post_queue WHERE id = ?",
                           (queue_id,)).fetchone()
        ids = [x for x in (row["material_asset_ids"] or "").split(",") if x] if row else []
        if str(asset_id) not in ids:
            ids.append(str(asset_id))
        conn.execute("""
            UPDATE post_queue
            SET material_asset_ids = ?, material_status = 'provided', needs_update = 1
            WHERE id = ?
        """, (",".join(ids), queue_id))


def touch_assets(ids: list[int]):
    """참조로 실제 사용됨 → last_used_at / use_count 갱신."""
    if not ids:
        return
    now = datetime.now().isoformat()
    with get_conn() as conn:
        q = ",".join("?" * len(ids))
        conn.execute(f"""
            UPDATE asset_library SET last_used_at = ?, use_count = use_count + 1
            WHERE id IN ({q})
        """, [now, *ids])


def toggle_pin(asset_id: int) -> int | None:
    """고정 토글. 새 pinned 값(0/1) 반환, 없으면 None."""
    with get_conn() as conn:
        row = conn.execute("SELECT pinned FROM asset_library WHERE id = ?", (asset_id,)).fetchone()
        if row is None:
            return None
        new = 0 if row["pinned"] else 1
        conn.execute("UPDATE asset_library SET pinned = ? WHERE id = ?", (new, asset_id))
        return new


def delete_assets(ids: list[int]):
    """asset_library 행 삭제 (버킷/로컬 파일 삭제 성공 후에만 호출)."""
    if not ids:
        return
    with get_conn() as conn:
        q = ",".join("?" * len(ids))
        conn.execute(f"DELETE FROM asset_library WHERE id IN ({q})", ids)


def open_item_asset_refs() -> tuple[set[int], set[str]]:
    """아직 게시 전(pending/notified/approved)인 큐 항목이 참조 중인 (asset id 집합, 태그 집합)."""
    ids: set[int] = set()
    tags: set[str] = set()
    with get_conn() as conn:
        rows = conn.execute("""
            SELECT material_asset_ids, reference_tags FROM post_queue
            WHERE status IN ('pending', 'notified', 'approved')
        """).fetchall()
    for r in rows:
        for x in (r["material_asset_ids"] or "").split(","):
            if x.strip().isdigit():
                ids.add(int(x))
        if r["reference_tags"]:
            try:
                tags.update(t.lower() for t in json.loads(r["reference_tags"]))
            except (json.JSONDecodeError, TypeError):
                pass
    return ids, tags


# ---------- 라이브러리 정리 배치 ----------

def create_cleanup_batch(asset_ids: list[int]) -> int:
    with get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO library_cleanup (asset_ids, status, created_at) VALUES (?, 'open', ?)",
            (json.dumps(asset_ids), datetime.now().isoformat()))
        return cur.lastrowid


def has_open_cleanup_batch() -> bool:
    with get_conn() as conn:
        return conn.execute(
            "SELECT 1 FROM library_cleanup WHERE status IN ('open', 'sent')").fetchone() is not None


def get_cleanup_batches(status: str) -> list[dict]:
    with get_conn() as conn:
        rows = conn.execute("SELECT * FROM library_cleanup WHERE status = ? ORDER BY id",
                            (status,)).fetchall()
        return [dict(r) for r in rows]


def get_cleanup_batch(batch_id: int) -> dict | None:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM library_cleanup WHERE id = ?", (batch_id,)).fetchone()
        return dict(row) if row else None


def set_cleanup_status(batch_id: int, status: str, message_id: str | int | None = None):
    with get_conn() as conn:
        if message_id is not None:
            conn.execute("UPDATE library_cleanup SET status = ?, discord_message_id = ? WHERE id = ?",
                         (status, str(message_id), batch_id))
        else:
            conn.execute("UPDATE library_cleanup SET status = ? WHERE id = ?", (status, batch_id))


def hold_assets(ids: list[int]):
    """보류: last_used_at 을 지금으로 → 미사용 기간 시계를 리셋해 당분간 후보에서 제외."""
    if not ids:
        return
    with get_conn() as conn:
        q = ",".join("?" * len(ids))
        conn.execute(f"UPDATE asset_library SET last_used_at = ? WHERE id IN ({q})",
                     [datetime.now().isoformat(), *ids])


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
