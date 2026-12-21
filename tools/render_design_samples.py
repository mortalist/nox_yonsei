"""디자인 시안 A/B/C 샘플 렌더 (네트워크·DB 없음).

    .venv/bin/python tools/render_design_samples.py [배경이미지]
→ media/design_samples/{A,B,C}_1_cover.jpg, _2.jpg, _3.jpg, _long.jpg
"""
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import roster  # noqa: E402
from processors import card_maker  # noqa: E402

OUT = ROOT / "media" / "design_samples"
BG = sys.argv[1] if len(sys.argv) > 1 else str(OUT / "_bg_cadillac.jpg")

TITLE = "캐딜락, F1 파워유닛 공장 공식 오픈"
S2 = ("제너럴모터스(GM)가 2030년 규정에 맞춘 자체 F1 파워유닛 제작을 위해 신규 공장 "
      "'GM 퍼포먼스 파워 유닛'을 공식 개소했습니다.\n\n노스캐롤라이나주 콩코드에 위치한 이 시설은 "
      "약 23만 8천 평방피트 규모로 첨단 제조 및 테스트 장비를 갖추고 있습니다.")
S3 = ("이번 프로젝트는 GM과 F1 팀 대주주인 TWG의 합작 투자를 통해 진행되며, "
      "캐딜락의 F1 진출을 위한 핵심 엔진 개발 거점 역할을 담당할 예정입니다.")
LONG = ("페라리가 2026 시즌 개막을 앞두고 마라넬로에서 신차 SF-26 을 공개했습니다.\n\n"
        "새 규정에 맞춰 차체 폭이 줄고 액티브 에어로가 도입된 이번 머신은 전기 출력 비중이 약 50%로 "
        "커진 파워유닛과 함께 설계됐으며, 팀은 겨울 동안 다이노 테스트를 수천 시간 진행했다고 밝혔습니다.\n\n"
        "르클레르는 첫 주행 뒤 차량 밸런스가 지난해보다 훨씬 예측 가능하다고 평가했고, 해밀턴은 "
        "바르셀로나 비공개 테스트에서 주행 거리를 최대한 쌓는 것이 목표라고 전했습니다. 팀은 이후 "
        "바레인 공식 테스트에서 성능 점검을 이어갈 예정이며, 개막전은 3월 호주 그랑프리입니다.")


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    cad, fer = roster.team_color(["cadillac"]), roster.team_color(["ferrari"])
    lead = S2.split("\n\n")[0]
    for st in ("A", "B", "C"):
        jobs = {
            "1_cover": card_maker.make_card(BG, TITLE, style=st, team_color=cad, category="TEAM NEWS",
                                            total=3, lead=lead),
            "2": card_maker.make_body_slide(BG, S2, TITLE, 2, 3, style=st, team_color=cad,
                                            category="TEAM NEWS", source="Autosport"),
            "3": card_maker.make_body_slide(BG, S3, TITLE, 3, 3, style=st, team_color=cad,
                                            category="TEAM NEWS", source="Autosport"),
            "long": card_maker.make_body_slide(BG, LONG, "페라리, 2026 신차 SF-26 공개", 2, 3, style=st,
                                               team_color=fer, category="TECH", source="Formula1.com"),
        }
        for name, path in jobs.items():
            dest = OUT / f"{st}_{name}.jpg"
            shutil.move(path, dest)
            print(dest)


if __name__ == "__main__":
    main()
