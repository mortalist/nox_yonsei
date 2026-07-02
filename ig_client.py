"""instagrapi 클라이언트 공유 모듈.

세션 파일(ig_session.json)을 재사용해 재로그인을 최소화한다 (차단 위험 완화).
scrapers/instagram.py 와 publishers/ig_story.py 가 공유한다.
"""
import os
import sys
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")

SESSION_PATH = ROOT / "ig_session.json"

_client = None


def _clean(v: str | None) -> str:
    return v.split("#", 1)[0].strip() if v else ""


def get_instagram_client(login: bool = True):
    """로그인된 instagrapi Client 를 반환 (프로세스 내 캐시).

    1) 세션 파일이 있으면 로드해서 그대로 사용 (검증 후 필요시 재로그인)
    2) 없으면 ID/PW 로 로그인 후 세션 저장
    """
    global _client
    if _client is not None:
        return _client

    from instagrapi import Client
    from instagrapi.exceptions import LoginRequired

    username = _clean(os.getenv("INSTAGRAM_USERNAME"))
    password = _clean(os.getenv("INSTAGRAM_PASSWORD"))
    sessionid = _clean(os.getenv("INSTAGRAM_SESSIONID"))

    cl = Client()
    cl.delay_range = [1, 3]  # 요청 사이 랜덤 딜레이 (차단 완화)

    def _reauth():
        """세션이 무효일 때 재인증: sessionid 우선(기기차단 우회), 없으면 비번."""
        if sessionid:
            cl.login_by_sessionid(sessionid)
        elif username and password:
            cl.login(username, password)
        else:
            raise RuntimeError(
                "재인증 실패: INSTAGRAM_SESSIONID 또는 USERNAME/PASSWORD 필요.")

    # 1) 저장된 세션이 있으면 그대로 로드하고 유효성만 확인 (비번 로그인 금지)
    if SESSION_PATH.exists():
        cl.load_settings(SESSION_PATH)
        if login:
            try:
                cl.get_timeline_feed()  # 세션 유효성 확인
            except LoginRequired:
                # 세션 만료 → uuid 유지한 채 재인증
                old = cl.get_settings()
                cl.set_settings({})
                cl.set_uuids(old.get("uuids", {}))
                _reauth()
    else:
        # 2) 세션 없음 → sessionid 우선, 없으면 비번
        _reauth()

    cl.dump_settings(SESSION_PATH)
    _client = cl
    return cl


if __name__ == "__main__":
    try:
        cl = get_instagram_client()
        print(f"로그인 성공: user_id={cl.user_id}, 세션={SESSION_PATH}")
    except Exception as e:  # noqa: BLE001
        print(f"로그인 실패: {e}", file=sys.stderr)
        sys.exit(1)
