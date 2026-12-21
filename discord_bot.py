"""매연 승인 봇 (discord.py 2.7+).

상시 구동되는 봇:
1) tasks.loop 로 DB 의 pending·미알림 항목을 폴링 → 카드 이미지 첨부 임베드 + [✅승인][❌거절] 버튼 전송
2) 버튼 클릭 → 권한 확인 → DB status 를 approved/rejected 로 갱신, 메시지 수정

버튼은 DynamicItem 으로 custom_id 에 queue row id 를 인코딩 →
봇이 재시작해도 이전 메시지의 버튼이 그대로 동작.

실행: python3 discord_bot.py   (systemd 유저 서비스로 상시 구동 권장)
"""
import asyncio
import json
import os
import re
import sys
import uuid
from pathlib import Path

import discord
from discord import app_commands
from discord.ext import commands, tasks
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
load_dotenv(ROOT / ".env")

import db  # noqa: E402
import newslog  # noqa: E402
import roster  # noqa: E402
from processors import gemini_vision  # noqa: E402
from publishers import graph_api  # noqa: E402

LIBRARY_DIR = ROOT / "media" / "library"
MAX_UPLOAD_BYTES = 8 * 1024 * 1024
_EXT_BY_MIME = {"image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp"}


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
    if result.get("used_reference"):
        embed.add_field(name="소재", value="🖼️ 참조 소재 반영됨", inline=False)
    elif result.get("ref_requested"):
        embed.add_field(name="소재",
                        value="⚠️ 참조 이미지가 반영되지 않았습니다 (모델 거부/차단) — AI 단독 생성으로 대체",
                        inline=False)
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


def _apply_fresh_fields(embed: discord.Embed, item: dict):
    """기존 메시지 embed 의 필드만 최신 DB 상태로 교체 (이미지·푸터는 유지)."""
    fresh = _build_embed(item)
    embed.clear_fields()
    for f in fresh.fields:
        embed.add_field(name=f.name, value=f.value, inline=f.inline)


# 업로드 안내 메시지의 마지막 줄. 답장이 어느 카드용인지 이 문구로 찾는다
# (DB 에 상태를 두지 않아 봇이 재시작해도 이전 안내 메시지에 답장하면 동작).
_UPLOAD_MARK = "소재 업로드 · queue #{}"
_UPLOAD_RE = re.compile(r"소재 업로드 · queue #(\d+)")
_CARD_FOOTER_RE = re.compile(r"queue #(\d+)")
MAX_REPLY_IMAGES = 3


def _slug(text: str) -> str:
    return re.sub(r"[^\w]+", "-", (text or "").strip().lower()).strip("-")


async def _store_asset(data: bytes, mime: str, tag: str, description: str,
                       queue_id: int | None) -> tuple[int, str | None]:
    """이미지를 로컬·Supabase 에 저장하고 라이브러리에 등록, queue_id 가 있으면 카드에 연결."""
    name = f"{uuid.uuid4().hex}{_EXT_BY_MIME[mime]}"
    LIBRARY_DIR.mkdir(parents=True, exist_ok=True)
    local = LIBRARY_DIR / name
    local.write_bytes(data)
    public_url = await asyncio.to_thread(graph_api.upload_to_supabase, str(local), f"library/{name}")
    asset_id = db.add_asset(tag, f"library/{name}", str(local), public_url, description)
    if queue_id:
        db.attach_asset(queue_id, asset_id)
    return asset_id, public_url


async def _ai_describe(data: bytes, mime: str, note: str, item: dict | None) -> tuple[str, str]:
    """Gemini 가 이미지를 보고 (tag, description) 생성. 실패하면 메모 기반 폴백."""
    context = ""
    if item:
        context = (item.get("title") or "")
        req = item.get("material_note") or item.get("material_hint")
        if req:
            context += f"\n소재 요청: {req}"
    existing = [t["tag"] for t in db.list_assets_for_prompt(100)]
    try:
        info = await asyncio.to_thread(gemini_vision.describe_asset, data, mime,
                                       note, context, existing)
        tag, desc = _slug(info.tag), (info.description or "").strip()
    except Exception as e:  # noqa: BLE001
        print(f"[bot] 소재 AI 설명 실패, 메모로 대체: {e}", file=sys.stderr)
        tag, desc = "", ""
    if not tag:
        tag = _slug(note)[:60] or (f"material-q{item['id']}" if item else "material")
    return tag, desc or note


