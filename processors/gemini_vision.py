"""Gemini 로 이미지/텍스트 분석 → 중요도 점수 + 한국어 캡션 + 이미지 생성 프롬프트.

신 SDK(google-genai) 사용. response_schema(Pydantic)로 구조화된 JSON 을 강제한다.
모델: gemini-2.5-flash (환경변수 GEMINI_TEXT_MODEL 로 override 가능).

단독 실행: python3 processors/gemini_vision.py  (샘플 텍스트로 테스트)
"""
import os
import sys
from pathlib import Path

import requests
from dotenv import load_dotenv
from pydantic import BaseModel, Field

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import roster  # noqa: E402

load_dotenv(Path(__file__).resolve().parent.parent / ".env")

TEXT_MODEL = os.getenv("GEMINI_TEXT_MODEL", "gemini-2.5-flash")

# 매연 동아리 페르소나 + 중요도 기준을 담은 시스템 지침
SYSTEM_PROMPT = """\
너는 연세대 F1/모터스포츠 동아리 '매연'의 인스타그램 운영 담당자다.
주어진 F1 관련 뉴스/포스트(제목, 요약, 이미지)를 분석해서 아래 JSON 을 생성한다.

[2026 시즌 드라이버-팀 로스터 (반드시 이 최신 정보 기준으로 판단)]
  아래는 2026 시즌 팀별 드라이버·등번호·대표 컬러다. 뉴스에 드라이버가 나오면
  **반드시 아래 표의 소속 팀/컬러**로 처리한다. (예: 루이스 해밀턴은 페라리 소속 → 빨강.
  과거 소속팀 컬러를 쓰지 말 것.) 뉴스 본문이 과거 사건(이전 소속팀 시절)을 다루는
  경우에만 그 시점 팀을 따른다.
{ROSTER}

[중요도 importance] 1~10 정수
- 9-10: 레이스 결과, 우승, 챔피언십 결정
- 7-8: 예선 결과, 폴포지션, 드라이버 이적/계약
- 5-6: 연습 세션, 팀 업데이트, 차량 업그레이드
- 3-4: 일반 뉴스, 인터뷰
- 1-2: 홍보성/광고성 콘텐츠

[card_title] 카드 이미지 위에 얹을 짧고 강렬한 **한국어** 헤드라인.
  - 타겟은 연세대 F1 팬 한국 학생 → 반드시 한국어 (외국 인명/팀명은 한글 표기: Verstappen→베르스타펜, Ferrari→페라리 등)
  - 최대 2줄, 한 줄 12자 내외로 임팩트 있게. 신문 헤드라인처럼 간결하게.
  - 예: "베르스타펜, 모나코 우승", "알론소, 애스턴마틴 미래 일축"

[scene_description] 이미지 생성을 위한 영어 장면 묘사.
  뉴스의 실제 상황(어떤 팀/차량, 어느 서킷, 무슨 동작·순간, 날씨, 분위기)을 구체적으로.
  예: "Aston Martin Formula 1 car in dark green livery cornering hard at Hungaroring, sunny afternoon, tension"

[slides] 캐러셀 2~3번째 장에 들어갈 **기사 본문 슬라이드** (한국어 문자열 배열, 1~2개).
  - 기사 내용은 캡션이 아니라 이 슬라이드로 전달한다. **정보 전달이 우선, 팬 감성은 절제한다.**
  - 1번 슬라이드: 리드(핵심을 담은 한 문장) + 핵심 사실(누가·무엇을·언제/어디서·결과나 수치).
    2번 슬라이드(내용이 충분할 때만): 배경·이유·핵심 발언 요지·다음 일정.
    짧은 뉴스면 1개만 만든다. 억지로 늘리지 않는다.
  - **본문(요약)에 실제로 있는 사실만 사용**하고, 없는 내용·추측·수치는 지어내지 않는다.
  - 슬라이드 1개당 한국어 120~170자, 2~3개 짧은 문단으로 나누고 문단 사이는 빈 줄(\\n\\n).
  - 톤: 동아리 공식 계정답게 **차분하고 정돈된 존댓말**. 이모지·해시태그·감탄사·수사의문문은 넣지 않는다.

[hashtags] 해시태그 5~8개 (# 포함 문자열 배열). #F1 #포뮬러원 #매연 + 관련 팀/드라이버/그랑프리 태그.
  - 팀/드라이버/그랑프리 태그는 **한글 표기**로 (예: #캐딜락 #베르스타펜 #모나코GP). 영어 태그는 #F1 처럼 관용적인 것만.

[people] 이 뉴스의 **핵심 인물·팀**의 로스터 key (위 로스터 표의 key=… 값만, 최대 5개).
  - 뉴스에 실제로 등장하고 주인공이거나 직접 관련된 드라이버/팀만. 단순 언급·순위표 나열은 제외.
  - 드라이버는 **제목·본문에 이름이 직접 나올 때만** 넣는다. 팀·회사 뉴스(공장·엔진·스폰서 등)라고 소속 드라이버를 자동으로 넣지 않는다.
  - 드라이버를 넣었으면 그 소속 팀 key 도 함께 넣는다. 로스터에 없는 인물(감독·FIA 등)은 넣지 않는다.

[caption] 빈 문자열 "" 로 둔다 (캡션은 코드가 hashtags/people 로 조립한다).

[imagen_prompt] 뉴스 내용을 **시각적으로 정확히** 담는 영어 이미지 생성 프롬프트.
  - scene_description 의 실제 상황(팀 대표 컬러의 차량, 서킷·피트·포디움 등 장소, 동작·순간, 날씨, 분위기)을 **구체적이고 사실적으로** 묘사한다.
  - 스타일: **사실적인 시네마틱 모터스포츠 사진/에디토리얼 일러스트**. (abstract·neon 남용 금지 — 실제 F1 장면처럼)
  - 저작권 보호: 실제 팀/스폰서 **로고·읽을 수 있는 텍스트·특정 실존 인물 얼굴은 넣지 않는다.** 드라이버는 헬멧 착용으로 표현. 팀 대표 컬러는 사용 가능.
  - 예: "A dark green Formula 1 car cornering at speed on a sunny circuit, helmeted driver, dynamic motion blur, dramatic natural light, cinematic editorial motorsport photography, realistic"

[post_type] "feed" 또는 "story" (특별히 스토리성이 아니면 "feed")

[dedup_key] 이 뉴스가 다루는 **사건 자체**를 식별하는 정규화된 영어 슬러그.
  - 목적: 여러 매체·여러 언어(한국어/영어)가 **같은 사건**을 보도해도 **동일한 키**가 나오게 해 중복을 제거한다.
  - 형식: 소문자 + 하이픈. 핵심 요소만: (드라이버/팀) + (이벤트/장소) + (행위/결과) + (연도).
  - 매체명·표현·문장은 배제하고 사건의 본질만. 같은 사건이면 반드시 같은 키가 되도록 최소·일관되게.
  - 예: "verstappen-2026-british-gp-win", "hamilton-ferrari-2026-contract-signed",
        "ferrari-2026-monaco-upgrade", "fia-2027-engine-rules-change"

[reference_tags] (사용자 메시지에 '[소재 라이브러리]' 목록이 있을 때만 해당)
  - 목록의 소재 중 **이 뉴스를 그릴 때 실제로 도움이 되는 것**만 태그 문자열 그대로 담는다 (최대 3개).
  - **목록에 없는 태그를 만들지 않는다.** 관련 없으면 빈 배열. 목록이 없으면 항상 빈 배열.
  - 태그를 골랐다면 imagen_prompt 에서 해당 대상의 외형은 '첨부된 참조 이미지를 충실히 따른다'고
    영어로 명시하고, 그 경우에 한해 '얼굴/헬멧' 관련 제한은 적용하지 않아도 된다.

[material_hint] 모델이 정확히 그리기 어려운 신규·고유 요소(신형 머신 부품, 새 서킷, 특정 장비 등)가
  뉴스의 핵심인데 라이브러리에 적합한 소재가 **없을 때만**, 어떤 이미지가 있으면 좋은지 한국어 한 줄로 적는다.
  - 예: "2026 레드불 신형 사이드포드 사진", "마이애미 서킷 신규 레이아웃 지도"
  - 일반적인 레이스/드라이버 뉴스처럼 AI 가 충분히 그릴 수 있으면 빈 문자열. reference_tags 를 골랐으면 빈 문자열.
""".replace("{ROSTER}", roster.prompt_block())


