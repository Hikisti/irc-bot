"""What nicks save for themselves (user_settings.py). Each test has its own empty database (tests/conftest.py)."""
import datetime

import pytest

import database
import user_settings
from user_settings import WEATHER

T0 = datetime.datetime(2026, 12, 11, 17, 0, tzinfo=datetime.UTC)


class TestSaveAndGet:
    def test_nothing_saved(self):
        assert user_settings.get("#c", "matti", WEATHER) is None

    def test_a_value_is_stored_as_given(self):
        assert user_settings.save("#Chan", "Matti", WEATHER, "Tampere, Finland", now=T0) is True
        with database.connect() as conn:
            rows = conn.execute("SELECT channel, nick_key, key, value, at FROM user_settings").fetchall()
        assert rows == [("#chan", "matti", WEATHER, "Tampere, Finland", "2026-12-11T17:00:00+00:00")]

    def test_channel_and_nick_are_case_insensitive(self):
        user_settings.save("#Chan", "Matti", WEATHER, "Tampere")
        assert user_settings.get("#chan", "MATTI", WEATHER) == "Tampere"

    def test_a_new_value_replaces_the_old(self):
        user_settings.save("#c", "matti", WEATHER, "Tampere")
        user_settings.save("#c", "matti", WEATHER, "Oulu")
        assert user_settings.get("#c", "matti", WEATHER) == "Oulu"

    def test_another_channel_nick_or_key_is_kept_apart(self):
        user_settings.save("#a", "matti", WEATHER, "Tampere")
        assert user_settings.get("#b", "matti", WEATHER) is None
        assert user_settings.get("#a", "maija", WEATHER) is None
        assert user_settings.get("#a", "matti", "time") is None


class TestDelete:
    def test_deleting_what_was_saved(self):
        user_settings.save("#c", "matti", WEATHER, "Tampere")
        assert user_settings.delete("#C", "Matti", WEATHER) is True
        assert user_settings.get("#c", "matti", WEATHER) is None

    def test_deleting_when_nothing_was_saved(self):
        assert user_settings.delete("#c", "matti", WEATHER) is False


class TestUnreachableDatabase:
    @pytest.fixture
    def unreachable(self, monkeypatch, tmp_path):
        monkeypatch.setattr(database, "DB_FILE", str(tmp_path / "missing-dir" / "db.sqlite3"))

    @pytest.mark.parametrize("call, result, action", [
        (lambda: user_settings.get("#c", "matti", WEATHER), None, "read a setting"),
        (lambda: user_settings.save("#c", "matti", WEATHER, "Oulu"), False, "save a setting"),
        (lambda: user_settings.delete("#c", "matti", WEATHER), None, "delete a setting"),
    ])
    def test_each_call_degrades_and_is_journalled(self, unreachable, capsys, call, result, action):
        assert call() is result
        assert f"User settings: failed to {action}: OperationalError" in capsys.readouterr().out
