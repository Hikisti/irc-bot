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
)


@contextmanager
def connect():
    """A connection to DB_FILE with the schema in place; committed when the block ends, rolled back if it raises."""
    with closing(sqlite3.connect(DB_FILE, timeout=TIMEOUT_SECONDS)) as conn:
        with conn:
            for statement in SCHEMA:
                conn.execute(statement)
            yield conn
