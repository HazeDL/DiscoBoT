async def add_xp(user_id, guild_id, amount):
    row = await db.fetchone(
        "SELECT total_xp, level FROM user_levels WHERE user_id=? AND guild_id=?",
        (user_id, guild_id)
    )
    if not row:
        total_xp, level = 0, 0
    else:
        total_xp, level = row
    
    total_xp += amount
    # Формула уровня: level = floor(sqrt(total_xp / 100))
    new_level = int((total_xp / 100) ** 0.5)
    
    await db.execute("""
        INSERT INTO user_levels (user_id, guild_id, total_xp, level)
        VALUES (?, ?, ?, ?)
        ON CONFLICT(user_id, guild_id)
        DO UPDATE SET total_xp=?, level=?
    """, (user_id, guild_id, total_xp, new_level, total_xp, new_level))