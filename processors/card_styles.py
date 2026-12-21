"""카드 디자인 시안 A/B/C (4:5, 1080x1350) — 스펙: vault `Tech/카드뉴스 디자인 레퍼런스.md` §3.

A  Telemetry Dark  : 현재 블러 다크 계승 + 팀 컬러 + 카테고리 배지 + 본문 수직 중앙 정렬
B  Paddock Magazine: 본문 상단 1/3 선명 사진 + 하단 솔리드 다크 에디토리얼 카드
C  Pit Wall Briefing: 포스터형 표지 + 오프화이트 브리핑 본문(히어로 숫자 + 볼드 리드인 불릿)
   (2026-12-21 사용자 선택: 운영 기본값. 영문 라벨(KEY TAKEAWAY·카테고리·SWIPE 등)은 제거, 마지막 장도 불릿 형식)

card_maker.make_card / make_body_slide 가 style 인자로 여기 함수를 호출한다.
폰트는 Pretendard Black/Bold/SemiBold/Regular 만 있음 → 스펙의 ExtraBold=Black, Medium=SemiBold 로 대체.
"""
import re
from datetime import datetime
from pathlib import Path

from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont

ROOT = Path(__file__).resolve().parent.parent
MEDIA_DIR = ROOT / "media"
F_BLACK = ROOT / "fonts" / "Pretendard-Black.otf"
F_BOLD = ROOT / "fonts" / "Pretendard-Bold.otf"
F_SEMI = ROOT / "fonts" / "Pretendard-SemiBold.otf"
F_REG = ROOT / "fonts" / "Pretendard-Regular.otf"

W, H = 1080, 1350          # 4:5 — Graph API 가 허용하는 최대 세로 비율(0.8)
MX = 88                    # 좌우 안전 여백 (프로필 그리드 3:4 크롭 대비)
DEFAULT_ACCENT = "#E10600"
HANDLE = "@nox_yonsei"
STYLES = ("A", "B", "C")

# RSS 피드 키 → 카드에 표기할 매체명 (애그리게이터·미등록 키는 출처 생략)
SOURCE_NAMES = {
    "autosport": "Autosport", "motorsport": "Motorsport.com", "racefans": "RaceFans",
    "crash": "Crash.net", "planetf1": "PlanetF1", "f1i": "F1i", "motorsportweek": "Motorsport Week",
    "gpfans": "GPFans", "skysports_f1": "Sky Sports", "bbc_f1": "BBC Sport", "espn_f1": "ESPN",
    "f1_official": "Formula1.com", "fia": "FIA", "autoracing_f1": "오토레이싱", "autoracing_all": "오토레이싱",
}


def source_name(feed_key: str | None) -> str | None:
    return SOURCE_NAMES.get((feed_key or "").strip())


# ---------- 공통 유틸 ----------

def _font(path: Path, size: int):
    try:
        return ImageFont.truetype(str(path), size)
    except OSError:
        return ImageFont.load_default()


def _rgb(hex_: str | None) -> tuple[int, int, int]:
    h = (hex_ or DEFAULT_ACCENT).lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def _on_color(rgb) -> tuple[int, int, int]:
    """배지 위 글자색: 상대 휘도 > 0.45 면 다크, 아니면 흰색."""
    def lin(c):
        c /= 255
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
    lum = 0.2126 * lin(rgb[0]) + 0.7152 * lin(rgb[1]) + 0.0722 * lin(rgb[2])
    return (17, 17, 24) if lum > 0.45 else (255, 255, 255)


def _on_paper(rgb) -> tuple[int, int, int]:
    """밝은 배경(시안 C 본문)용: 밝은 팀 컬러(실버·민트 등)는 어둡게 보정해 대비 확보."""
    return tuple(int(c * 0.5) for c in rgb) if _on_color(rgb) != (255, 255, 255) else rgb


def _fit(path: str | None, w: int, h: int, fallback=(20, 20, 28)) -> Image.Image:
    """cover-fit. 이미지가 없으면 단색."""
    if not path or not Path(path).exists():
        return Image.new("RGB", (w, h), fallback)
    img = Image.open(path).convert("RGB")
    s = max(w / img.width, h / img.height)
    img = img.resize((max(1, round(img.width * s)), max(1, round(img.height * s))), Image.LANCZOS)
    left, top = (img.width - w) // 2, (img.height - h) // 2
    return img.crop((left, top, left + w, top + h))


