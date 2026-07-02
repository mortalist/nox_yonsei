"""F1 뉴스 RSS 피드 스크래핑.

각 피드에서 최신 N개 항목을 파싱하고, 이미 처리한 항목(db.is_seen)은 스킵.
이미지 추출 우선순위: media:content → media:thumbnail → enclosures → summary 내 <img>.

단독 실행: python3 scrapers/rss.py
"""
import hashlib
import re
import sys
from datetime import datetime
from pathlib import Path

import feedparser

# 패키지가 아닌 스크립트로 직접 실행할 때도 db 를 임포트할 수 있게 경로 추가
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import db  # noqa: E402

# 모니터링할 F1 뉴스 RSS 피드 (이름: URL). 모두 feedparser 로 작동 검증됨.
# 저널리스트 리서치 에이전트가 검증한 큐레이션 세트 (2026-07-03).
FEEDS = {
    # --- 해외 F1 전문 매체 ---
    "autosport": "https://www.autosport.com/rss/f1/news/",
    "motorsport": "https://www.motorsport.com/rss/f1/news/",
    "racefans": "https://www.racefans.net/feed/",
    "crash": "https://www.crash.net/rss/f1",
    "planetf1": "https://www.planetf1.com/ps-rss",
    "f1i": "https://f1i.com/feed",
    "motorsportweek": "https://www.motorsportweek.com/feed",
    "gpfans": "https://www.gpfans.com/en/rss.xml",
    "skysports_f1": "https://www.skysports.com/rss/12433",
    "bbc_f1": "http://feeds.bbci.co.uk/sport/formula1/rss.xml",
    "espn_f1": "https://www.espn.com/espn/rss/f1/news",
    # --- 공식 ---
    "f1_official": "https://www.formula1.com/en/latest/all.xml",
    "fia": "https://www.fia.com/rss/news",
    # --- 애그리게이터 (구글뉴스) ---
    "gnews_f1": "https://news.google.com/rss/search?q=Formula%201&hl=en-US&gl=US&ceid=US:en",
    # --- 한국어 (타겟: 연세대 한국 학생) ---
    "autoracing_f1": "https://www.autoracing.co.kr/rss/S1N2.xml",        # F1 전용
    "autoracing_all": "https://www.autoracing.co.kr/rss/allArticle.xml",  # 모터스포츠 전반
    "gnews_ko_f1": "https://news.google.com/rss/search?q=%ED%8F%AC%EB%AE%AC%EB%9F%AC%EC%9B%90&hl=ko&gl=KR&ceid=KR:ko",
}

MAX_ITEMS_PER_FEED = 10
SUMMARY_MAX_LEN = 500     # summary(티저)만 있을 때의 상한
BODY_MAX_LEN = 2800       # content:encoded(본문)까지 쓸 때의 상한 (Gemini 분석 입력용)

_TAG_RE = re.compile(r"<[^>]+>")
_IMG_SRC_RE = re.compile(r'<img[^>]+src=["\']([^"\']+)["\']', re.IGNORECASE)
# WordPress 피드 말미 보일러플레이트 ("The post ... appeared first on ...")
_BOILERPLATE_RE = re.compile(r"The post .*? appeared first on .*?\.?\s*$",
                             re.IGNORECASE | re.DOTALL)


def _clean_text(text: str, max_len: int) -> str:
    if not text:
        return ""
    text = _TAG_RE.sub(" ", text)
    text = re.sub(r"\s+", " ", text).strip()
    text = _BOILERPLATE_RE.sub("", text).strip()
    return text[:max_len]


def _strip_html(text: str) -> str:
    return _clean_text(text, SUMMARY_MAX_LEN)


