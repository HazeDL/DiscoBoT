import os
import time
import datetime
from datetime import timezone, timedelta
import asyncio
import aiohttp
import discord
from discord.ext import commands, tasks
from discord import app_commands
from dotenv import load_dotenv
import aiosqlite

from levels import (
    init_db, add_xp, get_user_level, get_live_voice_seconds,
    get_stats, build_stats_embed, build_level_embed,
    get_live_xp_breakdown, format_duration, plural, DB_PATH
)
from channels import (
    ensure_stats_channel, ensure_stats_message,
    get_saved_message, save_message,
    STATS_CHANNEL_NAME
)

load_dotenv()
TOKEN = os.getenv("DISCORD_TOKEN")
WEBHOOK_URL = os.getenv("WEBHOOK_URL")

intents = discord.Intents.default()
intents.message_content = True
intents.voice_states = True
intents.members = True

bot = commands.Bot(command_prefix="!", intents=intents)
AUTO_MESSAGES = {}


def get_msk_time() -> str:
    """Возвращает текущую дату и время по МСК (UTC+3) в формате Majestic"""
    msk = timezone(timedelta(hours=3))
    now = datetime.datetime.now(msk)
    return now.strftime("Дата: %d.%m.%Y %H:%M")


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

    @discord.ui.button(label="Статистика за всё время", style=discord.ButtonStyle.secondary)
    async def all_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        rows = await get_stats(self.guild.id, "all")
        embed = build_stats_embed(self.guild, rows, "all")
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @discord.ui.button(label="Мой уровень", style=discord.ButtonStyle.primary)
    async def my_level_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        member = interaction.user
        messages, voice_seconds, live_xp, live_level, saved_xp, saved_level = \
            await get_live_xp_breakdown(member.id, self.guild.id)
        total_xp = max(live_xp, saved_xp)
        level = int((total_xp / 100) ** 0.5)
        embed = build_level_embed(self.guild, member, total_xp, level, messages, voice_seconds)
        await interaction.response.send_message(embed=embed, ephemeral=True)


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


@tasks.loop(seconds=10)
async def auto_update_loop():
    if AUTO_MESSAGES:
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
                    await asyncio.sleep(10)
                continue

    for guild in bot.guilds:
        stats_ch = discord.utils.get(guild.text_channels, name=STATS_CHANNEL_NAME)
        if stats_ch:
            try:
                msg_id = await get_saved_message(stats_ch.id, "stats")
                if msg_id:
                    rows = await get_stats(guild.id, "today")
                    embed = build_stats_embed(guild, rows, "today")
                    message = await stats_ch.fetch_message(msg_id)
                    view = StatsView(guild, "today", message_ref=(stats_ch.id, msg_id))
                    await message.edit(embed=embed, view=view)
            except discord.NotFound:
                view = StatsView(guild, "today", message_ref=(stats_ch.id, 0))
                msg = await ensure_stats_message(bot, guild, stats_ch, view)
                view.message_ref = (stats_ch.id, msg.id)
            except discord.HTTPException:
                pass


@bot.event
async def on_ready():
    await init_db()
    print("DB path:", os.path.abspath(DB_PATH))
    await bot.change_presence(status=discord.Status.online)

    # Исправление дублирования команд:
    # Удаляем локальные копии команд с серверов и регистрируем только один общий глобальный список
    try:
        for guild in bot.guilds:
            bot.tree.clear_commands(guild=guild)
            await bot.tree.sync(guild=guild)
        synced = await bot.tree.sync()
        print(f"Успешно синхронизировано {len(synced)} уникальных команд")
    except Exception as e:
        print(f"Ошибка синхронизации команд: {e}")

    for guild in bot.guilds:
        try:
            stats_ch = await ensure_stats_channel(guild)
            view = StatsView(guild, "today")
            msg = await ensure_stats_message(bot, guild, stats_ch, view)
            view.message_ref = (stats_ch.id, msg.id)
        except discord.Forbidden:
            print(f"Нет прав для создания канала на сервере {guild.name}")
        except discord.HTTPException as e:
            print(f"Ошибка канала на {guild.name}: {e}")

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
    today = time.strftime("%Y-%m-%d")
    async with aiosqlite.connect(DB_PATH) as db:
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


# =====================================================================
#                     КОМАНДЫ СТАТИСТИКИ
# =====================================================================

