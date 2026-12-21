"""Instagram Graph API 피드 포스팅 (Instagram Login, graph.instagram.com).

게시 흐름:
1. 로컬 이미지를 '공개 URL' 로 노출 (Supabase Storage 우선 → self-host 터널 → Imgur 순, 각 URL은 이미지로 열리는지 검증)
2. POST /{ig-user-id}/media          → 컨테이너 생성 (image_url, caption)
3. 잠시 대기
4. POST /{ig-user-id}/media_publish  → 퍼블리시

Graph 이미지 제약: JPEG, ≤8MB, 종횡비 4:5~1.91:1 (1080x1080 OK).

캐러셀(post_carousel): 이미지마다 자식 컨테이너(is_carousel_item, 표지에만 user_tags) →
  부모 컨테이너(media_type=CAROUSEL, children, caption) → status FINISHED 대기 → media_publish.

단독 실행(테스트):
    python3 publishers/graph_api.py <이미지경로> "<캡션>"
    python3 publishers/graph_api.py --dry-run <표지> <슬라이드2> [<슬라이드3>] [--tag 핸들 ...]
        → 캐러셀 컨테이너까지만 만들고 게시하지 않음 (API·user_tags 검증용)
"""
import json
import base64
import os
import sys
import time
from pathlib import Path

import requests
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
load_dotenv(ROOT / ".env")

MEDIA_DIR = ROOT / "media"


def _clean(v: str | None) -> str:
    return v.split("#", 1)[0].strip() if v else ""


API_VERSION = _clean(os.getenv("INSTAGRAM_GRAPH_API_VERSION")) or "v25.0"
GRAPH_HOST = f"https://graph.instagram.com/{API_VERSION}"


# ---------- 이미지 공개 URL 확보 ----------

def _public_url_via_selfhost(image_path: str) -> str | None:
    """PUBLIC_MEDIA_BASE_URL 이 설정되어 있고 파일이 media/ 안에 있으면 공개 URL 구성."""
    base = _clean(os.getenv("PUBLIC_MEDIA_BASE_URL"))
    if not base:
        return None
    p = Path(image_path).resolve()
    try:
        rel = p.relative_to(MEDIA_DIR.resolve())
    except ValueError:
        return None
    return f"{base.rstrip('/')}/{rel.as_posix()}"


def _public_url_via_imgur(image_path: str) -> str | None:
    client_id = _clean(os.getenv("IMGUR_CLIENT_ID"))
    if not client_id:
        return None
    with open(image_path, "rb") as f:
        b64 = base64.b64encode(f.read()).decode()
    try:
        resp = requests.post(
            "https://api.imgur.com/3/image",
            headers={"Authorization": f"Client-ID {client_id}"},
            data={"image": b64, "type": "base64"},
            timeout=30,
        )
        if resp.ok:
            return resp.json()["data"]["link"]
        print(f"[graph] imgur 실패 {resp.status_code}: {resp.text[:200]}", file=sys.stderr)
    except requests.RequestException as e:
        print(f"[graph] imgur 예외: {e}", file=sys.stderr)
    return None


def _public_url_via_supabase(image_path: str) -> str | None:
    """Supabase Storage 공개 버킷에 업로드 (anon 키 + INSERT 전용 정책). 터널 불필요."""
    return upload_to_supabase(image_path, Path(image_path).name)


def supabase_auth_headers(key: str) -> dict:
    """키 형식별 인증 헤더. legacy JWT(eyJ...)는 apikey+Bearer, 새 publishable/secret 키는 apikey 만
    (새 키는 JWT 가 아니라 Bearer 로 보내면 거부될 수 있음)."""
    if key.startswith("eyJ"):
        return {"apikey": key, "Authorization": f"Bearer {key}"}
    return {"apikey": key}


def upload_to_supabase(image_path: str, object_name: str) -> str | None:
    """image_path 를 버킷의 object_name(예: 'card_x.jpg', 'library/<uuid>.png')으로 업로드.

    성공 시 공개 URL, 실패/미설정 시 None. anon 키는 INSERT 만 가능 → 덮어쓰기·삭제 불가.
    """
    base = _clean(os.getenv("SUPABASE_URL")).rstrip("/")
    key = _clean(os.getenv("SUPABASE_ANON_KEY"))
    bucket = _clean(os.getenv("SUPABASE_BUCKET")) or "nox-media"
    if not (base and key):
        return None
    name = object_name
    low = name.lower()
    ctype = ("image/png" if low.endswith(".png") else
             "image/webp" if low.endswith(".webp") else "image/jpeg")
    try:
        with open(image_path, "rb") as f:
            resp = requests.post(
                f"{base}/storage/v1/object/{bucket}/{name}",
                headers={**supabase_auth_headers(key), "Content-Type": ctype},
                data=f.read(), timeout=60,
            )
    except (OSError, requests.RequestException) as e:
        print(f"[graph] supabase 업로드 예외: {e}", file=sys.stderr)
        return None
    # 409 = 같은 이름이 이미 있음(재시도) → 기존 공개 URL 그대로 사용
    if not resp.ok and resp.status_code != 409 and "already exists" not in resp.text:
        print(f"[graph] supabase 업로드 실패 {resp.status_code}: {resp.text[:200]}", file=sys.stderr)
        return None
    return f"{base}/storage/v1/object/public/{bucket}/{name}"