def _extract_text(entry) -> str:
    """분석용 본문 추출: content:encoded(전체 본문)가 있으면 우선, 없으면 summary(티저).

    많은 WordPress 계열 F1 피드는 content:encoded 에 기사 전문을 담아준다.
    이를 쓰면 캡션이 티저 재탕이 아니라 실제 사실을 담을 수 있다.
    """
    blobs = [c.get("value", "") for c in (entry.get("content") or []) if c.get("value")]
    best = max(blobs, key=len) if blobs else entry.get("summary", "")
    # 본문이 티저보다 실질적으로 길 때만 본문 상한 적용
    max_len = BODY_MAX_LEN if len(best or "") > SUMMARY_MAX_LEN else SUMMARY_MAX_LEN
    return _clean_text(best, max_len)


def _extract_image(entry) -> str | None:
    # 1) media:content
    for m in entry.get("media_content", []) or []:
        if m.get("url"):
            return m["url"]
    # 2) media:thumbnail
    for m in entry.get("media_thumbnail", []) or []:
        if m.get("url"):
            return m["url"]
    # 3) enclosures
    for enc in entry.get("enclosures", []) or []:
        href = enc.get("href") or enc.get("url")
        if href and str(enc.get("type", "")).startswith("image"):
            return href
        if href:
            return href
    # 4) summary/content 내 <img>
    html_blobs = [entry.get("summary", "")]
    for c in entry.get("content", []) or []:
        html_blobs.append(c.get("value", ""))
    for blob in html_blobs:
        m = _IMG_SRC_RE.search(blob or "")
        if m:
            return m.group(1)
    return None


def _parse_published(entry) -> datetime | None:
    for key in ("published_parsed", "updated_parsed"):
        t = entry.get(key)
        if t:
            try:
                return datetime(*t[:6])
            except (TypeError, ValueError):
                pass
    return None


def _make_item(entry, source: str) -> dict | None:
    link = entry.get("link")
    if not link:
        return None
    item_id = hashlib.md5(link.encode("utf-8")).hexdigest()
    return {
        "item_id": item_id,
        "source": source,
        "source_url": link,
        "title": (entry.get("title") or "").strip(),
        "summary": _extract_text(entry),
        "original_image_url": _extract_image(entry),
        "published": _parse_published(entry),
    }


def fetch_new_items(mark: bool = True) -> list[dict]:
    """모든 피드에서 아직 안 본 신규 항목만 반환.

    mark=True 면 반환한 항목을 db.mark_seen 으로 표시한다.
    (수집 후 파이프라인이 실패할 수 있으므로, 실제 파이프라인에서는
     enqueue 성공 후 mark_seen 하도록 mark=False 로 호출하는 것을 권장.)
    """
    new_items: list[dict] = []
    for source, url in FEEDS.items():
        try:
            parsed = feedparser.parse(url)
        except Exception as e:  # noqa: BLE001
            print(f"[rss] {source} 파싱 실패: {e}", file=sys.stderr)
            continue
        if parsed.bozo and not parsed.entries:
            print(f"[rss] {source} 응답 이상: {getattr(parsed, 'bozo_exception', '')}",
                  file=sys.stderr)
            continue
        for entry in parsed.entries[:MAX_ITEMS_PER_FEED]:
            item = _make_item(entry, source)
            if not item:
                continue
            if db.is_seen(item["item_id"]):
                continue
            new_items.append(item)
            if mark:
                db.mark_seen(item["item_id"], source)
    return new_items


if __name__ == "__main__":
    db.init_db()
    # 테스트 시에는 mark 하지 않고 조회만 (반복 실행 가능하도록)
    items = fetch_new_items(mark=False)
    print(f"신규 항목 {len(items)}개\n")
    for it in items[:10]:
        img = "🖼️" if it["original_image_url"] else "  "
        pub = it["published"].strftime("%m-%d %H:%M") if it["published"] else "     ?     "
        print(f"{img} [{it['source']:>10}] {pub}  {it['title'][:70]}")
    if items:
        print("\n--- 첫 항목 상세 ---")
        first = items[0]
        for k, v in first.items():
            print(f"  {k}: {str(v)[:120]}")
