"""Pillow 로 최종 Instagram 게시용 정방형 카드 이미지 제작.

입력 배경(생성 이미지 또는 스크랩 원본)을 1080x1080 으로 cover-fit 하고,
하단 그라디언트 오버레이 + '매연 🏎️' 로고 + 제목(최대 2줄)을 얹는다.
배경이 없으면(None) 검정+레드 액센트 단색 카드로 폴백.

폰트: 프로젝트 fonts/Pretendard-*.otf (OFL 1.1, 한국어 지원).
      헤드라인=Black, 로고=Bold. 나눔고딕 파일도 fonts/ 에 남아있음(폴백/대체용).

단독 실행: python3 processors/card_maker.py  (폴백 카드 + 샘플 배경 테스트)
"""
import sys
from datetime import datetime
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent.parent
MEDIA_DIR = ROOT / "media"
# Pretendard (OFL 1.1) — claude.ai 한국어 느낌의 현대적 산세리프.
FONT_BLACK = ROOT / "fonts" / "Pretendard-Black.otf"      # 헤드라인 (강렬)
FONT_BOLD = ROOT / "fonts" / "Pretendard-Bold.otf"        # 로고 등
FONT_REGULAR = ROOT / "fonts" / "Pretendard-Regular.otf"

SIZE = 1080
ACCENT = (225, 6, 0)      # F1 레드
WHITE = (255, 255, 255)


def _font(path: Path, size: int) -> ImageFont.FreeTypeFont:
    try:
        return ImageFont.truetype(str(path), size)
    except OSError:
        return ImageFont.load_default()


def _cover_fit(img: Image.Image, size: int) -> Image.Image:
    """비율 유지하며 size x size 를 꽉 채우도록 확대/크롭 (object-fit: cover)."""
    w, h = img.size
    scale = max(size / w, size / h)
    new = img.resize((max(1, round(w * scale)), max(1, round(h * scale))), Image.LANCZOS)
    left = (new.width - size) // 2
    top = (new.height - size) // 2
    return new.crop((left, top, left + size, top + size))


def _bottom_gradient(size: int, height_frac: float = 0.55) -> Image.Image:
    """하단에서 위로 갈수록 투명해지는 검정 그라디언트 (텍스트 가독성)."""
    grad = Image.new("L", (1, size), 0)
    start = int(size * (1 - height_frac))
    for y in range(start, size):
        t = (y - start) / max(1, (size - start))
        grad.putpixel((0, y), int(220 * t))
    alpha = grad.resize((size, size))
    overlay = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    overlay.putalpha(alpha)
    black = Image.new("RGBA", (size, size), (0, 0, 0, 255))
    black.putalpha(alpha)
    return black


def _wrap(draw, text: str, font, max_width: int, max_lines: int = 2) -> list[str]:
    """단어/문자 단위 줄바꿈. 한국어는 공백이 적을 수 있어 문자 단위 폴백."""
    words = text.split()
    lines: list[str] = []
    cur = ""
    tokens = words if len(words) > 1 else list(text)
    joiner = " " if len(words) > 1 else ""
    for tok in tokens:
        trial = f"{cur}{joiner}{tok}".strip() if cur else tok
        if draw.textlength(trial, font=font) <= max_width:
            cur = trial
        else:
            if cur:
                lines.append(cur)
            cur = tok
            if len(lines) == max_lines:
                break
    if cur and len(lines) < max_lines:
        lines.append(cur)
    if len(lines) == max_lines and draw.textlength(lines[-1], font=font) > max_width:
        # 마지막 줄 말줄임
        while lines[-1] and draw.textlength(lines[-1] + "…", font=font) > max_width:
            lines[-1] = lines[-1][:-1]
        lines[-1] += "…"
    return lines[:max_lines]


def _fallback_bg(size: int) -> Image.Image:
    """검정 배경 + 좌측 레드 액센트 바."""
    bg = Image.new("RGB", (size, size), (10, 10, 12))
    draw = ImageDraw.Draw(bg)
    draw.rectangle([0, 0, int(size * 0.02), size], fill=ACCENT)
    return bg


def make_card(generated_image_path: str | None, title: str,
              caption: str | None = None) -> str:
    """카드 이미지를 만들어 media/card_{timestamp}.jpg 로 저장, 경로 반환."""
    MEDIA_DIR.mkdir(exist_ok=True)

    if generated_image_path and Path(generated_image_path).exists():
        base = Image.open(generated_image_path).convert("RGB")
        base = _cover_fit(base, SIZE)
    else:
        base = _fallback_bg(SIZE)

    canvas = base.convert("RGBA")
    canvas = Image.alpha_composite(canvas, _bottom_gradient(SIZE))
    draw = ImageDraw.Draw(canvas)

    margin = 60

    # 우상단 로고
    logo_font = _font(FONT_BOLD, 46)
    logo = "매연"
    lw = draw.textlength(logo, font=logo_font)
    draw.text((SIZE - margin - lw, margin), logo, font=logo_font, fill=WHITE)
    # 로고 밑줄 액센트
    draw.rectangle([SIZE - margin - lw, margin + 60, SIZE - margin, margin + 66], fill=ACCENT)

    # 하단 제목 (최대 2줄)
    title_font = _font(FONT_BLACK, 62)
    lines = _wrap(draw, title.strip(), title_font, SIZE - 2 * margin, max_lines=2)
    line_h = title_font.size + 14
    total_h = line_h * len(lines)
    y = SIZE - margin - total_h
    # 상단에 짧은 레드 바
    draw.rectangle([margin, y - 34, margin + 90, y - 22], fill=ACCENT)
    for line in lines:
        draw.text((margin, y), line, font=title_font, fill=WHITE)
        y += line_h

    out = MEDIA_DIR / f"card_{datetime.now().strftime('%Y%m%d_%H%M%S_%f')}.jpg"
    canvas.convert("RGB").save(out, "JPEG", quality=90)
    return str(out)


if __name__ == "__main__":
    print(f"폰트 존재: bold={FONT_BOLD.exists()} regular={FONT_REGULAR.exists()}")

    # 1) 폴백 카드 (배경 없음)
    p1 = make_card(None, "버스타펜, 모나코 그랑프리 극적인 우승! 챔피언십 리드 확대")
    print(f"폴백 카드: {p1}")

    # 2) 샘플 배경 카드 (그라디언트 배경 임시 생성)
    sample = MEDIA_DIR / "_sample_bg.jpg"
    MEDIA_DIR.mkdir(exist_ok=True)
    g = Image.new("RGB", (1600, 900))
    for x in range(1600):
        for y in range(0, 900, 30):
            pass
    g = Image.linear_gradient("L").resize((1600, 900)).convert("RGB")
    g.save(sample)
    p2 = make_card(str(sample), "Leclerc takes pole position at Monza in front of home crowd")
    print(f"배경 카드: {p2}")