def _is_image_url(url: str) -> bool:
    """공개 URL이 실제로 이미지로 열리는지 확인 (터널이 404/HTML을 돌려주는 경우 걸러냄)."""
    try:
        r = requests.get(url, timeout=15, stream=True)
        ok = r.ok and r.headers.get("content-type", "").startswith("image/")
        r.close()
        if not ok:
            print(f"[graph] 공개 URL 검증 실패 {r.status_code} {r.headers.get('content-type')}: {url}",
                  file=sys.stderr)
        return ok
    except requests.RequestException as e:
        print(f"[graph] 공개 URL 검증 예외: {e}", file=sys.stderr)
        return False


def get_public_url(image_path: str) -> str | None:
    """Supabase → self-host 터널 → Imgur 순으로 시도. 이미지로 열리는 URL만 반환."""
    for fn in (_public_url_via_supabase, _public_url_via_selfhost, _public_url_via_imgur):
        url = fn(image_path)
        if url and _is_image_url(url):
            return url
    return None


# ---------- Graph API 게시 ----------

def post_feed(image_path: str, caption: str) -> str | None:
    """피드에 사진 1장 게시. 성공 시 instagram media id 반환, 실패 시 None."""
    token = _clean(os.getenv("INSTAGRAM_GRAPH_TOKEN"))
    ig_user_id = _clean(os.getenv("INSTAGRAM_BUSINESS_ACCOUNT_ID"))
    if not (token and ig_user_id):
        print("[graph] INSTAGRAM_GRAPH_TOKEN / BUSINESS_ACCOUNT_ID 누락", file=sys.stderr)
        return None

    public_url = get_public_url(image_path)
    if not public_url:
        print("[graph] 공개 이미지 URL 확보 실패 (PUBLIC_MEDIA_BASE_URL 또는 IMGUR_CLIENT_ID 필요)",
              file=sys.stderr)
        return None

    # 1) 컨테이너 생성
    try:
        r1 = requests.post(
            f"{GRAPH_HOST}/{ig_user_id}/media",
            data={"image_url": public_url, "caption": caption, "access_token": token},
            timeout=60,
        )
    except requests.RequestException as e:
        print(f"[graph] 컨테이너 요청 예외: {e}", file=sys.stderr)
        return None
    if not r1.ok:
        print(f"[graph] 컨테이너 생성 실패 {r1.status_code}: {r1.text[:300]}", file=sys.stderr)
        return None
    creation_id = r1.json().get("id")

    time.sleep(3)  # 컨테이너 처리 대기

    # 2) 퍼블리시
    try:
        r2 = requests.post(
            f"{GRAPH_HOST}/{ig_user_id}/media_publish",
            data={"creation_id": creation_id, "access_token": token},
            timeout=60,
        )
    except requests.RequestException as e:
        print(f"[graph] 퍼블리시 예외: {e}", file=sys.stderr)
        return None
    if not r2.ok:
        print(f"[graph] 퍼블리시 실패 {r2.status_code}: {r2.text[:300]}", file=sys.stderr)
        return None
    return r2.json().get("id")


def _creds() -> tuple[str, str] | None:
    token = _clean(os.getenv("INSTAGRAM_GRAPH_TOKEN"))
    ig_user_id = _clean(os.getenv("INSTAGRAM_BUSINESS_ACCOUNT_ID"))
    if not (token and ig_user_id):
        print("[graph] INSTAGRAM_GRAPH_TOKEN / BUSINESS_ACCOUNT_ID 누락", file=sys.stderr)
        return None
    return token, ig_user_id


def _create_container(ig_user_id: str, token: str, data: dict, label: str) -> str | None:
    try:
        r = requests.post(f"{GRAPH_HOST}/{ig_user_id}/media",
                          data={**data, "access_token": token}, timeout=60)
    except requests.RequestException as e:
        print(f"[graph] {label} 컨테이너 요청 예외: {e}", file=sys.stderr)
        return None
    if not r.ok:
        print(f"[graph] {label} 컨테이너 생성 실패 {r.status_code}: {r.text[:300]}", file=sys.stderr)
        return None
    return r.json().get("id")


