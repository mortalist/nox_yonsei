# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

연세대 F1 동아리 **매연**의 Instagram 자동 운영 봇. F1 뉴스를 수집→Gemini 분석→Discord 승인→Graph API 게시까지 자동화하며, 라즈베리파이에서 cron + systemd 유저 서비스로 상시 구동된다. 코드·주석·로그는 모두 한국어다.

상세 운영 현황·의사결정은 `SETUP_STATUS.md`(살아있는 런북), 전체 플로우·환경변수 표는 `README.md` 참고. `IMPLEMENTATION_PROMPT.md`는 최초 스펙으로 실제 구현과 다른 부분이 많다.

## 자주 쓰는 명령

가상환경은 `.venv/`. 모든 실행은 `.venv/bin/python` 으로 한다.

```bash
.venv/bin/pip install -r requirements.txt
.venv/bin/python db.py                        # DB 초기화 + 컬럼 마이그레이션 (WAL). 스키마 변경 시 필수
```

모듈 단독 테스트 (각 파일의 `__main__` 이 샘플로 실행 — 별도 테스트 프레임워크 없음):

```bash
.venv/bin/python scrapers/rss.py              # RSS 수집 (키 불필요)
.venv/bin/python processors/gemini_vision.py  # 분석 + dedup_key (GEMINI_API_KEY 필요)
.venv/bin/python processors/imagen.py         # 이미지 생성 (GEMINI_API_KEY, 유료)
.venv/bin/python processors/card_maker.py     # Pillow 카드 제작 (키 불필요)
.venv/bin/python run_rss.py                   # 수집→분석→중복제거→pending E2E
```

운영 (봇은 systemd 유저 서비스 `nox-bot`):

```bash
systemctl --user restart nox-bot     # 코드 변경 후 반드시 재시작해야 반영됨
journalctl --user -u nox-bot -f      # 실시간 로그
cat logs/collected-$(date +%F).md    # 오늘 수집·중복처리 내역
cat logs/approved-$(date +%F).md     # 오늘 승인 내역
```

## 아키텍처: 반드시 이해해야 할 것

**두 종류의 프로세스가 SQLite(`nox.db`, WAL 모드)를 큐로 공유한다.** cron 스크립트가 writer, 상시 봇이 poller. WAL과 `busy_timeout` 덕에 서로 블로킹하지 않는다 (`db.py:get_conn`).

- **Writer (cron):** `run_rss.py` / `run_instagram.py` → `pipeline.process_items()` → `pending` 적재.
- **Poller (systemd):** `discord_bot.py` 가 5분마다 `pending` 을 폴링해 승인 카드 전송, 버튼 클릭 시 즉시 게시.
- **Fallback (cron):** `run_publish.py` 가 게시 실패로 `approved` 에 남은 건을 재시도.

상태 흐름: `pending → notified → approved → posted`. 게시 실패 시 `approved` 로 **유지**되어 `run_publish` 배치가 재시도하는 게 핵심 안전망이다.

### 이미지 생성은 승인 후로 지연된다 (비용 절감)

이미지 생성은 장당 ~$0.04–0.07. 그래서 **수집 시점엔 `imagen_prompt`(영어 프롬프트)만 DB에 저장**하고, 실제 생성은 승인 순간에만 한다. 이 게시 로직은 `publisher_core.produce_and_publish()` 한 곳에 있고 **두 곳에서 공유**된다: `discord_bot.py`(승인 버튼 즉시) + `run_publish.py`(배치 폴백). 승인 전 Discord 미리보기는 원본 기사 썸네일(`original_image_url`)이다. 게시 파이프라인 수정 시 `publisher_core` 만 고치면 두 경로에 반영된다.

### 소재(참조 이미지) 요청 + 라이브러리

Gemini 이미지 모델이 컷오프 때문에 못 그리는 신규 요소(신형 머신 부품·새 서킷 등)를 사람이 이미지로 보충하는 흐름이다.

