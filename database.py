import time
from discord.ext import commands

@bot.event
async def on_voice_state_update(member, before, after):
    if member.bot:
        return
    
    # Вход в голосовой канал
    if before.channel is None and after.channel is not None:
        await db.execute(
            "INSERT OR REPLACE INTO voice_sessions VALUES (?, ?, ?, ?)",
            (member.id, member.guild.id, after.channel.id, int(time.time()))
        )
    
    # Выход из голосового канала
    elif before.channel is not None and after.channel is None:
        row = await db.fetchone(
            "SELECT join_time FROM voice_sessions WHERE user_id=? AND guild_id=?",
            (member.id, member.guild.id)
        )
        if row:
            duration = int(time.time()) - row[0]
            await db.execute(
                "DELETE FROM voice_sessions WHERE user_id=? AND guild_id=?",
                (member.id, member.guild.id)
            )
            # Записываем в ежедневную статистику
            today = time.strftime("%Y-%m-%d")
            await db.execute("""
                INSERT INTO daily_stats (user_id, guild_id, date, voice_seconds)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(user_id, guild_id, date) 
                DO UPDATE SET voice_seconds = voice_seconds + ?
            """, (member.id, member.guild.id, today, duration, duration))