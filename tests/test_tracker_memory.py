import datetime

import pytest

import database
import tracker_memory

UTC = datetime.timezone.utc
HELSINKI = datetime.timezone(datetime.timedelta(hours=2))
T0 = datetime.datetime(2026, 12, 11, 17, 0, tzinfo=UTC)


class TestStops:
    def test_none_saved(self):
        assert tracker_memory.stops("!nhl") == {}

    def test_the_last_stop_per_channel_and_tracker(self):
        tracker_memory.record_stop("!nhl", "#a", T0)
        tracker_memory.record_stop("!nhl", "#a", T0 + datetime.timedelta(hours=1))
        tracker_memory.record_stop("!nhl", "#b", T0)
        tracker_memory.record_stop("!liiga", "#a", T0)
        assert tracker_memory.stops("!nhl") == {"#a": T0 + datetime.timedelta(hours=1), "#b": T0}

    def test_the_offset_is_kept(self):
        tracker_memory.record_stop("!nhl", "#a", T0.astimezone(HELSINKI))
        assert tracker_memory.stops("!nhl")["#a"].utcoffset() == datetime.timedelta(hours=2)


class TestSightings:
    def test_none_saved(self):
        assert tracker_memory.sighting("!nhl", T0) is None

    def test_the_same_first_start_in_another_timezone_matches(self):
        tracker_memory.record_sighting("!nhl", T0, T0 - datetime.timedelta(hours=8))
        assert tracker_memory.sighting("!nhl", T0.astimezone(HELSINKI)) == T0 - datetime.timedelta(hours=8)

    def test_another_slate_does_not_match(self):
        tracker_memory.record_sighting("!nhl", T0, T0 - datetime.timedelta(hours=8))
        assert tracker_memory.sighting("!nhl", T0 + datetime.timedelta(days=1)) is None
        assert tracker_memory.sighting("!liiga", T0) is None

    def test_a_newer_slate_replaces_the_older(self):
        tracker_memory.record_sighting("!nhl", T0, T0 - datetime.timedelta(hours=8))
        tomorrow = T0 + datetime.timedelta(days=1)
        tracker_memory.record_sighting("!nhl", tomorrow, tomorrow - datetime.timedelta(hours=8))
        assert tracker_memory.sighting("!nhl", T0) is None
        assert tracker_memory.sighting("!nhl", tomorrow) == tomorrow - datetime.timedelta(hours=8)


class TestWithoutADatabase:
    @pytest.fixture(autouse=True)
    def unreachable(self, monkeypatch, tmp_path):
        monkeypatch.setattr(database, "DB_FILE", str(tmp_path / "missing-dir" / "db.sqlite3"))

    def test_everything_degrades_to_nothing_saved(self, capsys):
        tracker_memory.record_stop("!nhl", "#a", T0)
        tracker_memory.record_sighting("!nhl", T0, T0)
        assert tracker_memory.stops("!nhl") == {}
        assert tracker_memory.sighting("!nhl", T0) is None
        out = capsys.readouterr().out
        for action in ("record a stop", "record a slate", "read the stops", "read the slate"):
            assert f"Tracker memory: failed to {action}: OperationalError" in out


class TestAnUnreadableRow:
    def test_is_skipped_with_a_journal_line(self, capsys):
        with database.connect() as conn:
            conn.execute("INSERT INTO tracker_stops VALUES ('!nhl', '#a', 'not a time')")
            conn.execute("INSERT INTO slate_sightings VALUES ('!nhl', 'not a time', 'x')")
        assert tracker_memory.stops("!nhl") == {}
        assert tracker_memory.sighting("!nhl", T0) is None
        assert "failed to read the stops: ValueError" in capsys.readouterr().out
