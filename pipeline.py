"""수집된 아이템 공통 처리 파이프라인.

각 아이템: Gemini 분석 → 중요도 필터 → 이미지 생성 → 카드 제작 → DB enqueue(pending).
run_rss.py 와 run_instagram.py 가 공유한다.
"""
import json
import os
import sys
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
load_dotenv(ROOT / ".env")

import db  # noqa: E402
import newslog  # noqa: E402
import roster  # noqa: E402
from processors import gemini_vision  # noqa: E402


def _clean(v: str | None) -> str:
    return v.split("#", 1)[0].strip() if v else ""


def _env_int(name: str, default: int) -> int:
    raw = _clean(os.getenv(name))
    try:
        return int(raw) if raw else default
    except ValueError:
        return default


MIN_IMPORTANCE = _env_int("MIN_IMPORTANCE", 4)
# 분석 AI 가 소재 라이브러리에서 참조 이미지를 고르게 할지 (0 이면 끔)
LIBRARY_AUTOPICK = _env_int("LIBRARY_AUTOPICK", 1)
# 분석 프롬프트에 넘기는 라이브러리 태그 최대 개수 (저장 개수와 별개)
LIBRARY_PROMPT_MAX = _env_int("LIBRARY_PROMPT_MAX", 50)
LIBRARY_REF_TAGS_MAX = 3
# 실행당 최대 신규 enqueue 건수 — 비용 급증·디스코드 알림 폭주 방지
# (중복 병합/스킵은 카운트하지 않음 → 새 승인 요청 개수만 상한)
MAX_ITEMS_PER_RUN = _env_int("MAX_ITEMS_PER_RUN", 5)
# 이미 포스팅/승인된 사건을 재게시 차단하는 기간(일)
DEDUP_WINDOW_DAYS = _env_int("DEDUP_WINDOW_DAYS", 7)
# dedup_key 완전 일치를 놓친 비슷한 미승인 뉴스를 찾는 시간창(시간)
SIMILAR_WINDOW_HOURS = _env_int("SIMILAR_WINDOW_HOURS", 12)


def _norm_title_key(title: str) -> str:
    """dedup_key 가 비었을 때의 폴백: 제목을 소문자·영숫자 슬러그로 정규화."""
    import re
    slug = re.sub(r"[^a-z0-9]+", "-", (title or "").lower()).strip("-")
    return slug[:80]


