"""저장소 정리 (cron 권장: 매일 1회). 기본은 dry-run, 실제 삭제는 --apply.

1) 게시용 카드(Supabase 버킷 루트): 게시(posted) 후 CLEANUP_CARD_DAYS(7)일 지난 것 삭제
2) 로컬 media/: generated_*/card_*/slide_* 중 CLEANUP_LOCAL_DAYS(30)일 지났고, 게시 전 항목이 참조하지 않는 것 삭제
3) 소재 라이브러리:
   - 승인(approved)된 삭제 배치(Discord 에서 🗑️ 삭제 승인) 실행: 버킷 → 로컬 → DB 순
   - 새 삭제 후보 선정(고정 아님 + CLEANUP_LIB_DAYS(90)일 미사용, 또는 LIBRARY_MAX(200)장 초과 시
     오래된 순) → 배치 생성. 자동 삭제하지 않고 봇이 Discord 로 승인 요청을 보낸다.

버킷 삭제는 SUPABASE_SERVICE_KEY 가 필요하다 (anon 은 INSERT 전용). 이 키는 이 스크립트에서만 읽는다.
키가 없으면 버킷 삭제는 건너뛰고(= DB/로컬도 유지) 경고만 출력한다.

사용:
    .venv/bin/python cleanup.py            # dry-run: 대상만 출력
    .venv/bin/python cleanup.py --apply    # 실제 삭제/배치 생성
"""
import argparse
import json
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path

import requests
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
load_dotenv(ROOT / ".env")

import db  # noqa: E402
from publishers.graph_api import supabase_auth_headers  # noqa: E402

MEDIA_DIR = ROOT / "media"


def _clean(v: str | None) -> str:
    return v.split("#", 1)[0].strip() if v else ""


def _env_int(name: str, default: int) -> int:
    raw = _clean(os.getenv(name))
    try:
        return int(raw) if raw else default
    except ValueError:
        return default


CARD_DAYS = _env_int("CLEANUP_CARD_DAYS", 7)
CARD_LOOKBACK_DAYS = 60          # 이보다 오래된 카드는 이전 실행에서 이미 정리된 것으로 간주
LOCAL_DAYS = _env_int("CLEANUP_LOCAL_DAYS", 30)
LIB_DAYS = _env_int("CLEANUP_LIB_DAYS", 90)
LIBRARY_MAX = _env_int("LIBRARY_MAX", 200)

SUPABASE_URL = _clean(os.getenv("SUPABASE_URL")).rstrip("/")
BUCKET = _clean(os.getenv("SUPABASE_BUCKET")) or "nox-media"
SERVICE_KEY = _clean(os.getenv("SUPABASE_SERVICE_KEY"))


def delete_from_bucket(names: list[str]) -> bool:
    """버킷에서 객체 일괄 삭제 (Storage API). 존재하지 않는 이름은 무시된다. 성공 여부 반환."""
    if not names:
        return True
    if not (SUPABASE_URL and SERVICE_KEY):
        print("  [경고] SUPABASE_URL / SUPABASE_SERVICE_KEY 없음 → 버킷 삭제 건너뜀", file=sys.stderr)
        return False
    try:
        r = requests.delete(
            f"{SUPABASE_URL}/storage/v1/object/{BUCKET}",
            headers=supabase_auth_headers(SERVICE_KEY),
            json={"prefixes": names}, timeout=60)
    except requests.RequestException as e:
        print(f"  [경고] 버킷 삭제 예외: {e}", file=sys.stderr)
        return False
    if not r.ok:
        print(f"  [경고] 버킷 삭제 실패 {r.status_code}: {r.text[:200]}", file=sys.stderr)
        return False
    return True


def _json_paths(v) -> list[str]:
    """slide_image_paths(JSON 배열) → 경로 목록."""
    import json
    try:
        out = json.loads(v) if v else []
        return [x for x in out if isinstance(x, str)] if isinstance(out, list) else []
    except (json.JSONDecodeError, TypeError):
        return []


# ---------- 1) 게시용 카드 (버킷 루트) ----------

def step_cards(apply: bool):
    now = datetime.now()
    newer = (now - timedelta(days=CARD_DAYS)).isoformat()
    older = (now - timedelta(days=CARD_LOOKBACK_DAYS)).isoformat()
    with db.get_conn() as conn:
        rows = conn.execute("""
            SELECT DISTINCT q.card_image_path, q.slide_image_paths FROM post_queue q
            JOIN posted p ON p.queue_id = q.id
            WHERE p.posted_at < ? AND p.posted_at >= ? AND q.card_image_path IS NOT NULL
        """, (newer, older)).fetchall()
    names = sorted({Path(r["card_image_path"]).name for r in rows}
                   | {Path(x).name for r in rows for x in _json_paths(r["slide_image_paths"])})
    print(f"[1] 게시용 카드: 버킷 삭제 대상 {len(names)}건 (게시 후 {CARD_DAYS}일 경과)")
    if apply and names:
        ok = delete_from_bucket(names)
        print(f"    → {'삭제 요청 완료' if ok else '실패/건너뜀'}")