def _gradient(canvas: Image.Image, y0: int, y1: int, color=(0, 0, 0),
              a0: float = 0.0, a1: float = 0.92, power: float = 1.6):
    """y0→y1 구간을 a0→a1 알파로 (이차 감쇠) 덮는다."""
    band = Image.new("RGBA", (canvas.width, max(1, y1 - y0)), color + (0,))
    alpha = Image.new("L", (1, band.height))
    for y in range(band.height):
        t = y / max(1, band.height - 1)
        alpha.putpixel((0, y), int(255 * (a0 + (a1 - a0) * (t ** power))))
    band.putalpha(alpha.resize(band.size))
    canvas.alpha_composite(band, (0, y0))


def _overlay(canvas: Image.Image, color, alpha: float, box=None):
    x0, y0, x1, y1 = box or (0, 0, canvas.width, canvas.height)
    canvas.alpha_composite(Image.new("RGBA", (x1 - x0, y1 - y0), color + (int(255 * alpha),)), (x0, y0))


def _wrap(draw, text: str, font, width: int) -> list[str]:
    """단어 단위 줄바꿈, 한 단어가 한 줄보다 길면 문자 단위."""
    lines, cur = [], ""
    for word in text.split():
        trial = f"{cur} {word}" if cur else word
        if draw.textlength(trial, font=font) <= width:
            cur = trial
            continue
        if cur:
            lines.append(cur)
        cur = ""
        for ch in word:
            if draw.textlength(cur + ch, font=font) <= width:
                cur += ch
            else:
                lines.append(cur)
                cur = ch
    if cur:
        lines.append(cur)
    return lines


def _wrap_balanced(draw, text: str, font, width: int, max_lines: int = 3) -> list[str]:
    """헤드라인용: 줄 수는 그대로 두고 폭을 줄여가며 마지막 줄이 너무 짧지 않게(외톨이 단어 방지)."""
    text = " ".join(text.split())
    base = _wrap(draw, text, font, width)
    if len(base) < 2 or len(base) > max_lines:
        return base
    best = base
    w = width
    while w > width * 0.55:
        w -= 20
        trial = _wrap(draw, text, font, w)
        if len(trial) != len(base):
            break
        best = trial
        if draw.textlength(trial[-1], font=font) >= 0.6 * max(draw.textlength(x, font=font) for x in trial):
            break
    return best


def _ellipsize(draw, text: str, font, width: int) -> str:
    text = " ".join(text.split())
    if draw.textlength(text, font=font) <= width:
        return text
    while text and draw.textlength(text + "…", font=font) > width:
        text = text[:-1]
    return text + "…"


def _paras(text: str) -> list[str]:
    ps = [" ".join(p.split()) for p in (text or "").replace("\r", "").split("\n\n")]
    return [p for p in ps if p] or [" ".join((text or "").split())]


def _block(draw, paras: list[str], width: int, max_h: int, specs: list[tuple]):
    """문단들을 specs[(lead_font, body_font, lead_lh, body_lh, gap, lead_color, body_color)] 순서로
    시도해 max_h 안에 맞는 첫 스펙으로 배치. 최소 스펙으로도 넘치면 말줄임.
    반환: (rows[(text, font, color, dy)], total_height)
    """
    for spec in specs:
        lf, bf, llh, blh, gap, lc, bc = spec
        rows, y = [], 0
        for i, p in enumerate(paras):
            f, lh, c = (lf, llh, lc) if i == 0 else (bf, blh, bc)
            for ln in _wrap(draw, p, f, width):
                rows.append((ln, f, c, y, lh))
                y += lh
            y += gap
        total = y - gap
        if total <= max_h:
            return [(t, f, c, dy) for t, f, c, dy, _ in rows], total
    keep = [r for r in rows if r[3] + r[4] <= max_h]
    if keep:
        t, f, c, dy, lh = keep[-1]
        while t and draw.textlength(t + "…", font=f) > width:
            t = t[:-1]
        keep[-1] = (t + "…", f, c, dy, lh)
    return [(t, f, c, dy) for t, f, c, dy, _ in keep], max_h


