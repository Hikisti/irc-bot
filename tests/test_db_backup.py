"""tools/db_backup.py: the server's daily copy of the bot's database, against the temporary database
tests/conftest.py gives every test."""
import datetime
import os
import sqlite3
import stat
import sys
from contextlib import closing

import pytest

TOOLS_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools")
if TOOLS_DIR not in sys.path:
    sys.path.insert(0, TOOLS_DIR)

import database  # noqa: E402
import db_backup  # noqa: E402

NOW = datetime.datetime(2026, 12, 11, 4, 0, tzinfo=datetime.timezone.utc)


@pytest.fixture
def backups(tmp_path, monkeypatch):
    folder = tmp_path / "backups"
    monkeypatch.setattr(db_backup, "BACKUP_DIR", str(folder))
    monkeypatch.setattr(os, "umask", lambda mask: 0o022)  # the real umask would outlive the test
    return folder


def _penalties(path):
    with closing(sqlite3.connect(path)) as conn:
        return conn.execute("SELECT nick, level FROM link_penalties ORDER BY nick").fetchall()


def _add(nick):
    with database.connect() as conn:
        conn.execute("INSERT INTO link_penalties VALUES ('#c', ?, ?, 'minor', '2026-12-10T12:00:00+00:00')",
                     (nick.lower(), nick))


def test_no_database_yet_is_not_an_error_and_creates_nothing(backups, capsys):
    assert db_backup.main([], now=NOW) == 0
    assert "no database yet" in capsys.readouterr().out
    assert not backups.exists() and not os.path.exists(database.DB_FILE)


def test_a_copy_has_every_row_under_the_date_and_as_the_latest(backups):
    _add("Alice")
    _add("Bob")
    assert db_backup.main([], now=NOW) == 0
    for name in ("kukistibot-2026-12-11.sqlite3", db_backup.LATEST):
        assert _penalties(backups / name) == [("Alice", "minor"), ("Bob", "minor")]
    assert sorted(os.listdir(backups)) == sorted([db_backup.LATEST, "kukistibot-2026-12-11.sqlite3"])


def test_the_copy_is_consistent_while_a_write_is_open(backups):
    # A transaction still open on the live file: the copy has the committed rows, not half a write.
    _add("Alice")
    writer = sqlite3.connect(database.DB_FILE, isolation_level=None)
    writer.execute("BEGIN")
    writer.execute("INSERT INTO link_penalties VALUES ('#c', 'bob', 'Bob', 'minor', 'x')")
    try:
        assert db_backup.main([], now=NOW) == 0
    finally:
        writer.execute("ROLLBACK")
        writer.close()
    assert _penalties(backups / db_backup.LATEST) == [("Alice", "minor")]


def test_the_newest_seven_dated_copies_stay(backups):
    _add("Alice")
    backups.mkdir()
    for day in range(1, 11):
        (backups / f"kukistibot-2026-12-{day:02d}.sqlite3").write_text("old")
    (backups / "notes.txt").write_text("not a copy")
    assert db_backup.main([], now=NOW) == 0
    dated = sorted(n for n in os.listdir(backups) if db_backup.DATED.match(n))
    assert dated == [f"kukistibot-2026-12-{day:02d}.sqlite3" for day in range(5, 12)]
    assert (backups / "notes.txt").exists()


def test_a_copy_that_fails_leaves_the_earlier_ones_as_they_were(backups, monkeypatch, capsys):
    _add("Alice")
    assert db_backup.main([], now=NOW - datetime.timedelta(days=1)) == 0
    before = (backups / db_backup.LATEST).read_bytes()

    def broken(source, dest):
        raise sqlite3.DatabaseError("database disk image is malformed")
    monkeypatch.setattr(db_backup, "snapshot", broken)
    assert db_backup.main([], now=NOW) == 1
    assert "db backup: failed (DatabaseError: database disk image is malformed)" in capsys.readouterr().out
    assert (backups / db_backup.LATEST).read_bytes() == before
    assert not (backups / "kukistibot-2026-12-11.sqlite3").exists()


def test_a_damaged_source_is_refused_without_a_file_under_the_real_name(backups, tmp_path):
    damaged = tmp_path / "damaged.sqlite3"
    damaged.write_bytes(b"SQLite format 3\x00" + b"\xff" * 4000)
    backups.mkdir()
    with pytest.raises(sqlite3.DatabaseError):
        db_backup.snapshot(str(damaged), str(backups / "copy.sqlite3"))
    assert os.listdir(backups) == []


def test_the_live_database_is_opened_read_only(backups, monkeypatch):
    _add("Alice")
    opened = []
    real_connect = sqlite3.connect
    monkeypatch.setattr(db_backup.sqlite3, "connect", lambda target, **kw: opened.append(target) or real_connect(target, **kw))
    assert db_backup.main([], now=NOW) == 0
    assert opened[0].startswith("file://") and opened[0].endswith("?mode=ro")


def test_the_copies_are_for_the_bots_user_only(tmp_path, monkeypatch):
    monkeypatch.setattr(db_backup, "BACKUP_DIR", str(tmp_path / "backups"))
    _add("Alice")
    old = os.umask(0o022)
    try:
        assert db_backup.main([], now=NOW) == 0
    finally:
        os.umask(old)
    for name in os.listdir(tmp_path / "backups"):
        assert stat.S_IMODE(os.stat(tmp_path / "backups" / name).st_mode) == 0o600


def test_dry_run_copies_nothing(backups, capsys):
    _add("Alice")
    assert db_backup.main(["--dry-run"], now=NOW) == 0
    assert "would copy the database to kukistibot-2026-12-11.sqlite3 and kukistibot-latest.sqlite3" in capsys.readouterr().out
    assert not backups.exists()
