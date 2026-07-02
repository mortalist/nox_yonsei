# 매연 Instagram 자동화 봇 — 구현 프롬프트 (Raspberry Pi용)

> ⚠️ **이 문서는 최초 스펙(원본 프롬프트)이며, 실제 구현과 다릅니다.**
> 구현 과정에서 아키텍처·라이브러리·플로우가 크게 바뀌었습니다(n8n→cron, 웹훅→Discord 버튼,
> Imagen 3 "디지털 아트"→gemini-2.5-flash-image "사실적", 수집 시 전량 생성→**승인된 건만 생성**,
> URL 중복제거→사건 단위 중복제거+출처 병합, 30분→2시간 주기 등).
> **현재 코드플로우·구조는 [`README.md`](README.md), 실운영 현황은 [`SETUP_STATUS.md`](SETUP_STATUS.md) 를 보세요.**
> 이 파일은 최초 의도의 역사적 기록으로만 보존합니다.

---

아래 내용을 라즈베리파이의 Claude에게 그대로 붙여넣으세요.

---

## 붙여넣기 시작 ↓

나는 연세대 F1/모터스포츠 동아리 "매연"의 Instagram 계정 자동화 봇을 구현하려고 한다.
모든 파일을 `~/nox-bot/` 에 생성해줘.

---

## 프로젝트 개요

**목표**: F1 뉴스 RSS + Instagram 공식 계정 스크래핑 → Gemini Vision 분석 → 디지털 아트 이미지 생성 → 한국어 캡션 생성 → Discord 승인 알림 → Instagram 자동 포스팅

**핵심 플로우**:
1. RSS 피드 + instagrapi로 F1 콘텐츠 수집 (30분/1시간 주기)
2. Gemini Vision으로 이미지 분석 → 내용 추출
3. Imagen 3으로 디지털 아트 스타일 이미지 생성 (저작권 없는 원본)
4. Gemini로 한국어 캡션 + 해시태그 생성
5. 중요도 점수 4 미만은 자동 스킵
6. Discord Webhook으로 승인 요청 알림 발송 (이미지 미리보기 포함)
7. 사용자가 Approve/Reject URL 클릭
8. 승인된 경우만 Instagram Graph API로 포스팅

**n8n**: 전체 오케스트레이션 담당 (스케줄링, Discord 알림, 승인 플로우)
**Python 스크립트**: n8n에서 Execute Command로 호출 (instagrapi, Imagen, Pillow)

---

## 환경 전제조건

- Raspberry Pi (Python 3.11+, Node.js v22 설치됨)
- n8n 설치됨 (`npm install -g n8n`)
- Cloudflare Tunnel 설정됨 (외부 Webhook 수신용)
- 아래 API 키/계정 정보 준비됨

---

## 환경 변수 (.env)

`~/nox-bot/.env` 파일:

```
GEMINI_API_KEY=                        # Google AI Studio에서 발급
INSTAGRAM_GRAPH_TOKEN=                 # Facebook Developer → 장기 토큰 (60일)
INSTAGRAM_BUSINESS_ACCOUNT_ID=         # Graph API Explorer에서 확인
INSTAGRAM_USERNAME=                    # 매연 Instagram 계정 ID
INSTAGRAM_PASSWORD=                    # 매연 Instagram 비밀번호
DISCORD_WEBHOOK_URL=                   # Discord 채널 웹훅 URL
APPROVE_BASE_URL=                      # Cloudflare Tunnel URL (예: https://nox.example.com)
```

---

## 프로젝트 구조

```
~/nox-bot/
├── .env
├── .env.example
├── requirements.txt
├── db.py                       # SQLite CRUD
├── scrapers/
│   ├── __init__.py
│   ├── rss.py                  # RSS 피드 스크래핑
│   └── instagram.py            # instagrapi 계정 스크래핑
├── processors/
│   ├── __init__.py
│   ├── gemini_vision.py        # Gemini Vision 이미지 분석 + 캡션 생성
│   ├── imagen.py               # Imagen 3 디지털 아트 이미지 생성
│   └── card_maker.py           # Pillow 텍스트 오버레이
├── publishers/
│   ├── __init__.py
│   ├── graph_api.py            # Instagram Graph API 피드 포스팅
│   └── ig_story.py             # instagrapi 스토리/리포스트
├── discord_notify.py           # Discord Webhook 알림
├── media/                      # 다운로드된 미디어 + 생성된 이미지 저장
└── logs/
    └── bot.log
```

