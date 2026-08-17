"""승인된 항목 1건을 실제 게시물로 만들어 올리는 공통 로직.

승인 시점에만 호출됨 (비용 절감 — 승인 안 된 건 이미지 생성 안 함):
  imagen 프롬프트로 이미지 생성 → Pillow 카드 → Instagram 게시 → mark_posted.

discord_bot.py(버튼 승인 즉시 게시)와 run_publish.py(배치 폴백)가 공유한다.
"""
import os
import sys
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
load_dotenv(ROOT / ".env")

import db  # noqa: E402
from processors import imagen, card_maker  # noqa: E402
from publishers import graph_api  # noqa: E402

# 해시태그 뒤에 항상 붙는 고정 고지 (AI 이미지 자동생성 안내)
AI_DISCLAIMER = "해당 이미지는 ai로 자동생성 되었습니다."


def _clean(v: str | None) -> str:
    return v.split("#", 1)[0].strip() if v else ""


def has_graph_creds() -> bool:
    return bool(_clean(os.getenv("INSTAGRAM_GRAPH_TOKEN"))
                and _clean(os.getenv("INSTAGRAM_BUSINESS_ACCOUNT_ID")))


def choose_backend() -> str:
    """POST_BACKEND=auto|graph|instagrapi. auto 는 Graph 자격 있으면 graph."""
    be = _clean(os.getenv("POST_BACKEND")) or "auto"
    if be in ("graph", "instagrapi"):
        return be
    return "graph" if has_graph_creds() else "instagrapi"


def produce_and_publish(item: dict) -> dict:
    """승인된 item 1건: 이미지 생성 → 카드 → 게시 → mark_posted.

    반환: {"ok": bool, "media_id": str|None, "permalink": str|None, "error": str|None}
    """
    qid = item["id"]

    # 1) 이미지 생성 (이미 이전 시도에서 생성된 이미지가 남아있으면 재사용 —
    #    run_publish.py 재시도 때마다 Imagen 을 다시 호출해 비용이 새는 것을 방지)
    gen_path = item.get("generated_image_path")
    if not gen_path or not Path(gen_path).exists():
        gen_path = imagen.generate_image(item.get("imagen_prompt") or item.get("title") or "")

    # 2) 카드 제작 (한국어 제목 오버레이)
    card_path = card_maker.make_card(gen_path, item.get("title") or "", item.get("caption"))
    db.record_media(qid, gen_path, card_path)

    # 3) 게시 (해시태그 뒤에 AI 고지 문구를 항상 덧붙임)
    caption = item.get("caption") or item.get("title") or ""
    if AI_DISCLAIMER not in caption:
        caption = f"{caption}\n\n{AI_DISCLAIMER}".strip()
    backend = choose_backend()
    media_id = None
    if backend == "graph":
        media_id = graph_api.post_feed(card_path, caption)
    else:
        try:
            from ig_client import get_instagram_client
            cl = get_instagram_client()
            media = cl.photo_upload(Path(card_path), caption)
            media_id = str(media.pk)
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "media_id": None, "permalink": None,
                    "error": f"instagrapi 게시 실패: {e}"}

    if not media_id:
        return {"ok": False, "media_id": None, "permalink": None,
                "error": "게시 실패 (업로드 단계 — 로그 확인)"}

    db.mark_posted(qid, media_id, item.get("post_type", "feed"), backend=backend)
    permalink = graph_api.get_permalink(media_id) if backend == "graph" else None
    return {"ok": True, "media_id": media_id, "permalink": permalink, "error": None}
