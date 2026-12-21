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

from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont

ROOT = Path(__file__).resolve().parent.parent
MEDIA_DIR = ROOT / "media"
# Pretendard (OFL 1.1) — claude.ai 한국어 느낌의 현대적 산세리프.
FONT_BLACK = ROOT / "fonts" / "Pretendard-Black.otf"      # 헤드라인 (강렬)
FONT_BOLD = ROOT / "fonts" / "Pretendard-Bold.otf"        # 로고 등
FONT_REGULAR = ROOT / "fonts" / "Pretendard-Regular.otf"
FONT_SEMIBOLD = ROOT / "fonts" / "Pretendard-SemiBold.otf"   # 본문 슬라이드 리드 문단

SIZE = 1080
ACCENT = (225, 6, 0)      # F1 레드
WHITE = (255, 255, 255)
GREY = (175, 175, 180)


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


def _style(style: str | None) -> str:
    """인자 또는 CARD_STYLE env (A/B/C/legacy). 기본값 C (2026-12-21 선택). legacy = 기존 1:1 디자인."""
    import os
    s = (style or (os.getenv("CARD_STYLE") or "").split("#", 1)[0]).strip().upper() or "C"
    return s if s in ("A", "B", "C") else "legacy"


def make_card(generated_image_path: str | None, title: str,
              caption: str | None = None, *, style: str | None = None,
              team_color: str | None = None, category: str | None = None,
              total: int = 1, lead: str | None = None) -> str:
    """표지 카드를 만들어 media/ 에 저장, 경로 반환.

    style A/B/C 는 4:5 신규 시안(processors/card_styles.py), 그 외는 기존 1:1 디자인.
    """
    st = _style(style)
    if st != "legacy":
        from processors import card_styles
        return card_styles.COVERS[st](generated_image_path, title, team_color,
                                      category=category, total=total, lead=lead)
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


# ---------- 캐러셀 본문 슬라이드 ----------

def _wrap_all(draw, text: str, font, max_width: int) -> list[str]:
    """문단 하나를 제한 없이 줄바꿈 (단어 단위, 한 단어가 너무 길면 문자 단위)."""
    lines: list[str] = []
    cur = ""
    for word in text.split():
        trial = f"{cur} {word}" if cur else word
        if draw.textlength(trial, font=font) <= max_width:
            cur = trial
            continue
        if cur:
            lines.append(cur)
        cur = ""
        for ch in word:  # 단어가 한 줄보다 길면 문자 단위로 쪼갬
            if draw.textlength(cur + ch, font=font) <= max_width:
                cur += ch
            else:
                lines.append(cur)
                cur = ch
    if cur:
        lines.append(cur)
    return lines


def _layout_body(draw, text: str, max_width: int, max_height: int):
    """본문 레이아웃: 폰트를 44→40→36 으로 줄여가며 맞춤. 그래도 넘치면 말줄임.

    반환: [(line, font, y_offset)], 첫 문단(리드)은 SemiBold.
    """
    paras = [p.strip() for p in text.replace("\r", "").split("\n\n") if p.strip()]
    if not paras:
        paras = [text.strip()]
    for size in (44, 40, 36):
        lead_f, body_f = _font(FONT_SEMIBOLD, size), _font(FONT_REGULAR, size)
        line_h = int(size * 1.55)
        para_gap = int(size * 0.8)
        placed, y = [], 0
        for i, para in enumerate(paras):
            f = lead_f if i == 0 and len(paras) > 1 else body_f
            for ln in _wrap_all(draw, " ".join(para.split()), f, max_width):
                placed.append((ln, f, y))
                y += line_h
            y += para_gap
        total = y - para_gap
        if total <= max_height or size == 36:
            break
    if total > max_height:  # 최소 폰트로도 넘침 → 들어가는 줄까지만 + 말줄임
        keep = [pl for pl in placed if pl[2] + line_h <= max_height]
        if keep:
            ln, f, yy = keep[-1]
            while ln and draw.textlength(ln + "…", font=f) > max_width:
                ln = ln[:-1]
            keep[-1] = (ln + "…", f, yy)
        placed = keep
    return placed


