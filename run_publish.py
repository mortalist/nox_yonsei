"""승인된(approved) 항목을 Instagram 에 게시하는 배치 폴백. (cron 08/12/18/21 KST)

보통은 Discord 승인 버튼 클릭 즉시 게시되므로(publisher_core), 이 스크립트는
그때 게시가 실패해 approved 로 남은 항목을 재시도하는 안전망이다.

- 하루 최대 DAILY_FEED_LIMIT 개 제한
- 이미지 생성→카드→게시→mark_posted 는 publisher_core.produce_and_publish 가 담당
    (백엔드 auto|graph|instagrapi 선택 포함)

실행: python3 run_publish.py
"""
import os
import sys
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
load_dotenv(ROOT / ".env")

import db  # noqa: E402
import publisher_core  # noqa: E402


def _clean(v: str | None) -> str:
    return v.split("#", 1)[0].strip() if v else ""


def _env_int(name: str, default: int) -> int:
    raw = _clean(os.getenv(name))
    try:
        return int(raw) if raw else default
    except ValueError:
        return default


DAILY_FEED_LIMIT = _env_int("DAILY_FEED_LIMIT", 5)


def main():
    db.init_db()
    already = db.get_today_posted_count("feed")
    remaining = max(0, DAILY_FEED_LIMIT - already)
    if remaining == 0:
        print(f"[publish] 오늘 게시 한도({DAILY_FEED_LIMIT}) 도달, 종료")
        return

    print(f"[publish] 백엔드={publisher_core.choose_backend()}, "
          f"오늘 {already}개 게시됨, 잔여 {remaining}개")

    approved = db.get_approved(limit=remaining)
    posted = 0
    for item in approved:
        result = publisher_core.produce_and_publish(item)
        if result.get("ok"):
            posted += 1
            print(f"[publish] 게시 성공 queue #{item['id']} id={result.get('media_id')} "
                  f"{result.get('permalink') or ''}")
        else:
            print(f"[publish] 게시 실패 queue #{item['id']} (approved 유지, 다음 실행 재시도): "
                  f"{result.get('error')}", file=sys.stderr)

    print(f"posted {posted}")


if __name__ == "__main__":
    main()