async def _refresh_card(channel, item_id: int):
    """소재가 연결된 승인 카드 embed 를 즉시 갱신 (실패해도 폴링이 needs_update 로 다시 시도)."""
    item = db.get_by_id(item_id)
    if not item or not item.get("discord_message_id"):
        return
    try:
        msg = await channel.fetch_message(int(item["discord_message_id"]))
        embed = msg.embeds[0] if msg.embeds else _build_embed(item)
        _apply_fresh_fields(embed, item)
        await msg.edit(embed=embed, view=ApprovalView(item_id))
        db.clear_update(item_id)
    except (discord.DiscordException, ValueError) as e:
        print(f"[bot] 카드 갱신 실패 queue #{item_id}: {e}", file=sys.stderr)


class NeedMaterialButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"nox:material:(?P<row_id>[0-9]+)",
):
    def __init__(self, row_id: int):
        self.row_id = row_id
        super().__init__(discord.ui.Button(
            label="🖼️ 이미지 첨부", style=discord.ButtonStyle.secondary,
            custom_id=f"nox:material:{row_id}"))

    @classmethod
    async def from_custom_id(cls, interaction, item, match: re.Match):
        return cls(int(match["row_id"]))

    async def callback(self, interaction: discord.Interaction):
        if not _is_approver(interaction.user):
            await interaction.response.send_message("권한이 없습니다.", ephemeral=True)
            return
        item = db.get_by_id(self.row_id)
        if not item or item["status"] in ("approved", "rejected", "posted"):
            await interaction.response.send_message("이미 처리된 항목입니다.", ephemeral=True)
            return
        req = item.get("material_note") or item.get("material_hint") or ""
        if item.get("material_status") != "provided":
            db.set_material_status(self.row_id, "requested", req)
            item = db.get_by_id(self.row_id)
        embed = interaction.message.embeds[0] if interaction.message.embeds else _build_embed(item)
        _apply_fresh_fields(embed, item)
        await interaction.response.edit_message(embed=embed, view=ApprovalView(self.row_id))
        hint = f"\n> 필요한 소재: {req[:200]}" if req else ""
        await interaction.message.reply(
            f"📎 {interaction.user.mention} 이 메시지에 **답장**으로 소재 사진을 올려주세요 "
            f"(최대 {MAX_REPLY_IMAGES}장, png/jpg/webp). 사진과 함께 쓴 글은 메모로 AI 설명에 반영됩니다."
            f"{hint}\n-# {_UPLOAD_MARK.format(self.row_id)}",
            mention_author=False)


class SkipMaterialButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"nox:skipmat:(?P<row_id>[0-9]+)",
):
    def __init__(self, row_id: int):
        self.row_id = row_id
        super().__init__(discord.ui.Button(
            label="⏭️ 건너뛰기", style=discord.ButtonStyle.secondary,
            custom_id=f"nox:skipmat:{row_id}"))

    @classmethod
    async def from_custom_id(cls, interaction, item, match: re.Match):
        return cls(int(match["row_id"]))

    async def callback(self, interaction: discord.Interaction):
        if not _is_approver(interaction.user):
            await interaction.response.send_message("권한이 없습니다.", ephemeral=True)
            return
        item = db.get_by_id(self.row_id)
        if not item or item["status"] in ("approved", "rejected", "posted"):
            await interaction.response.send_message("이미 처리된 항목입니다.", ephemeral=True)
            return
        db.set_material_status(self.row_id, "skipped")
        item["material_status"] = "skipped"
        embed = interaction.message.embeds[0] if interaction.message.embeds else _build_embed(item)
        _apply_fresh_fields(embed, item)
        await interaction.response.edit_message(embed=embed, view=ApprovalView(self.row_id))


class LibDeleteButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"nox:libdel:(?P<batch_id>[0-9]+)",
):
    def __init__(self, batch_id: int):
        self.batch_id = batch_id
        super().__init__(discord.ui.Button(
            label="🗑️ 삭제 승인", style=discord.ButtonStyle.danger,
            custom_id=f"nox:libdel:{batch_id}"))

    @classmethod
    async def from_custom_id(cls, interaction, item, match: re.Match):
        return cls(int(match["batch_id"]))

    async def callback(self, interaction: discord.Interaction):
        if not _is_approver(interaction.user):
            await interaction.response.send_message("권한이 없습니다.", ephemeral=True)
            return
        batch = db.get_cleanup_batch(self.batch_id)
        if not batch or batch["status"] != "sent":
            await interaction.response.send_message("이미 처리된 요청입니다.", ephemeral=True)
            return
        db.set_cleanup_status(self.batch_id, "approved")
        embed = interaction.message.embeds[0]
        embed.color = discord.Color.red()
        embed.set_footer(text=f"🗑️ 삭제 승인됨 · 다음 cleanup.py 실행 때 삭제 · {interaction.user.display_name}")
        await interaction.response.edit_message(embed=embed, view=None)


class LibKeepButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"nox:libkeep:(?P<batch_id>[0-9]+)",
):
    def __init__(self, batch_id: int):
        self.batch_id = batch_id
        super().__init__(discord.ui.Button(
            label="보류", style=discord.ButtonStyle.secondary,
            custom_id=f"nox:libkeep:{batch_id}"))

    @classmethod
    async def from_custom_id(cls, interaction, item, match: re.Match):
        return cls(int(match["batch_id"]))

    async def callback(self, interaction: discord.Interaction):
        if not _is_approver(interaction.user):
            await interaction.response.send_message("권한이 없습니다.", ephemeral=True)
            return
        batch = db.get_cleanup_batch(self.batch_id)
        if not batch or batch["status"] != "sent":
            await interaction.response.send_message("이미 처리된 요청입니다.", ephemeral=True)
            return
        db.hold_assets(json.loads(batch["asset_ids"]))   # 미사용 기간 리셋 → 당분간 후보 제외
        db.set_cleanup_status(self.batch_id, "held")
        embed = interaction.message.embeds[0]
        embed.color = discord.Color.greyple()
        embed.set_footer(text=f"보류됨 (미사용 기간 초기화) · {interaction.user.display_name}")
        await interaction.response.edit_message(embed=embed, view=None)


class ApprovalView(discord.ui.View):
    def __init__(self, row_id: int, show_skip: bool = False):
        super().__init__(timeout=None)   # 영속 버튼
        self.add_item(ApproveButton(row_id))
        self.add_item(RejectButton(row_id))
        self.add_item(NeedMaterialButton(row_id))
        if show_skip:
            self.add_item(SkipMaterialButton(row_id))


class LibCleanupView(discord.ui.View):
    def __init__(self, batch_id: int):
        super().__init__(timeout=None)
        self.add_item(LibDeleteButton(batch_id))
        self.add_item(LibKeepButton(batch_id))


def _json_list(v) -> list:
    try:
        out = json.loads(v) if v else []
        return out if isinstance(out, list) else []
    except (json.JSONDecodeError, TypeError):
        return []


