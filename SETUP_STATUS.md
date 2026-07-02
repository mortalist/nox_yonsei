# 매연 봇 — 셋업 & 유지보수 현황

> 이 문서는 구축 진행 상황·의사결정·운영법을 기록하는 **살아있는 문서**입니다.
> 최종 갱신: 2026-07-03
> ⚠️ 실제 키/토큰/비밀번호 값은 여기 적지 않습니다. 모두 `.env`(및 임시로 `secret.py`)에 있고 `.gitignore` 처리됨.

---

## 1. 전체 진행 요약

| 구성요소 | 상태 | 비고 |
|---|---|---|
| 환경(venv·deps·폰트·DB) | ✅ 완료 | Python 3.13, NanumGothic `fonts/` |
| RSS 스크래퍼 | ✅ 검증 | 실뉴스 40건 수집 |
| Gemini 분석(gemini-2.5-flash) | ✅ 검증 | 크레딧 활성 |
| 이미지 생성(gemini-2.5-flash-image) | ✅ 검증 | 장당 ~$0.04–0.07 |
| 카드 제작(Pillow) | ✅ 검증 | 1080² 한글 렌더 |
| Discord 승인 봇(버튼) | ✅ 검증 | 버튼 클릭→**즉시 게시**(이미지 생성→카드→Graph)→permalink 표시 |
| 내용 중복제거 + 뉴스 로그 | ✅ 검증 | dedup_key 사건 단위 중복제거·출처 병합, collected/approved .md 로그 |
| 파이프라인 통합(run_*.py) | ✅ 검증 | RSS(2h)→분석→중복제거→pending→승인 즉시 게시. run_publish는 폴백 |
| 이미지 공개 호스팅(터널) | ✅ 상시화 | nox-media(8099) + nox-tunnel(quick tunnel, URL 자동 .env 반영) systemd |
| instagrapi 읽기(스크래핑) | ✅ 세션OK | 세션 로그인 성공 |
| instagrapi 쓰기(게시/스토리) | ❌ 차단 | IP/기기 체크포인트 → Graph로 대체 |
| **Graph API 게시** | ✅ 검증 | 실게시 성공 (p/DaS6LEmAdfy). @nox_yonsei user_id 17841445164026258 |

---

## 2. 자격증명 현황 (값은 .env 참조)

| 변수 | 상태 | 메모 |
|---|---|---|
| `GEMINI_API_KEY` | ✅ | 유료 크레딧 활성. 키 형식 `AQ.…`(신형) |
| `GEMINI_TEXT_MODEL` | ✅ | gemini-2.5-flash |
| `GEMINI_IMAGE_MODEL` | ✅ | gemini-2.5-flash-image |
| `DISCORD_BOT_TOKEN` | ✅ | 봇 상시구동 중 |
| `DISCORD_CHANNEL_ID` | ✅ | 웹훅에서 자동 조회함 |
| `DISCORD_APPROVER_IDS` | ✅ | 소유자 ID로 잠금 |
| `DISCORD_WEBHOOK_URL` | ✅ | 보조 알림용 |
| `INSTAGRAM_USERNAME/PASSWORD` | ✅ | @nox_yonsei. 단, 비번 로그인은 기기차단됨 |
| `INSTAGRAM_SESSIONID` | ✅ | 브라우저 쿠키. 읽기 로그인용(쓰기는 차단) |
| `PUBLIC_MEDIA_BASE_URL` | 🟡 | 현재 quick tunnel URL(재시작 시 변경) |
| `INSTAGRAM_GRAPH_TOKEN` | ✅ | IGAA…(Instagram Login, ~60일). refresh_token.py로 갱신 |
| `INSTAGRAM_BUSINESS_ACCOUNT_ID` | ✅ | 17841445164026258 (토큰으로 자동조회) |
| `POST_BACKEND` | ✅ | graph 로 설정됨 |
| `IMGUR_CLIENT_ID` | ⏭️ | Imgur 실패 → 터널로 대체(미사용) |

---

## 3. 인프라 / 상시 프로세스

### systemd 유저 서비스
- **`nox-bot.service`** — Discord 승인 봇. `active` + `enabled` + linger.
  - 파일: `~/.config/systemd/user/nox-bot.service`
  - 5분마다 DB의 pending 폴링 → 버튼 알림. 버튼 클릭 → 승인/거절.
  - 로그: `logs/bot.log` (`PYTHONUNBUFFERED=1`)

