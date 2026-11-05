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
_BASE_STYLE = (
    ", cinematic editorial motorsport photography, realistic, dynamic composition, "
    "dramatic natural lighting, sharp focus, high detail, depth of field, 4K, "
    "no text, no watermark, no readable sponsor logos"
)
_DEFAULT_STYLE = _BASE_STYLE + ", no identifiable real person's face"
STYLE_SUFFIX = os.getenv("IMAGE_STYLE_SUFFIX") or _DEFAULT_STYLE

# 참조 이미지가 있을 때: 사용자가 일부러 올린 소재이므로 '얼굴 금지' 문구는 뺀다.
REF_STYLE_SUFFIX = _BASE_STYLE
REF_INSTRUCTION = (
    "Use the attached reference image(s) as the visual source of truth for the appearance "
    "of the subject (car, equipment, circuit, or person). Keep the subject faithful to the "
    "reference, including a person's face if one is shown; this overrides any instruction "
    "to hide faces or use helmets. Compose a new scene as described: "
)

_MIME_BY_EXT = {".png": "image/png", ".webp": "image/webp",
                ".jpg": "image/jpeg", ".jpeg": "image/jpeg"}


def _client():
    from google import genai
    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY 가 .env 에 없습니다.")
    return genai.Client(api_key=api_key)


def generate_image(scene_or_prompt: str, add_style: bool = True,
                   reference_paths: list[str] | None = None) -> str | None:
    """장면 묘사/프롬프트로 이미지 1장 생성 → media/generated_*.jpg 경로 반환.

    실패 시 None (폴백 유도). 참조 이미지 사용 여부가 필요하면 generate_image_ex.
    """
    return generate_image_ex(scene_or_prompt, add_style, reference_paths)[0]


def generate_image_ex(scene_or_prompt: str, add_style: bool = True,
                      reference_paths: list[str] | None = None) -> tuple[str | None, bool]:
    """(경로|None, 참조 이미지가 실제로 반영됐는지) 반환.

    참조가 있으면 먼저 참조 포함으로 생성하고, 실패(거부·차단·이미지 없음)하면
    참조 없이 1회 재시도한다. 두 번째 결과의 used_reference 는 False.
    """
    refs = [p for p in (reference_paths or []) if p and Path(p).exists()]
    if refs:
        path = _generate(_build_contents(scene_or_prompt, add_style, refs))
        if path:
            return path, True
        print("[imagen] 참조 포함 생성 실패 → 참조 없이 재시도", file=sys.stderr)
    return _generate(_build_contents(scene_or_prompt, add_style, [])), False


def _build_contents(scene: str, add_style: bool, refs: list[str]):
    if not refs:
        return scene + (STYLE_SUFFIX if add_style else "")
    from google.genai import types
    parts = []
    for p in refs:
        mime = _MIME_BY_EXT.get(Path(p).suffix.lower(), "image/jpeg")
        parts.append(types.Part.from_bytes(data=Path(p).read_bytes(), mime_type=mime))
    parts.append(REF_INSTRUCTION + scene + (REF_STYLE_SUFFIX if add_style else ""))
    return parts


def _generate(contents) -> str | None:
    """contents(문자열 또는 [Part..., 문자열]) 로 이미지 1장 생성. 실패 시 None."""
    try:
        client = _client()
        resp = client.models.generate_content(model=IMAGE_MODEL, contents=contents)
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
    # 사용: python3 processors/imagen.py [참조이미지경로 ...]
    print(f"모델: {IMAGE_MODEL}")
    sample = ("Formula 1 race car with red and blue livery on Monaco street "
              "circuit, victory celebration, confetti")
    refs = sys.argv[1:]
    print(f"생성 중... (참조 {len(refs)}장)")
    path, used = generate_image_ex(sample, reference_paths=refs)
    print(f"참조 반영: {used}")
    if path:
        from PIL import Image
        img = Image.open(path)
        print(f"저장됨: {path}  ({img.size}, {img.mode})")
    else:
        print("생성 실패 (None) — 폴백 카드로 처리됨")
