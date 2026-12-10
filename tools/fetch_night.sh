#!/bin/bash
# Fetches one or more game nights' files from the server into tools/logs/ with one SSH login (run on
# the Mac, from anywhere): for each night the nightcheck.sh output and the bot's raw journal for its
# window, and with --probe / --sampler the goal probe's / Liiga sampler's log. Then `/post-game NAME`
# in Claude Code reads them. With --db (nights optional) also the newest copy of the bot's database that
# tools/db_backup.py made on the server, into tools/backups/ (gitignored; it holds nicks), KEEP_DB kept.
#
#   tools/fetch_night.sh [NAME "FROM" "TO" ...] [--probe] [--sampler] [--db] [--dry-run]
#   tools/fetch_night.sh 2026-11-19_nhl "2026-11-18 23:30" "2026-11-19 07:30" --probe
#
# NAME labels the files (tools/logs/journal_NAME.log, nightcheck_NAME.log); FROM and TO are the
# journal window in UTC. The server's address, the bot's unit and its checkout come from
# tools/fetch_night.conf, which is gitignored: this repository is public, so nothing about the
# server is written here. The fetched files hold chat and addresses; *.log keeps them out of git.
#
# Without a password where the server allows it: the journal is read without sudo when the login is
# in a group that may read it (otherwise sudo asks, once per login). The probe logs are read only as
# BOT_USER, through a sudo rule for exactly that read (DEPLOY.md), so --probe / --sampler / --db need
# BOT_USER in the conf. Never as root: the bot user owns those files and could point them anywhere.
set -euo pipefail
cd "$(dirname "$0")/.."
usage() { sed -n '8,9p' "$0" | sed 's/^# *//' >&2; exit 2; }
probe=0 sampler=0 db=0 dry_run=0 windows=()
for arg in "$@"; do
    case $arg in
        --probe) probe=1 ;;
        --sampler) sampler=1 ;;
        --db) db=1 ;;
        --dry-run) dry_run=1 ;;
        --*) usage ;;
        *) windows+=("$arg") ;;
    esac