---

## 구현할 파일들

### 1. requirements.txt

```
feedparser>=6.0.11
instagrapi>=2.1.2
google-generativeai>=0.8.0
requests>=2.32.0
Pillow>=10.0.0
python-dotenv>=1.0.0
```

---

### 2. db.py

SQLite 기반 큐 시스템. 테이블:
- `seen_items`: 중복 방지 (이미 처리한 아이템 ID 저장)
- `post_queue`: 처리된 아이템 큐 (pending → approved/rejected → posted)
- `posted`: 포스팅 완료 기록

```python
import sqlite3
from datetime import datetime
from pathlib import Path

DB_PATH = Path(__file__).parent / "nox.db"


def get_conn():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    with get_conn() as conn:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS seen_items (
                id TEXT PRIMARY KEY,
                source TEXT NOT NULL,
                seen_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS post_queue (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                item_id TEXT UNIQUE NOT NULL,
                source TEXT NOT NULL,
                source_url TEXT,
                title TEXT,
                summary TEXT,
                original_image_url TEXT,
                generated_image_path TEXT,
                caption TEXT,
                importance INTEGER DEFAULT 5,
                post_type TEXT DEFAULT 'feed',
                status TEXT DEFAULT 'pending',
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS posted (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                queue_id INTEGER,
                instagram_post_id TEXT,
                posted_at TEXT NOT NULL,
                post_type TEXT
            );
        """)


def is_seen(item_id: str) -> bool:
    with get_conn() as conn:
        return conn.execute(
            "SELECT 1 FROM seen_items WHERE id = ?", (item_id,)
        ).fetchone() is not None


def mark_seen(item_id: str, source: str):
    with get_conn() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO seen_items (id, source, seen_at) VALUES (?, ?, ?)",
            (item_id, source, datetime.now().isoformat())
        )


def enqueue(item: dict) -> int:
    with get_conn() as conn:
        cur = conn.execute("""
            INSERT OR IGNORE INTO post_queue
            (item_id, source, source_url, title, summary, original_image_url,
             generated_image_path, caption, importance, post_type, status, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?)
        """, (
            item["item_id"], item["source"], item.get("source_url"),
            item.get("title"), item.get("summary"), item.get("original_image_url"),
            item.get("generated_image_path"), item.get("caption"),
            item.get("importance", 5), item.get("post_type", "feed"),
            datetime.now().isoformat()
        ))
        return cur.lastrowid


def get_pending(limit: int = 5) -> list:
    with get_conn() as conn:
        rows = conn.execute("""
            SELECT * FROM post_queue
            WHERE status = 'pending'
            ORDER BY importance DESC, created_at ASC
            LIMIT ?
        """, (limit,)).fetchall()
        return [dict(r) for r in rows]


def get_by_id(queue_id: int) -> dict | None:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM post_queue WHERE id = ?", (queue_id,)).fetchone()
        return dict(row) if row else None


def update_status(queue_id: int, status: str):
    with get_conn() as conn:
        conn.execute("UPDATE post_queue SET status = ? WHERE id = ?", (status, queue_id))


def get_approved(limit: int = 3) -> list:
    with get_conn() as conn:
        rows = conn.execute("""
            SELECT * FROM post_queue
            WHERE status = 'approved'
            ORDER BY importance DESC, created_at ASC
            LIMIT ?
        """, (limit,)).fetchall()
        return [dict(r) for r in rows]


def mark_posted(queue_id: int, instagram_post_id: str, post_type: str):
    with get_conn() as conn:
        conn.execute("UPDATE post_queue SET status = 'posted' WHERE id = ?", (queue_id,))
        conn.execute("""
            INSERT INTO posted (queue_id, instagram_post_id, posted_at, post_type)
            VALUES (?, ?, ?, ?)
        """, (queue_id, instagram_post_id, datetime.now().isoformat(), post_type))


def get_today_posted_count(post_type: str = "feed") -> int:
    today = datetime.now().strftime("%Y-%m-%d")
    with get_conn() as conn:
        row = conn.execute("""
            SELECT COUNT(*) FROM posted WHERE posted_at LIKE ? AND post_type = ?
        """, (f"{today}%", post_type)).fetchone()
        return row[0]


if __name__ == "__main__":
    init_db()
    print("DB initialized.")
```