- **라이브러리**: `asset_library` 테이블 + Supabase `library/<uuid>.<ext>` + 로컬 `media/library/`. 주 경로는 카드의 `🖼️ 이미지 첨부` 버튼 → 봇 안내 메시지에 **답장으로 사진 첨부**(승인 카드에 바로 답장해도 됨). 보조로 `/소재 image [tag] [description] [queue_id]`. 태그·설명은 비우면 `gemini_vision.describe_asset` 이 이미지를 보고 생성(기존 태그 재사용, 답장 본문은 메모로 반영). `/라이브러리` 목록, `/고정 asset_id` 로 정리 대상 제외. 답장 첨부를 읽으려면 개발자 포털에서 **Message Content Intent** 를 켜야 한다(꺼져 있으면 봇은 인텐트 없이 재기동해 답장 업로드만 비활성). 답장 대상은 안내 메시지의 `소재 업로드 · queue #N` 문구로 찾으므로 DB 상태 없이 재시작 후에도 동작. 슬래시 커맨드는 초대 시 `applications.commands` 스코프 필요, `DISCORD_GUILD_ID` 가 있으면 길드 한정 sync.
- **분석 AI 가 직접 고른다**: `pipeline` 이 라이브러리 태그 목록(상위 `LIBRARY_PROMPT_MAX`=50)을 `gemini_vision.analyze(library_tags=)` 에 넘기면 `Analysis.reference_tags`(목록 안에서만, 코드에서 재검증) 와 `material_hint`(라이브러리에 없고 AI가 못 그릴 때 한 줄 제안)가 나온다. `LIBRARY_AUTOPICK=0` 으로 끔. 상태는 `post_queue.material_status`(none/suggested/requested/provided/skipped).
- **Discord 카드**: `🖼️ 이미지 첨부`(답장 업로드 안내) · `⏭️ 건너뛰기`(제안이 있을 때만) 버튼. 소재 요청/제안이 있어도 **승인은 막지 않는다**(소재 없으면 AI 단독 생성). 수동 연결(`material_asset_ids`)이 AI 선택(`reference_tags`)보다 우선.
- **생성**: `publisher_core.collect_references` → `imagen.generate_image_ex(reference_paths=)`. 참조가 있으면 얼굴 금지 문구를 빼고 "참조를 충실히 따를 것"을 지시. **참조 포함 생성이 실패(거부·차단)하면 참조 없이 1회 재시도**하고, 결과 embed 에 반영 여부를 표시(`ref_requested`/`used_reference`). AI 고지 문구는 유지.
- 얼굴 사진도 허용한다. 실존 인물 사진 사용에 대한 초상권 책임은 업로드하는 운영자에게 있다.
- **정리**: `cleanup.py`(기본 dry-run, `--apply` 로 실행, cron 매일 권장). 게시 7일 지난 버킷 카드 삭제, 30일 지난 로컬 `generated_*`/`card_*` 삭제, 라이브러리는 90일 미사용 또는 200장 초과 시 **삭제 후보를 배치로 만들어 봇이 Discord 로 승인 요청**(🗑️ 승인 시 다음 실행에서 삭제 / 보류 시 미사용 기간 초기화). 버킷 삭제에는 `SUPABASE_SERVICE_KEY` 가 필요하며 `cleanup.py` 에서만 읽는다(anon 은 INSERT 전용).

### 2단 중복제거 (URL + 사건)

같은 F1 사건을 여러 매체가 보도해도 알람이 하나만 뜨게 하는 핵심 로직 (`pipeline.process_items` 3단계):

1. **URL 단위:** `seen_items` (md5(link)) — 이미 처리한 아이템 재수집 방지.
2. **사건 단위:** `dedup_key` — Gemini가 분석과 함께 뽑는 정규화 영어 슬러그(예 `verstappen-2026-british-gp-win`). 추가 API 비용 없이 매체·언어 달라도 같은 사건이면 같은 키.
   - 이미 `approved`/`posted` 된 사건(최근 `DEDUP_WINDOW_DAYS`일) → **재게시 차단**, Discord까지 안 감.
   - 아직 `pending`/`notified` 인 같은 사건 → 새 승인 대신 기존 항목에 **출처 URL만 병합**(`db.append_source`, `needs_update=1`) → 봇이 기존 Discord 메시지 embed를 자동 갱신.

`db.find_active_duplicate` 가 이 분기를 결정한다.

### 게시 백엔드: Graph API + 터널

라즈베리파이 IP에서 instagrapi **쓰기**는 체크포인트로 막혀 있어, 피드 게시는 **Graph API**(`graph.instagram.com`, Instagram Login)를 쓴다. instagrapi는 읽기(스크래핑)에만 사용. 백엔드 선택은 `publisher_core.choose_backend()` (`POST_BACKEND=auto|graph|instagrapi`).

Graph 게시는 **공개 이미지 URL**이 필요 → 우선순위 `publishers/graph_api.get_public_url`: **Supabase Storage**(`SUPABASE_URL/ANON_KEY/BUCKET`, 공개 버킷 `nox-media`, anon은 INSERT만 허용) → 터널 → Imgur, 각 URL은 `image/*` 로 열리는지 검증. (2026-11 quick tunnel이 엣지에서 404를 반환해 Supabase를 주 경로로 전환.) 아래 터널은 폴백이다. 기존 설명: `nox-media`(로컬 파일서버) + `nox-tunnel`(cloudflared quick tunnel)이 카드 이미지를 잠시 공개 URL로 노출한다. quick tunnel URL은 재시작마다 바뀌므로 `tunnel_run.py` 가 새 URL을 **`.env` 의 `PUBLIC_MEDIA_BASE_URL` 에 자동 기록**한다. Graph 장기 토큰(~60일)은 `refresh_token.py`(주간 cron)가 갱신.

### Gemini 분석 계약 (`processors/gemini_vision.py`)