done
# At least one night, or none with --db alone.
{ [ ${#windows[@]} -ge 3 ] || { [ ${#windows[@]} = 0 ] && [ $db = 1 ]; }; } && [ $((${#windows[@]} % 3)) = 0 ] || usage
# The values go into a command line run on the server, so only these shapes are accepted.
names=()
for ((i = 0; i < ${#windows[@]}; i += 3)); do
    name=${windows[i]} from=${windows[i+1]} to=${windows[i+2]}
    [[ $name =~ ^[A-Za-z0-9_-]+$ ]] || { echo "NAME may hold only letters, digits, - and _ ($name)" >&2; exit 2; }
    for t in "$from" "$to"; do
        [[ $t =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}\ [0-9]{2}:[0-9]{2}$ ]] || { echo "Times look like \"2026-11-19 07:30\" ($t)" >&2; exit 2; }
    done
    names+=("$name")
done
conf=tools/fetch_night.conf
[ -f "$conf" ] || { echo "Missing $conf: SERVER, SERVICE and BOT_DIR (see tools/README.md)" >&2; exit 2; }
BOT_USER=""
# shellcheck source=/dev/null
. "$conf"
: "${SERVER:?not set in $conf}" "${SERVICE:?not set in $conf}" "${BOT_DIR:?not set in $conf}"
# They go into the server command too, so a typo fails here instead of building a broken command.
[[ $SERVICE =~ ^[A-Za-z0-9@._:-]+$ ]] || { echo "SERVICE in $conf is not a unit name" >&2; exit 2; }
[[ $BOT_DIR =~ ^/[A-Za-z0-9/._-]+$ ]] || { echo "BOT_DIR in $conf is not an absolute path" >&2; exit 2; }
[ -z "$BOT_USER" ] || [[ $BOT_USER =~ ^[a-z_][a-z0-9_-]*$ ]] || { echo "BOT_USER in $conf is not a user name" >&2; exit 2; }
[ $probe = 0 ] && [ $sampler = 0 ] && [ $db = 0 ] || [ -n "$BOT_USER" ] || { echo "--probe / --sampler / --db need BOT_USER in $conf" >&2; exit 2; }
# A probe log is the bot user's file: a link to /dev/zero or a FIFO must not fill the disk or hang
# the fetch. The logs are a few MB a season; past the cap the read fails rather than being cut.
MAX_LOG_BYTES=$((100 * 1024 * 1024))
LOG_READ_SECONDS=300
files=()
# The copies go in one folder on the server that each run empties first, so they never pile up there,
# readable only by the login (they hold chat and addresses).
remote="set -eo pipefail; umask 077; mkdir -p ~/fetch_night; chmod 700 ~/fetch_night; rm -f ~/fetch_night/*; if id -nG | grep -qwE 'systemd-journal|adm'; then J=journalctl; else J='sudo journalctl'; fi"
for ((i = 0; i < ${#windows[@]}; i += 3)); do
    name=${windows[i]} from=${windows[i+1]} to=${windows[i+2]}
    remote+="; ~/nightcheck.sh '$from' '$to' > ~/fetch_night/nightcheck_$name.txt"
    remote+="; \$J -u '$SERVICE' -a --since '$from' --until '$to' > ~/fetch_night/journal_$name.txt"
    files+=("nightcheck_$name.txt" "journal_$name.txt")
done
for kind in probe sampler; do
    [ "${!kind}" = 1 ] || continue
    log=$([ $kind = probe ] && echo goal_probe || echo liiga_sampler)
    src="$BOT_DIR/tools/logs/$log.log" dst="~/fetch_night/${log}_server.txt"
    remote+="; timeout $LOG_READ_SECONDS sudo -n -u '$BOT_USER' cat '$src' | head -c $MAX_LOG_BYTES > $dst"
    files+=("${log}_server.txt")
done
# The database copy: a copy that cannot be read (none made yet, or the sudo rule for it missing) comes
# back empty instead of failing the nights' fetch with it.
DB_COPY=kukistibot_server.sqlite3
KEEP_DB=30
if [ $db = 1 ]; then
    src="$BOT_DIR/tools/backups/kukistibot-latest.sqlite3"
    remote+="; if ! timeout $LOG_READ_SECONDS sudo -n -u '$BOT_USER' cat '$src' | head -c $MAX_LOG_BYTES > ~/fetch_night/$DB_COPY; then : > ~/fetch_night/$DB_COPY; fi"
fi
# macOS's bash 3.2 treats an empty array as unset under set -u, hence the ${a[@]+...} forms.
sources=()
for f in ${files[@]+"${files[@]}"}; do sources+=("$SERVER:fetch_night/$f"); done
[ $db = 0 ] || sources+=("$SERVER:fetch_night/$DB_COPY")
if [ $dry_run = 1 ]; then
    echo "ssh -t <server> \"$remote\""
    [ ${#files[@]} = 0 ] || echo "scp ${files[*]/#/<server>:fetch_night/} into tools/logs/, renamed to .log"
    [ $db = 0 ] || echo "scp <server>:fetch_night/$DB_COPY into tools/backups/kukistibot-<today, UTC>.sqlite3"
    exit 0
fi
mkdir -p tools/logs
ssh -t "$SERVER" "$remote"
scp "${sources[@]}" tools/logs/
for f in ${files[@]+"${files[@]}"}; do
    mv "tools/logs/$f" "tools/logs/${f%.txt}.log"
    echo "  tools/logs/${f%.txt}.log ($(wc -l < "tools/logs/${f%.txt}.log" | tr -d ' ') lines)"
done
if [ $db = 1 ]; then
    copy=tools/logs/$DB_COPY
    if [ ! -s "$copy" ]; then
        rm -f "$copy"
        echo "  no database copy on the server yet (or the sudo rule for it is missing): nothing saved"
    elif [ "$(head -c 15 "$copy")" != "SQLite format 3" ]; then
        rm -f "$copy"
        echo "  the database copy is not an SQLite file: not saved" >&2
        exit 1
    else
        mkdir -p tools/backups
        chmod 700 tools/backups
        dest="tools/backups/kukistibot-$(date -u +%Y-%m-%d).sqlite3"
        chmod 600 "$copy"
        mv "$copy" "$dest"
        echo "  $dest ($(wc -c < "$dest" | tr -d ' ') bytes)"
        # The dates sort as text: everything past the newest KEEP_DB goes.
        ls -1 tools/backups/ | grep -E '^kukistibot-[0-9]{4}-[0-9]{2}-[0-9]{2}\.sqlite3$' | sort -r | tail -n +$((KEEP_DB + 1)) |
            while read -r old; do rm -f "tools/backups/$old"; done
    fi
fi
for name in ${names[@]+"${names[@]}"}; do echo "Now in Claude Code: /post-game $name"; done
