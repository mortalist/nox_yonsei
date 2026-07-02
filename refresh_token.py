"""Instagram Graph 장기 토큰(~60일) 갱신. (cron 주 1회)

규칙: 토큰이 24시간 이상 되었고 아직 만료되지 않았을 때 갱신 가능.
갱신된 토큰은 갱신 시점부터 60일 유효.

실행: python3 refresh_token.py
"""
import os
import re
import sys
from pathlib import Path

import requests
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")
ENV_PATH = ROOT / ".env"


def _clean(v: str | None) -> str:
    return v.split("#", 1)[0].strip() if v else ""


def refresh() -> bool:
    token = _clean(os.getenv("INSTAGRAM_GRAPH_TOKEN"))
    if not token:
        print("[token] INSTAGRAM_GRAPH_TOKEN 없음", file=sys.stderr)
        return False
    try:
        r = requests.get(
            "https://graph.instagram.com/refresh_access_token",
            params={"grant_type": "ig_refresh_token", "access_token": token},
            timeout=30,
        )
    except requests.RequestException as e:
        print(f"[token] 요청 예외: {e}", file=sys.stderr)
        return False
    if not r.ok:
        print(f"[token] 갱신 실패 {r.status_code}: {r.text[:300]}", file=sys.stderr)
        return False

    new_token = r.json().get("access_token")
    expires_in = r.json().get("expires_in")
    if not new_token:
        print(f"[token] 응답에 토큰 없음: {r.text[:200]}", file=sys.stderr)
        return False

    # .env 갱신
    t = ENV_PATH.read_text()
    t = re.sub(r'^INSTAGRAM_GRAPH_TOKEN=.*$',
               f'INSTAGRAM_GRAPH_TOKEN={new_token}', t, flags=re.M)
    ENV_PATH.write_text(t)
    days = round((expires_in or 0) / 86400, 1)
    print(f"[token] 갱신 성공, {days}일 유효")
    return True


if __name__ == "__main__":
    sys.exit(0 if refresh() else 1)
