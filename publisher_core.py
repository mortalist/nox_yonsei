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


LIBRARY_DIR = ROOT / "media" / "library"
REF_MAX = 3  # 한 번에 참조로 넘기는 최대 이미지 수


def _asset_local_path(asset: dict) -> str | None:
    """소재의 로컬 파일 경로. 없으면 공개 URL 에서 내려받아 복구."""
    lp = asset.get("local_path")
    if lp and Path(lp).exists():
        return lp
    url = asset.get("public_url")
    if not url:
        return None
    try:
        import requests
        r = requests.get(url, timeout=30)
        if not r.ok:
            return None
        LIBRARY_DIR.mkdir(parents=True, exist_ok=True)
        dest = LIBRARY_DIR / Path(asset["filename"]).name
        dest.write_bytes(r.content)
        return str(dest)
    except Exception as e:  # noqa: BLE001
        print(f"[core] 소재 #{asset.get('id')} 내려받기 실패: {e}", file=sys.stderr)
        return None


def collect_references(item: dict) -> list[dict]:
    """이 항목에 쓸 참조 소재들. 수동 연결(material_asset_ids)이 있으면 그것, 없으면 분석 AI 가 고른 태그."""
    import json
    ids = [int(x) for x in (item.get("material_asset_ids") or "").split(",") if x.strip().isdigit()]
    assets = db.get_assets_by_ids(ids)
    if not assets and item.get("reference_tags"):
        try:
            assets = db.get_assets_by_tags(json.loads(item["reference_tags"]))
        except (json.JSONDecodeError, TypeError):
            assets = []
    return assets[:REF_MAX]


def produce_and_publish(item: dict) -> dict:
    """승인된 item 1건: 이미지 생성 → 카드 → 게시 → mark_posted.

    반환: {"ok": bool, "media_id": str|None, "permalink": str|None, "error": str|None,
           "ref_requested": bool, "used_reference": bool}
    """
    qid = item["id"]
    ref_requested = False
    used_reference = False

    # 1) 이미지 생성 (이미 이전 시도에서 생성된 이미지가 남아있으면 재사용 —
    #    run_publish.py 재시도 때마다 Imagen 을 다시 호출해 비용이 새는 것을 방지)
    gen_path = item.get("generated_image_path")
    if not gen_path or not Path(gen_path).exists():
        assets = collect_references(item)
        ref_paths = [p for p in (_asset_local_path(a) for a in assets) if p]
        ref_requested = bool(ref_paths)
        gen_path, used_reference = imagen.generate_image_ex(
            item.get("imagen_prompt") or item.get("title") or "", reference_paths=ref_paths)
        print(f"[core] queue #{qid}: 참조 {len(ref_paths)}장 전달, 반영={used_reference}, "
              f"소재={[a['tag'] for a in assets]}", file=sys.stderr)
        if used_reference:
            db.touch_assets([a["id"] for a in assets])
        elif ref_requested:
            print(f"[core] queue #{qid}: 참조 이미지 반영 실패(거부/차단) → 참조 없이 생성", file=sys.stderr)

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
                    "error": f"instagrapi 게시 실패: {e}",
                    "ref_requested": ref_requested, "used_reference": used_reference}

    if not media_id:
        return {"ok": False, "media_id": None, "permalink": None,
                "error": "게시 실패 (업로드 단계 — 로그 확인)",
                "ref_requested": ref_requested, "used_reference": used_reference}

    db.mark_posted(qid, media_id, item.get("post_type", "feed"), backend=backend)
    permalink = graph_api.get_permalink(media_id) if backend == "graph" else None
    return {"ok": True, "media_id": media_id, "permalink": permalink, "error": None,
            "ref_requested": ref_requested, "used_reference": used_reference}
