"""매연 승인 봇 (discord.py 2.7+).

상시 구동되는 봇:
1) tasks.loop 로 DB 의 pending·미알림 항목을 폴링 → 카드 이미지 첨부 임베드 + [✅승인][❌거절] 버튼 전송
2) 버튼 클릭 → 권한 확인 → DB status 를 approved/rejected 로 갱신, 메시지 수정

버튼은 DynamicItem 으로 custom_id 에 queue row id 를 인코딩 →
봇이 재시작해도 이전 메시지의 버튼이 그대로 동작.

실행: python3 discord_bot.py   (systemd 유저 서비스로 상시 구동 권장)
"""
import asyncio
import os
import re
import sys
from pathlib import Path

import discord
from discord.ext import commands, tasks
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
load_dotenv(ROOT / ".env")

import db  # noqa: E402
import newslog  # noqa: E402


def _clean(val: str | None) -> str:
    """인라인 주석/공백 방어: '123  # 메모' → '123'."""
    if not val:
        return ""
    return val.split("#", 1)[0].strip()


def _env_int(name: str, default: int = 0) -> int:
    raw = _clean(os.getenv(name))
    try:
        return int(raw) if raw else default
    except ValueError:
        return default


TOKEN = _clean(os.getenv("DISCORD_BOT_TOKEN"))
CHANNEL_ID = _env_int("DISCORD_CHANNEL_ID")
POLL_MINUTES = _env_int("POLL_MINUTES", 5)

_APPROVER_IDS = {
    int(x) for x in re.split(r"[,\s]+", _clean(os.getenv("DISCORD_APPROVER_IDS"))) if x
}
_APPROVER_ROLE_ID = _env_int("DISCORD_APPROVER_ROLE_ID")


def _is_approver(user) -> bool:
    # 승인자 미지정 시 모두 허용
    if not _APPROVER_IDS and not _APPROVER_ROLE_ID:
        return True
    if user.id in _APPROVER_IDS:
        return True
    if _APPROVER_ROLE_ID:
        return any(r.id == _APPROVER_ROLE_ID for r in getattr(user, "roles", []))
    return False


async def _resolve(interaction: discord.Interaction, row_id: int, status: str,
                   color: discord.Color, label: str):
    """공통 처리: 권한 확인 → DB 갱신 → 메시지 수정."""
    if not _is_approver(interaction.user):
        await interaction.response.send_message("승인 권한이 없습니다.", ephemeral=True)
        return
    item = db.get_by_id(row_id)
    if not item:
        await interaction.response.send_message("항목을 찾을 수 없습니다.", ephemeral=True)
        return
    if item["status"] in ("approved", "rejected", "posted"):
        await interaction.response.send_message(
            f"이미 처리된 항목입니다 (상태: {item['status']}).", ephemeral=True)
        return
    db.set_status(row_id, status, approved_by=str(interaction.user.id))

    embed = interaction.message.embeds[0] if interaction.message.embeds else discord.Embed()
    embed.color = color

    if status != "approved":
        # 거절: 상태만 갱신하고 메시지 마감
        embed.set_footer(text=f"{label} · {interaction.user.display_name}")
        await interaction.response.edit_message(embed=embed, view=None)
        return

    # 승인: 즉시 이미지 생성 → 카드 → 게시 (비용 절감상 승인 건만 생성)
    newslog.log_approved(item, approver=interaction.user.display_name)
    # 1) 3초 내 응답: "게시 중…" 으로 버튼 제거 (중복 클릭 방지)
    embed.set_footer(text=f"✅ 승인됨 · 게시 중… · {interaction.user.display_name}")
    await interaction.response.edit_message(embed=embed, view=None)
    # 2) 무거운 작업은 이벤트 루프 밖 스레드에서 (이미지 생성·업로드는 블로킹)
    try:
        import publisher_core
        result = await asyncio.to_thread(publisher_core.produce_and_publish, item)
    except Exception as e:  # noqa: BLE001
        result = {"ok": False, "error": f"예외: {e}"}
    # 3) 결과를 메시지에 반영
    if result.get("ok"):
        embed.color = discord.Color.green()
        embed.set_footer(text=f"🚀 게시 완료 · {interaction.user.display_name}")
        if result.get("permalink"):
            embed.add_field(name="게시물", value=result["permalink"], inline=False)
    else:
        # 실패 시 status 는 approved 로 유지 → run_publish 배치가 재시도
        embed.color = discord.Color.orange()
        embed.set_footer(text=f"⚠️ 게시 실패(재시도 대기) · {interaction.user.display_name}")
        embed.add_field(name="오류", value=(result.get("error") or "unknown")[:250], inline=False)
    try:
        await interaction.message.edit(embed=embed)
    except discord.DiscordException as e:
        print(f"[bot] 결과 반영 실패 queue #{row_id}: {e}", file=sys.stderr)


class ApproveButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"nox:approve:(?P<row_id>[0-9]+)",
):
    def __init__(self, row_id: int):
        self.row_id = row_id
        super().__init__(discord.ui.Button(
            label="✅ 승인", style=discord.ButtonStyle.green,
            custom_id=f"nox:approve:{row_id}"))

    @classmethod
    async def from_custom_id(cls, interaction, item, match: re.Match):
        return cls(int(match["row_id"]))

    async def callback(self, interaction: discord.Interaction):
        await _resolve(interaction, self.row_id, "approved",
                       discord.Color.green(), "승인됨")


class RejectButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"nox:reject:(?P<row_id>[0-9]+)",
):
    def __init__(self, row_id: int):
        self.row_id = row_id
        super().__init__(discord.ui.Button(
            label="❌ 거절", style=discord.ButtonStyle.red,
            custom_id=f"nox:reject:{row_id}"))

    @classmethod
    async def from_custom_id(cls, interaction, item, match: re.Match):
        return cls(int(match["row_id"]))

    async def callback(self, interaction: discord.Interaction):
        await _resolve(interaction, self.row_id, "rejected",
                       discord.Color.red(), "거절됨")


class ApprovalView(discord.ui.View):
    def __init__(self, row_id: int):
        super().__init__(timeout=None)   # 영속 버튼
        self.add_item(ApproveButton(row_id))
        self.add_item(RejectButton(row_id))


def _build_embed(item: dict) -> discord.Embed:
    caption = item.get("caption") or ""
    preview = caption[:180] + ("…" if len(caption) > 180 else "")
    embed = discord.Embed(
        title="🏎️ [매연 봇] 포스팅 승인 요청",
        description=preview or (item.get("title") or ""),
        color=discord.Color.from_rgb(225, 6, 0),
    )
    sources = db.get_sources(item)
    feed_names = ", ".join(dict.fromkeys(s["source"] for s in sources if s["source"])) or \
        item.get("source", "-")
    embed.add_field(name="제목", value=(item.get("title") or "-")[:250], inline=False)
    embed.add_field(name="중요도", value=f"{item.get('importance', '?')}/10", inline=True)
    embed.add_field(name=f"출처 매체({len(sources) or 1})", value=feed_names[:250], inline=True)
    embed.add_field(name="유형", value=item.get("post_type", "feed"), inline=True)
    if sources:
        # 여러 매체가 같은 사건을 보도한 경우 모든 원문 링크를 나열
        links = "\n".join(f"• {s['url']}" for s in sources)
        embed.add_field(name=f"원문 링크({len(sources)})", value=links[:1000], inline=False)
    elif item.get("source_url"):
        embed.add_field(name="원문", value=item["source_url"][:250], inline=False)
    embed.set_footer(text=f"queue #{item['id']} · 승인/거절을 눌러주세요")
    return embed