def _pill(draw, x, y, text, font, fill, fg, pad=(16, 8), radius=6, outline=None, right=False):
    tw = draw.textlength(text, font=font)
    bw, bh = tw + 2 * pad[0], font.size + 2 * pad[1]
    if right:
        x -= bw
    draw.rounded_rectangle([x, y, x + bw, y + bh], radius=radius, fill=fill,
                           outline=outline, width=2 if outline else 0)
    draw.text((x + pad[0], y + pad[1] - font.size * 0.08), text, font=font, fill=fg)
    return bw, bh


def _rtext(draw, x_right, y, text, font, fill):
    draw.text((x_right - draw.textlength(text, font=font), y), text, font=font, fill=fill)


def _save(canvas: Image.Image, tag: str) -> str:
    MEDIA_DIR.mkdir(exist_ok=True)
    out = MEDIA_DIR / f"{tag}_{datetime.now().strftime('%Y%m%d_%H%M%S_%f')}.jpg"
    canvas.convert("RGB").save(out, "JPEG", quality=92)
    return str(out)


def _dots(draw, cx, y, idx, total, accent, off=(255, 255, 255, 90)):
    """점 인디케이터: 현재 장은 24x8 pill, 나머지 8x8 원."""
    widths = [24 if i == idx else 8 for i in range(1, total + 1)]
    x = cx - (sum(widths) + 10 * (total - 1)) / 2
    for i, w in enumerate(widths, 1):
        draw.rounded_rectangle([x, y, x + w, y + 8], radius=4, fill=accent if i == idx else off)
        x += w + 10


HERO_RE = re.compile(r"(약\s*)?\d[\d,.]*\s*(만\s*\d[\d,.]*\s*천|만|천|억)?\s*"
                     r"(%|퍼센트|위|초|명|개|대|바퀴|점|평방피트|km|kg|마력|달러|유로|파운드)?")


def _hero(text: str) -> str | None:
    """본문에서 히어로로 쓸 첫 '숫자+단위' (연도 단독 4자리는 제외)."""
    for m in HERO_RE.finditer(text):
        s = m.group(0).strip()
        digits = re.sub(r"\D", "", s)
        if not digits or (len(digits) == 4 and s.isdigit()):
            continue
        if m.group(2) or m.group(3):
            return re.sub(r"\s+", " ", s)
    return None


# ---------- 시안 A — Telemetry Dark ----------

def cover_a(bg, title, accent, category=None, total=1, **_):
    acc = _rgb(accent)
    c = _fit(bg, W, H).convert("RGBA")
    _gradient(c, 0, int(H * 0.15), a0=0.45, a1=0.0, power=1.0)
    _gradient(c, int(H * 0.45), H, a0=0.0, a1=0.92)
    d = ImageDraw.Draw(c)
    if category:
        _pill(d, MX, 90, category.upper(), _font(F_BOLD, 24), acc, _on_color(acc))
    lf = _font(F_BLACK, 34)
    _rtext(d, W - MX, 88, "매연", lf, (255, 255, 255))
    lw = d.textlength("매연", font=lf)
    d.rectangle([W - MX - lw, 134, W - MX, 138], fill=acc)

    tf = _font(F_BLACK, 76)
    lines = _wrap_balanced(d, title, tf, W - 2 * MX)[:3]
    if len(lines) == 3 and len(_wrap(d, " ".join(title.split()), tf, W - 2 * MX)) > 3:
        lines[-1] = _ellipsize(d, lines[-1] + " …", tf, W - 2 * MX)
    lh = int(76 * 1.22)
    y = 1180 - lh * len(lines)
    d.rectangle([MX, y - 26, MX + 64, y - 20], fill=acc)
    for ln in lines:
        d.text((MX, y), ln, font=tf, fill=(255, 255, 255))
        y += lh
    d.text((MX, 1240), "매연 F1 NEWS", font=_font(F_SEMI, 22), fill=(154, 154, 166))
    if total > 1:
        _rtext(d, W - MX, 1238, "SWIPE →", _font(F_BOLD, 24), (255, 255, 255, 217))
    return _save(c, "card_A")


