import os
import time
import datetime
import asyncio
import aiohttp
import discord
from discord.ext import commands, tasks
from dotenv import load_dotenv
import aiosqlite

load_dotenv()
TOKEN = os.getenv("DISCORD_TOKEN")
WEBHOOK_URL = os.getenv("WEBHOOK_URL")
DB_PATH = os.getenv("DB_PATH", "bot.db")

intents = discord.Intents.default()
intents.message_content = True
intents.voice_states = True
intents.members = True

bot = commands.Bot(command_prefix="!", intents=intents)

# (channel_id, message_id) -> {"period": str, "last_hash": str, "guild_id": int}
AUTO_MESSAGES = {}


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
        """)
        await db.commit()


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
    )[:10]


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
        for i, (uid, msg, voice) in enumerate(rows, 1):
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


class StatsView(discord.ui.View):
    def __init__(self, guild, period="today", message_ref=None):
        super().__init__(timeout=None)
        self.guild = guild
        self.period = period
        self.message_ref = message_ref

    async def refresh(self, interaction: discord.Interaction, period: str):
        self.period = period
        if self.message_ref:
            key = (self.message_ref[0], self.message_ref[1])
            if key in AUTO_MESSAGES:
                AUTO_MESSAGES[key]["period"] = period
        rows = await get_stats(self.guild.id, period)
        embed = build_stats_embed(self.guild, rows, period)
        await interaction.response.edit_message(embed=embed, view=self)

    @discord.ui.button(label="Сегодня", style=discord.ButtonStyle.success)
    async def today_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.refresh(interaction, "today")

    @discord.ui.button(label="Статистика за неделю", style=discord.ButtonStyle.primary)
    async def week_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.refresh(interaction, "week")

    @discord.ui.button(label="Статистика за всё время", style=discord.ButtonStyle.secondary)
    async def all_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.refresh(interaction, "all")


async def send_embed_via_webhook(embed, view=None):
    async with aiohttp.ClientSession() as session:
        webhook = discord.Webhook.from_url(WEBHOOK_URL, session=session)
        msg = await webhook.send(
            embed=embed,
            username="Статистика сервера",
            avatar_url=None,
            wait=True,
            view=view,
        )
        return msg.channel.id, msg.id


@tasks.loop(seconds=1)
async def auto_update_loop():
    if not AUTO_MESSAGES:
        return
    for key, info in list(AUTO_MESSAGES.items()):
        channel_id, message_id = key
        period = info["period"]
        guild = bot.get_guild(info["guild_id"])
        if not guild:
            AUTO_MESSAGES.pop(key, None)
            continue
        try:
            rows = await get_stats(guild.id, period)
            embed = build_stats_embed(guild, rows, period)
            new_hash = str(hash(embed.to_dict().__str__()))
            if info.get("last_hash") == new_hash:
                continue
            channel = guild.get_channel(channel_id)
            if not channel:
                AUTO_MESSAGES.pop(key, None)
                continue
            message = await channel.fetch_message(message_id)
            view = StatsView(guild, period, message_ref=(channel_id, message_id))
            await message.edit(embed=embed, view=view)
            AUTO_MESSAGES[key]["last_hash"] = new_hash
        except discord.NotFound:
            AUTO_MESSAGES.pop(key, None)
        except discord.HTTPException as e:
            if e.status == 429:
                await asyncio.sleep(5)
            continue


@bot.event
async def on_ready():
    await init_db()
    print("DB path:", os.path.abspath(DB_PATH))
    await bot.change_presence(status=discord.Status.online)
    if not auto_update_loop.is_running():
        auto_update_loop.start()
    print(f"Бот запущен как {bot.user}")


@bot.event
async def on_voice_state_update(member, before, after):
    if member.bot:
        return
    now = int(time.time())
    async with aiosqlite.connect(DB_PATH) as db:
        if before.channel is not None and after.channel is None:
            async with db.execute(
                "SELECT join_time FROM voice_sessions WHERE user_id=? AND guild_id=?",
                (member.id, member.guild.id)
            ) as cur:
                row = await cur.fetchone()
            if row:
                duration = now - row[0]
                await db.execute(
                    "DELETE FROM voice_sessions WHERE user_id=? AND guild_id=?",
                    (member.id, member.guild.id)
                )
                today = time.strftime("%Y-%m-%d")
                await db.execute("""
                    INSERT INTO daily_stats (user_id, guild_id, date, voice_seconds)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(user_id, guild_id, date)
                    DO UPDATE SET voice_seconds = voice_seconds + ?
                """, (member.id, member.guild.id, today, duration, duration))
                await db.commit()
                await add_xp(member.id, member.guild.id, duration // 60)
        elif before.channel is None and after.channel is not None:
            await db.execute(
                "INSERT OR REPLACE INTO voice_sessions VALUES (?, ?, ?, ?)",
                (member.id, member.guild.id, after.channel.id, now)
            )
            await db.commit()
        elif before.channel != after.channel and after.channel is not None:
            async with db.execute(
                "SELECT join_time FROM voice_sessions WHERE user_id=? AND guild_id=?",
                (member.id, member.guild.id)
            ) as cur:
                row = await cur.fetchone()
            if row:
                duration = now - row[0]
                today = time.strftime("%Y-%m-%d")
                await db.execute("""
                    INSERT INTO daily_stats (user_id, guild_id, date, voice_seconds)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(user_id, guild_id, date)
                    DO UPDATE SET voice_seconds = voice_seconds + ?
                """, (member.id, member.guild.id, today, duration, duration))
            await db.execute(
                "INSERT OR REPLACE INTO voice_sessions VALUES (?, ?, ?, ?)",
                (member.id, member.guild.id, after.channel.id, now)
            )
            await db.commit()


@bot.event
async def on_message(message):
    if message.author.bot or not message.guild:
        return
    if message.webhook_id is not None:
        return
    async with aiosqlite.connect(DB_PATH) as db:
        today = time.strftime("%Y-%m-%d")
        await db.execute("""
            INSERT INTO daily_stats (user_id, guild_id, date, messages)
            VALUES (?, ?, ?, 1)
            ON CONFLICT(user_id, guild_id, date)
            DO UPDATE SET messages = messages + 1
        """, (message.author.id, message.guild.id, today))
        await db.commit()
    leveled_up = await add_xp(message.author.id, message.guild.id, 1)
    if leveled_up:
        await message.channel.send(f"🎉 {message.author.mention} достиг нового уровня!")
    await bot.process_commands(message)


@bot.command(name="stats")
async def stats_command(ctx):
    rows = await get_stats(ctx.guild.id, "today")
    embed = build_stats_embed(ctx.guild, rows, "today")
    view = StatsView(ctx.guild, "today", message_ref=(ctx.channel.id, 0))

    if WEBHOOK_URL:
        channel_id, message_id = await send_embed_via_webhook(embed, view)
        view.message_ref = (channel_id, message_id)
        AUTO_MESSAGES[(channel_id, message_id)] = {
            "period": "today",
            "last_hash": None,
            "guild_id": ctx.guild.id,
        }
    else:
        msg = await ctx.send(embed=embed, view=view)
        view.message_ref = (ctx.channel.id, msg.id)
        AUTO_MESSAGES[(ctx.channel.id, msg.id)] = {
            "period": "today",
            "last_hash": None,
            "guild_id": ctx.guild.id,
        }


@bot.command(name="level")
async def level_command(ctx):
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT total_xp, level FROM user_levels WHERE user_id=? AND guild_id=?",
            (ctx.author.id, ctx.guild.id)
        ) as cur:
            row = await cur.fetchone()
    if not row:
        await ctx.send(f"{ctx.author.mention}, у тебя пока 0 опыта.")
    else:
        await ctx.send(f"{ctx.author.mention}, уровень {row[1]}, опыт {row[0]}.")


if __name__ == "__main__":
    bot.run(TOKEN)
