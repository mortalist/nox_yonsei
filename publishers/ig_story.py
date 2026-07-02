"""instagrapi 로 스토리 포스팅 (Graph API 로는 임의 스토리 게시 불가).

단독 실행: python3 publishers/ig_story.py <이미지경로>
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from ig_client import get_instagram_client  # noqa: E402


def post_story(image_path: str) -> str | None:
    """이미지를 스토리로 업로드. 성공 시 media pk 반환, 실패 시 None."""
    if not Path(image_path).exists():
        print(f"[story] 파일 없음: {image_path}", file=sys.stderr)
        return None
    try:
        cl = get_instagram_client()
        media = cl.photo_upload_to_story(image_path)
        return str(media.pk)
    except Exception as e:  # noqa: BLE001
        print(f"[story] 업로드 실패: {e}", file=sys.stderr)
        return None


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("사용법: python3 publishers/ig_story.py <이미지경로>")
        sys.exit(1)
    pk = post_story(sys.argv[1])
    print(f"스토리 게시 {'성공 pk=' + pk if pk else '실패'}")
