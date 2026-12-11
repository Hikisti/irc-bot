"""What the live trackers remember across a restart of the bot (every deploy is one), kept in the database: each
channel's last manual `stop`, and when the automatic start first saw a slate's first start. The automatic start
needs both to honour a stop made earlier that day: a stop counts only if it came after the slate was first seen.
A database that cannot be reached costs only that memory; the bot carries on with what it holds in memory."""
import datetime
import sqlite3

import database


def _journal(action, e):
    print(f"Tracker memory: failed to {action}: {type(e).__name__}: {e}")


def record_stop(tracker, channel, at):
    """Stores `at` (aware) as the last manual stop of `tracker` (its command name) in `channel`."""
    try:
        with database.connect() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO tracker_stops (tracker, channel, at) VALUES (?, ?, ?)",
                (tracker, channel, at.isoformat()),
            )
    except (sqlite3.Error, OSError) as e:
        _journal("record a stop", e)


def stops(tracker):
    """{channel: the last manual stop there (aware)} for `tracker`; {} if the database cannot be read."""
    try:
        with database.connect() as conn:
            rows = conn.execute("SELECT channel, at FROM tracker_stops WHERE tracker = ?", (tracker,)).fetchall()
        return {channel: datetime.datetime.fromisoformat(at) for channel, at in rows}
    except (sqlite3.Error, OSError, ValueError) as e:
        _journal("read the stops", e)
        return {}


def record_sighting(tracker, first_start, seen_at):
    """Stores that `tracker`'s slate starting at `first_start` was first seen at `seen_at` (both aware)."""
    try:
        with database.connect() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO slate_sightings (tracker, first_start, seen_at) VALUES (?, ?, ?)",
                (tracker, first_start.isoformat(), seen_at.isoformat()),
            )
    except (sqlite3.Error, OSError) as e:
        _journal("record a slate", e)


def sighting(tracker, first_start):
    """When `tracker`'s slate starting at `first_start` was first seen, or None if the saved one is another
    slate's, there is none, or the database cannot be read."""
    try:
        with database.connect() as conn:
            row = conn.execute(
                "SELECT first_start, seen_at FROM slate_sightings WHERE tracker = ?", (tracker,)
            ).fetchone()
        if row is None or datetime.datetime.fromisoformat(row[0]) != first_start:
            return None
        return datetime.datetime.fromisoformat(row[1])
    except (sqlite3.Error, OSError, ValueError) as e:
        _journal("read the slate", e)
        return None