### cron (활성 3 / 주석 1)
- `crontab -e` 의 "nox-bot 스케줄" 블록 (절대경로, KST). **활성:**
  - `0 */2` run_rss.py ✅ **(2시간마다 — 알람 폭주 방지로 */30 에서 변경)**. 실행당 최대 신규 enqueue MAX_ITEMS_PER_RUN=5건
  - `0 8,12,18,21` run_publish.py ✅ **(폴백 배치)** — 보통은 승인 클릭 즉시 게시되므로, 그때 실패해 approved 로 남은 건만 재시도
  - `0 4 * * 1` refresh_token.py ✅
  - `0 * * * *` run_instagram.py — **주석(비활성)**, 필요 시 `#` 해제
- 기존 사용자 cron(버스예약·rclone)은 보존됨.

### 이미지 호스팅 (systemd 상시화 완료)
- **`nox-media.service`** — `python -m http.server 8099 --bind 127.0.0.1 --directory media`
- **`nox-tunnel.service`** — `tunnel_run.py`가 cloudflared quick tunnel 실행 + 발급 URL을 `PUBLIC_MEDIA_BASE_URL`에 자동 기록. 로그 `logs/tunnel.log`.
  - ⚠️ quick tunnel URL은 재시작마다 바뀌지만 `tunnel_run.py`가 자동 갱신하므로 수동 개입 불필요.
  - 인스타는 게시 시점에 이미지를 가져가므로, 이미 올라간 게시물은 URL이 바뀌어도 유지됨.
  - (선택) 고정 URL 원하면 named tunnel(CF 계정+도메인)로 업그레이드.

---

## 4. 주요 의사결정 (스펙 대비 변경)

| 항목 | 스펙 | 실제 | 이유 |
|---|---|---|---|
| 스케줄러 | n8n | cron | 미설치·과함 |
| 승인 | 웹훅 URL 클릭 | Discord 봇 버튼 | 터널 불필요, UX↑ |
| Gemini SDK | google-generativeai | google-genai | 구 SDK 폐기 |
| 분석모델 | gemini-2.0-flash | gemini-2.5-flash | 최신 |
| 이미지 | imagen-3.0 REST | gemini-2.5-flash-image | 최신, SDK |
| IG 공식 | graph.facebook+페이지 | graph.instagram(Login) | 페이지 불필요 |
| 상시구동 | pm2 | systemd user | 네이티브 |
| 피드 게시 | — | **Graph 우선** | instagrapi 쓰기 차단됨 |

---

## 5. 알려진 이슈

1. **instagrapi 쓰기 차단** — @nox_yonsei 게시/스토리 업로드가 라즈베리파이 IP에서 `TooManyRedirects`(로그인 리다이렉트 루프)로 막힘. 인스타 안티봇 체크포인트. → **피드 게시는 Graph API로 전환.** 읽기(스크래핑)는 세션으로 동작.
2. **quick tunnel URL 가변** — 재시작 시 `PUBLIC_MEDIA_BASE_URL` 재설정 필요. named tunnel로 업그레이드 권장.
3. **이미지 생성 간헐 실패** — 안전필터로 이미지 데이터 미반환 시 폴백 카드로 처리됨(정상 동작).
4. **Graph 토큰 만료** — ~60일. `refresh_token.py` 주간 cron으로 갱신(토큰 발급 후 활성화).

---

## 6. 운영 런북 (자주 쓰는 명령)

```bash
cd ~/nox-bot

# 봇 관리
systemctl --user status nox-bot          # 상태
systemctl --user restart nox-bot         # 재시작
journalctl --user -u nox-bot -f          # 실시간 로그
tail -f logs/bot.log                     # 앱 로그

# 파이프라인 수동 실행
.venv/bin/python run_rss.py              # 수집→분석→이미지→카드→pending
.venv/bin/python run_publish.py          # 승인건 게시
.venv/bin/python refresh_token.py        # Graph 토큰 갱신

# 모듈 단독 테스트
.venv/bin/python scrapers/rss.py
.venv/bin/python processors/gemini_vision.py
.venv/bin/python processors/imagen.py
.venv/bin/python processors/card_maker.py

# DB 확인
.venv/bin/python -c "import db; print(db.get_pending())"

# 뉴스 로그 확인 (사람용, 일별)
cat logs/collected-$(date +%F).md      # 오늘 수집·중복처리 내역
cat logs/approved-$(date +%F).md       # 오늘 승인 내역

# cron 편집 (nox 블록 # 해제)
crontab -e

# 터널/파일서버 (임시 수동)
cat logs/tunnel.log | grep trycloudflare   # 현재 URL 확인
kill $(cat /tmp/nox_tunnel.pid) $(cat /tmp/nox_media.pid)   # 중지
```