class NoxBot(commands.Bot):
    def __init__(self):
        intents = discord.Intents.default()
        if _APPROVER_ROLE_ID:
            intents.members = True  # 역할 확인 시에만 필요
        super().__init__(command_prefix="!nox ", intents=intents)

    async def setup_hook(self):
        # 두 동적 버튼 클래스를 한 번만 등록 → 모든 row 의 버튼이 재시작 후에도 동작
        self.add_dynamic_items(ApproveButton, RejectButton)
        self.poll_pending.start()

    async def on_ready(self):
        print(f"[bot] 로그인: {self.user} (channel_id={CHANNEL_ID})")

    @tasks.loop(minutes=POLL_MINUTES)
    async def poll_pending(self):
        channel = self.get_channel(CHANNEL_ID)
        if channel is None:
            print(f"[bot] 채널 {CHANNEL_ID} 을 찾을 수 없음", file=sys.stderr)
            return
        # 1) 새 pending 항목 → 승인 요청 전송
        for item in db.get_unnotified_pending(limit=5):
            img_path = item.get("card_image_path") or item.get("generated_image_path")
            files = []
            embed = _build_embed(item)
            if img_path and Path(img_path).exists():
                files.append(discord.File(img_path, filename=f"card_{item['id']}.jpg"))
                embed.set_image(url=f"attachment://card_{item['id']}.jpg")
            try:
                sent = await channel.send(embed=embed, files=files,
                                          view=ApprovalView(item["id"]))
                db.mark_notified(item["id"])   # 전송 성공 후에만 표시 → 중복 방지
                db.set_message_id(item["id"], sent.id)  # 나중에 출처 병합 시 메시지 수정용
                print(f"[bot] 승인요청 전송: queue #{item['id']} - {item.get('title','')[:40]}")
            except discord.DiscordException as e:
                print(f"[bot] 전송 실패 queue #{item['id']}: {e}", file=sys.stderr)

        # 2) 출처가 덧붙은(needs_update) 이미 전송된 항목 → 메시지 embed 갱신
        for item in db.get_pending_updates(limit=10):
            try:
                msg = await channel.fetch_message(int(item["discord_message_id"]))
                embed = msg.embeds[0] if msg.embeds else _build_embed(item)
                if item.get("status") == "rejected" and item.get("reject_reason") == "superseded":
                    # 유사 뉴스로 자동 대체된 이전 항목 → 버튼 제거하고 마감 표시만
                    embed.color = discord.Color.greyple()
                    embed.set_footer(text="🔁 유사 뉴스와 병합되어 자동 거절됨")
                    await msg.edit(embed=embed, view=None)
                    db.clear_update(item["id"])
                    print(f"[bot] 자동거절 반영: queue #{item['id']}")
                    continue
                # 출처 관련 필드만 새로 계산해 교체 (이미지/제목 등은 유지)
                fresh = _build_embed(item)
                embed.clear_fields()
                for f in fresh.fields:
                    embed.add_field(name=f.name, value=f.value, inline=f.inline)
                await msg.edit(embed=embed)
                db.clear_update(item["id"])
                print(f"[bot] 출처 갱신: queue #{item['id']}")
            except (discord.NotFound, discord.DiscordException, ValueError) as e:
                # 메시지를 못 찾거나 편집 실패 → 플래그만 해제(무한 재시도 방지)
                db.clear_update(item["id"])
                print(f"[bot] 출처 갱신 실패 queue #{item['id']}: {e}", file=sys.stderr)

    @poll_pending.before_loop
    async def _before(self):
        await self.wait_until_ready()


def main():
    if not TOKEN:
        print("DISCORD_BOT_TOKEN 이 .env 에 없습니다. 봇 토큰을 발급해 넣어주세요.",
              file=sys.stderr)
        sys.exit(1)
    if not CHANNEL_ID:
        print("DISCORD_CHANNEL_ID 이 .env 에 없습니다.", file=sys.stderr)
        sys.exit(1)
    db.init_db()
    NoxBot().run(TOKEN)


if __name__ == "__main__":
    main()
