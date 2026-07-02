"""cloudflared quick tunnel 실행 + URL 자동 .env 반영.

미디어 파일서버(127.0.0.1:8099)를 cloudflared quick tunnel 로 공개하고,
발급된 https://*.trycloudflare.com URL 을 .env 의 PUBLIC_MEDIA_BASE_URL 에 기록한다.
quick tunnel URL 은 재시작마다 바뀌므로 이 래퍼가 매번 갱신한다.

systemd 서비스(nox-tunnel)로 상시 구동. cloudflared 종료 시 함께 종료 → systemd 재시작.

명명된 터널(고정 URL)로 업그레이드하려면 CF 계정+도메인 필요 (SETUP_STATUS.md 참조).
"""
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
ENV_PATH = ROOT / ".env"
CLOUDFLARED = os.path.expanduser("~/.local/bin/cloudflared")
LOCAL_URL = "http://127.0.0.1:8099"
URL_RE = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com")


def update_env(url: str):
    t = ENV_PATH.read_text()
    if f"PUBLIC_MEDIA_BASE_URL={url}" in t:
        return
    t = re.sub(r'^PUBLIC_MEDIA_BASE_URL=.*$', f'PUBLIC_MEDIA_BASE_URL={url}', t, flags=re.M)
    ENV_PATH.write_text(t)
    print(f"[tunnel] PUBLIC_MEDIA_BASE_URL 갱신: {url}", flush=True)


def main():
    proc = subprocess.Popen(
        [CLOUDFLARED, "tunnel", "--url", LOCAL_URL, "--no-autoupdate"],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1,
    )
    found = False
    try:
        for line in proc.stdout:
            print(line.rstrip(), flush=True)
            if not found:
                m = URL_RE.search(line)
                if m:
                    update_env(m.group(0))
                    found = True
    finally:
        proc.terminate()
    sys.exit(proc.wait())


if __name__ == "__main__":
    main()
