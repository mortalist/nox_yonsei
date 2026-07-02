"""RSS 수집 → 분석 → 이미지 → 카드 → DB enqueue. (cron */30분)

실행: python3 run_rss.py
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

import db  # noqa: E402
from scrapers import rss  # noqa: E402
from pipeline import process_items  # noqa: E402


def main():
    db.init_db()
    items = rss.fetch_new_items(mark=False)  # enqueue 성공 시 pipeline 이 mark_seen
    print(f"[rss] 신규 {len(items)}개 수집")
    queued = process_items(items)
    print(f"queued {queued}")  # n8n/cron 로그에서 확인용 키워드


if __name__ == "__main__":
    main()
