"""The bot's SQLite database: one gitignored file next to the code, which the deploy (`git reset --hard`)
leaves alone, as it does the other state files in src/. Each use opens its own short connection, so no
connection is shared between threads. The tables are created when first needed; a caller that cannot reach the
database degrades (see penalty_stats.py) and the bot carries on."""
import os
import sqlite3
from contextlib import closing, contextmanager

DB_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".kukistibot.sqlite3")
TIMEOUT_SECONDS = 5

SCHEMA = (
    """CREATE TABLE IF NOT EXISTS link_penalties (
        channel TEXT NOT NULL,   -- lower case
        nick_key TEXT NOT NULL,  -- the nick in lower case, what penalties are counted by
        nick TEXT NOT NULL,      -- the nick as written
        level TEXT NOT NULL,     -- link_penalty.MINOR or MAJOR
        at TEXT NOT NULL         -- when it was posted, ISO 8601 UTC
    )""",
    "CREATE INDEX IF NOT EXISTS link_penalties_by_nick ON link_penalties (channel, nick_key)",
    """CREATE TABLE IF NOT EXISTS tracker_stops (
        tracker TEXT NOT NULL,   -- the tracker's command name, e.g. !nhl
        channel TEXT NOT NULL,
        at TEXT NOT NULL,        -- the last manual stop there, ISO 8601 with its offset
        PRIMARY KEY (tracker, channel)
    )""",
    """CREATE TABLE IF NOT EXISTS slate_sightings (
        tracker TEXT PRIMARY KEY,
        first_start TEXT NOT NULL,  -- the slate's first scheduled start, ISO 8601 with its offset
        seen_at TEXT NOT NULL       -- when the automatic start first read that first start
    )""",
    """CREATE TABLE IF NOT EXISTS user_settings (
        channel TEXT NOT NULL,   -- lower case
        nick_key TEXT NOT NULL,  -- the nick in lower case
        key TEXT NOT NULL,       -- what the value is for, e.g. user_settings.WEATHER
        value TEXT NOT NULL,     -- as the user gave it
        at TEXT NOT NULL,        -- when it was saved, ISO 8601 UTC
        PRIMARY KEY (channel, nick_key, key)
    )""",
    """CREATE TABLE IF NOT EXISTS link_posts (
        channel TEXT NOT NULL,   -- lower case
        url_key TEXT NOT NULL,   -- link_reposts.normalize() of the link
        nick TEXT NOT NULL,      -- who posted it first, as written
        at TEXT NOT NULL,        -- when, ISO 8601 UTC; rows older than link_reposts.RETENTION are deleted
        PRIMARY KEY (channel, url_key)
    )""",
    """CREATE TABLE IF NOT EXISTS checkin_follows (
        channel TEXT NOT NULL,       -- lower case
        nick_key TEXT NOT NULL,      -- the nick as the IRC server compares it (checkins.nick_key)
        nick TEXT NOT NULL,          -- the nick as written, which the check-in lines show
        untappd_name TEXT NOT NULL,  -- as Untappd writes it, proved by a code in its bio
        untappd_uid INTEGER NOT NULL,  -- the account that gave the proof; a name can change hands, the uid can't
        at TEXT NOT NULL,            -- when the signup was confirmed, ISO 8601 UTC
        PRIMARY KEY (channel, nick_key)
    )""",
)


@contextmanager
def connect():
    """A connection to DB_FILE with the schema in place; committed when the block ends, rolled back if it raises."""
    with closing(sqlite3.connect(DB_FILE, timeout=TIMEOUT_SECONDS)) as conn:
        with conn:
            for statement in SCHEMA:
                conn.execute(statement)
            yield conn