def _wait_finished(container_id: str, token: str, timeout_s: int = 60) -> bool:
    """컨테이너 status_code 가 FINISHED 가 될 때까지 폴링. ERROR/EXPIRED 면 False."""
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        try:
            r = requests.get(f"{GRAPH_HOST}/{container_id}",
                             params={"fields": "status_code,status", "access_token": token},
                             timeout=20)
            if r.ok:
                st = r.json().get("status_code")
                if st == "FINISHED":
                    return True
                if st in ("ERROR", "EXPIRED"):
                    print(f"[graph] 컨테이너 {container_id} 상태 {st}: {r.json().get('status')}",
                          file=sys.stderr)
                    return False
        except requests.RequestException:
            pass
        time.sleep(3)
    print(f"[graph] 컨테이너 {container_id} 처리 대기 시간 초과", file=sys.stderr)
    return False


def _tag_positions(handles: list[str]) -> list[dict]:
    """사진 태그 좌표 — 표지 하단 제목 영역 위쪽에 가로로 고르게 분산 (0~1 비율)."""
    n = len(handles)
    return [{"username": h, "x": round((i + 1) / (n + 1), 3), "y": 0.62}
            for i, h in enumerate(handles)]


def post_carousel(image_paths: list[str], caption: str, user_tags: list[str] | None = None,
                  dry_run: bool = False) -> str | None:
    """캐러셀(2~10장) 게시. 표지(첫 장)에 user_tags(IG 핸들) 사진 태그.

    user_tags 때문에 표지 컨테이너가 실패하면 태그 없이 1회 재시도.
    성공 시 media id, 실패 시 None. dry_run 이면 부모 컨테이너 id 를 반환하고 게시하지 않음.
    """
    creds = _creds()
    if not creds:
        return None
    token, ig_user_id = creds
    paths = image_paths[:10]
    if len(paths) < 2:
        print("[graph] 캐러셀은 2장 이상 필요", file=sys.stderr)
        return None
    tags = [h.lstrip("@") for h in (user_tags or []) if h][:20]

    children: list[str] = []
    for i, path in enumerate(paths):
        url = get_public_url(path)
        if not url:
            print(f"[graph] 캐러셀 {i + 1}장 공개 URL 확보 실패: {path}", file=sys.stderr)
            return None
        data = {"image_url": url, "is_carousel_item": "true"}
        cid = None
        if i == 0 and tags:
            cid = _create_container(ig_user_id, token,
                                    {**data, "user_tags": json.dumps(_tag_positions(tags))},
                                    "캐러셀 표지(태그)")
            if not cid:
                print("[graph] 사진 태그 포함 실패 → 태그 없이 재시도", file=sys.stderr)
        if not cid:
            cid = _create_container(ig_user_id, token, data, f"캐러셀 {i + 1}장")
        if not cid:
            return None
        children.append(cid)

    for cid in children:
        if not _wait_finished(cid, token):
            return None

    parent = _create_container(ig_user_id, token,
                               {"media_type": "CAROUSEL", "children": ",".join(children),
                                "caption": caption}, "캐러셀 부모")
    if not parent or not _wait_finished(parent, token):
        return None
    if dry_run:
        print(f"[graph] dry-run: 부모 컨테이너 {parent} 준비 완료 (게시 안 함)", file=sys.stderr)
        return parent

    try:
        r = requests.post(f"{GRAPH_HOST}/{ig_user_id}/media_publish",
                          data={"creation_id": parent, "access_token": token}, timeout=60)
    except requests.RequestException as e:
        print(f"[graph] 캐러셀 퍼블리시 예외: {e}", file=sys.stderr)
        return None
    if not r.ok:
        print(f"[graph] 캐러셀 퍼블리시 실패 {r.status_code}: {r.text[:300]}", file=sys.stderr)
        return None
    return r.json().get("id")


def get_permalink(media_id: str) -> str | None:
    """게시된 미디어의 permalink 조회 (실패 시 None)."""
    token = _clean(os.getenv("INSTAGRAM_GRAPH_TOKEN"))
    if not (token and media_id):
        return None
    try:
        r = requests.get(f"{GRAPH_HOST}/{media_id}",
                         params={"fields": "permalink", "access_token": token}, timeout=20)
        if r.ok:
            return r.json().get("permalink")
    except requests.RequestException:
        pass
    return None


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--dry-run":
        args = sys.argv[2:]
        tags = args[args.index("--tag") + 1:] if "--tag" in args else []
        imgs = args[:args.index("--tag")] if "--tag" in args else args
        cid = post_carousel(imgs, "매연 캐러셀 dry-run #F1 #매연", tags, dry_run=True)
        print(f"dry-run {'성공 container=' + cid if cid else '실패'}")
        sys.exit(0 if cid else 1)
    if len(sys.argv) < 2:
        print('사용법: python3 publishers/graph_api.py <이미지경로> "<캡션>"')
        sys.exit(1)
    path = sys.argv[1]
    cap = sys.argv[2] if len(sys.argv) > 2 else "매연 테스트 게시 #F1 #매연"
    print(f"공개 URL: {get_public_url(path)}")
    mid = post_feed(path, cap)
    print(f"게시 {'성공 id=' + mid if mid else '실패'}")
