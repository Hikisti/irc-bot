"""Small defaults a nick saves for itself in a channel (the city a bare `!w` shows), kept in the database. Nicks
are not owned on the IRC network, so whoever uses a nick reads and changes what it saved: nothing private
belongs here. A database that cannot be reached costs only the saved default; the command answers as if none
were saved, and the bot carries on."""
import datetime
import sqlite3

import database

WEATHER = "weather"


def _journal(action, e):
    print(f"User settings: failed to {action}: {type(e).__name__}: {e}")


def get(channel, nick, key):
    """What `nick` saved under `key` in `channel`, or None if nothing is saved or the database cannot be read."""
    try:
        with database.connect() as conn:
            row = conn.execute(
                "SELECT value FROM user_settings WHERE channel = ? AND nick_key = ? AND key = ?",
                (channel.lower(), nick.lower(), key),
            ).fetchone()
        return row[0] if row else None
    except (sqlite3.Error, OSError) as e:
        _journal("read a setting", e)
        return None


def save(channel, nick, key, value, now=None):
    """Stores `value` as what `nick` saved under `key` in `channel`. True if it was stored."""
    at = (now or datetime.datetime.now(datetime.UTC)).isoformat(timespec="seconds")
    try:
        with database.connect() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO user_settings (channel, nick_key, key, value, at) VALUES (?, ?, ?, ?, ?)",
                (channel.lower(), nick.lower(), key, value, at),
            )
        return True
    except (sqlite3.Error, OSError) as e:
        _journal("save a setting", e)
        return False


def delete(channel, nick, key):
    """Deletes what `nick` saved under `key` in `channel`: True if something was deleted, False if nothing was
    saved, None if the database cannot be reached."""
    try:
        with database.connect() as conn:
            deleted = conn.execute(
                "DELETE FROM user_settings WHERE channel = ? AND nick_key = ? AND key = ?",
                (channel.lower(), nick.lower(), key),
            ).rowcount
        return deleted > 0
    except (sqlite3.Error, OSError) as e:
        _journal("delete a setting", e)
        return None