---

### 3. scrapers/rss.py

F1 뉴스 RSS 피드 파싱. 모니터링할 피드 목록:
- `https://www.autosport.com/rss/f1/news/`
- `https://www.motorsport.com/rss/f1/news/`
- `https://www.racefans.net/feed/`
- `https://the-race.com/formula-1/feed/`
- `https://www.crash.net/rss/f1`

여기서 리스트는 더 추가될 예정.

각 피드에서 최신 10개 항목 파싱. 이미 처리한 항목은 `db.is_seen()`으로 스킵.

반환 형식:
```python
{
    "item_id": str,       # MD5(link)
    "source": str,        # 피드 이름
    "source_url": str,    # 기사 URL
    "title": str,
    "summary": str,       # HTML 태그 제거, 500자 제한
    "original_image_url": str | None,  # 기사 대표 이미지
    "published": datetime | None,
}
```

이미지 추출 우선순위: `media:content` → `enclosures` → summary 내 `<img>` 태그

구현 후 `python3 scrapers/rss.py` 로 테스트 가능하도록 `if __name__ == "__main__":` 블록 추가.

---

### 4. scrapers/instagram.py

instagrapi로 F1 관련 Instagram 계정 최신 포스트 스크래핑.

모니터링 계정 목록:
```python
ACCOUNTS = [
    "f1", "fia", "mercedesamgf1", "redbullracing",
    "scuderiaferrari", "mclaren", "astonmartinf1",
    "lewishamilton", "maxverstappen1", "charles_leclerc",
]
```

- 세션 파일: `~/nox-bot/ig_session.json` (재로그인 최소화)
- 각 계정당 최신 5개 포스트 확인
- 미디어 다운로드: `media/` 폴더에 저장
- 반환: rss.py와 동일한 형식 (item_id = `ig_{media.pk}`)

구현 후 `python3 scrapers/instagram.py` 로 테스트 가능하도록 `if __name__ == "__main__":` 블록 추가.

---

### 5. processors/gemini_vision.py

Gemini Vision API로 이미지 분석 + 한국어 캡션 + 중요도 점수 생성.

**입력**: title, summary, image_url 또는 local_image_path
**출력** (JSON):
```json
{
  "importance": 8,
  "scene_description": "Verstappen, Red Bull RB21, Monaco circuit, podium, sunny",
  "caption": "버스타펜, 모나코 그랑프리 우승! 🏆🇲🇨\n...\n#F1 #포뮬러원 #매연 #Monaco",
  "imagen_prompt": "Formula 1 race car red blue livery, Monaco street circuit, victory, confetti, digital art, neon lights, cinematic, 4K",
  "post_type": "feed"
}
```

**중요도 기준**:
- 9-10: 레이스 결과, 우승, 챔피언십 결정
- 7-8: 예선 결과, 폴포지션, 드라이버 이적/계약
- 5-6: 연습 세션, 팀 업데이트, 차량 업그레이드
- 3-4: 일반 뉴스, 인터뷰
- 1-2: 홍보성 콘텐츠