def process_items(items: list[dict], limit: int | None = None) -> int:
    """아이템들을 처리해 pending 큐에 넣는다. enqueue 한 개수 반환.

    limit(기본 MAX_ITEMS_PER_RUN)만큼 enqueue 되면 나머지는 이번 실행에서 건너뜀
    (다음 실행 때 다시 수집됨 — mark_seen 안 함).
    """
    cap = limit if limit is not None else MAX_ITEMS_PER_RUN
    queued = 0
    for it in items:
        if queued >= cap:
            print(f"[pipe] 이번 실행 상한({cap}) 도달 — 나머지 {len(items)-items.index(it)}건 다음 실행으로")
            break
        title = it.get("title") or ""
        summary = it.get("summary") or ""
        img_ref = it.get("original_image_url")

        # 1) Gemini 분석 (이미지 URL 또는 로컬 경로)
        local_path = img_ref if (img_ref and Path(str(img_ref)).exists()) else None
        image_url = None if local_path else img_ref
        library_tags = db.list_assets_for_prompt(LIBRARY_PROMPT_MAX) if LIBRARY_AUTOPICK else []
        try:
            analysis = gemini_vision.analyze(title, summary,
                                             image_url=image_url,
                                             local_image_path=local_path,
                                             library_tags=library_tags)
        except Exception as e:  # noqa: BLE001
            print(f"[pipe] 분석 실패, 스킵: {title[:40]} ({e})", file=sys.stderr)
            continue

        card_title = (analysis.card_title or "").strip() or title
        dedup_key = (analysis.dedup_key or "").strip() or _norm_title_key(title)
        log_item = {
            "source": it["source"], "source_url": it.get("source_url"),
            "importance": analysis.importance, "dedup_key": dedup_key,
            "title": card_title,
        }

        # 2) 중요도 필터
        if analysis.importance < MIN_IMPORTANCE:
            print(f"[pipe] 중요도 {analysis.importance} < {MIN_IMPORTANCE}, 스킵: {title[:40]}")
            newslog.log_collected(log_item, "LOW-IMP")
            db.mark_seen(it["item_id"], it["source"])  # 다시 처리 안 하도록
            continue

        # 3) 내용 중복제거 — 같은 사건(dedup_key)이 이미 있으면 분기
        dup = db.find_active_duplicate(dedup_key, within_days=DEDUP_WINDOW_DAYS)
        superseded_sources = []
        if dup is None:
            # dedup_key 완전 일치는 없지만 제목이 비슷한 미승인 건이 있는지 확인
            # (같은 사건을 매체마다 Gemini가 다른 슬러그로 뽑은 경우 보완)
            similar = db.find_similar_open(card_title, within_hours=SIMILAR_WINDOW_HOURS)
            if similar is not None:
                superseded_sources = db.get_sources(similar)
                db.supersede(similar["id"])
                print(f"[pipe] 유사 뉴스 자동거절(#{similar['id']} → 신규로 교체): {title[:40]}")
                newslog.log_collected(log_item, f"SUPERSEDE→#{similar['id']}")
        if dup is not None:
            if dup["status"] in ("approved", "posted"):
                # 이미 승인/게시된 사건 → 디스코드까지 안 보냄
                print(f"[pipe] 재게시 차단(#{dup['id']} {dup['status']}): {title[:40]}")
                newslog.log_collected(log_item, "DUP-POSTED")
            else:
                # 아직 승인 안 됨(pending/notified) → 기존 항목에 출처만 덧붙임
                added = db.append_source(dup["id"], it["source"], it.get("source_url") or "")
                tag = f"MERGED→#{dup['id']}" if added else f"DUP-QUEUED→#{dup['id']}"
                print(f"[pipe] 출처 병합({tag}): {title[:40]}")
                newslog.log_collected(log_item, tag)
            db.mark_seen(it["item_id"], it["source"])
            continue

        # 3-b) 분석 AI 가 고른 참조 태그는 실제 라이브러리에 있는 것만 인정 (환각 방지)
        known = {t["tag"].lower(): t["tag"] for t in library_tags}
        ref_tags = []
        for t in analysis.reference_tags or []:
            canon = known.get((t or "").strip().lower())
            if canon and canon not in ref_tags:
                ref_tags.append(canon)
        ref_tags = ref_tags[:LIBRARY_REF_TAGS_MAX]
        # 소재를 이미 골랐으면 제안은 불필요
        hint = "" if ref_tags else (analysis.material_hint or "").strip()

        # 3-c) 본문 슬라이드·해시태그·인물 태그 정리 (인물은 로스터 key 만 인정 — 핸들 환각 방지)
        slides = [s.strip() for s in (analysis.slides or []) if s and s.strip()][:2]
        hashtags = []
        for h in analysis.hashtags or []:
            h = "#" + (h or "").strip().lstrip("#").replace(" ", "")
            if len(h) > 1 and h not in hashtags:
                hashtags.append(h)
        people = roster.valid_keys(analysis.people, text=f"{title}\n{summary}")

        # 4) 신규 enqueue — 이미지 생성은 승인 후로 미룸(비용 절감).
        #    imagen_prompt 를 저장해 두었다가 승인 시 생성한다.
        #    title 은 한국어 헤드라인(card_title) → 디스코드 알림도 한글.
        row_id = db.enqueue({
            "item_id": it["item_id"],
            "source": it["source"],
            "source_url": it.get("source_url"),
            "title": card_title,
            "summary": summary,
            "original_image_url": image_url or img_ref,  # 승인 미리보기용(원본 썸네일)
            "imagen_prompt": analysis.imagen_prompt or analysis.scene_description,
            "caption": analysis.caption,
            "importance": analysis.importance,
            "post_type": analysis.post_type or "feed",
            "dedup_key": dedup_key,
            "reference_tags": json.dumps(ref_tags, ensure_ascii=False) if ref_tags else None,
            "material_hint": hint or None,
            "material_status": "suggested" if hint else "none",
            "slides_json": json.dumps(slides, ensure_ascii=False) if slides else None,
            "hashtags_json": json.dumps(hashtags[:30], ensure_ascii=False) if hashtags else None,
            "people_json": json.dumps(people, ensure_ascii=False) if people else None,
        })
        for s in superseded_sources:
            db.append_source(row_id, s.get("source", ""), s.get("url", ""))
        db.mark_seen(it["item_id"], it["source"])
        queued += 1
        newslog.log_collected(log_item, "NEW")
        print(f"[pipe] queued #{row_id} (중요도 {analysis.importance}): {title[:50]}")

    return queued
