"""2026 시즌 드라이버·팀 로스터 — 분석 프롬프트와 캡션 @멘션/사진 태그의 단일 출처.

시즌이 바뀌면 이 파일만 갱신한다 (gemini_vision.SYSTEM_PROMPT 가 prompt_block() 으로 읽음).

ig: 공식 Instagram 핸들(@ 없이). **실제 프로필을 열어 확인한 것만** 넣는다.
    확인 전이거나 불확실하면 None → 캡션 멘션·사진 태그에서 자동 제외.
    2026-12-21 검증: Antigravity 워커 2회(flash 조사 → sonnet 교차검증, 공식 사이트·Wikidata·언론) +
    기존 후보가 일치한 것만 채택. 엇갈려 보류(None): 콜라핀토(francolapinto/francocolapinto),
    린드블라드(arvid.lindblad/arvidlindblad), 윌리엄스(williamsracing/williamsf1team), 레이싱 불스, 캐딜락.
    Graph user_tags 로 존재 확인(게시 안 한 컨테이너): mclaren 은 "액세스할 수 없는 사용자"로 태그 불가 → None
    (넣으면 표지 태그 전체가 실패함). 보류 후보는 양쪽 다 존재해 존재 여부로는 판별 불가.
    팀 대표들은 대부분 개인 계정이 없어 로스터에 넣지 않음.
"""

TEAMS: dict[str, dict] = {
    "mclaren":      {"ko": "맥라렌",        "en": "McLaren",      "color": "파파야 오렌지",     "hex": "#FF8000", "ig": None},
    "mercedes":     {"ko": "메르세데스",    "en": "Mercedes",     "color": "실버/청록",        "hex": "#27F4D2", "ig": "mercedesamgf1"},
    "redbull":      {"ko": "레드불 레이싱", "en": "Red Bull",     "color": "네이비/레드",      "hex": "#4D8BFF", "ig": "redbullracing"},
    "ferrari":      {"ko": "페라리",        "en": "Ferrari",      "color": "빨강",            "hex": "#E8002D", "ig": "scuderiaferrari"},
    "williams":     {"ko": "윌리엄스",      "en": "Williams",     "color": "파랑",            "hex": "#64C4FF", "ig": None},
    "racingbulls":  {"ko": "레이싱 불스",   "en": "Racing Bulls", "color": "네이비/화이트",    "hex": "#6692FF", "ig": None},
    "astonmartin":  {"ko": "애스턴 마틴",   "en": "Aston Martin", "color": "다크 그린",        "hex": "#2AC792", "ig": "astonmartinf1"},
    "haas":         {"ko": "하스",          "en": "Haas",         "color": "화이트/레드/블랙", "hex": "#E6002B", "ig": "haasf1team"},
    "audi":         {"ko": "아우디",        "en": "Audi",         "color": "그린/블랙",        "hex": "#FF2D00", "ig": "audif1"},
    "alpine":       {"ko": "알핀",          "en": "Alpine",       "color": "블루/핑크",        "hex": "#1CA0FF", "ig": "alpinef1team"},
    "cadillac":     {"ko": "캐딜락",        "en": "Cadillac",     "color": "",                "hex": "#D0D0D6", "ig": None},
}