@bot.tree.command(name="stats", description="Показать статистику сервера")
async def stats_slash(interaction: discord.Interaction):
    rows = await get_stats(interaction.guild.id, "today")
    embed = build_stats_embed(interaction.guild, rows, "today")
    view = StatsView(interaction.guild, "today")
    if WEBHOOK_URL:
        await interaction.response.send_message("Отправляю статистику...", ephemeral=True)
        channel_id, message_id = await send_embed_via_webhook(embed, view)
        AUTO_MESSAGES[(channel_id, message_id)] = {
            "period": "today",
            "last_hash": None,
            "guild_id": interaction.guild.id,
        }
    else:
        await interaction.response.send_message(embed=embed, view=view)
        msg = await interaction.original_response()
        AUTO_MESSAGES[(msg.channel.id, msg.id)] = {
            "period": "today",
            "last_hash": None,
            "guild_id": interaction.guild.id,
        }


@bot.tree.command(name="level", description="Показать карточку уровня")
@app_commands.describe(member="Участник (по умолчанию — вы)")
async def level_slash(interaction: discord.Interaction, member: discord.Member = None):
    member = member or interaction.user
    messages, voice_seconds, live_xp, live_level, saved_xp, saved_level = \
        await get_live_xp_breakdown(member.id, interaction.guild.id)
    total_xp = max(live_xp, saved_xp)
    level = int((total_xp / 100) ** 0.5)
    embed = build_level_embed(interaction.guild, member, total_xp, level, messages, voice_seconds)
    await interaction.response.send_message(embed=embed, ephemeral=True)


# =====================================================================
#                      БЛОК: КАДРОВЫЙ АУДИТ
# =====================================================================

# 1. ПРИНЯТИЕ
@bot.tree.command(name="принятие", description="Оформить отчет о принятии нового сотрудника")
@app_commands.describe(
    сотрудник="Новый сотрудник",
    ранг="Ранг, на который принимается сотрудник",
    роль="Начальная роль сотрудника",
    причина="Причина (собеседование, заявка и т.д.)"
)
async def hire_slash(
    interaction: discord.Interaction,
    сотрудник: discord.Member,
    ранг: int,
    роль: discord.Role,
    причина: str
):
    # Выдача роли сотруднику
    try:
        await сотрудник.add_roles(роль, reason=f"Кадровый аудит: принятие ({interaction.user})")
    except discord.Forbidden:
        await interaction.response.send_message(
            "⚠️ Ошибка прав: роль бота находится ниже выдаваемой роли!",
            ephemeral=True
        )
        return

    content = f"{interaction.user.mention} **принимает** {сотрудник.mention}"

    embed = discord.Embed(
        title="📩 Отчет о принятии сотрудника",
        color=discord.Color.from_rgb(43, 45, 49)
    )

    embed.description = (
        f">>> **Причина принятия:** {причина}\n"
        f"**Принят'а на** `{ранг}` **ранг**"
    )

    # 1 ряд: Принятый сотрудник
    embed.add_field(name="Принят'а :", value=сотрудник.mention, inline=True)
    embed.add_field(name="Имя Фамилия :", value=сотрудник.display_name, inline=True)
    embed.add_field(name="Discord ID :", value=str(сотрудник.id), inline=True)

    # 2 ряд: Кто принял
    embed.add_field(name="Принял :", value=interaction.user.mention, inline=True)
    embed.add_field(name="Имя Фамилия :", value=interaction.user.display_name, inline=True)
    embed.add_field(name="Discord ID :", value=str(interaction.user.id), inline=True)

    embed.set_footer(text=get_msk_time())

    await interaction.response.send_message(content=content, embed=embed)


# 2. ПОВЫШЕНИЕ (со сменой ролей)
@bot.tree.command(name="повышение", description="Оформить отчет о повышении сотрудника")
@app_commands.describe(
    сотрудник="Сотрудник, которого вы повышаете",
    с_ранга="Текущий ранг сотрудника",
    на_ранг="Ранг, на который повышаете",
    старая_роль="Текущая роль сотрудника (будет снята)",
    новая_роль="Новая роль сотрудника (будет выдана)",
    причина="Причина (отчет, канал, ссылка или текст)"
)
async def promotion_slash(
    interaction: discord.Interaction,
    сотрудник: discord.Member,
    с_ранга: int,
    на_ранг: int,
    старая_роль: discord.Role,
    новая_роль: discord.Role,
    причина: str
):
    # Смена ролей
    try:
        if старая_роль in сотрудник.roles:
            await сотрудник.remove_roles(старая_роль, reason=f"Кадровый аудит: повышение ({interaction.user})")
        await сотрудник.add_roles(новая_роль, reason=f"Кадровый аудит: повышение ({interaction.user})")
    except discord.Forbidden:
        await interaction.response.send_message(
            "⚠️ Ошибка прав: роль бота находится ниже изменяемых ролей!",
            ephemeral=True
        )
        return

    content = f"{interaction.user.mention} **повышает** {сотрудник.mention}"

    embed = discord.Embed(
        title="📩 Отчет о повышении сотрудника",
        color=discord.Color.from_rgb(43, 45, 49)
    )

    embed.description = (
        f">>> **Причина повышения:** {причина}\n"
        f"**Повышен'а с ранга** `{с_ранга}` **на** `{на_ранг}` **ранг**"
    )

    embed.add_field(name="Повышен'а :", value=сотрудник.mention, inline=True)
    embed.add_field(name="Имя Фамилия :", value=сотрудник.display_name, inline=True)
    embed.add_field(name="Discord ID :", value=str(сотрудник.id), inline=True)

    embed.add_field(name="Повышает :", value=interaction.user.mention, inline=True)
    embed.add_field(name="Имя Фамилия :", value=interaction.user.display_name, inline=True)
    embed.add_field(name="Discord ID :", value=str(interaction.user.id), inline=True)

    embed.set_footer(text=get_msk_time())

    await interaction.response.send_message(content=content, embed=embed)


