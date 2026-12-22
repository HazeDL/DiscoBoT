import os
import time
import datetime
import discord
import aiosqlite

DB_PATH = os.getenv("DB_PATH", "bot.db")


async def init_db():
    os.makedirs(os.path.dirname(os.path.abspath(DB_PATH)), exist_ok=True)
    async with aiosqlite.connect(DB_PATH) as db:
        await db.executescript("""
            CREATE TABLE IF NOT EXISTS daily_stats (
                user_id INTEGER, guild_id INTEGER, date TEXT,
                messages INTEGER DEFAULT 0, voice_seconds INTEGER DEFAULT 0,
                PRIMARY KEY (user_id, guild_id, date)
            );
            CREATE TABLE IF NOT EXISTS user_levels (
                user_id INTEGER, guild_id INTEGER,
                total_xp INTEGER DEFAULT 0, level INTEGER DEFAULT 0,
                PRIMARY KEY (user_id, guild_id)
            );
            CREATE TABLE IF NOT EXISTS voice_sessions (
                user_id INTEGER, guild_id INTEGER,
                channel_id INTEGER, join_time INTEGER,
                PRIMARY KEY (user_id, guild_id)
            );
            CREATE TABLE IF NOT EXISTS bot_messages (
                channel_id INTEGER, key TEXT, message_id INTEGER,
                PRIMARY KEY (channel_id, key)
            );
        """)
        await db.commit()


async def get_user_level(user_id, guild_id):
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT total_xp, level FROM user_levels WHERE user_id=? AND guild_id=?",
            (user_id, guild_id)
        ) as cur:
            return await cur.fetchone()


async def add_xp(user_id, guild_id, amount):
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT total_xp, level FROM user_levels WHERE user_id=? AND guild_id=?",
            (user_id, guild_id)
        ) as cur:
            row = await cur.fetchone()
        total_xp, level = row if row else (0, 0)
        total_xp += amount
        new_level = int((total_xp / 100) ** 0.5)
        await db.execute("""
            INSERT INTO user_levels (user_id, guild_id, total_xp, level)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(user_id, guild_id)
            DO UPDATE SET total_xp=?, level=?
        """, (user_id, guild_id, total_xp, new_level, total_xp, new_level))
        await db.commit()
        return new_level > level


async def get_live_voice_seconds(guild_id):
    now = int(time.time())
    result = {}
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT user_id, join_time FROM voice_sessions WHERE guild_id=?",
            (guild_id,)
        ) as cur:
            rows = await cur.fetchall()
    today_start = int(datetime.datetime.combine(datetime.date.today(), datetime.time.min).timestamp())
    for user_id, join_time in rows:
        start = max(join_time, today_start)
        if now > start:
            result[user_id] = now - start
    return result


async def get_stats(guild_id, period="today"):
    live = await get_live_voice_seconds(guild_id)
    async with aiosqlite.connect(DB_PATH) as db:
        if period == "today":
            today = time.strftime("%Y-%m-%d")
            query = """SELECT user_id, SUM(messages), SUM(voice_seconds)
                       FROM daily_stats WHERE guild_id=? AND date=? GROUP BY user_id"""
            params = (guild_id, today)
        elif period == "week":
            date_from = (datetime.date.today() - datetime.timedelta(days=7)).isoformat()
            query = """SELECT user_id, SUM(messages), SUM(voice_seconds)
                       FROM daily_stats WHERE guild_id=? AND date >= ? GROUP BY user_id"""
            params = (guild_id, date_from)
        else:
            query = """SELECT user_id, SUM(messages), SUM(voice_seconds)
                       FROM daily_stats WHERE guild_id=? GROUP BY user_id"""
            params = (guild_id,)
        async with db.execute(query, params) as cur:
            rows = await cur.fetchall()

    data = {}
    for uid, msg, voice in rows:
        data[uid] = [msg or 0, voice or 0]

    if period in ("today", "week"):
        for uid, secs in live.items():
            if uid not in data:
                data[uid] = [0, 0]
            data[uid][1] += secs

    return sorted(
        ((uid, vals[0], vals[1]) for uid, vals in data.items()),
        key=lambda x: (x[1] + x[2] / 60),
        reverse=True
    )