def body_a(bg, text, title, idx, total, accent, source=None, is_last=False, **_):
    acc = _rgb(accent)
    base = _fit(bg, W, H).filter(ImageFilter.GaussianBlur(26)).convert("RGBA")
    _overlay(base, (14, 14, 22), 0.76)
    d = ImageDraw.Draw(base)
    d.rectangle([0, 0, W, 6], fill=(42, 42, 53))
    d.rectangle([0, 0, int(W * idx / total), 6], fill=acc)

    pf = _font(F_BOLD, 28)
    page = f"{idx:02d} / {total:02d}"
    d.text((MX, 96), page, font=pf, fill=acc)
    pw = d.textlength(page, font=pf)
    hf = _font(F_SEMI, 26)
    d.text((MX + pw + 22, 98), _ellipsize(d, title, hf, W - 2 * MX - pw - 140), font=hf, fill=(154, 154, 166))
    _rtext(d, W - MX, 98, "매연", _font(F_BOLD, 26), (255, 255, 255, 140))

    tx, tw = MX + 30, W - (MX + 30) - MX
    short = len(text) <= 90
    specs = ([(_font(F_SEMI, 50), _font(F_REG, 46), 72, 70, 36, (255, 255, 255), (228, 228, 236))] if short else []) + [
        (_font(F_SEMI, 46), _font(F_REG, 42), 67, 64, 36, (255, 255, 255), (228, 228, 236)),
        (_font(F_SEMI, 42), _font(F_REG, 38), 61, 58, 30, (255, 255, 255), (228, 228, 236)),
        (_font(F_SEMI, 38), _font(F_REG, 35), 55, 53, 26, (255, 255, 255), (228, 228, 236)),
    ]
    top, bottom = 200, 1150
    rows, bh = _block(d, _paras(text), tw, bottom - top, specs)
    y0 = top + (bottom - top - bh) // 2
    d.rectangle([MX, y0 + 6, MX + 6, y0 + bh - 6], fill=acc)
    for t, f, col, dy in rows:
        d.text((tx, y0 + dy), t, font=f, fill=col)

    d.line([MX, 1235, W - MX, 1235], fill=(255, 255, 255, 38), width=1)
    if source:
        d.text((MX, 1258), f"Source · {source}", font=_font(F_SEMI, 24), fill=(142, 142, 155))
    _rtext(d, W - MX, 1258, f"{HANDLE} · 저장해두기" if is_last else "SWIPE →",
           _font(F_BOLD, 24), acc if is_last else (255, 255, 255, 217))
    return _save(base, f"slide_A{idx}")


# ---------- 시안 B — Paddock Magazine ----------

def cover_b(bg, title, accent, category=None, total=1, lead=None, **_):
    acc = _rgb(accent)
    c = _fit(bg, W, H).convert("RGBA")
    _gradient(c, int(H * 0.52), H, color=(18, 18, 24), a0=0.0, a1=0.95, power=1.4)
    _gradient(c, 0, 220, a0=0.40, a1=0.0, power=1.0)
    d = ImageDraw.Draw(c)
    d.rectangle([0, 0, W, 8], fill=acc)
    d.text((MX, 96), "매연 · NOX YONSEI", font=_font(F_BOLD, 26), fill=(255, 255, 255, 230))
    if category:
        _pill(d, W - MX, 90, category.upper(), _font(F_BOLD, 22), (0, 0, 0, 120), (255, 255, 255),
              pad=(16, 8), radius=20, outline=acc, right=True)

    tf = _font(F_BLACK, 72)
    lh = int(72 * 1.24)
    lines = _wrap_balanced(d, title, tf, W - 2 * MX)[:3]
    sub = None
    if lead:
        sf = _font(F_SEMI, 30)
        sub = _ellipsize(d, lead, sf, W - 2 * MX)
    y_end = 1170 - (52 if sub else 0)
    y = y_end - lh * len(lines)
    for ln in lines:
        d.text((MX, y), ln, font=tf, fill=(255, 255, 255))
        y += lh
    if sub:
        d.text((MX, y + 22 - 10), sub, font=sf, fill=(200, 200, 212))
    if total > 1:
        _dots(d, W / 2, 1250, 1, total, acc)
        _rtext(d, W - MX, 1240, "SWIPE →", _font(F_BOLD, 24), (255, 255, 255, 217))
    return _save(c, "card_B")