---

## 7. 다음 할 일 (TODO)

- [x] Graph API: 토큰 + Business ID 발급 (Meta 앱, Instagram 테스터 수락으로 role 해결)
- [x] `POST_BACKEND=graph` 전환 후 실게시 검증 (p/DaS6LEmAdfy)
- [x] 파일서버·터널 systemd 서비스화 (nox-media, nox-tunnel, URL 자동 .env 반영)
- [x] cron 활성화 (run_rss 0 */2, run_publish 08/12/18/21, refresh_token 월04:00 — run_instagram만 주석)
- [x] 승인 즉시 게시 흐름 + 내용 중복제거 + 뉴스 로그 (2026-07-03)
- [ ] (선택) 고정 URL 필요 시 named tunnel(CF 계정+도메인) 업그레이드
- [ ] (선택) instagrapi 스토리는 차단 이슈로 보류
- [ ] (관찰) `dedup_key` 의 연도 표기가 간혹 부정확(모델 환각) — 사건 식별엔 무해하나 확인 시 프롬프트 보강

### 카드 텍스트 = 한국어 (2026-07-03 변경)
- Gemini 분석 출력에 `card_title`(짧은 한국어 헤드라인, 외국 인명/팀명 한글표기) 추가.
- `pipeline.py`가 카드 오버레이·DB `title`(→디스코드 알림)에 영문 원제 대신 `card_title` 사용.
- 원문 링크는 `source_url`에 보존. 타겟=연세대 한국 학생.

### 이미지 스타일 = 사실적·내용연관 (2026-07-03 변경)
- 기존 "abstract/neon 디지털아트" → **사실적 시네마틱 모터스포츠 사진** 스타일로 변경.
- `gemini_vision` imagen_prompt 지침: 뉴스 실제 상황(팀컬러 차량·장소·동작·분위기) 구체 묘사, 헬멧 착용, 로고·텍스트·실존얼굴 배제.
- `imagen.py` `STYLE_SUFFIX` 개편 + `IMAGE_STYLE_SUFFIX` env 로 튜닝 가능.
- ⚠️ 트레이드오프: 사실적일수록 모델이 팀명/스폰서 유사 로고·깨진 텍스트를 넣기도 함(팬 계정엔 대체로 무방). 완전 오리지널 원하면 스타일을 일러스트 쪽으로 다시 조정.

### 캡션 품질 개선 = 본문 활용 + 정돈된 톤 (2026-07-03)
- **문제**: 캡션이 구어체·정보 빈약. 원인은 Gemini에 RSS `summary`(2문장 티저, ~335자)만 넣었기 때문.
- **핵심 발견**: 다수 WordPress 계열 피드가 `content:encoded`에 **기사 전문(수천 자)**을 이미 제공. 이를 버리고 있었음.
- **수정**:
  - `scrapers/rss.py` `_extract_text()` — content:encoded(본문) 우선 사용, 없으면 summary 폴백. 본문 상한 `BODY_MAX_LEN=2800`. WordPress 말미 보일러플레이트("The post … appeared first on …") 제거.
  - `gemini_vision` caption 지침 개편 — **정보 전달 우선**(누가·무엇·수치·발언 요지, 본문 사실만), **정돈된 존댓말**, 과한 구어체·수사의문문·이모지 지양, 200~300자.
  - **문단 구분(가독성)**: 리드 1문장 → 빈 줄 → 본문 1~2문단 → 빈 줄 → 해시태그. 블록 사이는 `\n\n`. Graph API caption 이 줄바꿈 보존 → 인스타에서 문단으로 렌더.
  - ⚠️ 인스타 Graph API는 **게시 후 캡션 수정 엔드포인트가 없음** → 이미 올라간 글의 캡션 교정은 앱에서 수동, 또는 삭제 후 재게시.
- 검증(르클레르 기사): 입력 335→2,800자, 캡션이 오스트리아 8위·브레이크 공급사 교체·차량 개선 등 실제 맥락 포함으로 개선.
- ⚠️ 본문이 없는 일부 피드(요약만 제공)는 여전히 티저 기반 — 이 경우만 정보량 제한.