# ---------- 2) 로컬 media/ ----------

def step_local(apply: bool):
    with db.get_conn() as conn:
        rows = conn.execute("""
            SELECT card_image_path, generated_image_path, slide_image_paths FROM post_queue
            WHERE status IN ('pending', 'notified', 'approved')
        """).fetchall()
    keep = set()
    for r in rows:
        for p in (r["card_image_path"], r["generated_image_path"], *_json_paths(r["slide_image_paths"])):
            if p:
                keep.add(Path(p).resolve())
    cutoff = (datetime.now() - timedelta(days=LOCAL_DAYS)).timestamp()
    targets = []
    for pat in ("generated_*", "card_*", "slide_*"):
        for f in MEDIA_DIR.glob(pat):    # media/library/ 하위는 건드리지 않음 (glob 은 비재귀)
            if f.is_file() and f.stat().st_mtime < cutoff and f.resolve() not in keep:
                targets.append(f)
    size = sum(f.stat().st_size for f in targets)
    print(f"[2] 로컬 media: 삭제 대상 {len(targets)}개 ({size/1e6:.1f}MB, {LOCAL_DAYS}일 경과·미참조)")
    if apply:
        for f in targets:
            try:
                f.unlink()
            except OSError as e:
                print(f"    삭제 실패 {f.name}: {e}", file=sys.stderr)


# ---------- 3) 소재 라이브러리 ----------

def step_execute_approved(apply: bool):
    batches = db.get_cleanup_batches("approved")
    print(f"[3a] 승인된 삭제 배치 {len(batches)}건")
    for b in batches:
        ids = json.loads(b["asset_ids"])
        assets = db.get_assets_by_ids(ids)
        # 승인 이후 새로 참조되기 시작한 소재는 제외 (안전장치)
        ref_ids, ref_tags = db.open_item_asset_refs()
        assets = [a for a in assets if a["id"] not in ref_ids and a["tag"].lower() not in ref_tags]
        print(f"    batch #{b['id']}: {len(assets)}장 삭제 예정")
        if not apply:
            continue
        if delete_from_bucket([a["filename"] for a in assets if a.get("public_url")]):
            for a in assets:
                lp = a.get("local_path")
                if lp and Path(lp).exists():
                    Path(lp).unlink(missing_ok=True)
            db.delete_assets([a["id"] for a in assets])
            db.set_cleanup_status(b["id"], "done")
            print(f"    → 삭제 완료")
        else:
            print(f"    → 버킷 삭제 실패/건너뜀: DB 행 유지, 다음 실행에서 재시도")


def step_propose(apply: bool):
    if db.has_open_cleanup_batch():
        print("[3b] 이미 진행 중인 삭제 제안이 있어 새 후보 선정은 건너뜀")
        return
    assets = db.list_assets()
    ref_ids, ref_tags = db.open_item_asset_refs()
    cutoff = (datetime.now() - timedelta(days=LIB_DAYS)).isoformat()

    def last_used(a):
        return a.get("last_used_at") or a["created_at"]

    eligible = [a for a in assets
                if not a.get("pinned") and a["id"] not in ref_ids and a["tag"].lower() not in ref_tags]
    cand = {a["id"]: a for a in eligible if last_used(a) < cutoff}
    over = len(assets) - LIBRARY_MAX
    if over > 0:   # 용량 상한 초과분은 오래 안 쓴 순으로 채움
        for a in sorted(eligible, key=last_used):
            if len(cand) >= over:
                break
            cand.setdefault(a["id"], a)
    print(f"[3b] 라이브러리 {len(assets)}장 중 삭제 후보 {len(cand)}장 "
          f"(미사용 {LIB_DAYS}일 이상 / 상한 {LIBRARY_MAX}장)")
    for a in cand.values():
        print(f"    #{a['id']} {a['tag']} (마지막 사용 {last_used(a)[:10]}, {a.get('use_count') or 0}회)")
    if apply and cand:
        bid = db.create_cleanup_batch(sorted(cand))
        print(f"    → 배치 #{bid} 생성: 봇이 Discord 로 승인 요청을 보냅니다")


def main():
    ap = argparse.ArgumentParser(description="저장소 정리 (기본 dry-run)")
    ap.add_argument("--apply", action="store_true", help="실제로 삭제/배치 생성")
    args = ap.parse_args()
    db.init_db()
    print(f"== cleanup {'APPLY' if args.apply else 'DRY-RUN'} @ {datetime.now():%F %T} ==")
    step_cards(args.apply)
    step_local(args.apply)
    step_execute_approved(args.apply)
    step_propose(args.apply)


if __name__ == "__main__":
    main()
