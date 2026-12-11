# tools/ - read-only probes of the live feeds

Small scripts for watching the NHL and Liiga feeds while real games are on, so a change to a
tracker can be checked against what the feed actually does, not only against mocks. They are **not
part of the bot**: nothing in `src/` imports them and they never send anything to IRC or to the
bot, except the bot watcher (`bot_watch.py`, below), which asks the network whether the bot is there.
The probes only read the same public feeds the trackers read, and reuse the trackers' fetch code
(`NHLCommand._fetch_scores` / `_fetch_play_by_play`, `LiigaCommand`), so a change to those needs
the matching change here (`tests/test_tools.py` covers the pure parts).

Run them from the repository root with the project's virtualenv, ideally with the Mac kept awake
(`caffeinate -i`), in the background:

    caffeinate -i nohup .venv/bin/python tools/goal_probe.py 2026-10-04 14 > /dev/null 2>&1 &

Each writes a log to `tools/logs/<name>.log` (the folder is created on first use; `*.log` is
git-ignored) and prints the same lines. Every line carries UTC and the bot's display time.

| script | reads | logs |
|---|---|---|
| `goal_probe.py DATE [hours] [poll_seconds]` | NHL play-by-play of every game of a US-Eastern slate date | per goal: first sight (scorer, assists), later changes of scorer / assists / clock with names and the seconds since first seen, goals that **leave** the play list (disallowed or a feed flicker) and **come back**, goals listed **twice**, a goal list whose running scores **contradict** each other (a score that goes down), logged with the whole list when it starts and when it changes, and once more when it clears; each **challenge or video-review stoppage** the first time it appears, with how many seconds after a removed goal near it left the feed (how late the bot's `NO GOAL:` reason arrives); per game ending, whether the header score agreed with the play list; a summary at the end |
| `state_watch.py DATE [hours]` | NHL `/score/DATE` | every change of a game's state (`LIVE`, `CRIT`, `OVER`, `FINAL`, `OFF`, ...) with score, period and clock; shows how long the transitional `OVER` state lasts |
| `liiga_sampler.py DATE [hours]` | Liiga games feed (`runkosarja`) every 10 s | every poll with the response's CDN headers (`Age`, cache node) and each live game's period / `gameTime` / score; flags every **backwards** step of clock, score, period or `ended`; `FIELD` lines when `spectators` or `finishedType` change; `GOALS` lines with each game's goal identities (eventId / period / gameTime / scorer id, numbers only) whenever they change; a summary at the end |
| `darts_probe.py DATE [hours] [tournament_id]` | the PDC tournament feed behind pdc.tv (default: the 2026/27 World Championship) every 20 s | each fixture of the date when its status, set score, winner or start time changes; `NEW-STATUS` the first time a status name appears; flags a set score going **backwards**, a winner changing, a status returning, a start time moving; the whole reply gzipped to `tools/logs/darts_raw/` whenever the date's fixtures change (for replay tests); each fixture's status path in the summary. Not tied to a tracker: there is none yet |

### `journal_report.py` - a report on the bot's own journal

Not a probe: it reads text, not the feeds. It turns a night's `journalctl -a` output (a file or
stdin) into a plain-text report per channel and game: the `GOAL:` / `NO GOAL:` / `FINAL:` lines the
bot posted, the delay from the last goal to the FINAL, whether and when the attendance arrived, the
lines the bot journals about its own decisions (a repeated goal ignored, a goal retracted, the FINAL
score source, a FINAL read from the plays or held back for a level score), the end-of-slate results list (told apart from someone's `!nhl results`), the
`!nhl now` boards it saw (their live statuses), and an **anomalies** list: a duplicate `GOAL:` line, a goal retracted and then
announced again, a `NO GOAL:` with no reason, a FINAL that differs from the last goal, a FINAL with a level score (never valid), a FINAL that
never got its attendance, goals without a FINAL, restarts and errors.

    <journalctl command for the bot's unit> -a --since "..." --until "..." | python3 tools/journal_report.py
    python3 tools/journal_report.py journal.txt --year 2026

It uses only the bot's own lines and ignores incoming chat; host names, process ids, nicks and
addresses never reach the report, and printed free text is scrubbed of home paths, addresses and
user@host strings. Standard library only, so it runs on the server or on a laptop with a copy of the
journal. NHL and Liiga lines are covered, the Pesis trackers' are not. A raw journal file contains
chat and addresses: keep it in `tools/logs/` (ignored by git), never commit or post it.
(`tests/test_journal_report.py` includes round trips through the bot's own message builders, so a
reworded message breaks a test there.)

### `goal_check.py` - the night's GOAL lines against the official play-by-play

Run on the Mac by the `/post-game` skill. Goal lines are never corrected after posting, so this
measures how often one ends up wrong instead of finding it by hand in the goal probe's log. It takes
the NHL `GOAL:` lines that stood (a `NO GOAL:` line takes its goal back) from a fetched journal,
fetches each game's play-by-play as it is now, and lists every posted goal whose scorer or clock
(more than 2 s) differs from the official one, posted goals with no official match, and official
goals never posted (a goal before the tracker started is one too), then a count line.

    .venv/bin/python tools/goal_check.py tools/logs/journal_NAME.log --year 2026

A posted goal is matched by team and running score, else by team, period and clock within 60 s (a
disallowed goal renumbers the later ones). Shootout goals are left out; Liiga lines are left out
because their teams match no NHL game. It parses the journal through `journal_report.py` and builds
the official side with the bot's own team names, period labels and player names
(`_all_real_goals`, `_team_name`, `_period_label`, `_resolve_player_name`), and fetches with
`_fetch_scores`, `_fetch_play_by_play` and `_fetch_concurrently`, so those are its contract too.
The journal's times are taken as UTC. Its output holds only team and player names.

### `feed_contract.py` - a daily check of the feeds' shape

Not a probe either: one pass, no loop. It fetches yesterday's NHL schedule, score games and one finished
game's play-by-play, and the latest Liiga day with an ended game in the last two weeks, and checks that
every field the trackers read is still there with the same type (values are never checked, so a day
without games passes). Exit status 0 when all is as expected, 1 when a field is missing or of another
type or an endpoint answers 404/410, 2 when a feed cannot be reached (an outage, told apart from a
change). `.github/workflows/feed-contract.yml` runs it at 07:30 and 15:30 UTC and on demand; a failed run
comes as GitHub's usual workflow notification.

    .venv/bin/python tools/feed_contract.py

It uses the trackers' URLs and sessions (`NHLCommand.BASE_URL`, `LiigaCommand.BASE_URL` / `TOURNAMENTS` /
`_current_season`), and its field lists mirror what the code reads: a tracker that starts reading a new
field should add it there. Pesis is not covered yet (no matches out of season).
(`tests/test_feed_contract.py` checks it against payloads trimmed from the live feeds.)