def _build_embed(item: dict) -> discord.Embed:
    slides = [t for t in _json_list(item.get("slides_json")) if isinstance(t, str) and t.strip()]
    if slides:
        # 신규 형식: 기사 내용은 캐러셀 본문 슬라이드 → 설명엔 첫 슬라이드 미리보기
        preview = slides[0][:300] + ("…" if len(slides[0]) > 300 else "")
    else:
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
    if slides:
        embed.add_field(name="🖼️ 구성", value=f"캐러셀 {1 + len(slides)}장 (표지 + 본문 {len(slides)})",
                        inline=False)
        for i, t in enumerate(slides[1:], 3):
            embed.add_field(name=f"📄 본문 {i}장", value=t[:1000], inline=False)
        people = _json_list(item.get("people_json"))
        if people:
            handles = roster.handles(people)
            names = ", ".join(roster.ALL[k]["ko"] for k in people if k in roster.ALL)
            embed.add_field(name="🏷️ 인물·팀 태그",
                            value=(names + ("\n" + " ".join(f"@{h}" for h in handles) if handles
                                            else "\n(확인된 IG 핸들 없음 → 태그 생략)"))[:1000],
                            inline=False)
        tags = _json_list(item.get("hashtags_json"))
        if tags:
            embed.add_field(name="# 해시태그", value=" ".join(tags)[:1000], inline=False)
    if sources:
        # 여러 매체가 같은 사건을 보도한 경우 모든 원문 링크를 나열
        links = "\n".join(f"• {s['url']}" for s in sources)
        embed.add_field(name=f"원문 링크({len(sources)})", value=links[:1000], inline=False)
    elif item.get("source_url"):
        embed.add_field(name="원문", value=item["source_url"][:250], inline=False)
    # 소재(참조 이미지) 상태
    mstatus = item.get("material_status") or "none"
    if mstatus == "suggested" and item.get("material_hint"):
        embed.add_field(name="📎 소재 제안", value=item["material_hint"][:250], inline=False)
    elif mstatus == "requested":
        embed.add_field(name="🖼️ 소재 요청됨", value=(item.get("material_note") or "-")[:250], inline=False)
    elif mstatus == "provided":
        n = len([x for x in (item.get("material_asset_ids") or "").split(",") if x])
        embed.add_field(name="✅ 소재 제공됨", value=f"{n}장 연결 — 승인 시 참조 이미지로 사용", inline=False)
    if item.get("reference_tags"):
        try:
            tags = json.loads(item["reference_tags"])
        except (json.JSONDecodeError, TypeError):
            tags = []
        if tags and mstatus != "provided":
            embed.add_field(name="🎞️ 참조 소재 (AI 자동 선택)", value=", ".join(tags)[:250], inline=False)
    embed.set_footer(text=f"queue #{item['id']} · 승인/거절을 눌러주세요")
    return embed


@app_commands.command(name="소재", description="참조 이미지를 라이브러리에 저장하고, 큐 항목에 연결합니다")
@app_commands.describe(image="올릴 이미지 (png/jpg/webp, 8MB 이하)",
                       tag="소재 태그 (비우면 AI 가 이미지를 보고 생성)",
                       description="AI 가 고를 때 참고할 한 줄 설명 (비우면 AI 가 생성)",
                       queue_id="연결할 승인 카드의 queue # (0 이면 라이브러리에만 저장)")
async def cmd_material(interaction: discord.Interaction, image: discord.Attachment, tag: str = "",
                       description: str = "", queue_id: int = 0):
    if not _is_approver(interaction.user):
        await interaction.response.send_message("권한이 없습니다.", ephemeral=True)
        return
    mime = (image.content_type or "").split(";")[0]
    if mime not in _EXT_BY_MIME:
        await interaction.response.send_message("png/jpg/webp 이미지만 올릴 수 있습니다.", ephemeral=True)
        return
    if image.size > MAX_UPLOAD_BYTES:
        await interaction.response.send_message("8MB 이하 이미지만 가능합니다.", ephemeral=True)
        return
    tag = _slug(tag)
    item = None
    if queue_id:
        item = db.get_by_id(queue_id)
        if not item or item["status"] in ("rejected", "posted"):
            await interaction.response.send_message(
                f"queue #{queue_id} 은(는) 연결할 수 없는 항목입니다 (없거나 이미 마감).", ephemeral=True)
            return
    await interaction.response.defer(ephemeral=True, thinking=True)

    data = await image.read()
    description = description.strip()
    if not tag or not description:
        ai_tag, ai_desc = await _ai_describe(data, mime, description or tag, item)
        tag = tag or ai_tag
        description = description or ai_desc
    asset_id, public_url = await _store_asset(data, mime, tag, description,
                                              queue_id if item else None)
    msg = f"✅ 소재 #{asset_id} `{tag}` 저장"
    if description:
        msg += f"\n> {description[:300]}"
    if not public_url:
        msg += "\n(⚠️ Supabase 업로드 실패 — 로컬에만 저장됨)"
    if item:
        msg += f"\nqueue #{queue_id} 에 연결했습니다. 승인 시 참조 이미지로 사용됩니다."
        if interaction.channel is not None:
            await _refresh_card(interaction.channel, queue_id)
    await interaction.followup.send(msg, ephemeral=True)