**캡션 스타일**: 매연 동아리 팬 감성 (열정적이고 친근하게, 한국어 + 영어 혼용 가능), 150-200자, 해시태그 3-5개 끝에 추가 (#F1 #포뮬러원 #매연 + 관련 태그)

**Gemini 모델**: `gemini-2.0-flash`

응답에서 JSON만 파싱 (```json ... ``` 블록 처리 포함).

구현 후 `python3 processors/gemini_vision.py` 로 테스트 가능하도록 `if __name__ == "__main__":` 블록 추가 (샘플 텍스트로 테스트).

---

### 6. processors/imagen.py

Imagen 3으로 디지털 아트 스타일 이미지 생성.

**모델**: `imagen-3.0-generate-002` (Vertex AI) 또는 Gemini API의 이미지 생성 엔드포인트
- Gemini API: `https://generativelanguage.googleapis.com/v1beta/models/imagen-3.0-generate-002:predict`

**프롬프트 구조**:
```
{scene_description from gemini_vision} + 
", digital art style, abstract, neon colors, dark background, 
cinematic lighting, Formula 1 themed, high quality, 4K, 
no text, no logos, no faces"
```

**출력**: 생성된 이미지를 `media/generated_{timestamp}.jpg`로 저장, 경로 반환

**에러 처리**: Imagen API 실패 시 `None` 반환 (이후 Pillow로 단순 카드 생성으로 폴백)

구현 후 `python3 processors/imagen.py` 로 테스트 가능하도록 `if __name__ == "__main__":` 블록 추가.

---

### 7. processors/card_maker.py

Pillow로 최종 Instagram 포스팅용 이미지 제작.

**입력**: generated_image_path, caption (첫 2줄만), title

**출력 이미지 스펙**:
- 크기: 1080×1080 (Instagram 정방형)
- 생성 이미지를 배경으로 전체 채움 (cover fit)
- 하단 그라디언트 오버레이 (검정 반투명, 텍스트 가독성)
- 매연 로고 텍스트: 우상단 "매연 🏎️" (흰색, 굵게)
- 제목 텍스트: 하단 중앙 (흰색, 굵게, 최대 2줄)
- 폰트: 시스템 폰트 또는 `NanumGothicBold.ttf` (한국어 지원)

**폴백**: generated_image_path가 None이면 검정 배경 + 레드 액센트 단색 카드 생성

출력: `media/card_{timestamp}.jpg`로 저장, 경로 반환

---

### 8. discord_notify.py

Discord Webhook으로 승인 요청 알림 발송.

**Discord Embed 형식**:
```
🏎️ [매연 봇] 포스팅 승인 요청

제목: {title}
중요도: {importance}/10
출처: {source}

캡션 미리보기:
{caption 앞 100자}...

[이미지 첨부: card 이미지]

✅ 승인: {APPROVE_BASE_URL}/approve?id={queue_id}&token={token}
❌ 거절: {APPROVE_BASE_URL}/reject?id={queue_id}&token={token}

⏳ 24시간 내 응답 없으면 자동 스킵
```

- 이미지는 Discord `files` 멀티파트로 첨부 (embed image는 외부 URL 필요 없음)
- token: `secrets.token_urlsafe(16)` — DB에 함께 저장 (보안)
- 함수: `send_approval_request(queue_id: int, item: dict) -> bool`

---

### 9. publishers/graph_api.py

Instagram Graph API로 피드 포스팅.

**포스팅 흐름**:
1. 이미지를 공개 URL로 업로드해야 함 → Cloudflare Tunnel을 통해 로컬 파일 서빙 OR Imgur API 무료 업로드 사용
2. `POST /{account_id}/media` — 컨테이너 생성
3. 2초 대기
4. `POST /{account_id}/media_publish` — 퍼블리시

**이미지 공개 URL 해결책**: 
- 심플한 방법: Python `http.server`로 `media/` 폴더를 Cloudflare Tunnel 통해 서빙
- 또는 Imgur API (무료, 계정 불필요): `https://api.imgur.com/3/image` 에 base64로 업로드 → public URL 획득

Imgur 방식 추천 (별도 서버 불필요):
```python
def upload_to_imgur(image_path: str) -> str | None:
    with open(image_path, "rb") as f:
        b64 = base64.b64encode(f.read()).decode()
    resp = requests.post(
        "https://api.imgur.com/3/image",
        headers={"Authorization": "Client-ID YOUR_IMGUR_CLIENT_ID"},
        json={"image": b64, "type": "base64"}
    )
    return resp.json()["data"]["link"] if resp.ok else None
```

환경변수에 `IMGUR_CLIENT_ID` 추가 필요.

---

### 10. publishers/ig_story.py

instagrapi로 스토리 포스팅 (Graph API 불가).

```python
def post_story(image_path: str) -> bool:
    cl = get_instagram_client()
    cl.photo_upload_to_story(image_path)
    return True
```

`get_instagram_client()`: ig_session.json 로드 → 로그인 → 세션 저장 (scrapers/instagram.py와 공유)

---

### 11. n8n 워크플로우 설명

n8n에서 아래 5개 워크플로우를 직접 UI로 만들어야 함. 각 워크플로우의 노드 구성:

**워크플로우 1: RSS Scraper (30분마다)**
```
Schedule Trigger (*/30 * * * *)
→ Execute Command: python3 ~/projects/maeyeon-bot/run_rss.py
→ IF: stdout에 "queued" 포함 시 → 로그 기록
```

**워크플로우 2: Instagram Scraper (1시간마다)**
```
Schedule Trigger (0 * * * *)
→ Execute Command: python3 ~/projects/maeyeon-bot/run_instagram.py
→ 로그 기록
```

**워크플로우 3: Approval Notifier (15분마다)**
```
Schedule Trigger (*/15 * * * *)
→ Execute Command: python3 ~/projects/maeyeon-bot/run_notify.py
→ 로그 기록
```

**워크플로우 4: Approval Handler (Webhook)**
```
Webhook Trigger: GET /approve 또는 /reject
→ Execute Command: python3 ~/projects/maeyeon-bot/run_approve.py --id={{query.id}} --action={{query.action}} --token={{query.token}}
→ Respond to Webhook: "✅ 승인되었습니다" 또는 "❌ 거절되었습니다"
```

**워크플로우 5: Publisher (08/12/18/21시 KST)**
```
Schedule Trigger (0 8,12,18,21 * * * Asia/Seoul)
→ Execute Command: python3 ~/projects/maeyeon-bot/run_publish.py
→ 로그 기록
```

---

### 12. 실행 스크립트들 (n8n에서 호출)

**run_rss.py**: RSS 스크래핑 → Gemini 분석 → Imagen 이미지 생성 → card_maker → DB enqueue

**run_instagram.py**: instagrapi 스크래핑 → Gemini 분석 → Imagen 이미지 생성 → card_maker → DB enqueue

**run_notify.py**: DB pending 항목 조회 → Discord 알림 발송 → status를 'notified'로 업데이트

**run_approve.py**: CLI 인자(--id, --action, --token) 파싱 → token 검증 → status 업데이트 (approved/rejected)

**run_publish.py**: DB approved 항목 조회 → Graph API 포스팅 → mark_posted → 하루 최대 5개 제한

각 스크립트는 `~/projects/maeyeon-bot/` 에서 `python3 run_xxx.py` 로 독립 실행 가능해야 함.

---

## 구현 순서

1. `requirements.txt` + `db.py` 작성 → `python3 db.py` 테스트
2. `scrapers/rss.py` 작성 → `python3 scrapers/rss.py` 테스트
3. `processors/gemini_vision.py` 작성 → 테스트
4. `processors/imagen.py` 작성 → 테스트
5. `processors/card_maker.py` 작성 → 테스트
6. `discord_notify.py` 작성 → 테스트
7. `publishers/graph_api.py` 작성 → 테스트
8. `scrapers/instagram.py` 작성 → 테스트
9. `publishers/ig_story.py` 작성 → 테스트
10. `run_rss.py`, `run_instagram.py`, `run_notify.py`, `run_approve.py`, `run_publish.py` 작성
11. 전체 통합 테스트 (`python3 run_rss.py` → Discord 알림 확인 → 승인 URL 클릭 → `python3 run_publish.py`)
12. n8n 워크플로우 5개 설정

---

## 추가 환경 설정

**PM2로 n8n 데몬화**:
```bash
npm install -g pm2
pm2 start n8n --name n8n
pm2 startup
pm2 save
```

**Python 가상환경**:
```bash
cd ~/projects/maeyeon-bot
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
```

**미디어 폴더 생성**:
```bash
mkdir -p ~/projects/maeyeon-bot/media
mkdir -p ~/projects/maeyeon-bot/logs
```

**crontab 백업 (n8n 대신 직접 cron 쓸 경우)**:
```
*/30 * * * * cd ~/projects/maeyeon-bot && source venv/bin/activate && python3 run_rss.py >> logs/bot.log 2>&1
0 * * * * cd ~/projects/maeyeon-bot && source venv/bin/activate && python3 run_instagram.py >> logs/bot.log 2>&1
*/15 * * * * cd ~/projects/maeyeon-bot && source venv/bin/activate && python3 run_notify.py >> logs/bot.log 2>&1
0 8,12,18,21 * * * cd ~/projects/maeyeon-bot && source venv/bin/activate && TZ=Asia/Seoul python3 run_publish.py >> logs/bot.log 2>&1
```

---

## 붙여넣기 끝 ↑

---

## 메모 (나만 보는 것)

- Imgur Client ID: developers.imgur.com 에서 무료 발급 (로그인 없이 이미지 업로드 가능)
- Instagram Graph API 토큰은 60일마다 갱신 필요 → 나중에 자동 갱신 스크립트 추가 예정
- instagrapi 사용은 Instagram ToS 위반이므로 매연 계정 IP 차단 위험 있음 → 무리하게 많이 스크래핑 금지 (1시간 1회로 제한)
