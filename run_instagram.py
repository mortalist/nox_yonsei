"""instagrapi 수집 → 분석 → 이미지 → 카드 → DB enqueue. (cron 1시간, 차단 완화)

실행: python3 run_instagram.py
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

import db  # noqa: E402
from scrapers import instagram  # noqa: E402
from pipeline import process_items  # noqa: E402


def main():
    db.init_db()
    try:
        items = instagram.fetch_new_items(mark=False)
    except Exception as e:  # noqa: BLE001
        print(f"[ig] 수집 실패: {e}", file=sys.stderr)
        return
    print(f"[ig] 신규 {len(items)}개 수집")
    queued = process_items(items)
    print(f"queued {queued}")


if __name__ == "__main__":
    main()