def make_body_slide(bg_path: str | None, text: str, title: str = "",
                    index: int = 2, total: int = 2, *, style: str | None = None,
                    team_color: str | None = None, category: str | None = None,
                    source: str | None = None, is_last: bool | None = None) -> str:
    """캐러셀 본문 슬라이드: 표지 이미지를 배경으로 기사 본문을 얹는다.

    style A/B/C 는 4:5 신규 시안, 그 외는 기존 1:1(블러 배경). is_last 기본값은 index == total.
    bg_path 가 없으면 단색 폴백 배경. media/ 에 저장, 경로 반환.
    """
    st = _style(style)
    if st != "legacy":
        from processors import card_styles
        return card_styles.BODIES[st](bg_path, text, title, index, total, team_color,
                                      category=category, source=source,
                                      is_last=(index == total) if is_last is None else is_last)
    MEDIA_DIR.mkdir(exist_ok=True)
    if bg_path and Path(bg_path).exists():
        base = _cover_fit(Image.open(bg_path).convert("RGB"), SIZE)
        base = base.filter(ImageFilter.GaussianBlur(28))
        base = ImageEnhance.Brightness(base).enhance(0.32)
        ImageDraw.Draw(base).rectangle([0, 0, int(SIZE * 0.02), SIZE], fill=ACCENT)
    else:
        base = _fallback_bg(SIZE)
    draw = ImageDraw.Draw(base)
    margin = 80

    # 상단: 우상단 로고 + 밑줄 (표지와 동일 위치), 좌상단 페이지 표시
    logo_font = _font(FONT_BOLD, 46)
    logo = "매연"
    lw = draw.textlength(logo, font=logo_font)
    draw.text((SIZE - 60 - lw, 60), logo, font=logo_font, fill=WHITE)
    draw.rectangle([SIZE - 60 - lw, 126, SIZE - 60, 132], fill=ACCENT)
    page_font = _font(FONT_BOLD, 30)
    draw.text((margin, 72), f"{index} / {total}", font=page_font, fill=GREY)

    # 작은 헤드라인 (1줄) + 레드 바
    y = 170
    if title.strip():
        tfont = _font(FONT_BOLD, 34)
        tline = _wrap(draw, " ".join(title.split()), tfont, SIZE - 2 * margin, max_lines=1)[0]
        draw.text((margin, y), tline, font=tfont, fill=GREY)
        y += 34 + 26
    draw.rectangle([margin, y, margin + 90, y + 10], fill=ACCENT)
    y += 10 + 48

    # 본문
    bottom = SIZE - 110
    for ln, f, yy in _layout_body(draw, text, SIZE - 2 * margin, bottom - y):
        draw.text((margin, y + yy), ln, font=f, fill=WHITE)

    out = MEDIA_DIR / f"slide_{datetime.now().strftime('%Y%m%d_%H%M%S_%f')}_{index}.jpg"
    base.save(out, "JPEG", quality=90)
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

    # 3) 본문 슬라이드 (짧은 것 / 긴 것 — 폰트 축소·말줄임 확인)
    short = ("베르스타펜이 모나코 그랑프리에서 우승했습니다.\n\n"
             "막판 세이프티카 이후 노리스의 추격을 막아내며 챔피언십 선두를 지켰고, "
             "르클레르는 홈 관중 앞에서 3위에 올랐습니다.")
    long_ = ("레드불 레이싱이 2026 시즌을 앞두고 신형 파워유닛의 첫 시동 영상을 공개했습니다.\n\n"
             "포드와 공동 개발한 이 파워유닛은 전기 출력 비중이 약 50%로 커진 새 규정에 맞춰 설계됐으며, "
             "팀은 밀턴킨스 공장에서 다이노 테스트를 수천 시간 진행했다고 밝혔습니다.\n\n"
             "크리스찬 호너의 후임으로 팀을 이끄는 로랑 메키스 대표는 첫 시즌 신뢰성이 가장 큰 과제라며, "
             "바르셀로나 비공개 테스트에서 주행 거리를 최대한 쌓는 것이 목표라고 전했습니다. "
             "팀은 이후 바레인 공식 테스트에서 성능 점검을 이어갈 예정입니다.")
    print(f"본문 슬라이드(짧음): {make_body_slide(str(sample), short, '베르스타펜, 모나코 우승', 2, 3)}")
    print(f"본문 슬라이드(김):   {make_body_slide(str(sample), long_, '레드불 신형 PU 첫 시동', 3, 3)}")
    print(f"본문 슬라이드(폴백): {make_body_slide(None, short, '', 2, 2)}")