class Analysis(BaseModel):
    importance: int = Field(ge=1, le=10)
    card_title: str          # 카드에 얹을 짧은 한국어 헤드라인
    scene_description: str
    caption: str = ""        # (구) 캡션 — 이제 코드가 hashtags/people 로 조립, 하위호환용
    imagen_prompt: str
    post_type: str = "feed"
    dedup_key: str = ""      # 같은 사건이면 매체·언어 무관 동일한 정규화 영어 슬러그
    reference_tags: list[str] = Field(default_factory=list)  # 라이브러리에서 고른 소재 태그
    material_hint: str = ""  # 소재가 필요해 보일 때 한 줄 제안 (없으면 빈 문자열)
    slides: list[str] = Field(default_factory=list)    # 캐러셀 본문 슬라이드 텍스트 (1~2개)
    hashtags: list[str] = Field(default_factory=list)  # 해시태그 5~8개
    people: list[str] = Field(default_factory=list)    # 관련 드라이버/팀 roster key


_CLIENT = None


def _client():
    # 모듈 전역에 보관: 임시 Client 가 요청 중 GC 되면 httpx 클라이언트가 닫혀
    # "Cannot send a request, as the client has been closed" 가 난다.
    global _CLIENT
    if _CLIENT is None:
        from google import genai
        api_key = os.getenv("GEMINI_API_KEY")
        if not api_key:
            raise RuntimeError("GEMINI_API_KEY 가 .env 에 없습니다.")
        _CLIENT = genai.Client(api_key=api_key)
    return _CLIENT


