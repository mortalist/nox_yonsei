"""읽기용 일별 뉴스 로그 (사람이 훑어보기용, DB 와 별개).

- logs/collected-YYYY-MM-DD.md : 하루 동안 수집·분석된 모든 항목과 처리 결정(decision).
- logs/approved-YYYY-MM-DD.md  : 포스팅 승인된 항목.

DB(nox.db)가 중복제거의 근거이고, 이 파일들은 운영자가 "오늘 뭐가 들어왔나"를
빠르게 확인하기 위한 사람용 기록이다. 파일 IO 만 사용(외부 의존성 없음).
"""
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
LOG_DIR = ROOT / "logs"


def _append(path: Path, header_title: str, line: str):
    """날짜별 파일에 한 줄 append. 파일이 없으면 헤더 생성."""
    try:
        LOG_DIR.mkdir(exist_ok=True)
        new_file = not path.exists()
        with open(path, "a", encoding="utf-8") as f:
            if new_file:
                f.write(f"# {header_title}\n\n")
            f.write(line.rstrip() + "\n")
    except OSError as e:  # 로그 실패가 파이프라인을 막지 않도록
        print(f"[newslog] 기록 실패 {path.name}: {e}", file=sys.stderr)


def log_collected(item: dict, decision: str):
    """수집·분석된 항목 1건 기록.

    decision 예: NEW, MERGED→#12, DUP-POSTED, DUP-QUEUED, LOW-IMP
    """
    now = datetime.now()
    path = LOG_DIR / f"collected-{now:%Y-%m-%d}.md"
    src = item.get("source", "-")
    imp = item.get("importance", "?")
    key = item.get("dedup_key") or "-"
    title = (item.get("title") or "").replace("\n", " ").strip()
    url = item.get("source_url") or "-"
    line = (f"- `{now:%H:%M}` **{decision}** [{src}] (중요도 {imp}) "
            f"`{key}` — {title}  <{url}>")
    _append(path, f"수집 로그 {now:%Y-%m-%d}", line)


def log_approved(item: dict, approver: str | None = None):
    """포스팅 승인된 항목 1건 기록 (모든 출처 URL 포함)."""
    import db  # 지연 import (순환 방지)
    now = datetime.now()
    path = LOG_DIR / f"approved-{now:%Y-%m-%d}.md"
    title = (item.get("title") or "").replace("\n", " ").strip()
    key = item.get("dedup_key") or "-"
    sources = db.get_sources(item)
    src_str = " ".join(f"<{s['url']}>" for s in sources) or "-"
    who = f" (승인:{approver})" if approver else ""
    line = f"- `{now:%H:%M}` `{key}` — {title}{who}\n    출처: {src_str}"
    _append(path, f"승인 로그 {now:%Y-%m-%d}", line)


if __name__ == "__main__":
    log_collected({"source": "test", "importance": 8, "dedup_key": "demo-key",
                   "title": "테스트 뉴스", "source_url": "https://example.com/a"}, "NEW")
    print(f"기록 완료 → {LOG_DIR}")
