import discord
import aiosqlite

from levels import (
    DB_PATH, get_stats, build_stats_embed,
    get_user_level, get_live_xp_breakdown, init_db
)

STATS_CHANNEL_NAME = "📊・статистика"


async def ensure_stats_channel(guild):
    channel = discord.utils.get(guild.text_channels, name=STATS_CHANNEL_NAME)
    if channel:
        return channel
    overwrites = {
        guild.default_role: discord.PermissionOverwrite(view_channel=True, send_messages=False),
        guild.me: discord.PermissionOverwrite(view_channel=True, send_messages=True, embed_links=True),
    }
    return await guild.create_text_channel(STATS_CHANNEL_NAME, overwrites=overwrites)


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
                channel_id INTEGER, key TEXT, message_id INTEGER,
                PRIMARY KEY (channel_id, key)
            )
        """)
        await db.execute(
            "INSERT OR REPLACE INTO bot_messages (channel_id, key, message_id) VALUES (?, ?, ?)",
            (channel_id, key, message_id)
        )
        await db.commit()


async def ensure_stats_message(bot, guild, stats_ch, view):
    msg_id = await get_saved_message(stats_ch.id, "stats")
    if msg_id:
        try:
            msg = await stats_ch.fetch_message(msg_id)
            return msg
        except discord.NotFound:
            pass

    rows = await get_stats(guild.id, "today")
    embed = build_stats_embed(guild, rows, "today")
    msg = await stats_ch.send(embed=embed, view=view)
    await save_message(stats_ch.id, "stats", msg.id)
    return msg
