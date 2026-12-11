"""A daily copy of the bot's SQLite database, made on the server by a systemd timer (DEPLOY.md).

The database (src/database.py) is the only state the bot cannot rebuild: the all-time link penalty
statistics (and the trackers' last stops, which only matter for a day). A deploy leaves it alone, but nothing else keeps a copy. This makes one with SQLite's own
backup API, which gives a consistent copy while the bot keeps writing (a plain file copy can catch a
write halfway), checks the copy with `PRAGMA integrity_check`, and keeps the newest KEEP dated copies in
tools/backups/ plus LATEST, the one the Mac's morning fetch reads (fetch_night.sh --db). The copies hold
IRC nicks, so they are readable by the bot's user only. The live database is opened read-only and never
created: before its first use there is nothing to copy.

    .venv/bin/python tools/db_backup.py [--dry-run]

Exit 0: copied, or no database yet. Exit 1: the copy failed or did not pass its check (the timer's
unit shows as failed); the earlier copies are left as they were.
"""
import datetime
import os
import pathlib
import re
import shutil
import sqlite3
import sys
from contextlib import closing

import probe_common  # noqa: F401  (puts src/ on the path)
import database  # noqa: E402

BACKUP_DIR = os.path.join(probe_common.TOOLS_DIR, "backups")
KEEP = 7
LATEST = "kukistibot-latest.sqlite3"
DATED = re.compile(r"^kukistibot-\d{4}-\d{2}-\d{2}\.sqlite3$")


def snapshot(source, dest):
    """Copies the database at `source` to `dest` through the backup API and checks the copy. The copy is
    written beside `dest` and moved into place only once it has passed, so a failed run never leaves a
    broken file under the real name. Raises on any failure."""
    tmp = dest + ".tmp"
    if os.path.exists(tmp):
        os.remove(tmp)
    try:
        with closing(sqlite3.connect(pathlib.Path(source).as_uri() + "?mode=ro", uri=True,
                                     timeout=database.TIMEOUT_SECONDS)) as src, closing(sqlite3.connect(tmp)) as dst:
            src.backup(dst)
            result = dst.execute("PRAGMA integrity_check").fetchone()[0]
        if result != "ok":
            raise ValueError(f"the copy failed its integrity check: {result}")
        os.replace(tmp, dest)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def to_delete(names, keep=KEEP):
    """The dated copies among `names` beyond the newest `keep` (the dates sort as text)."""
    dated = sorted(name for name in names if DATED.match(name))
    return dated[:-keep] if keep else dated


def main(argv, now=None):
    now = now or datetime.datetime.now(datetime.timezone.utc)
    source = database.DB_FILE
    if not os.path.exists(source):
        print("db backup: no database yet, nothing to copy")
        return 0
    dated = os.path.join(BACKUP_DIR, f"kukistibot-{now:%Y-%m-%d}.sqlite3")
    if "--dry-run" in argv:
        print(f"db backup: would copy the database to {os.path.basename(dated)} and {LATEST} in "
              f"{BACKUP_DIR}, keeping {KEEP} dated copies")
        return 0
    os.umask(0o077)
    os.makedirs(BACKUP_DIR, exist_ok=True)
    try:
        snapshot(source, dated)
        latest = os.path.join(BACKUP_DIR, LATEST)
        shutil.copyfile(dated, latest + ".tmp")
        os.replace(latest + ".tmp", latest)
    except Exception as e:  # unattended: one line in the journal, and a failed unit
        print(f"db backup: failed ({type(e).__name__}: {e})")
        return 1
    removed = to_delete(os.listdir(BACKUP_DIR))
    for name in removed:
        os.remove(os.path.join(BACKUP_DIR, name))
    size = os.path.getsize(dated)
    print(f"db backup: {os.path.basename(dated)} ({size} bytes), {len(removed)} old copies removed")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