@app_commands.command(name="라이브러리", description="저장된 소재 목록을 봅니다")
async def cmd_library(interaction: discord.Interaction):
    assets = db.list_assets()
    if not assets:
        await interaction.response.send_message("저장된 소재가 없습니다. `/소재` 로 추가하세요.", ephemeral=True)
        return
    lines = [
        f"#{a['id']} `{a['tag']}`{' 📌' if a.get('pinned') else ''} · 사용 {a.get('use_count') or 0}회"
        + (f" — {a['description']}" if a.get("description") else "")
        for a in assets]
    text = f"소재 {len(assets)}장\n" + "\n".join(lines)
    if len(text) > 1900:
        text = text[:1900].rsplit("\n", 1)[0] + "\n…(생략)"
    await interaction.response.send_message(text, ephemeral=True)


@app_commands.command(name="고정", description="소재를 정리 대상에서 제외(고정)하거나 해제합니다")
@app_commands.describe(asset_id="소재 번호 (/라이브러리 에서 확인)")
async def cmd_pin(interaction: discord.Interaction, asset_id: int):
    if not _is_approver(interaction.user):
        await interaction.response.send_message("권한이 없습니다.", ephemeral=True)
        return
    new = db.toggle_pin(asset_id)
    if new is None:
        await interaction.response.send_message(f"소재 #{asset_id} 을(를) 찾을 수 없습니다.", ephemeral=True)
        return
    await interaction.response.send_message(
        f"소재 #{asset_id} {'📌 고정됨' if new else '고정 해제'}", ephemeral=True)