def body_b(bg, text, title, idx, total, accent, category=None, source=None, is_last=False, **_):
    acc = _rgb(accent)
    c = Image.new("RGBA", (W, H), (20, 20, 28, 255))
    photo = _fit(bg, W, 450).convert("RGBA")
    _overlay(photo, (0, 0, 0), 0.28)
    c.alpha_composite(photo, (0, 0))
    d = ImageDraw.Draw(c)
    _pill(d, W - MX, 60, f"{idx} / {total}", _font(F_BOLD, 24), (0, 0, 0, 150), (255, 255, 255),
          pad=(18, 8), radius=22, right=True)
    d.rectangle([0, 450, W, 455], fill=acc)

    kf = _font(F_BOLD, 28)
    x = MX
    if category:
        d.text((x, 515), category.upper(), font=kf, fill=acc)
        x += d.textlength(category.upper(), font=kf) + 18
    d.text((x, 515), _ellipsize(d, title, kf, W - MX - x), font=kf, fill=(142, 142, 155))

    specs = [
        (_font(F_SEMI, 44), _font(F_REG, 40), 64, 61, 30, (255, 255, 255), (220, 220, 230)),
        (_font(F_SEMI, 40), _font(F_REG, 37), 58, 56, 26, (255, 255, 255), (220, 220, 230)),
        (_font(F_SEMI, 36), _font(F_REG, 34), 52, 51, 22, (255, 255, 255), (220, 220, 230)),
    ]
    top, bottom = 580, 1170
    rows, bh = _block(d, _paras(text), W - 2 * MX, bottom - top, specs)
    y0 = top + (bottom - top - bh) // 2
    for t, f, col, dy in rows:
        d.text((MX, y0 + dy), t, font=f, fill=col)

    if source:
        d.text((MX, 1244), f"Source · {source}", font=_font(F_SEMI, 24), fill=(122, 122, 136))
    _dots(d, W / 2, 1254, idx, total, acc)
    if is_last:
        _pill(d, W - MX, 1234, HANDLE, _font(F_BOLD, 24), acc, _on_color(acc), radius=22, right=True)
    else:
        _rtext(d, W - MX, 1244, "SWIPE →", _font(F_BOLD, 24), (255, 255, 255, 217))
    return _save(c, f"slide_B{idx}")


# ---------- 시안 C — Pit Wall Briefing ----------

INK = (17, 17, 24)
PAPER = (245, 245, 247)


def cover_c(bg, title, accent, total=1, **_):
    """표지: 상단 60% 사진 + 하단 포스터 블록(팀 컬러 바 + 헤드라인). 영문 라벨 없이 '매연' 로고만."""
    acc = _rgb(accent)
    c = Image.new("RGBA", (W, H), INK + (255,))
    photo = _fit(bg, W, 810).convert("RGBA")
    c.alpha_composite(photo, (0, 0))
    _gradient(c, 690, 810, color=INK, a0=0.0, a1=1.0, power=1.2)
    _gradient(c, 0, 200, a0=0.35, a1=0.0, power=1.0)
    d = ImageDraw.Draw(c)
    lf = _font(F_BLACK, 34)
    _rtext(d, W - MX, 78, "매연", lf, (255, 255, 255))
    lw = d.textlength("매연", font=lf)
    d.rectangle([W - MX - lw, 124, W - MX, 128], fill=acc)

    tf = _font(F_BLACK, 78)
    lh = int(78 * 1.18)
    tx = MX + 36
    all_lines = _wrap_balanced(d, title, tf, W - MX - tx, max_lines=99)
    lines = all_lines[:3]
    if len(all_lines) > 3:
        lines[-1] = _ellipsize(d, lines[-1] + " …", tf, W - MX - tx)
    block_h = lh * len(lines)
    y = 810 + (H - 810 - block_h) // 2 - 10
    d.rectangle([MX, y + 8, MX + 12, y + block_h - 8], fill=acc)
    for ln in lines:
        d.text((tx, y), ln, font=tf, fill=(255, 255, 255))
        y += lh
    return _save(c, "card_C")