### RSS 소스 확장 (2026-07-03)
- 기존 5개(1개 고장) → **검증된 17개**로 확장 (`scrapers/rss.py` FEEDS). 저널리스트 리서치 에이전트가 feedparser로 작동 확인.
- 구성: 해외 F1 매체 11 (autosport, motorsport, racefans, crash, planetf1, f1i, motorsportweek, gpfans, skysports_f1, bbc_f1, espn_f1) + 공식 2 (f1_official, fia) + 애그리게이터 1 (gnews_f1) + **한국어 3** (autoracing_f1=F1전용, autoracing_all, gnews_ko_f1).
- 깨진 the-race 제거. reddit/youtube는 뉴스+이미지 파이프라인에 부적합해 제외.
- 볼륨 참고: 실행당 후보 ~170건이지만 `MAX_ITEMS_PER_RUN=5`로 처리 상한. 백로그는 시간 두고 소진(미처리분은 mark_seen 안 함). 알림이 많으면 상한↓ 또는 실행주기↑.

### 승인 즉시 게시 (비용 최적화, 2026-07-03)
- **이미지 생성은 승인 후에만**. `pipeline`은 `imagen_prompt`만 저장(디스코드 미리보기는 원본 썸네일), 승인 시 생성.
- **Discord 승인 버튼 클릭 → 즉시 게시**: `_resolve`가 `interaction.response.edit_message`로 3초 내 "게시 중…" 응답(버튼 제거) 후, `asyncio.to_thread`로 `publisher_core.produce_and_publish`(이미지→카드→Graph 게시→mark_posted) 실행, 완료되면 메시지에 permalink/오류 반영.
  - 게시 실패 시 status는 **approved 유지** → `run_publish` cron(08/12/18/21)이 재시도(폴백).
- `publisher_core.produce_and_publish(item)` → `{ok, media_id, permalink, error}`. `run_publish.py`도 이 함수 사용(중복 로직 제거).

### 내용 중복제거 + 뉴스 로그 (2026-07-03 추가)
- **문제**: 확장된 17개 RSS에서 같은 사건을 여러 매체가 보도 → URL이 달라 별개 승인 알람 폭주.
- **해결**: URL 단위 중복(`seen_items`)에 더해 **내용(사건) 단위 중복제거** 도입.
  - `gemini_vision.analyze()`가 `dedup_key`(정규화 영어 사건 슬러그, 예 `verstappen-2026-british-gp-win`)를 함께 반환. **한↔영 교차 매체도 같은 키** → 추가 API 비용 없음(기존 분석 호출에 필드만 추가).
  - `pipeline.process_items` 분기(`db.find_active_duplicate`, 기본 창 `DEDUP_WINDOW_DAYS=7`):
    - 신규 → enqueue(디스코드 승인 요청).
    - 이미 **승인/게시**(최근 7일) → **디스코드까지 안 감**(재게시 차단).
    - 아직 미승인 **pending/notified** 중복 → 새 승인 대신 **기존 큐 항목에 출처 URL 덧붙임**(`db.append_source`, `extra_sources` JSON) + `needs_update=1`.
  - 디스코드 봇 `poll_pending`이 `needs_update` 항목의 기존 메시지를 fetch해 **출처 링크 목록 embed를 갱신**(`discord_message_id` 저장 활용). embed "원문 링크(N)"에 모든 매체 링크 나열.
  - `MAX_ITEMS_PER_RUN` 상한은 **신규 enqueue 건수** 기준(병합/스킵은 미포함).
- **읽기용 로그**(`newslog.py`, DB와 별개 사람용):
  - `logs/collected-YYYY-MM-DD.md` — 수집·분석된 모든 항목 + 결정(NEW/MERGED→#id/DUP-POSTED/DUP-QUEUED/LOW-IMP).
  - `logs/approved-YYYY-MM-DD.md` — 승인된 항목 + 모든 출처 URL + 승인자.
- 관련 컬럼(post_queue): `dedup_key`, `extra_sources`, `discord_message_id`, `needs_update` (init_db 마이그레이션 자동).

### Graph API 운영 메모
- 게시 흐름: 카드 → 터널 공개URL → graph.instagram.com/{uid}/media → media_publish. 인스타가 게시 시점에 이미지를 가져가므로 이후 터널이 꺼져도 게시물 유지.
- 피드 삭제 엔드포인트 없음 → 삭제는 인스타 앱에서 수동.
- 토큰 ~60일 만료 → refresh_token.py 주간 cron 필요.