`goal_probe.py` polls every `poll_seconds` (default 10, half of that while a game is ending) and stops by
itself when the games are settled, after `hours`, or when the API has not answered for 10 cycles in a row
(so an outage or a throttle is not hammered). It makes about 1 + N requests per cycle for N live games:
run from the machine that also runs the bot, use a slower interval (20) so that its requests add less to the
bot's own.

`DATE` is `YYYY-MM-DD` (for the NHL, the **US-Eastern** date of the slate; for Liiga, the local
game date). `hours` is the longest the script runs; each also stops by itself when its games are
over. Running a script without arguments prints its usage.

### `untappd_probe.py` - the Untappd API's real reply fields

A one-off for the `!beer` idea: the API documentation leaves the reply fields out, so this makes the
calls a `!beer` command would make (beer search, beer info with `compact=true` for the top hit,
trending) and prints each reply's shape (field path, type, a short sample), the HTTP status and the
rate-limit headers. `--user USERNAME` adds that user's check-in feed, printed as types only.

    .venv/bin/python tools/untappd_probe.py ["brewery beer"] [--user USERNAME]

The key comes from `UNTAPPD_CLIENT_ID` and `UNTAPPD_CLIENT_SECRET` in `.env`. It is personal under the
API terms and travels in the query string, so no URL is printed and both values are scrubbed from the
output. At most four calls (of the key's 100 an hour); nothing is written to disk.

## How they are used

1. Start the matching probe before the games (it can run all day), and `!nhl start` / `!liiga start`
   in the channel as usual.
2. Afterwards compare the probe's log with the channel log: which goals the bot announced, what it
   got wrong, and what the feed did around it.
3. Put what was found in the relevant GitHub issue (counts and short timelines; no identifying
   details).

## Keep these free of identifying details

The repository is public. The scripts only print public sports data. Do not hard-code local paths,
user names, hostnames, keys or addresses in them, and do not commit their logs (`*.log` is ignored;
keep it that way).

### `lock_check.py` - the locks against pip-compile's output

Run by CI (the `Lock check` job of `ci-cd.yml`, which the deploy waits for). It compiles each lock again in a
scratch folder from its `.in` file, with every hash read fresh from PyPI, and fails when a lock has a line
other than a hashed pin, a package pip-compile would not write or would add, another version, or a hash
PyPI does not list for that version. A hash PyPI added since (a wheel uploaded after the release) is not a
difference. It needs pip-tools from `requirements-tools.txt`, in a venv of its own. In CI, a run on any ref
other than `main` takes pip-tools from `main`'s lock, so a pull request that bumps pip-tools is checked by the
version already merged:

    python3.14 -m venv .venv-tools && .venv-tools/bin/pip install --require-hashes --only-binary=:all: -r requirements-tools.txt
    .venv-tools/bin/python tools/lock_check.py

Exit 0 = every lock matches, 1 = a difference (listed), 2 = pip-compile failed (PyPI unreachable). The lock
tests (`tests/test_requirements.py`) use its parser, which reads a lock the way pip does.

### `start_extras.py` - the probes start themselves on big game days

Run once a day by a timer on the server (installed by hand, see the private deploy notes). It reads
today's Liiga and NHL schedules with the trackers' own fetch code and starts `liiga_sampler.py` on
days of 5+ Liiga games and `goal_probe.py` on slates of 10+ NHL games, each from 30 minutes before
that league's first game, with the date (Helsinki for Liiga, US Eastern for the NHL) and hours
worked out by `plan()`, a plain function the tests call. A probe already running is left alone; it
waits for the probes, so its service lasts as long as they do.

    .venv/bin/python tools/start_extras.py --dry-run    # today's plan, starts nothing

It reads the schedules through `_fetch_today_games`, `_parse_start_dt`, `START_TIME_KEY` and the
trackers' timezones, and starts the probes with their command-line arguments, so all of those are
its contract (`tests/test_tools.py` checks the real trackers still have them). Its thresholds
(`LIIGA_MIN_GAMES`, `NHL_MIN_GAMES`) are repeated here, in the `/post-game` skill and in the private
deploy notes, which change with them.

### `fetch_night.sh` - the night's files from the server, in one command

Run on the Mac after a game night: it logs in once, runs the server's `nightcheck.sh` for the window,
saves the bot's raw journal and, with `--probe` / `--sampler`, the goal probe's or Liiga sampler's
log, and copies them into `tools/logs/` (`nightcheck_NAME.log`, `journal_NAME.log`,
`goal_probe_server.log`, `liiga_sampler_server.log`). Then `/post-game NAME` in Claude Code runs the
morning check (`.claude/skills/post-game/`).

    tools/fetch_night.sh 2026-11-19_nhl "2026-11-18 23:30" "2026-11-19 07:30" --probe

Several nights go in one run, each with its own NAME and window and its own pair of files, still
with one login (`--probe` / `--sampler` copy the log once, as it holds every night):

    tools/fetch_night.sh 2026-11-23_nhl "2026-11-23 23:00" "2026-11-24 06:00" \
                         2026-11-24 "2026-11-24 15:30" "2026-11-25 05:30" --probe

The windows are UTC. The server's details come from `tools/fetch_night.conf`, which is gitignored and
holds `SERVER="<login>@<host>"`, `SERVICE="<the bot's unit>"`, `BOT_DIR="<the bot's checkout on the
server>"` and `BOT_USER="<the user the bot runs as>"` (needed for `--probe` / `--sampler` / `--db`). `--dry-run` prints the commands
without running them.

`--db`, with nights or alone, also copies the newest database copy that `db_backup.py` made on the
server into `tools/backups/kukistibot-<today, UTC>.sqlite3` (gitignored, folder 700 and file 600: it
holds IRC nicks), keeping the newest 30. It is read like the probe logs, as `BOT_USER` through the
sudo rule. A copy that cannot be read (none made yet, or the rule missing) comes back empty and is
reported, without failing the nights' fetch; one that is not an SQLite file is not saved.

    tools/fetch_night.sh --db

No password is asked where the server allows it: the journal is read without sudo when the login is
in a group that may read it (otherwise sudo asks, once per run). The probe logs are read only as
`BOT_USER`, through a sudo rule for exactly that read (the private deploy notes have the steps), and
never as root: the bot's user owns those files, so a root copy would follow wherever it pointed them.
That read is capped (100 MB, 5 minutes) and a failed read fails the fetch. On the server the copies
sit in a folder only the login can read.

### `auto_fetch.py` - the morning fetch, by itself

Run on the Mac each morning by a `launchd` job: it fetches the game nights not fetched yet, so the
files are in `tools/logs/` before `/post-game`. A night D is the Liiga games of Helsinki date D and
the NHL games of US-Eastern date D; its window runs from 1 h before the first start to 2 h after the
last game's end (a game taken as 3 h), ending before 06:00 UTC when the games allow. The nights are
those after the newest `journal_*.log` up to yesterday (at most 7), each named like a fetch by hand
(`D`, or `D_nhl` / `D_liiga` when one league played), with `--probe` / `--sampler` by the same
thresholds as `start_extras.py`, all in one `fetch_night.sh` call. Nights without games are skipped;
a night not over yet, or a schedule that cannot be read, waits for the next run, and so does every
night after it. A schedule that cannot be read is first read once more 2 minutes later (once per run),
since the run at wake can start before the network is up. Until today's database copy is in
`tools/backups/`, each run also asks for it (`--db`): in the same call as the nights, or on its own on
a morning without games.

    .venv/bin/python tools/auto_fetch.py --dry-run    # the plan and the fetch command, runs nothing

The job is a `LaunchAgents` plist on the Mac (not in the repository: it names the checkout's path)
that runs `tools/auto_fetch.py` from the checkout once a day and at login (`RunAtLoad`, since launchd
skips a scheduled run the Mac was shut down for), and writes its output to
`tools/logs/auto_fetch.log`. It logs in to the server only through `fetch_night.sh`, so it needs the
password-free fetch set up first and an SSH key that works without a prompt.

### `db_backup.py` - a daily copy of the bot's database

Run on the server once a day by a systemd timer (the private deploy notes have the unit and the
restore steps). The database (`src/database.py`) holds the all-time link penalty statistics, which
nothing can rebuild. It copies the database with SQLite's backup API, which is consistent while the
bot writes, checks the copy with `PRAGMA integrity_check`, and keeps the newest 7 dated copies in
`tools/backups/` (gitignored) plus `kukistibot-latest.sqlite3`, the one `fetch_night.sh --db` reads.
The copies are readable by the bot's user only. The live file is opened read-only and never created,
so before the first penalty there is nothing to copy (exit 0). A failed or damaged copy exits 1 and
leaves the earlier copies as they were.

    .venv/bin/python tools/db_backup.py --dry-run

### `pre_push.py` - the checks before a push to main

Run on the Mac by the `/pre-push` skill (`.claude/skills/pre-push/`) before every push, since a push
deploys and may restart the bot. It changes nothing: it lists the open pull requests (merging one is
a push too) and the outgoing commits, asks
`.github/needs-restart.sh` whether the deploy would restart the bot (against the commit the last
successful deploy's log names, read with `gh`), lists today's games of every tracker as live / soon /
later / over (each tracker's own `_fetch_today_items`), checks that a commit whose subject says "move
only" removes and adds the same lines, scans the added lines for issue numbers in CLAUDE.md, and
scans everything that goes out (added lines, the commits' full messages, the changed file paths) for
server details: an IP address, or a value from `fetch_night.conf` (named, never printed). Exit 1
means something to look at.

    .venv/bin/python tools/pre_push.py

### `issue_check.py` - the GitHub issue rules, checked

Run on the Mac by the `/issue-update` skill (`.claude/skills/issue-update/`). It reads GitHub with
`gh` and prints; it never edits an issue, so what it prints is read before `gh issue edit` posts it.
The tracking issue is the repository's pinned issue.

- `check [N ...]`: open issues with other than one `priority:` label or with more than one area
  label, open issues without a `## Status` section, and issues missing from the tracking list or
  ticked the wrong way there.
- `scan FILE ...`: a draft's lines that carry a server detail (an IP address, a value from
  `fetch_night.conf`, the same check as `pre_push.py`) or chat (a journal host prefix, an IRC
  `nick!user@host`, a home directory path), named, never printed.
- `status N FILE`: issue N's body with its `## Status` section replaced by the file.
- `track N FILE [N FILE ...] [--section Low]`: the tracking issue's body with each issue N's
  checklist line replaced by its file's line, or added at the end of that section's list. All the
  pairs go into one body, since each run starts again from the live one.

Exit 1 means something to look at (`check`, `scan`) or a change that could not be made.

    .venv/bin/python tools/issue_check.py check

### `bot_watch.py` - is the bot on IRC?

Run every 30 minutes on GitHub by the Bot watch workflow (`.github/workflows/bot-watch.yml`), not on
the server: nothing there watches the bot after a deploy, and the server cannot report itself down.
It connects to the network under a throwaway nick, asks `ISON` for the bot and, if it is gone, asks
again three minutes later, so a deploy restart or the morning update restart raises no alarm. Still
gone: one private message to the owner (the nick is the `WATCH_NOTIFY_NICK` repository secret, so it
is masked in the public logs) and a failed run, so GitHub's failed-run notification arrives as well.
Once per outage: a state file, kept between runs as an artifact, says it was already reported, and
later runs only warn until the bot has been seen again. A watcher that cannot reach the network
fails with that, not with "the bot is missing". It joins no channel. Standard library only.

    python tools/bot_watch.py --state bot_watch_state.json [--wait SECONDS]