def _bullets(draw, paras, width, max_h, color_lead, color_body, accent):
    """볼드 리드인 불릿: 문단 첫 어절 2~3개를 Bold 로. 반환 rows, height."""
    sizes = ((42, 40, 60, 36), (38, 36, 54, 28), (34, 32, 48, 22))
    if sum(len(p) for p in paras) <= 110:  # 짧은 장(예: 마지막 한 문단)은 한 단계 크게
        sizes = ((50, 48, 72, 40),) + sizes
    for lsz, bsz, lh, gap in sizes:
        lf, bf = _font(F_BOLD, lsz), _font(F_REG, bsz)
        rows, y = [], 0
        for p in paras[:3]:
            words = p.split()
            n = 2 if len(words) > 4 else 1
            lead, rest = " ".join(words[:n]), " ".join(words[n:])
            # 첫 줄: 리드(볼드) + 나머지 이어서 — 단순화를 위해 리드인을 한 줄 앞부분에 두고 이어 씀
            lead_w = draw.textlength(lead + " ", font=lf)
            first_lines = _wrap(draw, rest, bf, width - int(lead_w)) if rest else []
            first = first_lines[0] if first_lines else ""
            remain = rest[len(first):].strip() if first else ""
            rows.append(("bullet", None, accent, y))
            rows.append((lead, lf, color_lead, y, 0))
            rows.append((first, bf, color_body, y + (lsz - bsz) * 0.6, int(lead_w)))
            y += lh
            for ln in _wrap(draw, remain, bf, width):
                rows.append((ln, bf, color_body, y, 0))
                y += lh
            y += gap
        total = y - gap
        if total <= max_h:
            return rows, total
    return rows, total


def body_c(bg, text, title, idx, total, accent, source=None, **_):
    """본문: 오프화이트 + 상단 팀 컬러 바 + (숫자 있으면) 히어로 카드 + 볼드 리드인 불릿.
    마지막 장도 같은 형식. 라벨은 페이지 번호·'매연'·출처만."""
    acc = _on_paper(_rgb(accent))
    c = Image.new("RGBA", (W, H), PAPER + (255,))
    d = ImageDraw.Draw(c)
    d.rectangle([0, 0, W, 12], fill=acc)
    d.text((MX, 92), f"{idx} / {total}", font=_font(F_BLACK, 28), fill=acc)
    _rtext(d, W - MX, 92, "매연", _font(F_BLACK, 28), INK)

    paras = _paras(text)
    hero = _hero(text)
    top = 190
    if hero:
        d.rounded_rectangle([MX, 170, W - MX, 410], radius=16, fill=(234, 234, 239))
        hf = _font(F_BLACK, 88)
        d.text((MX + 40, 205), _ellipsize(d, hero, hf, W - 2 * MX - 80), font=hf, fill=acc)
        df = _font(F_SEMI, 30)
        d.text((MX + 40, 330), _ellipsize(d, title, df, W - 2 * MX - 80), font=df, fill=(74, 74, 85))
        top = 470
    bottom = 1180
    width = W - 2 * MX - 34
    rows, bh = _bullets(d, paras, width, bottom - top, INK, (44, 44, 53), acc)
    y0 = top if hero else top + (bottom - top - bh) // 2
    x0 = MX + 34
    for r in rows:
        if r[0] == "bullet":
            d.rectangle([MX, y0 + r[3] + 22, MX + 10, y0 + r[3] + 32], fill=acc)
            continue
        t, f, col, dy, dx = r
        if t:
            d.text((x0 + dx, y0 + dy), t, font=f, fill=col)

    if source:
        d.text((MX, 1250), f"출처 · {source}", font=_font(F_SEMI, 24), fill=(130, 130, 142))
    return _save(c, f"slide_C{idx}")


COVERS = {"A": cover_a, "B": cover_b, "C": cover_c}
BODIES = {"A": body_a, "B": body_b, "C": body_c}
