"""instagrapi 로 F1 관련 공식 Instagram 계정의 최신 포스트 스크래핑.

- 세션 재사용(ig_client.get_instagram_client)
- 각 계정당 최신 N개 확인, 미디어를 media/ 에 다운로드
- 반환 형식은 rss.py 와 동일 (item_id = ig_{media.pk})

⚠️ Instagram ToS 상 비공식 API 사용은 차단 위험이 있으므로 1시간 1회로 제한 운영.

단독 실행: python3 scrapers/instagram.py
"""
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import db  # noqa: E402
from ig_client import get_instagram_client  # noqa: E402

MEDIA_DIR = ROOT / "media"

ACCOUNTS = [
    "f1", "fia", "mercedesamgf1", "redbullracing",
    "scuderiaferrari", "mclaren", "astonmartinf1",
    "lewishamilton", "maxverstappen1", "charles_leclerc",
]

POSTS_PER_ACCOUNT = 5


def _download(cl, media, dest_dir: Path) -> str | None:
    """미디어 대표 이미지를 다운로드해 로컬 경로 반환."""
    dest_dir.mkdir(exist_ok=True)
    try:
        if media.media_type == 1:  # photo
            path = cl.photo_download(media.pk, folder=dest_dir)
        elif media.media_type == 8:  # album → 첫 장
            resources = media.resources or []
            if resources and resources[0].media_type == 1:
                path = cl.photo_download(resources[0].pk, folder=dest_dir)
            else:
                return None
        elif media.media_type == 2:  # video → 썸네일
            return str(media.thumbnail_url) if media.thumbnail_url else None
        else:
            return None
        return str(path)
    except Exception as e:  # noqa: BLE001
        print(f"[ig] 미디어 다운로드 실패 {media.pk}: {e}", file=sys.stderr)
        return None


def fetch_new_items(mark: bool = True, accounts: list[str] | None = None) -> list[dict]:
    cl = get_instagram_client()
    accounts = accounts or ACCOUNTS
    new_items: list[dict] = []

    for username in accounts:
        try:
            user_id = cl.user_id_from_username(username)
            medias = cl.user_medias(user_id, amount=POSTS_PER_ACCOUNT)
        except Exception as e:  # noqa: BLE001
            print(f"[ig] {username} 조회 실패: {e}", file=sys.stderr)
            continue

        for media in medias:
            item_id = f"ig_{media.pk}"
            if db.is_seen(item_id):
                continue
            local_path = _download(cl, media, MEDIA_DIR)
            caption = (media.caption_text or "")[:500]
            item = {
                "item_id": item_id,
                "source": f"ig:{username}",
                "source_url": f"https://www.instagram.com/p/{media.code}/",
                "title": caption.split("\n")[0][:200] if caption else f"@{username} 새 포스트",
                "summary": caption,
                "original_image_url": local_path,  # 로컬 경로 또는 썸네일 URL
                "published": media.taken_at if isinstance(media.taken_at, datetime) else None,
            }
            new_items.append(item)
            if mark:
                db.mark_seen(item_id, item["source"])
        time.sleep(2)  # 계정 사이 딜레이 (차단 완화)

    return new_items


if __name__ == "__main__":
    db.init_db()
    items = fetch_new_items(mark=False, accounts=["f1"])  # 테스트는 1계정만
    print(f"신규 항목 {len(items)}개\n")
    for it in items[:5]:
        print(f"[{it['source']}] {it['title'][:60]}  img={bool(it['original_image_url'])}")