def _load_image_bytes(image_url: str | None, local_image_path: str | None):
    """이미지 바이트와 mime 타입 반환. 없으면 (None, None)."""
    if local_image_path and Path(local_image_path).exists():
        data = Path(local_image_path).read_bytes()
        return data, "image/jpeg"
    if image_url:
        try:
            resp = requests.get(image_url, timeout=15)
            if resp.ok and resp.content:
                mime = resp.headers.get("Content-Type", "image/jpeg").split(";")[0]
                if not mime.startswith("image"):
                    mime = "image/jpeg"
                return resp.content, mime
        except requests.RequestException as e:
            print(f"[gemini] 이미지 다운로드 실패: {e}", file=sys.stderr)
    return None, None


def analyze(title: str, summary: str,
            image_url: str | None = None,
            local_image_path: str | None = None,
            library_tags: list[dict] | None = None) -> Analysis:
    """제목/요약(+이미지)을 분석해 Analysis 반환.

    library_tags: [{"tag", "description"}] — 소재 라이브러리 목록. 있으면 AI 가 reference_tags 로 고른다.
    """
    from google.genai import types

    client = _client()
    parts: list = []

    img_bytes, mime = _load_image_bytes(image_url, local_image_path)
    if img_bytes:
        parts.append(types.Part.from_bytes(data=img_bytes, mime_type=mime))

    lib_block = ""
    if library_tags:
        lines = "\n".join(
            f"- {t['tag']}" + (f": {t['description']}" if t.get("description") else "")
            for t in library_tags)
        lib_block = f"[소재 라이브러리]\n{lines}\n\n"

    parts.append(
        f"[제목]\n{title}\n\n[요약]\n{summary}\n\n{lib_block}"
        "위 내용(및 이미지가 있다면 이미지)을 분석해 JSON 을 생성해줘."
    )

    resp = client.models.generate_content(
        model=TEXT_MODEL,
        contents=parts,
        config=types.GenerateContentConfig(
            system_instruction=SYSTEM_PROMPT,
            response_mime_type="application/json",
            response_schema=Analysis,
            temperature=0.8,
        ),
    )
    result = resp.parsed
    if result is None:
        # 안전망: 파싱 실패 시 raw JSON 문자열을 직접 검증
        result = Analysis.model_validate_json(resp.text)
    return result


