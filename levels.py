@bot.event
async def on_message(message):
    if message.author.bot or not message.guild:
        return
    
    today = time.strftime("%Y-%m-%d")
    await db.execute("""
        INSERT INTO daily_stats (user_id, guild_id, date, messages)
        VALUES (?, ?, ?, 1)
        ON CONFLICT(user_id, guild_id, date)
        DO UPDATE SET messages = messages + 1
    """, (message.author.id, message.guild.id, today))
    
    # Начисление опыта: 1 сообщение = 1 XP (можно настроить)
    await add_xp(message.author.id, message.guild.id, 1)
    
    await bot.process_commands(message)