-- Ежедневная статистика (ядро, все топы агрегируются из неё)
CREATE TABLE daily_stats (
    user_id INTEGER,
    guild_id INTEGER,
    date TEXT,              -- YYYY-MM-DD
    messages INTEGER DEFAULT 0,
    voice_seconds INTEGER DEFAULT 0,
    PRIMARY KEY (user_id, guild_id, date)
);

-- Общий опыт и уровень (для быстрого чтения)
CREATE TABLE user_levels (
    user_id INTEGER,
    guild_id INTEGER,
    total_xp INTEGER DEFAULT 0,
    level INTEGER DEFAULT 0,
    PRIMARY KEY (user_id, guild_id)
);

-- Временные записи о входе в голосовой канал (для расчёта длительности)
CREATE TABLE voice_sessions (
    user_id INTEGER,
    guild_id INTEGER,
    channel_id INTEGER,
    join_time INTEGER       -- Unix timestamp
);