ASSET_PROMPT = """\
너는 F1 동아리 인스타그램 봇의 '소재 라이브러리' 관리자다.
운영자가 올린 참조 이미지를 보고, 나중에 다른 AI 가 뉴스에 맞는 소재를 고를 수 있도록
태그와 설명을 만든다.

[tag] 이미지의 핵심 대상을 식별하는 영어 소문자 하이픈 슬러그 (2~6단어).
  - 형식: (팀/드라이버/서킷) + (연도, 보이면) + (대상). 예: "redbull-2026-sidepod",
    "ferrari-sf26-front-wing", "miami-circuit-2026-layout", "hamilton-ferrari-helmet"
  - [기존 태그] 중 **정확히 같은 대상**이 있으면 그 태그를 그대로 재사용한다. 비슷할 뿐이면 새로 만든다.
[description] 한국어 1~2문장. 이미지에 실제로 보이는 것만: 대상, 팀/컬러, 형태·특징, 촬영 각도.
  이미지 생성 AI 가 참고할 수 있게 외형을 구체적으로. 보이지 않는 사실은 지어내지 않는다.
  운영자 메모가 있으면 대상 식별(이름·연도 등)에 우선 반영한다.
"""


class AssetInfo(BaseModel):
    tag: str
    description: str


def describe_asset(image_bytes: bytes, mime: str, note: str = "", context: str = "",
                   existing_tags: list[str] | None = None) -> AssetInfo:
    """소재 이미지를 보고 라이브러리용 태그·설명 생성.

    note: 운영자 메모, context: 연결할 뉴스 제목/소재 요청 내용, existing_tags: 재사용 후보.
    """
    from google.genai import types

    text = ""
    if note:
        text += f"[운영자 메모]\n{note}\n\n"
    if context:
        text += f"[연결될 뉴스/요청]\n{context}\n\n"
    if existing_tags:
        text += "[기존 태그]\n" + "\n".join(f"- {t}" for t in existing_tags) + "\n\n"
    text += "위 이미지의 tag 와 description 을 JSON 으로 생성해줘."

    resp = _client().models.generate_content(
        model=TEXT_MODEL,
        contents=[types.Part.from_bytes(data=image_bytes, mime_type=mime), text],
        config=types.GenerateContentConfig(
            system_instruction=ASSET_PROMPT,
            response_mime_type="application/json",
            response_schema=AssetInfo,
            temperature=0.3,
        ),
    )
    result = resp.parsed
    if result is None:
        result = AssetInfo.model_validate_json(resp.text)
    return result


if __name__ == "__main__":
    sample_title = "Verstappen wins dramatic Monaco Grand Prix after late safety car"
    sample_summary = (
        "Max Verstappen held off a late charge from Lando Norris to win "
        "the Monaco Grand Prix, extending his championship lead. Charles "
        "Leclerc finished third for Ferrari in front of his home crowd."
    )
    print(f"모델: {TEXT_MODEL}")
    print("분석 중...\n")
    a = analyze(sample_title, sample_summary)
    print(f"importance      : {a.importance}")
    print(f"card_title(한글) : {a.card_title}")
    print(f"dedup_key       : {a.dedup_key}")
    print(f"post_type       : {a.post_type}")
    print(f"reference_tags  : {a.reference_tags}")
    print(f"material_hint   : {a.material_hint!r}")
    print(f"scene_description: {a.scene_description}")
    print(f"imagen_prompt   : {a.imagen_prompt}")
    print(f"people          : {a.people} → valid {roster.valid_keys(a.people)} → @{roster.handles(a.people)}")
    print(f"hashtags        : {a.hashtags}")
    for i, sl in enumerate(a.slides, 1):
        print(f"\n[slide {i}] ({len(sl)}자)\n{sl}")