신 SDK `google-genai` 사용, 모델 `gemini-2.5-flash`. `Analysis` Pydantic 모델을 `response_schema` 로 넘겨 구조화 JSON을 강제한다. `SYSTEM_PROMPT` 하나가 필드를 동시에 생성: `importance`(중요도 필터용), `card_title`(한국어 헤드라인), `scene_description`, `slides`(캐러셀 본문 슬라이드 1~2장, 기사 내용), `hashtags`, `people`(관련 드라이버/팀 roster key), `imagen_prompt`(영어 이미지 프롬프트), `dedup_key`, `reference_tags`(라이브러리 소재 선택), `material_hint`(소재 제안). `caption` 은 하위호환용으로만 남아 있고 이제 비어 있다. 로스터는 **`roster.py`** 가 단일 출처 — `prompt_block()` 으로 프롬프트에 주입되므로 시즌 변동(이적 등) 시 `roster.py` 만 갱신한다.

### 캐러셀 게시 + 캡션 (2026-12-21~)

- 기사 내용은 캡션이 아니라 **이미지로**: 1장 = 표지(`card_maker.make_card`), 2~3장 = 본문(`card_maker.make_body_slide`, 표지 생성 이미지를 블러·암전해 재사용 → 추가 생성 비용 0). 본문이 길면 폰트 44→40→36 축소 후 말줄임.
- 캡션 = `publisher_core.build_caption`: 해시태그 줄 + 관련 인물·팀 `@멘션` 줄 + AI 고지. 표지에는 같은 계정을 Graph `user_tags` 로 사진 태그.
- **IG 핸들은 `roster.py` 에 확인된 것만** (`ig=None` 이면 멘션·태그 생략). AI 는 roster key 만 고르고 `roster.valid_keys` 로 재검증 → 핸들 환각 불가.
- `graph_api.post_carousel`: 자식 컨테이너(`is_carousel_item`) → 부모(`CAROUSEL`) → `status_code=FINISHED` 대기 → publish. 사진 태그로 표지 컨테이너가 실패하면 태그 없이 재시도, 캐러셀 전체가 실패하면 표지 단독 게시로 폴백(첫 슬라이드 텍스트를 캡션 앞에). `python publishers/graph_api.py --dry-run 표지 s2 [s3] --tag 핸들` 로 게시 없이 검증.
- `slides_json` 없는 구 큐 항목은 기존처럼 단일 카드 + 기존 캡션.
- **카드 디자인 (2026-12-21~)**: `processors/card_styles.py` 의 4:5(1080x1350) 시안 A/B/C, 운영 기본은 **C (Pit Wall Briefing)** — 포스터형 표지(상단 60% 사진 + 하단 다크 블록 헤드라인) + 오프화이트 본문(본문에 숫자+단위가 있으면 히어로 카드, 볼드 리드인 불릿). 사용자 요청으로 영문 라벨(KEY TAKEAWAY·카테고리·SWIPE·날짜)은 넣지 않는다 — 표기는 '매연' 로고·페이지 번호·`출처 · 매체명`(`card_styles.SOURCE_NAMES`, 애그리게이터는 생략)만. 액센트는 `roster.team_color(people)`(밝은 팀 색은 본문에서 어둡게 보정). `CARD_STYLE=A|B|legacy` 로 전환, 샘플은 `tools/render_design_samples.py`. 디자인 근거: vault `Tech/카드뉴스 디자인 레퍼런스.md`. DB 컬럼: `slides_json`/`hashtags_json`/`people_json`/`slide_image_paths`.

## 코드 컨벤션 / 주의점

- **`.env` 값은 항상 `_clean()` 으로 읽는다.** 각 진입 파일에 `v.split("#",1)[0].strip()` 형태의 `_clean`/`_env_int` 헬퍼가 있다 — `.env` 에 인라인 주석(`5  # 메모`)이 섞여도 방어하기 위함. 새 env 읽을 때 이 패턴을 따를 것.
- **Discord 버튼은 `DynamicItem`** 이라 `custom_id` 에 queue row id를 인코딩(`nox:approve:<id>`) → 봇 재시작 후에도 이전 메시지 버튼이 동작. 버튼 로직 수정 시 이 영속성을 깨지 말 것.
- **모든 진입 스크립트**는 `sys.path.insert(0, ROOT)` + `load_dotenv(ROOT/".env")` 로 시작 — 어디서 실행하든 루트 기준으로 import/env가 잡히게.
- **튜닝 변수(env):** `MIN_IMPORTANCE`(4, 미만 스킵), `MAX_ITEMS_PER_RUN`(5, 실행당 신규 enqueue 상한), `DEDUP_WINDOW_DAYS`(7), `DAILY_FEED_LIMIT`(5, 일 게시 상한). 소재/정리: `LIBRARY_AUTOPICK`(1), `LIBRARY_PROMPT_MAX`(50), `CLEANUP_CARD_DAYS`(7), `CLEANUP_LOCAL_DAYS`(30), `CLEANUP_LIB_DAYS`(90), `LIBRARY_MAX`(200).
- 비밀·런타임 파일(`.env`, `nox.db*`, `ig_session.json`, `media/`, `secret.py`)은 `.gitignore` 제외.