async def get_live_xp_breakdown(user_id, guild_id):
    """
    Возвращает (messages, voice_seconds, total_xp_live, level_live, saved_total_xp, saved_level).
    Учитывает как сохранённую статистику (daily_stats), так и текущую голосовую сессию.
    """
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT COALESCE(SUM(messages),0), COALESCE(SUM(voice_seconds),0) "
            "FROM daily_stats WHERE user_id=? AND guild_id=?",
            (user_id, guild_id)
        ) as cur:
            msg_row = await cur.fetchone()
        messages, saved_voice = msg_row if msg_row else (0, 0)

        # Живая голосовая сессия
        async with db.execute(
            "SELECT join_time FROM voice_sessions WHERE user_id=? AND guild_id=?",
            (user_id, guild_id)
        ) as cur:
            session = await cur.fetchone()

    live_voice = 0
    if session:
        now = int(time.time())
        live_voice = max(now - session[0], 0)

    total_voice = saved_voice + live_voice
    live_xp = messages * 1 + (total_voice // 60) * 1
    level_live = int((live_xp / 100) ** 0.5)

    # Сохранённые значения user_levels (для сравнения/отладки)
    saved = await get_user_level(user_id, guild_id)
    saved_xp, saved_level = saved if saved else (0, 0)

    return messages, total_voice, live_xp, level_live, saved_xp, saved_level


def plural(n, one, few, many):
    n = abs(n) % 100
    if 11 <= n <= 19:
        return many
    n %= 10
    if n == 1:
        return one
    if 2 <= n <= 4:
        return few
    return many


def format_duration(total_seconds: int) -> str:
    total_seconds = int(total_seconds)
    hours, rem = divmod(total_seconds, 3600)
    minutes, seconds = divmod(rem, 60)
    parts = []
    if hours:
        parts.append(f"{hours} {plural(hours, 'час', 'часа', 'часов')}")
    if minutes or hours:
        parts.append(f"{minutes} {plural(minutes, 'минута', 'минуты', 'минут')}")
    parts.append(f"{seconds} {plural(seconds, 'секунда', 'секунды', 'секунд')}")
    return " ".join(parts)


def build_stats_embed(guild, rows, period):
    titles = {
        "today": "Статистика сервера за сегодня",
        "week": "Статистика сервера за неделю",
        "all": "Статистика сервера за всё время",
    }
    period_text = {
        "today": "сегодняшний день",
        "week": "последние семь дней",
        "all": "всё время существования сервера",
    }
    title = titles[period]
    span = period_text[period]

    if not rows:
        description = "Пока нет данных. Активность появится, как только участники начнут общаться и заходить в голосовые каналы."
        top_value = "—"
        summary = "Статистика обновляется в реальном времени."
    else:
        lines = []
        for i, (uid, msg, voice) in enumerate(rows[:10], 1):
            member = guild.get_member(uid)
            name = member.display_name if member else f"User {uid}"
            duration_str = format_duration(voice)
            msg_str = f"{msg} {plural(msg, 'сообщение', 'сообщения', 'сообщений')}"
            lines.append(f"{i}. **{name}** - `{msg_str}`, `{duration_str}`")
        top_value = "\n".join(lines)
        total_msgs = sum(m for _, m, _ in rows)
        total_voice = sum(v for _, _, v in rows)
        total_msgs_str = f"{total_msgs} {plural(total_msgs, 'сообщение', 'сообщения', 'сообщений')}"
        description = (
            f"За {span} участники отправили `{total_msgs_str}` "
            f"и провели в голосовых каналах `{format_duration(total_voice)}`."
        )
        summary = "Данные автоматически пересчитываются в реальном времени."

    embed = discord.Embed(
        title=title,
        description=description,
        color=discord.Color.from_rgb(88, 101, 242),
    )
    embed.add_field(name="Топ участников", value=top_value, inline=False)
    embed.add_field(name="Активность в реальном времени", value=summary, inline=False)
    embed.set_footer(text="Статистика сервера • обновляется автоматически")
    return embed


def build_level_embed(guild, member, total_xp, level, messages, voice_seconds):
    next_level = level + 1
    current_required = (level ** 2) * 100
    next_required = (next_level ** 2) * 100
    progress = max(total_xp - current_required, 0)
    span = max(next_required - current_required, 1)
    need = max(next_required - total_xp, 0)

    msg_str = f"{messages} {plural(messages, 'сообщение', 'сообщения', 'сообщений')}"
    time_str = format_duration(voice_seconds)

    embed = discord.Embed(
        title=f"Уровень участника {member.display_name}",
        description=(
            f"Участник **{member.mention}** имеет уровень `{level}` "
            f"и общий опыт `{total_xp} XP`.\n"
            f"До следующего уровня осталось `{need} XP`."
        ),
        color=discord.Color.from_rgb(88, 101, 242),
    )
    embed.add_field(
        name="Текущая активность",
        value=f"Сообщений: `{msg_str}`\nВремя в голосе: `{time_str}`",
        inline=False,
    )
    embed.add_field(
        name="Прогресс до следующего уровня",
        value=f"`{progress} / {span} XP` (уровень `{level}` → `{next_level}`)",
        inline=False,
    )
    embed.set_footer(text="Статистика сервера • уровни обновляются автоматически")
    return embed
