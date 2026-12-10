"""!jäähyt: the link penalties given in a channel, all-time, in penalty minutes. Each penalty is stored when the
bot posts it (link_penalty.py decides; IrcBot.process_message() posts and records). The statistics are a
joke's, so a database that cannot be reached loses a penalty or answers with an error, and nothing else."""
import datetime
import sqlite3
from zoneinfo import ZoneInfo

import database
from base_command import BaseCommand
from link_penalty import LABELS, MAJOR, MINOR

HELSINKI_TZ = ZoneInfo("Europe/Helsinki")
MINUTES = {MINOR: 4, MAJOR: 25}  # 2+2 and 5+20, counted as in hockey
TOP = 5
MAX_NICK_CHARS = 30  # an IRC nick is far shorter; the reply repeats what was asked


def record(channel, nick, level, now=None):
    """Stores a posted penalty. A failure is journalled and the penalty, already posted, simply goes uncounted."""
    at = (now or datetime.datetime.now(datetime.UTC)).isoformat(timespec="seconds")
    try:
        with database.connect() as conn:
            conn.execute(
                "INSERT INTO link_penalties (channel, nick_key, nick, level, at) VALUES (?, ?, ?, ?, ?)",
                (channel.lower(), nick.lower(), nick, level, at),
            )
    except (sqlite3.Error, OSError) as e:
        print(f"Penalty stats: failed to record a penalty: {type(e).__name__}: {e}")


def totals(channel):
    """Each penalised nick in `channel`: (nick_key, nick as last written, minors, majors, latest ISO time)."""
    with database.connect() as conn:
        return conn.execute(
            """SELECT nick_key,
                      (SELECT p2.nick FROM link_penalties p2
                        WHERE p2.channel = p.channel AND p2.nick_key = p.nick_key
                        ORDER BY p2.at DESC, p2.rowid DESC LIMIT 1),
                      SUM(level = ?), SUM(level = ?), MAX(at)
                 FROM link_penalties p WHERE channel = ? GROUP BY nick_key""",
            (MINOR, MAJOR, channel.lower()),
        ).fetchall()


def minutes(row):
    return row[2] * MINUTES[MINOR] + row[3] * MINUTES[MAJOR]


def breakdown(row):
    counts = ((row[2], LABELS[MINOR]), (row[3], LABELS[MAJOR]))
    return ", ".join(f"{count}×{label}" for count, label in counts if count)


def format_standings(rows):
    if not rows:
        return "Jäähyt: no penalties in this channel yet."
    ranked = sorted(rows, key=lambda row: (-minutes(row), row[0]))[:TOP]
    return "Jäähyt: " + " | ".join(f"{row[1]} {minutes(row)} min ({breakdown(row)})" for row in ranked)


def format_nick(rows, asked):
    row = next((row for row in rows if row[0] == asked.lower()), None)
    if row is None:
        return f"Jäähyt: no penalties for {asked} in this channel."  # a fixed start: a user who chose the first word could make another bot read it as a command
    latest = datetime.datetime.fromisoformat(row[4]).astimezone(HELSINKI_TZ).date().isoformat()
    return f"{row[1]}: {minutes(row)} min ({breakdown(row)}), latest {latest}"


class JaahytCommand(BaseCommand):
    """The channel's link penalties, all-time: the top five by penalty minutes, or one nick's."""

    ALIASES = ("!jäähyt", "!jaahyt")
    HELP = "!jäähyt [nick]"
    needs_irc_context = True  # the statistics are the channel's own

    def execute(self, args=None, irc_bot=None, channel=None):
        try:
            rows = totals(channel or "")
        except (sqlite3.Error, OSError) as e:
            print(f"Penalty stats: failed to read: {type(e).__name__}: {e}")
            return "Error: the penalty statistics could not be read."
        words = (args or "").split(maxsplit=1)
        if not words:
            return format_standings(rows)
        return format_nick(rows, words[0][:MAX_NICK_CHARS])
