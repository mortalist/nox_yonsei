# 매연 (nox-bot) — Instagram 자동화 봇

연세대 F1/모터스포츠 동아리 **매연**의 Instagram 계정 자동 운영 봇.
라즈베리파이에서 동작하며, F1 콘텐츠를 수집·큐레이션·승인·게시하는 전 과정을 자동화한다.

**운영 중인 계정: [@nox_yonsei](https://www.instagram.com/nox_yonsei/)** (게시물의 이미지는 AI가 만들었고, 게시물마다 AI 생성 고지를 붙입니다)

| 표지 | 본문 | 이전 디자인 |
|---|---|---|
| <img src="docs/img/cover.jpg" width="240" alt="표지 카드"> | <img src="docs/img/slide.jpg" width="240" alt="본문 슬라이드"> | <img src="docs/img/no-reference.jpg" width="240" alt="이전 디자인 카드"> |

## 어떻게 쓰나

1. 2시간마다 뉴스 피드 17개를 읽고 AI가 중요도, 한국어 초안, 이미지 프롬프트를 만듭니다.
2. Discord에 승인 카드가 올라옵니다. 같은 사건을 다룬 기사는 카드 하나로 묶고 출처 링크를 모아 보여줍니다.
3. AI가 모르는 새 차나 서킷이면 운영진이 실제 사진을 답장으로 첨부합니다.
4. 승인을 누르면 그때 이미지를 만들어 인스타그램에 올리고, 카드에 게시물 링크를 남깁니다.

2026년 7월부터 12월 27일까지 후보 1,461건을 만들었고, 운영진이 고른 117건을 게시했습니다.

## 사진 첨부 기능을 만든 이유

이미지 모델(`gemini-2.5-flash-image`)은 학습한 시점까지의 모습만 압니다. F1은 매년 새 차가 나오고 리버리도 바뀌어서, 프롬프트만으로는 지금 모습을 그릴 수 없습니다.

- 승인 카드에 사진을 답장으로 올리면 AI가 태그와 설명을 붙여 저장합니다 (`discord_bot.py`, `processors/gemini_vision.py`의 `describe_asset`).
- 저장한 사진은 그 게시물의 참조 이미지로 씁니다 (`publisher_core.py`, `processors/imagen.py`).
- 다음에 비슷한 소식이 나오면 AI가 저장된 태그 중에서 맞는 사진을 고릅니다. 목록에 없는 태그는 코드가 버립니다.
- 참조 이미지를 모델이 거부하면 사진 없이 다시 만들고, 반영 여부를 카드에 표시합니다.

기획과 운영은 정승현이 혼자 했고, 코드는 Claude Code와 함께 썼습니다. 게시물 승인은 동아리 운영진이 함께합니다.

---

> 실운영 현황·의사결정·런북은 **[`SETUP_STATUS.md`](SETUP_STATUS.md)** 참고 (살아있는 유지보수 문서).
> `IMPLEMENTATION_PROMPT.md` 는 최초 스펙(원본)으로, 실제 구현과 다른 부분이 많다(하단 "스펙 대비 변경" 참고).

## 기술 스택

| 영역 | 기술 |
|---|---|
| 언어/런타임 | Python 3.13 (표준 asyncio 기반) |
| DB | SQLite (WAL 모드) — cron과 상시 봇이 공유하는 큐 |
| LLM 분석 | Google Gemini API (`google-genai` SDK), `gemini-2.5-flash` — 구조화 JSON 출력(Pydantic `response_schema`) |
| 이미지 생성 | `gemini-2.5-flash-image` (Imagen 계열) |
| 이미지 합성 | Pillow — 표지 카드(헤드라인+사진) + 본문 슬라이드(블러 배경) 렌더링, Pretendard 폰트 |
| 승인 UI | Discord 봇 (`discord.py`), 버튼 인터랙션(`DynamicItem`) |
| 게시 | Instagram Graph API (`graph.instagram.com`, Instagram Login) |
| 보조 수집 | `instagrapi` (세션쿠키 기반 읽기 전용 스크래핑) |
| 공개 URL 노출 | 로컬 정적 파일서버 + `cloudflared` quick tunnel |
| 스케줄링/운영 | cron (배치성 작업) + systemd 유저 서비스 (상시 프로세스) — 라즈베리파이에서 구동 |

## 핵심 플로우

```
F1 뉴스(RSS 17개) [+ 선택: 공식 IG 계정 스크래핑]
        ↓  Gemini 분석 (gemini-2.5-flash)
        │    → 중요도 점수 · 한국어 헤드라인(card_title) · 본문 슬라이드(slides) · 해시태그 · 관련 인물/팀(people)
        │    → 이미지 생성 프롬프트(imagen_prompt) · 사건 식별 키(dedup_key)
        ↓  중요도 4 미만 자동 스킵
        ↓  내용 중복제거 (dedup_key 기준)
        │    · 이미 승인/게시된 사건(최근 7일) → 버림 (재게시 차단)
        │    · 아직 미승인 큐에 있는 같은 사건  → 기존 항목에 출처 URL만 덧붙임(병합)
        │    · 신규 → DB(pending) 적재  ※ 이 시점엔 이미지 생성 안 함(비용 절감)
        ↓  Discord 봇 승인 카드 (원본 썸네일 미리보기 + 출처 링크 N개 + ✅승인/❌거절)
        ↓  ✅ 승인 클릭 순간에만:
        │    이미지 생성(gemini-2.5-flash-image, 사실적 시네마틱) → Pillow 표지 + 본문 슬라이드 1~2장
        │    → Graph API 캐러셀 게시 (캡션 = 해시태그 + @멘션 + AI 고지, 표지에 사진 태그)
        ↓  게시 완료 → 카드에 permalink 표시   (실패 시 approved 유지 → 배치가 재시도)
```

- **이미지는 승인된 콘텐츠에만 생성**한다 (장당 ~$0.04–0.07 비용 절감). 승인 전 미리보기는 원본 기사 썸네일.
- 스케줄링은 **cron**, 승인 봇은 **systemd 유저 서비스**로 상시 구동.

## 아키텍처

```
cron ──┬─ run_rss.py        (0 */2, 2시간)   RSS 수집 → 분석 → 중복제거 → DB(pending)
       ├─ run_instagram.py  (주석/선택)      instagrapi 수집 → … → DB(pending)
       ├─ run_publish.py    (08/12/18/21 KST) 폴백 배치: 미게시 approved 건 재시도
       └─ refresh_token.py  (월 04:00)       Graph 장기 토큰 갱신

systemd(user) ─┬─ nox-bot     discord_bot.py (상시)
               │    ├ 5분마다 DB의 pending 폴링 → Discord 승인 카드 전송
               │    ├ ✅ 클릭 → 이미지 생성→카드→게시(즉시), 결과 permalink 표시
               │    └ 병합으로 출처가 늘면 기존 승인 메시지 embed 자동 갱신
               ├─ nox-media   media/ 정적 파일서버 (127.0.0.1:8099)
               └─ nox-tunnel  cloudflared quick tunnel → 공개 URL을 .env 에 자동 반영
```

- 게시 백엔드는 **Graph API**(`graph.instagram.com`, Instagram Login). 라즈베리파이 IP에서 instagrapi **쓰기**는 체크포인트로 막혀 있어 게시는 Graph 사용(읽기/스크래핑은 세션쿠키로 동작).
- Graph 게시는 공개 이미지 URL이 필요 → `nox-media`(파일서버) + `nox-tunnel`(cloudflared)이 카드 이미지를 잠시 공개 URL로 노출.
- SQLite(`nox.db`, WAL 모드)가 cron 스크립트(writer)와 상시 봇(polling) 사이의 큐 역할.

## 상태 흐름 (post_queue)

```
pending → notified → approved → posted      (승인 후 게시 성공)
   │          │          └─ (게시 실패 시 approved 유지 → run_publish 재시도)
   │          └─ rejected                    (거절)
   └─ (같은 사건 중복은 여기 도달 전에 병합/차단)
```

## 프로젝트 구조

```
nox-bot/
├── .env / .env.example        # 환경변수 (키·토큰)
├── requirements.txt
├── db.py                      # SQLite 큐 (seen_items / post_queue / posted) + 중복제거·병합 헬퍼
├── newslog.py                 # 읽기용 일별 로그 (collected / approved)
├── pipeline.py                # 수집 아이템 공통 처리 (분석→중복제거→enqueue)
├── publisher_core.py          # 승인 1건 → 이미지 생성→표지+본문 슬라이드→캐러셀 게시→mark_posted
├── roster.py                  # 2026 드라이버·팀 로스터 + 공식 IG 핸들 (프롬프트·멘션·태그 단일 출처)
├── ig_client.py               # instagrapi 세션 클라이언트 (읽기용, 세션쿠키 로그인)
├── tunnel_run.py              # cloudflared quick tunnel 실행 + URL을 .env 에 반영
├── fonts/                     # Pretendard (OFL, 카드 헤드라인/로고) + NanumGothic(대체용)
├── scrapers/
│   ├── rss.py                 # F1 뉴스 RSS 17개 파싱                  ✅
│   └── instagram.py           # instagrapi 계정 스크래핑 (선택)         ✅
├── processors/
│   ├── gemini_vision.py       # Gemini 분석 → 중요도·슬라이드·해시태그·인물·프롬프트·dedup_key  ✅
│   ├── imagen.py              # 이미지 생성 (사실적 시네마틱)           ✅
│   └── card_maker.py          # Pillow 표지 카드 + 본문 슬라이드 (1080², 한국어)  ✅
├── publishers/
│   ├── graph_api.py           # Instagram Graph API 게시 + permalink 조회  ✅
│   └── ig_story.py            # instagrapi 스토리 (Pi에서 쓰기 차단, 보류)  🟡
├── discord_bot.py             # 승인 봇 (버튼, 즉시 게시)               ✅
├── run_rss.py / run_instagram.py / run_publish.py / refresh_token.py     ✅
├── media/                     # 생성 이미지·카드
└── logs/                      # bot.log, tunnel.log, collected-*.md, approved-*.md
```

범례: ✅ 구현·검증 완료 · 🟡 부분/보류

## 내용 중복제거 & 뉴스 로그

같은 F1 사건을 여러 매체(한국어 포함)가 보도하면 URL이 달라 별개 알람이 되던 문제를 해결한다.

- **2단 중복제거**: URL 단위(`seen_items`, md5(link)) + **사건 단위**(`dedup_key`).
  `dedup_key` 는 Gemini 분석이 함께 뽑는 정규화 영어 슬러그(예 `verstappen-2026-british-gp-win`)로,
  매체·언어가 달라도 같은 사건이면 같은 키가 나온다. 기존 분석 호출에 필드만 추가 → **추가 API 비용 없음**.
- **재게시 차단**: 최근 `DEDUP_WINDOW_DAYS`(기본 7일) 내 승인/게시된 사건과 같으면 승인까지 보내지 않음.
- **출처 병합**: 아직 승인 안 된 큐 항목과 같은 사건이면, 새 승인 대신 기존 항목에 출처 URL을 덧붙이고
  Discord 승인 카드의 "원문 링크(N)" 를 자동 갱신.
- **읽기용 로그**(`newslog.py`, DB와 별개 사람용):
  - `logs/collected-YYYY-MM-DD.md` — 수집·분석된 모든 항목 + 결정(NEW / MERGED→#id / DUP-POSTED / LOW-IMP)
  - `logs/approved-YYYY-MM-DD.md` — 승인된 항목 + 모든 출처 URL + 승인자

## 환경 · 설치

- Raspberry Pi OS, Python 3.13, Node.js v22 / 가상환경 `.venv/`

```bash
cd ~/nox-bot
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python db.py            # DB 초기화·마이그레이션 (WAL)
```

폰트(Pretendard, OFL 1.1)는 `fonts/` 에 포함되어 별도 설치 불필요.

## 자격증명 (`.env`)

`.env.example` 을 `.env` 로 복사한 뒤 채운다. 실제 값은 절대 커밋하지 않는다(`.gitignore`).

| 항목 | 발급처 | 사용처 |
|---|---|---|
| `GEMINI_API_KEY` | [Google AI Studio](https://aistudio.google.com/apikey) (유료 결제) | 분석·캡션·이미지 생성 |
| `DISCORD_BOT_TOKEN`, `DISCORD_CHANNEL_ID`, `DISCORD_APPROVER_IDS` | [Discord Developer Portal](https://discord.com/developers/applications) | 승인 봇 |
| `INSTAGRAM_GRAPH_TOKEN`, `INSTAGRAM_BUSINESS_ACCOUNT_ID` | Meta 개발자 (Instagram Login) | 공식 게시 |
| `PUBLIC_MEDIA_BASE_URL` | `nox-tunnel` 이 자동 기록 | Graph 게시용 공개 이미지 URL |
| `INSTAGRAM_SESSIONID` | 브라우저 쿠키 | instagrapi 읽기(스크래핑) |
| `POST_BACKEND` | `graph`(기본) | 게시 백엔드 선택 |

주요 튜닝 변수: `MIN_IMPORTANCE`(기본 4), `MAX_ITEMS_PER_RUN`(신규 enqueue 상한, 기본 5),
`DEDUP_WINDOW_DAYS`(기본 7), `DAILY_FEED_LIMIT`(기본 5), `IMAGE_STYLE_SUFFIX`.

## 모듈별 단독 테스트

```bash
.venv/bin/python db.py                       # DB 초기화·마이그레이션
.venv/bin/python scrapers/rss.py             # RSS 수집 (키 불필요)
.venv/bin/python processors/gemini_vision.py # 분석 + dedup_key (GEMINI_API_KEY)
.venv/bin/python processors/imagen.py        # 이미지 생성 (GEMINI_API_KEY)
.venv/bin/python processors/card_maker.py    # 카드 제작 (키 불필요)
.venv/bin/python run_rss.py                  # 수집→분석→중복제거→pending (E2E)
```

## 운영 (런북 요약)

```bash
systemctl --user status nox-bot          # 봇 상태
systemctl --user restart nox-bot         # 재시작 (코드 변경 후)
journalctl --user -u nox-bot -f          # 실시간 로그
cat logs/collected-$(date +%F).md        # 오늘 수집·중복처리 내역
cat logs/approved-$(date +%F).md         # 오늘 승인 내역
```

전체 명령·서비스 관리는 `SETUP_STATUS.md` 6절(런북) 참고.

## 주의사항

- **비용**: 이미지 생성 장당 ~$0.04–0.07 → **승인된 건만** 생성하도록 설계됨.
- **게시 백엔드**: 라즈베리파이 IP에서 instagrapi 쓰기 차단 → 피드 게시는 **Graph API** 사용. 스토리는 보류.
- **토큰 갱신**: Graph 장기 토큰 ~60일 만료 → `refresh_token.py` 주간 cron.
- **터널 URL**: quick tunnel URL은 재시작마다 바뀌지만 `tunnel_run.py` 가 `.env` 에 자동 반영. 고정 원하면 named tunnel.
- 비밀정보(`.env`, `secret.py`, `nox.db`, `ig_session.json`, `media/`)는 `.gitignore` 로 제외.

## 스펙(IMPLEMENTATION_PROMPT.md) 대비 변경

| 항목 | 원본 스펙 | 실제 구현 |
|---|---|---|
| 스케줄러 | n8n + pm2 | cron + systemd 유저 서비스 |
| 승인 | Cloudflare 웹훅 URL 클릭 | Discord 봇 인터랙티브 버튼 |
| Gemini SDK / 모델 | `google-generativeai` / `gemini-2.0-flash` | `google-genai` / `gemini-2.5-flash` |
| 이미지 생성 | Imagen 3 REST, "디지털 아트" | `gemini-2.5-flash-image`, **사실적 시네마틱** |
| 이미지 생성 시점 | 수집 시 전량 생성 | **승인된 건만** 생성(비용 절감) |
| Instagram API | `graph.facebook.com` + FB페이지 | `graph.instagram.com`(Instagram Login) |
| 중복제거 | URL 단위 | URL + **사건(dedup_key) 단위** + 출처 병합 |
| 수집 주기 | 30분 | **2시간**(알람 폭주 방지) |