# 3. ПЕРЕВОД (без рангов, со сменой ролей)
@bot.tree.command(name="перевод", description="Оформить отчет о переводе сотрудника")
@app_commands.describe(
    сотрудник="Сотрудник, которого переводят",
    старая_роль="Текущая роль/отдел (будет снята)",
    новая_роль="Новая роль/отдел (будет выдана)",
    причина="Причина перевода / ссылка на одобрение"
)
async def transfer_slash(
    interaction: discord.Interaction,
    сотрудник: discord.Member,
    старая_роль: discord.Role,
    новая_роль: discord.Role,
    причина: str
):
    # Смена ролей
    try:
        if старая_роль in сотрудник.roles:
            await сотрудник.remove_roles(старая_роль, reason=f"Кадровый аудит: перевод ({interaction.user})")
        await сотрудник.add_roles(новая_роль, reason=f"Кадровый аудит: перевод ({interaction.user})")
    except discord.Forbidden:
        await interaction.response.send_message(
            "⚠️ Ошибка прав: роль бота находится ниже изменяемых ролей!",
            ephemeral=True
        )
        return

    content = f"{interaction.user.mention} **переводит** {сотрудник.mention}"

    embed = discord.Embed(
        title="📩 Отчет о переводе сотрудника",
        color=discord.Color.from_rgb(43, 45, 49)
    )

    embed.description = (
        f">>> **Причина перевода:** {причина}\n"
        f"**Переведен'а из** `{старая_роль.name}` **в** `{новая_роль.name}`"
    )

    embed.add_field(name="Переведен'а :", value=сотрудник.mention, inline=True)
    embed.add_field(name="Имя Фамилия :", value=сотрудник.display_name, inline=True)
    embed.add_field(name="Discord ID :", value=str(сотрудник.id), inline=True)

    embed.add_field(name="Перевел :", value=interaction.user.mention, inline=True)
    embed.add_field(name="Имя Фамилия :", value=interaction.user.display_name, inline=True)
    embed.add_field(name="Discord ID :", value=str(interaction.user.id), inline=True)

    embed.set_footer(text=get_msk_time())

    await interaction.response.send_message(content=content, embed=embed)


# 4. УВОЛЬНЕНИЕ
@bot.tree.command(name="увольнение", description="Оформить отчет об увольнении сотрудника")
@app_commands.describe(
    сотрудник="Сотрудник, которого вы увольняете",
    ранг="Ранг, с которого увольняется сотрудник",
    причина="Статья устава / ТК / причина увольнения и ссылка"
)
async def dismissal_slash(
    interaction: discord.Interaction,
    сотрудник: discord.Member,
    ранг: int,
    причина: str
):
    content = f"{interaction.user.mention} **увольняет** {сотрудник.mention}"

    embed = discord.Embed(
        title="📩 Отчет об увольнении сотрудника",
        color=discord.Color.from_rgb(43, 45, 49)
    )

    embed.description = (
        f">>> **Причина увольнения:** {причина}\n"
        f"**Уволен'а с** `{ранг}` **ранга**"
    )

    embed.add_field(name="Уволен'а :", value=сотрудник.mention, inline=True)
    embed.add_field(name="Имя Фамилия :", value=сотрудник.display_name, inline=True)
    embed.add_field(name="Discord ID :", value=str(сотрудник.id), inline=True)

    embed.add_field(name="Уволил :", value=interaction.user.mention, inline=True)
    embed.add_field(name="Имя Фамилия :", value=interaction.user.display_name, inline=True)
    embed.add_field(name="Discord ID :", value=str(interaction.user.id), inline=True)

    embed.set_footer(text=get_msk_time())

    await interaction.response.send_message(content=content, embed=embed)


if __name__ == "__main__":
    bot.run(TOKEN)
