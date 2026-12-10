"""!jäähyt and the stored penalties behind it. Each test has its own empty database (tests/conftest.py)."""
import datetime
import sqlite3

import pytest

import database
import penalty_stats
from link_penalty import MAJOR, MINOR
from penalty_stats import JaahytCommand, format_nick, format_standings, record, totals

UTC = datetime.UTC


def at(day, hour=12):
    return datetime.datetime(2026, 12, day, hour, tzinfo=UTC)


@pytest.fixture
def jaahyt():
    command = JaahytCommand()
    return lambda args="", channel="#c": command.execute(args, irc_bot=None, channel=channel)


class TestRecord:
    def test_a_penalty_is_stored_as_given(self):
        record("#Nakkimuusi", "Matti", MAJOR, now=at(9, 17))
        with database.connect() as conn:
            rows = conn.execute("SELECT channel, nick_key, nick, level, at FROM link_penalties").fetchall()
        assert rows == [("#nakkimuusi", "matti", "Matti", MAJOR, "2026-12-09T17:00:00+00:00")]

    def test_a_database_that_cannot_be_opened_loses_the_penalty_quietly(self, monkeypatch, tmp_path, capsys):
        monkeypatch.setattr(database, "DB_FILE", str(tmp_path / "missing-dir" / "db.sqlite3"))
        record("#c", "matti", MINOR)
        assert "Penalty stats: failed to record a penalty: OperationalError" in capsys.readouterr().out

    def test_the_file_is_created_on_first_use(self, tmp_path, monkeypatch):
        path = tmp_path / "new.sqlite3"
        monkeypatch.setattr(database, "DB_FILE", str(path))
        record("#c", "matti", MINOR)
        assert path.exists()


class TestTotals:
    def test_counted_per_nick_regardless_of_case_and_per_channel(self):
        record("#c", "matti", MINOR, now=at(1))
        record("#c", "Matti", MAJOR, now=at(2))
        record("#c", "liisa", MINOR, now=at(3))
        record("#other", "matti", MAJOR, now=at(4))
        rows = sorted(totals("#C"))
        assert rows == [
            ("liisa", "liisa", 1, 0, "2026-12-03T12:00:00+00:00"),
            ("matti", "Matti", 1, 1, "2026-12-02T12:00:00+00:00"),
        ]

    def test_the_nick_is_shown_as_last_written(self):
        record("#c", "MATTI", MINOR, now=at(1))
        record("#c", "matti", MINOR, now=at(2))
        assert totals("#c")[0][1] == "matti"


class TestFormatting:
    def test_standings_by_penalty_minutes(self):
        rows = [
            ("liisa", "liisa", 2, 0, "x"),    # 8 min
            ("matti", "Matti", 1, 1, "x"),    # 29 min
            ("pekka", "pekka", 1, 0, "x"),    # 4 min
        ]
        assert format_standings(rows) == (
            "Jäähyt: Matti 29 min (1×2+2, 1×5+20) | liisa 8 min (2×2+2) | pekka 4 min (1×2+2)")

    def test_only_the_top_five_ties_by_name(self):
        rows = [(f"n{i}", f"n{i}", 1, 0, "x") for i in range(7, 0, -1)]
        assert format_standings(rows) == "Jäähyt: " + " | ".join(f"n{i} 4 min (1×2+2)" for i in range(1, 6))

    def test_no_penalties_yet(self):
        assert format_standings([]) == "Jäähyt: no penalties in this channel yet."

    def test_one_nick_with_the_latest_date_in_helsinki(self):
        rows = [("matti", "Matti", 1, 1, "2026-12-09T22:30:00+00:00")]  # 00:30 on the 10th in Helsinki
        assert format_nick(rows, "MATTI") == "Matti: 29 min (1×2+2, 1×5+20), latest 2026-12-10"

    def test_a_nick_with_no_penalties(self):
        assert format_nick([], "liisa") == "Jäähyt: no penalties for liisa in this channel."


class TestCommand:
    def test_bare_gives_the_channels_standings(self, jaahyt):
        record("#c", "matti", MAJOR)
        record("#other", "liisa", MINOR)
        assert jaahyt() == "Jäähyt: matti 25 min (1×5+20)"
        assert jaahyt(channel="#other") == "Jäähyt: liisa 4 min (1×2+2)"

    def test_a_nick(self, jaahyt):
        record("#c", "matti", MINOR, now=at(9))
        assert jaahyt("matti") == "matti: 4 min (1×2+2), latest 2026-12-09"

    def test_only_the_first_word_counts_and_it_is_cut_short(self, jaahyt):
        assert jaahyt("liisa and more") == "Jäähyt: no penalties for liisa in this channel."
        assert jaahyt("x" * 100) == f"Jäähyt: no penalties for {'x' * penalty_stats.MAX_NICK_CHARS} in this channel."

    def test_the_reply_never_starts_with_the_users_word(self, jaahyt):
        assert jaahyt("!op").startswith("Jäähyt: ")

    def test_quotes_in_the_nick_are_only_text(self, jaahyt):
        record("#c", "matti", MINOR)
        assert jaahyt("x'OR'1'='1") == "Jäähyt: no penalties for x'OR'1'='1 in this channel."

    def test_a_database_that_cannot_be_read(self, jaahyt, monkeypatch, capsys):
        def broken():
            raise sqlite3.DatabaseError("file is not a database")
        monkeypatch.setattr(penalty_stats, "totals", lambda channel: broken())
        assert jaahyt() == "Error: the penalty statistics could not be read."
        assert "Penalty stats: failed to read: DatabaseError" in capsys.readouterr().out

    def test_both_aliases_reach_it(self):
        from command_handler import CommandHandler
        handler = CommandHandler()
        assert handler.commands_by_alias["!jäähyt"] is handler.commands_by_alias["!jaahyt"]
