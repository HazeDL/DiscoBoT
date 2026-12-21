async def get_leaderboard(guild_id, days=None):
    if days:
        date_from = (datetime.date.today() - datetime.timedelta(days=days)).isoformat()
        query = """
            SELECT user_id, SUM(messages) as msg, SUM(voice_seconds) as voice
            FROM daily_stats
            WHERE guild_id=? AND date >= ?
            GROUP BY user_id
            ORDER BY (SUM(messages) + SUM(voice_seconds)/60) DESC
            LIMIT 10
        """
        return await db.fetchall(query, (guild_id, date_from))
    else:
        query = """
            SELECT user_id, SUM(messages) as msg, SUM(voice_seconds) as voice
            FROM daily_stats
            WHERE guild_id=?
            GROUP BY user_id
            ORDER BY (SUM(messages) + SUM(voice_seconds)/60) DESC
            LIMIT 10
        """
        return await db.fetchall(query, (guild_id,))