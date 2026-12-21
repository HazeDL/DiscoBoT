import os
import time
import datetime
import discord
from discord.ext import commands
from dotenv import load_dotenv
import aiosqlite

load_dotenv()
TOKEN = os.getenv("DISCORD_TOKEN")
DB_PATH = "bot.db"

intents = discord.Intents.default()
intents.message_content = True
intents.voice_states = True
intents.members = True

bot = commands.Bot(command_prefix="!", intents=intents)


async def init_db():
    async with aiosqlite.connect(DB_PATH) as db:
        await db.executescript("""
            CREATE TABLE IF NOT EXISTS daily_stats (
                user_id INTEGER,
                guild_id INTEGER,
                date TEXT,
                messages INTEGER DEFAULT 0,
                voice_seconds INTEGER DEFAULT 0,
                PRIMARY KEY (user_id, guild_id, date)
            );
            CREATE TABLE IF NOT EXISTS user_levels (
                user_id INTEGER,
                guild_id INTEGER,
                total_xp INTEGER DEFAULT 0,
                level INTEGER DEFAULT 0,
                PRIMARY KEY (user_id, guild_id)
            );
            CREATE TABLE IF NOT EXISTS voice_sessions (
                user_id INTEGER,
                guild_id INTEGER,
                channel_id INTEGER,
                join_time INTEGER,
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


async def get_stats(guild_id, period="today"):
    async with aiosqlite.connect(DB_PATH) as db:
        if period == "today":
            today = time.strftime("%Y-%m-%d")
            query = """
                SELECT user_id, SUM(messages), SUM(voice_seconds)
                FROM daily_stats
                WHERE guild_id=? AND date=?
                GROUP BY user_id
                ORDER BY (SUM(messages) + SUM(voice_seconds)/60) DESC
                LIMIT 10
            """
            params = (guild_id, today)
        elif period == "week":
            date_from = (datetime.date.today() - datetime.timedelta(days=7)).isoformat()
            query = """
                SELECT user_id, SUM(messages), SUM(voice_seconds)
                FROM daily_stats
                WHERE guild_id=? AND date >= ?
                GROUP BY user_id
                ORDER BY (SUM(messages) + SUM(voice_seconds)/60) DESC
                LIMIT 10
            """
            params = (guild_id, date_from)
        else:  # all
            query = """
                SELECT user_id, SUM(messages), SUM(voice_seconds)
                FROM daily_stats
                WHERE guild_id=?
                GROUP BY user_id
                ORDER BY (SUM(messages) + SUM(voice_seconds)/60) DESC
                LIMIT 10
            """
            params = (guild_id,)
        async with db.execute(query, params) as cur:
            return await cur.fetchall()


def format_stats(guild, rows, title):
    if not rows:
        return f"**{title}**\nПока нет данных."
    lines = [f"**{title}**"]
    for i, (uid, msg, voice) in enumerate(rows, 1):
        member = guild.get_member(uid)
        name = member.display_name if member else f"User {uid}"
        minutes = voice // 60
        lines.append(f"{i}. {name} — {msg} сообщений, {minutes} мин. в голосе")
    return "\n".join(lines)


class StatsView(discord.ui.View):
    def __init__(self, guild):
        super().__init__(timeout=None)
        self.guild = guild

    @discord.ui.button(label="Статистика за неделю", style=discord.ButtonStyle.primary)
    async def week_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        rows = await get_stats(self.guild.id, "week")
        text = format_stats(self.guild, rows, "Статистика за неделю")
        await interaction.response.edit_message(content=text, view=self)

    @discord.ui.button(label="Статистика за всё время", style=discord.ButtonStyle.secondary)
    async def all_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        rows = await get_stats(self.guild.id, "all")
        text = format_stats(self.guild, rows, "Статистика за всё время")
        await interaction.response.edit_message(content=text, view=self)


@bot.event
async def on_ready():
    await init_db()
    print(f"Бот запущен как {bot.user}")


@bot.event
async def on_voice_state_update(member, before, after):
    if member.bot:
        return
    async with aiosqlite.connect(DB_PATH) as db:
        if before.channel is None and after.channel is not None:
            await db.execute(
                "INSERT OR REPLACE INTO voice_sessions VALUES (?, ?, ?, ?)",
                (member.id, member.guild.id, after.channel.id, int(time.time()))
            )
            await db.commit()
        elif before.channel is not None and after.channel is None:
            async with db.execute(
                "SELECT join_time FROM voice_sessions WHERE user_id=? AND guild_id=?",
                (member.id, member.guild.id)
            ) as cur:
                row = await cur.fetchone()
            if row:
                duration = int(time.time()) - row[0]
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
        elif before.channel != after.channel and after.channel is not None:
            # Переход между каналами: фиксируем время в старом канале
            async with db.execute(
                "SELECT join_time FROM voice_sessions WHERE user_id=? AND guild_id=?",
                (member.id, member.guild.id)
            ) as cur:
                row = await cur.fetchone()
            if row:
                duration = int(time.time()) - row[0]
                today = time.strftime("%Y-%m-%d")
                await db.execute("""
                    INSERT INTO daily_stats (user_id, guild_id, date, voice_seconds)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(user_id, guild_id, date)
                    DO UPDATE SET voice_seconds = voice_seconds + ?
                """, (member.id, member.guild.id, today, duration, duration))
            await db.execute(
                "INSERT OR REPLACE INTO voice_sessions VALUES (?, ?, ?, ?)",
                (member.id, member.guild.id, after.channel.id, int(time.time()))
            )
            await db.commit()

@bot.event
async def on_ready():
    await init_db()
    await bot.change_presence(status=discord.Status.online)
    print(f"Бот запущен как {bot.user}")
    
@bot.event
async def on_message(message):
    if message.author.bot or not message.guild:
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
    text = format_stats(ctx.guild, rows, "Статистика за сегодня")
    view = StatsView(ctx.guild)
    await ctx.send(content=text, view=view)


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