DRIVERS: dict[str, dict] = {
    "norris":      {"ko": "랜도 노리스",        "team": "mclaren",     "no": 1,  "ig": "lando"},
    "piastri":     {"ko": "오스카 피아스트리",  "team": "mclaren",     "no": 81, "ig": "oscarpiastri"},
    "russell":     {"ko": "조지 러셀",          "team": "mercedes",    "no": 63, "ig": "georgerussell63"},
    "antonelli":   {"ko": "키미 안토넬리",      "team": "mercedes",    "no": 12, "ig": "kimi.antonelli"},
    "verstappen":  {"ko": "막스 베르스타펜",    "team": "redbull",     "no": 3,  "ig": "maxverstappen1"},
    "hadjar":      {"ko": "아이작 하자르",      "team": "redbull",     "no": 6,  "ig": "isackhadjar"},
    "leclerc":     {"ko": "샤를 르클레르",      "team": "ferrari",     "no": 16, "ig": "charles_leclerc"},
    "hamilton":    {"ko": "루이스 해밀턴",      "team": "ferrari",     "no": 44, "ig": "lewishamilton"},
    "albon":       {"ko": "알렉스 알본",        "team": "williams",    "no": 23, "ig": "alex_albon"},
    "sainz":       {"ko": "카를로스 사인츠",    "team": "williams",    "no": 55, "ig": "carlossainz55"},
    "lawson":      {"ko": "리암 로슨",          "team": "racingbulls", "no": 30, "ig": "liamlawson30"},
    "lindblad":    {"ko": "아비드 린드블라드",  "team": "racingbulls", "no": 41, "ig": None},
    "alonso":      {"ko": "페르난도 알론소",    "team": "astonmartin", "no": 14, "ig": "fernandoalo_oficial"},
    "stroll":      {"ko": "랜스 스트롤",        "team": "astonmartin", "no": 18, "ig": "lance_stroll"},
    "ocon":        {"ko": "에스테반 오콘",      "team": "haas",        "no": 31, "ig": "estebanocon"},
    "bearman":     {"ko": "올리버 베어맨",      "team": "haas",        "no": 87, "ig": "olliebearman"},
    "hulkenberg":  {"ko": "니코 휠켄베르크",    "team": "audi",        "no": 27, "ig": "hulkhulkenberg"},
    "bortoleto":   {"ko": "가브리엘 보르톨레토", "team": "audi",       "no": 5,  "ig": "gabrielbortoleto_"},
    "gasly":       {"ko": "피에르 가슬리",      "team": "alpine",      "no": 10, "ig": "pierregasly"},
    "colapinto":   {"ko": "프랑코 콜라핀토",    "team": "alpine",      "no": 43, "ig": None},
    "perez":       {"ko": "세르히오 페레스",    "team": "cadillac",    "no": 11, "ig": "schecoperez"},
    "bottas":      {"ko": "발테리 보타스",      "team": "cadillac",    "no": 77, "ig": "valtteribottas"},
}

ALL: dict[str, dict] = {**TEAMS, **DRIVERS}


DEFAULT_HEX = "#E10600"  # 매연/F1 레드 — 팀을 특정할 수 없을 때


def team_color(keys: list[str] | None) -> str:
    """뉴스 인물·팀 key 목록 → 카드 액센트 색 (첫 번째로 찾은 팀, 드라이버면 소속 팀).
    HEX 는 다크 배경용 UI 액센트 (vault `Tech/카드뉴스 디자인 레퍼런스.md` §2.2④)."""
    for k in keys or []:
        k = (k or "").strip().lower()
        team = k if k in TEAMS else DRIVERS.get(k, {}).get("team")
        if team in TEAMS:
            return TEAMS[team]["hex"]
    return DEFAULT_HEX


def prompt_block() -> str:
    """SYSTEM_PROMPT 에 넣을 팀별 로스터 + people 선택용 key 목록."""
    lines = []
    for tkey, t in TEAMS.items():
        ds = ", ".join(f"{d['ko']}({d['no']}, key={dk})"
                       for dk, d in DRIVERS.items() if d["team"] == tkey)
        meta = ", ".join(x for x in (t["en"], t["color"], f"key={tkey}") if x)
        lines.append(f"  - {t['ko']} ({meta}): {ds}")
    return "\n".join(lines)


def _fold(text: str) -> str:
    """소문자 + 악센트 제거 (Pérez→perez, Hülkenberg→hulkenberg)."""
    import unicodedata
    t = unicodedata.normalize("NFKD", text or "")
    return "".join(c for c in t if not unicodedata.combining(c)).lower()


def mentioned(key: str, text: str) -> bool:
    """드라이버가 기사 텍스트에 실제로 등장하는지: 영문 성(key) 또는 한글 이름/성."""
    d = DRIVERS.get(key)
    if not d:
        return True  # 팀은 기사 맥락으로 판단 → 그대로 인정
    folded = _fold(text)
    ko = d["ko"].split()
    return key in folded or d["ko"] in text or (len(ko) > 1 and ko[-1] in text)


def valid_keys(keys: list[str] | None, limit: int = 5, text: str | None = None) -> list[str]:
    """AI 가 고른 key 중 로스터에 실제로 있는 것만 (순서 유지, 중복 제거).

    text(기사 제목+요약)를 주면, 거기에 이름이 안 나오는 드라이버는 제외
    (팀 뉴스에 소속 드라이버를 자동으로 붙이는 AI 습관 방지).
    """
    out: list[str] = []
    for k in keys or []:
        k = (k or "").strip().lower()
        if k in ALL and k not in out and (text is None or mentioned(k, text)):
            out.append(k)
    return out[:limit]


def handles(keys: list[str] | None) -> list[str]:
    """key 목록 → 확인된 IG 핸들 목록 (None 제외)."""
    return [ALL[k]["ig"] for k in valid_keys(keys, limit=20) if ALL[k].get("ig")]
