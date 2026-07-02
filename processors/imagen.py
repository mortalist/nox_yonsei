"""디지털아트 스타일 이미지 생성 (Google 'Nano Banana' = gemini-2.5-flash-image).

신 SDK(google-genai) 의 generate_content 로 이미지를 생성하고 inline_data 를 저장.
모델: gemini-2.5-flash-image (환경변수 GEMINI_IMAGE_MODEL 로 override).
실패 시 None 반환 → 이후 card_maker 가 폴백 카드를 만든다.

단독 실행: python3 processors/imagen.py  (샘플 프롬프트로 1장 생성)
"""
import os
import sys
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
load_dotenv(ROOT / ".env")

MEDIA_DIR = ROOT / "media"
IMAGE_MODEL = os.getenv("GEMINI_IMAGE_MODEL", "gemini-2.5-flash-image")

# 스타일 접미사 (env IMAGE_STYLE_SUFFIX 로 튜닝 가능).
# 내용과 연관된 사실적 모터스포츠 장면을 유도. 저작권 보호(로고·텍스트·실존얼굴 배제) 유지.
_DEFAULT_STYLE = (
    ", cinematic editorial motorsport photography, realistic, dynamic composition, "
    "dramatic natural lighting, sharp focus, high detail, depth of field, 4K, "
    "no text, no watermark, no readable sponsor logos, no identifiable real person's face"
)
STYLE_SUFFIX = os.getenv("IMAGE_STYLE_SUFFIX") or _DEFAULT_STYLE


def _client():
    from google import genai
    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY 가 .env 에 없습니다.")
    return genai.Client(api_key=api_key)


def generate_image(scene_or_prompt: str, add_style: bool = True) -> str | None:
    """장면 묘사/프롬프트로 이미지 1장 생성 → media/generated_*.jpg 경로 반환.

    실패 시 None (폴백 유도).
    """
    prompt = scene_or_prompt + (STYLE_SUFFIX if add_style else "")
    try:
        client = _client()
        resp = client.models.generate_content(model=IMAGE_MODEL, contents=prompt)
    except Exception as e:  # noqa: BLE001
        print(f"[imagen] 생성 실패: {e}", file=sys.stderr)
        return None

    try:
        parts = resp.candidates[0].content.parts
    except (AttributeError, IndexError, TypeError):
        print("[imagen] 응답에 후보/파트 없음", file=sys.stderr)
        return None

    for part in parts:
        inline = getattr(part, "inline_data", None)
        if inline is not None and getattr(inline, "data", None):
            MEDIA_DIR.mkdir(exist_ok=True)
            # 저장은 PNG 로 받되 확장자는 원본 mime 참고, card_maker 가 다시 변환
            ext = "png"
            mime = getattr(inline, "mime_type", "") or ""
            if "jpeg" in mime or "jpg" in mime:
                ext = "jpg"
            out = MEDIA_DIR / f"generated_{datetime.now().strftime('%Y%m%d_%H%M%S_%f')}.{ext}"
            out.write_bytes(inline.data)
            return str(out)

    print("[imagen] 응답에 이미지 데이터 없음", file=sys.stderr)
    return None


if __name__ == "__main__":
    print(f"모델: {IMAGE_MODEL}")
    sample = ("Formula 1 race car with red and blue livery on Monaco street "
              "circuit, victory celebration, confetti")
    print("생성 중...")
    path = generate_image(sample)
    if path:
        from PIL import Image
        img = Image.open(path)
        print(f"저장됨: {path}  ({img.size}, {img.mode})")
    else:
        print("생성 실패 (None) — 폴백 카드로 처리됨")