class NoxBot(commands.Bot):
    def __init__(self, message_content: bool = True):
        intents = discord.Intents.default()
        if _APPROVER_ROLE_ID:
            intents.members = True  # 역할 확인 시에만 필요
        # 답장 메시지의 첨부 사진을 읽으려면 필요 (개발자 포털에서 Message Content Intent 를 켜야 함)
        intents.message_content = message_content
        self.has_message_content = message_content
        super().__init__(command_prefix="!nox ", intents=intents)

    async def setup_hook(self):
        # 두 동적 버튼 클래스를 한 번만 등록 → 모든 row 의 버튼이 재시작 후에도 동작
        self.add_dynamic_items(ApproveButton, RejectButton, NeedMaterialButton,
                               SkipMaterialButton, LibDeleteButton, LibKeepButton)
        for cmd in (cmd_material, cmd_library, cmd_pin):
            self.tree.add_command(cmd)
        try:
            guild_id = _env_int("DISCORD_GUILD_ID")
            if guild_id:   # 길드 한정 sync 는 즉시 반영
                guild = discord.Object(id=guild_id)
                self.tree.copy_global_to(guild=guild)
                await self.tree.sync(guild=guild)
            else:
                await self.tree.sync()
        except discord.DiscordException as e:
            print(f"[bot] 슬래시 커맨드 sync 실패 (초대 시 applications.commands 스코프 필요): {e}",
                  file=sys.stderr)
        self.poll_pending.start()

    async def on_ready(self):
        print(f"[bot] 로그인: {self.user} (channel_id={CHANNEL_ID})")

    async def on_message(self, message: discord.Message):
        """'이미지 첨부' 안내 메시지(또는 승인 카드)에 답장으로 올린 사진 → AI 설명 → 라이브러리 저장·카드 연결."""
        if message.author.bot or message.reference is None or message.channel.id != CHANNEL_ID:
            return
        ref = message.reference.resolved
        if not isinstance(ref, discord.Message):
            try:
                ref = await message.channel.fetch_message(message.reference.message_id)
            except discord.DiscordException:
                return
        if ref.author.id != self.user.id:
            return
        m = _UPLOAD_RE.search(ref.content or "")
        if not m and ref.embeds and ref.embeds[0].footer and ref.embeds[0].footer.text:
            m = _CARD_FOOTER_RE.search(ref.embeds[0].footer.text)
        if not m:
            return
        qid = int(m.group(1))

        if not _is_approver(message.author):
            await message.reply("권한이 없습니다.", mention_author=False)
            return
        item = db.get_by_id(qid)
        if not item or item["status"] in ("approved", "rejected", "posted"):
            await message.reply(f"queue #{qid} 은(는) 이미 처리된 항목이라 소재를 연결할 수 없습니다.",
                                mention_author=False)
            return
        images = [a for a in message.attachments
                  if (a.content_type or "").split(";")[0] in _EXT_BY_MIME][:MAX_REPLY_IMAGES]
        if not images:
            if not message.attachments:
                tip = "" if self.has_message_content else \
                    " (봇이 첨부를 못 보는 상태 — 개발자 포털에서 Message Content Intent 를 켜주세요)"
                await message.reply(f"사진이 첨부되지 않았습니다{tip}.", mention_author=False)
            else:
                await message.reply("png/jpg/webp 이미지만 올릴 수 있습니다.", mention_author=False)
            return

        note = (message.content or "").strip()
        lines = []
        async with message.channel.typing():
            for att in images:
                if att.size > MAX_UPLOAD_BYTES:
                    lines.append(f"⚠️ `{att.filename}` — 8MB 초과로 건너뜀")
                    continue
                mime = (att.content_type or "").split(";")[0]
                data = await att.read()
                tag, desc = await _ai_describe(data, mime, note, item)
                asset_id, public_url = await _store_asset(data, mime, tag, desc, qid)
                line = f"✅ 소재 #{asset_id} `{tag}`" + (f" — {desc[:200]}" if desc else "")
                if not public_url:
                    line += " (⚠️ Supabase 업로드 실패, 로컬에만 저장)"
                lines.append(line)
                print(f"[bot] 소재 #{asset_id} `{tag}` 저장 → queue #{qid} 연결")
        await _refresh_card(message.channel, qid)
        lines.append(f"queue #{qid} 에 연결했습니다. 승인 시 참조 이미지로 사용됩니다.")
        await message.reply("\n".join(lines)[:1900], mention_author=False)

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
            elif str(item.get("original_image_url") or "").startswith("http"):
                embed.set_thumbnail(url=item["original_image_url"])   # 승인 전 원본 썸네일 미리보기
            try:
                sent = await channel.send(
                    embed=embed, files=files,
                    view=ApprovalView(item["id"], show_skip=item.get("material_status") == "suggested"))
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
                # 필드(출처·소재 상태)만 새로 계산해 교체 (이미지/제목 등은 유지)
                _apply_fresh_fields(embed, item)
                await msg.edit(embed=embed)
                db.clear_update(item["id"])
                print(f"[bot] 출처 갱신: queue #{item['id']}")
            except (discord.NotFound, discord.DiscordException, ValueError) as e:
                # 메시지를 못 찾거나 편집 실패 → 플래그만 해제(무한 재시도 방지)
                db.clear_update(item["id"])
                print(f"[bot] 출처 갱신 실패 queue #{item['id']}: {e}", file=sys.stderr)

        # 3) cleanup.py 가 만든 라이브러리 삭제 후보 → 승인 요청 전송
        for batch in db.get_cleanup_batches("open"):
            ids = json.loads(batch["asset_ids"])
            assets = db.get_assets_by_ids(ids)
            if not assets:
                db.set_cleanup_status(batch["id"], "done")
                continue
            lines = "\n".join(
                f"• #{a['id']} `{a['tag']}` — 사용 {a.get('use_count') or 0}회, "
                f"마지막 {(a.get('last_used_at') or a['created_at'])[:10]}" for a in assets)
            embed = discord.Embed(
                title="🧹 소재 라이브러리 정리 제안",
                description=f"오래 쓰이지 않은 소재 {len(assets)}장을 삭제할까요?\n\n{lines}"[:4000],
                color=discord.Color.orange())
            embed.set_footer(text=f"batch #{batch['id']} · 보류 시 미사용 기간이 초기화됩니다")
            try:
                sent = await channel.send(embed=embed, view=LibCleanupView(batch["id"]))
                db.set_cleanup_status(batch["id"], "sent", message_id=sent.id)
            except discord.DiscordException as e:
                print(f"[bot] 정리 제안 전송 실패 batch #{batch['id']}: {e}", file=sys.stderr)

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
    try:
        NoxBot().run(TOKEN)
    except discord.PrivilegedIntentsRequired:
        # 포털에서 인텐트를 아직 안 켰으면 봇을 죽이지 말고 답장 업로드만 빼고 구동
        print("[bot] ⚠️ Message Content Intent 가 꺼져 있어 답장 사진 업로드가 동작하지 않습니다. "
              "Discord 개발자 포털 → Bot → Privileged Gateway Intents 에서 켜주세요.", file=sys.stderr)
        NoxBot(message_content=False).run(TOKEN)


if __name__ == "__main__":
    main()
