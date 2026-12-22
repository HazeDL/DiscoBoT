import discord
import aiosqlite

from levels import (
    DB_PATH, get_stats, build_stats_embed, build_level_embed,
    get_user_level, init_db
)

STATS_CHANNEL_NAME = "📊・статистика"
LEVELS_CHANNEL_NAME = "🏆・уровни"


async def ensure_channel(guild, name):
    channel = discord.utils.get(guild.text_channels, name=name)
    if channel:
        return channel
    overwrites = {
        guild.default_role: discord.PermissionOverwrite(view_channel=True, send_messages=False),
        guild.me: discord.PermissionOverwrite(view_channel=True, send_messages=True, embed_links=True),
    }
    return await guild.create_text_channel(name, overwrites=overwrites)


async def ensure_channels(guild):
    stats_ch = await ensure_channel(guild, STATS_CHANNEL_NAME)
    levels_ch = await ensure_channel(guild, LEVELS_CHANNEL_NAME)
    return stats_ch, levels_ch


async def get_saved_message(channel_id, key):
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT message_id FROM bot_messages WHERE channel_id=? AND key=?",
            (channel_id, key)
        ) as cur:
            row = await cur.fetchone()
    return row[0] if row else None


async def save_message(channel_id, key, message_id):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            CREATE TABLE IF NOT EXISTS bot_messages (
                channel_id INTEGER,
                key TEXT,
                message_id INTEGER,
                PRIMARY KEY (channel_id, key)
            )
        """)
        await db.execute(
            "INSERT OR REPLACE INTO bot_messages (channel_id, key, message_id) VALUES (?, ?, ?)",
            (channel_id, key, message_id)
        )
        await db.commit()


async def ensure_stats_message(bot, guild, stats_ch):
    msg_id = await get_saved_message(stats_ch.id, "stats")
    if msg_id:
        try:
            await stats_ch.fetch_message(msg_id)
            return
        except discord.NotFound:
            pass

    rows = await get_stats(guild.id, "today")
    embed = build_stats_embed(guild, rows, "today")
    msg = await stats_ch.send(embed=embed)
    await save_message(stats_ch.id, "stats", msg.id)


async def ensure_level_messages(bot, guild, levels_ch):
    """Создаёт/обновляет по одному сообщению для каждого участника с активностью."""
    rows = await get_stats(guild.id, "all")
    active_ids = {uid for uid, _, _ in rows}

    for uid in active_ids:
        member = guild.get_member(uid)
        if not member or member.bot:
            continue

        level_row = await get_user_level(uid, guild.id)
        total_xp, level = level_row if level_row else (0, 0)

        messages = 0
        voice_seconds = 0
        for u, m, v in rows:
            if u == uid:
                messages = m
                voice_seconds = v
                break

        embed = build_level_embed(guild, member, total_xp, level, messages, voice_seconds)

        msg_id = await get_saved_message(levels_ch.id, f"level_{uid}")
        if msg_id:
            try:
                msg = await levels_ch.fetch_message(msg_id)
                await msg.edit(embed=embed)
                continue
            except discord.NotFound:
                pass
        msg = await levels_ch.send(embed=embed)
        await save_message(levels_ch.id, f"level_{uid}", msg.id)
