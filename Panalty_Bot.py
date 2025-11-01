import os
import sqlite3
import asyncio
from datetime import datetime
import discord
from discord import app_commands

TOKEN = os.getenv("DISCORD_TOKEN")

INTENTS = discord.Intents.none()  # 슬래시 전용이면 기본으로 충분
CLIENT = discord.Client(intents=INTENTS)
TREE = app_commands.CommandTree(CLIENT)

DB_PATH = "finebot.db"

# ---------- DB 유틸 ----------
def db():
    conn = sqlite3.connect(DB_PATH)
    conn.execute("PRAGMA foreign_keys = ON")
    return conn

def init_db():
    conn = db()
    cur = conn.cursor()
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS fines (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            guild_id INTEGER NOT NULL,
            name TEXT NOT NULL,
            date TEXT NOT NULL,        -- YYYY-MM-DD
            amount INTEGER NOT NULL,
            note TEXT,
            created_at TEXT NOT NULL   -- ISO timestamp
        );
        """
    )
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS guild_settings (
            guild_id INTEGER PRIMARY KEY,
            default_amount INTEGER NOT NULL DEFAULT 1000
        );
        """
    )
    conn.commit()
    conn.close()

def normalize_name(s: str) -> str:
    # 공백 정리 + 소문자 변환으로 이름 동등성 확보
    return " ".join(s.strip().split()).lower()

def get_default_amount(guild_id: int) -> int:
    conn = db()
    cur = conn.cursor()
    cur.execute("SELECT default_amount FROM guild_settings WHERE guild_id = ?", (guild_id,))
    row = cur.fetchone()
    conn.close()
    return row[0] if row else 1000

def set_default_amount(guild_id: int, amount: int):
    conn = db()
    cur = conn.cursor()
    cur.execute(
        """
        INSERT INTO guild_settings (guild_id, default_amount)
        VALUES (?, ?)
        ON CONFLICT(guild_id) DO UPDATE SET default_amount=excluded.default_amount
        """,
        (guild_id, amount),
    )
    conn.commit()
    conn.close()

def add_fine(guild_id: int, name: str, date_str: str, amount: int, note: str | None):
    # 날짜 검증
    try:
        datetime.strptime(date_str, "%Y-%m-%d")
    except ValueError:
        raise ValueError("날짜 형식은 YYYY-MM-DD 로 입력해주세요.")
    conn = db()
    cur = conn.cursor()
    cur.execute(
        """
        INSERT INTO fines (guild_id, name, date, amount, note, created_at)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (guild_id, name.strip(), date_str, amount, note, datetime.now().isoformat(timespec="seconds")),
    )
    conn.commit()
    conn.close()

def sum_all(guild_id: int):
    conn = db()
    cur = conn.cursor()
    cur.execute(
        """
        SELECT name, SUM(amount) AS total, COUNT(*) AS cnt
        FROM fines
        WHERE guild_id = ?
        GROUP BY LOWER(TRIM(name))
        ORDER BY total DESC, name ASC
        """,
        (guild_id,),
    )
    rows = cur.fetchall()
    conn.close()
    return rows

def sum_one(guild_id: int, name: str):
    conn = db()
    cur = conn.cursor()
    cur.execute(
        """
        SELECT COALESCE(SUM(amount),0), COUNT(*)
        FROM fines
        WHERE guild_id = ? AND LOWER(TRIM(name)) = ?
        """,
        (guild_id, normalize_name(name)),
    )
    total, cnt = cur.fetchone()
    cur.execute(
        """
        SELECT id, date, amount, note, created_at
        FROM fines
        WHERE guild_id = ? AND LOWER(TRIM(name)) = ?
        ORDER BY date ASC, id ASC
        """,
        (guild_id, normalize_name(name)),
    )
    rows = cur.fetchall()
    conn.close()
    return total, cnt, rows

def cancel_latest(guild_id: int, name: str, date_or_none: str | None):
    conn = db()
    cur = conn.cursor()
    if date_or_none:
        # 주어진 날짜 중 가장 최근에 입력된 1건
        cur.execute(
            """
            SELECT id FROM fines
            WHERE guild_id = ? AND LOWER(TRIM(name)) = ? AND date = ?
            ORDER BY id DESC
            LIMIT 1
            """,
            (guild_id, normalize_name(name), date_or_none),
        )
    else:
        # 해당 인원의 가장 최근 1건
        cur.execute(
            """
            SELECT id FROM fines
            WHERE guild_id = ? AND LOWER(TRIM(name)) = ?
            ORDER BY id DESC
            LIMIT 1
            """,
            (guild_id, normalize_name(name)),
        )
    row = cur.fetchone()
    if not row:
        conn.close()
        return False
    fine_id = row[0]
    cur.execute("DELETE FROM fines WHERE id = ?", (fine_id,))
    conn.commit()
    conn.close()
    return True

def reset_all(guild_id: int):
    conn = db()
    cur = conn.cursor()
    cur.execute("DELETE FROM fines WHERE guild_id = ?", (guild_id,))
    conn.commit()
    conn.close()

# ---------- 봇 준비 ----------
@CLIENT.event
async def on_ready():
    init_db()
    # 길드별로 동기화하면 더 빠름. 전역 동기화는 1시간 이상 걸릴 수 있음.
    try:
        for g in CLIENT.guilds:
            await TREE.sync(guild=g)
        print(f"Logged in as {CLIENT.user} (synced to {len(CLIENT.guilds)} guilds)")
    except Exception as e:
        print("Command sync error:", e)

# ---------- 명령들 ----------
@TREE.command(name="도움말", description="벌금 봇 사용법을 보여줍니다.")
async def help_cmd(interaction: discord.Interaction):
    text = (
        "**불참 벌금 봇 사용법**\n"
        "• `/벌금 이름 날짜 [금액] [메모]`  — 불참 벌금을 추가합니다. (예: `/벌금 홍길동 2025-11-01 1000`) \n"
        "• `/log`  — 전체 인원의 누적 요약을 봅니다.\n"
        "• `/log 이름`  — 해당 인원의 누적과 상세 일자를 봅니다. (예: `/log 홍길동`)\n"
        "• `/취소 이름 [날짜]`  — 최근 1건 또는 해당 날짜의 최근 1건을 취소합니다. (예: `/취소 홍길동 2025-11-01`)\n"
        "• `/리셋 확인:true`  — **관리자만** 전체 기록을 초기화합니다.\n"
        "• `/설정벌금 금액`  — **관리자만** 기본 벌금(미입력 시 1000원)을 변경합니다.\n"
        "\n"
        "※ 날짜 형식은 `YYYY-MM-DD` 입니다.\n"
        "※ 이름은 자유 텍스트(스터디 명부 이름 권장)이며, 대소문자/공백은 자동 정리됩니다.\n"
    )
    await interaction.response.send_message(text, ephemeral=True)

@TREE.command(name="벌금", description="불참 벌금을 기록합니다: /벌금 이름 날짜 [금액] [메모]")
@app_commands.describe(
    이름="불참한 사람의 이름(자유 텍스트)",
    날짜="YYYY-MM-DD 형식",
    금액="기본은 길드 설정값(기본 1000원)",
    메모="선택 메모(예: 지각, 개인사정 등)"
)
async def add_fine_cmd(
    interaction: discord.Interaction,
    이름: str,
    날짜: str,
    금액: app_commands.Transform[int, app_commands.Range[int, 1, 10_000_000]] | None = None,
    메모: str | None = None
):
    if interaction.guild is None:
        await interaction.response.send_message("길드(서버)에서만 사용할 수 있어요.", ephemeral=True)
        return
    amount = 금액 if 금액 is not None else get_default_amount(interaction.guild.id)
    try:
        add_fine(interaction.guild.id, 이름, 날짜, amount, 메모)
    except ValueError as ve:
        await interaction.response.send_message(f"❌ {ve}", ephemeral=True)
        return
    await interaction.response.send_message(
        f"✅ `{이름}` 님 {날짜} 벌금 **{amount:,}원** 기록 완료{' ('+메모+')' if 메모 else ''}."
    )

@TREE.command(name="log", description="전체 요약 또는 특정 이름의 상세 내역을 보여줍니다.")
@app_commands.describe(이름="특정 인원의 상세 로그를 보려면 입력하세요.")
async def log_cmd(interaction: discord.Interaction, 이름: str | None = None):
    if interaction.guild is None:
        await interaction.response.send_message("길드(서버)에서만 사용할 수 있어요.", ephemeral=True)
        return
    if not 이름:
        rows = sum_all(interaction.guild.id)
        if not rows:
            await interaction.response.send_message("아직 기록이 없어요.")
            return
        lines = ["**전체 누적 요약**"]
        for name, total, cnt in rows:
            lines.append(f"- {name}: **{total:,}원** ({cnt}회)")
        await interaction.response.send_message("\n".join(lines))
    else:
        total, cnt, rows = sum_one(interaction.guild.id, 이름)
        if cnt == 0:
            await interaction.response.send_message(f"`{이름}` 님의 기록이 없어요.")
            return
        lines = [f"**{이름} — 총 {total:,}원 ({cnt}회)**"]
        for (_id, date, amount, note, created_at) in rows:
            note_part = f" — {note}" if note else ""
            lines.append(f"- {date}: {amount:,}원{note_part}")
        # 메시지가 길어질 수 있어 분할 전송
        msg = "\n".join(lines)
        if len(msg) <= 1900:
            await interaction.response.send_message(msg)
        else:
            await interaction.response.send_message(lines[0])
            chunk = []
            size = 0
            for line in lines[1:]:
                if size + len(line) + 1 > 1900:
                    await interaction.followup.send("\n".join(chunk))
                    chunk = [line]
                    size = len(line)
                else:
                    chunk.append(line)
                    size += len(line) + 1
            if chunk:
                await interaction.followup.send("\n".join(chunk))

@TREE.command(name="취소", description="최근 1건 또는 특정 날짜(해당 날짜의 최근 1건)를 취소합니다.")
@app_commands.describe(
    이름="취소할 인원 이름",
    날짜="선택: YYYY-MM-DD (주면 그 날짜의 최근 1건 취소, 미입력 시 전체 최근 1건)"
)
async def cancel_cmd(interaction: discord.Interaction, 이름: str, 날짜: str | None = None):
    if interaction.guild is None:
        await interaction.response.send_message("길드(서버)에서만 사용할 수 있어요.", ephemeral=True)
        return
    if 날짜:
        # 날짜 형식 간단 검증
        try:
            datetime.strptime(날짜, "%Y-%m-%d")
        except ValueError:
            await interaction.response.send_message("날짜 형식은 YYYY-MM-DD 로 입력해주세요.", ephemeral=True)
            return
    ok = cancel_latest(interaction.guild.id, 이름, 날짜)
    if ok:
        await interaction.response.send_message(f"✅ `{이름}` 님의 벌금 1건을 취소했어요{' (날짜: '+날짜+')' if 날짜 else ''}.")
    else:
        await interaction.response.send_message("취소할 항목을 찾지 못했어요.", ephemeral=True)

def is_admin(member: discord.Member) -> bool:
    return member.guild_permissions.manage_guild or member.guild_permissions.administrator

@TREE.command(name="리셋", description="전체 벌금 기록을 초기화합니다. (관리자 전용)")
@app_commands.describe(확인="정말로 초기화하려면 true 로 입력하세요.")
async def reset_cmd(interaction: discord.Interaction, 확인: bool):
    if interaction.guild is None:
        await interaction.response.send_message("길드(서버)에서만 사용할 수 있어요.", ephemeral=True)
        return
    if not isinstance(interaction.user, discord.Member) or not is_admin(interaction.user):
        await interaction.response.send_message("이 명령은 서버 관리자만 사용할 수 있어요.", ephemeral=True)
        return
    if not 확인:
        await interaction.response.send_message("취소되었습니다. 초기화하려면 `/리셋 확인:true` 로 실행하세요.", ephemeral=True)
        return
    reset_all(interaction.guild.id)
    await interaction.response.send_message("🧹 전체 벌금 기록을 초기화했습니다.")

@TREE.command(name="설정벌금", description="기본 벌금 금액을 설정합니다. (관리자 전용)")
@app_commands.describe(금액="기본 벌금 (미입력 시 1000원)")
async def set_default_cmd(interaction: discord.Interaction, 금액: app_commands.Transform[int, app_commands.Range[int, 1, 10_000_000]]):
    if interaction.guild is None:
        await interaction.response.send_message("길드(서버)에서만 사용할 수 있어요.", ephemeral=True)
        return
    if not isinstance(interaction.user, discord.Member) or not is_admin(interaction.user):
        await interaction.response.send_message("이 명령은 서버 관리자만 사용할 수 있어요.", ephemeral=True)
        return
    set_default_amount(interaction.guild.id, 금액)
    await interaction.response.send_message(f"✅ 기본 벌금을 **{금액:,}원**으로 설정했어요.")

# --------- 실행 ---------
if __name__ == "__main__":
    if not TOKEN:
        raise SystemExit("환경변수 DISCORD_TOKEN 을 설정하세요.")
    CLIENT.run(TOKEN)
