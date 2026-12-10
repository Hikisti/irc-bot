---
name: new-tracker
description: Add a live tracker for a new sport or feed (a `LiveTrackerCommand` subclass with its mixins), a new league on an existing engine (another pesis series), or a new feed endpoint to an existing tracker - probe the feed first (its date timezone, ids, corrections, end-of-game signals), fill the engine's hooks, wire the command, channels.toml and the README, and bring tools/ along (feed contract, journal report, pre-push, the night-time probes) before a real game night proves it. Use when starting a tracker for a new sport or league, when a tracker starts reading a new endpoint, for the pesistulokset feed contract work, or when Heikki types /new-tracker.
---

# A new live tracker

A tracker is the riskiest kind of code here: it runs unattended for hours against an unofficial
feed, with real users reading every line. The bugs that reached a channel came from what the feed
did, not from what the code meant (CLAUDE.md, "Architecture"; the issue history of the NHL and
Liiga ledgers). So find out what the feed does before writing the tracker.

Which kind of job is it?

- **A new sport or feed:** all of steps 1-7.
- **A new league on an existing engine** (a third pesis series): a thin subclass like
  `YkkospesisCommand` in `src/pesis_command.py` (`ALIASES`, `COMMAND_NAME`, `DISPLAY_NAME`,
  `CACHE_SLUG`, `SERIES_LEVEL_NAME`, `SERIES_NAME`), then steps 3, 5 (only `pre_push.py`'s
  `TRACKERS`) and 7.
- **A new endpoint for an existing tracker,** or a feed the contract check doesn't cover yet (the
  pesistulokset endpoints): steps 1 and 5, plus the tracker's own fetch and its tests.

## 1. Probe the feed first

Write a read-only probe in `tools/` (`liiga_sampler.py`, `goal_probe.py` and `untappd_probe.py`
are the models: they reuse the tracker's session and URLs, keep raw replies, carry no identifying
details, and log to a gitignored `*.log`). Then run it through real games, not finished ones.
Answer these on the issue, with counts:

- **Which timezone the feed buckets its dates by.** Confirm it live, around midnight. NHL dates
  are US Eastern (`EASTERN_TZ`); every time the bot displays is `HELSINKI_TZ`.
- **The ids.** Is an event's id stable, or can a goal come back under a new id, at a new clock or
  with a new scorer? Both NHL and Liiga do it.
- **Does the feed go backwards?** Older snapshots served after newer ones (Liiga: the clock went
  back in 29% of polls), an event that leaves and returns, a score that drops for a poll.
- **How a disallowed or corrected event shows:** removed, flagged, or replaced. With a reason?
- **The end of a game:** which field says it, whether the final score can still change after it
  (NHL: a goal entered after FINAL, so its FINAL waits for a second final poll), and how late it
  comes (Liiga's `ended`: up to 18 minutes after the clock).
- **Placeholders:** a figure that is briefly wrong before it settles (Liiga attendance `1`, NHL
  attendance `171549`).
- **Postponed and cancelled games,** and what a day without games returns.

## 2. The tracker

Subclass `LiveTrackerCommand` (`src/live_tracker_command.py`). Its docstring lists what a subclass
sets (`ALIASES`, `DISPLAY_NAME`, `COMMAND_NAME`, `CACHE_SLUG`, the nouns, `STATE_KEY`,
`START_TIME_KEY`, `ENDED_STATE_KEY`, `REQUIRES_CONTEXT`) and the hooks it implements:
`_fetch_today_items`, `_build_initial_state`, `_poll_once`, `_fetch_next_period`,
`_format_period_summary`. The engine already owns start/stop/next, the early-start and
already-finished guards, the poll loop and its last-resort error handler. Don't rebuild any of it.

- **One module per job,** as NHL and Liiga have: `<sport>_goal_ledger.py` (what was announced,
  retractions), `<sport>_goal_format.py` (the line), `<sport>_final.py` (the FINAL line),
  `<sport>_scoreboard.py` if it gets `now`/`results` (`ScoreboardMixin`, and an `execute()` ahead
  of `LiveTrackerCommand`'s in the MRO). The command module keeps the fetches and `_poll_once`.
  Copy the shape, not the code: if a third copy of a rule appears, propose the shared mixin
  instead (`/split-module`).
- **Decisions are plain functions** (same event? announce now or hold? is the game over?), so tests
  can feed them recorded snapshots without a network.
- **The first poll is the baseline.** Goals before the start are never announced; the "Tracking N
  games" line says the score instead (`_format_tracking_summary`).
- **Defensive parsing everywhere:** `.get()` with defaults, a type check before arithmetic,
  `None` on a failed fetch (never raise out of a poll), and an error string for the channel.
  Don't tighten an assumption "for cleanliness".
- **Per-game requests** go through `_fetch_concurrently()`, never `executor.map()`.
- **Journal prints** start with `DISPLAY_NAME:` and say what was decided and why, so the morning
  check can find them (`tools/journal_report.py` reads them).
- **`AUTO_START`:** True starts it at the first game in every channel that has it
  (`src/auto_start.py`). Leave it False until a few game nights have run with manual starts.
- **`SUPPORTS_TEAM_NEXT`** with `TeamNextMixin` (`src/team_next.py`) if `next <team>` makes sense.

## 3. Wiring

`/add-command` has the steps. For a tracker: add the class to `COMMAND_CLASSES` in
`src/command_handler.py`; it is `CHANNEL_ONLY`, so it works nowhere until a channel in
`channels.toml` adds it (`add = ["!newsport"]`); a row in the README commands table and the
Channels section (`tests/test_readme.py` checks both). `HELP` and the `Usage:` reply come from
`SUBCOMMANDS`.

## 4. Tests

Under `tests/test_<sport>_command.py` (and one file per mixin module), with a fixture in
`tests/conftest.py` like `nhl_command`/`liiga_command`. Replay recorded snapshots from step 1's
probe, poll by poll, including each odd behaviour you found there: a test per behaviour, named
for it. Loops on a fake clock get a call limit. No test touches the network. Run a mutation check
on each hold or retraction rule, then clear `__pycache__`.

## 5. Bring tools/ along

- `tools/feed_contract.py`: a field list per endpoint (`(path, type)`, `?` for optional) of
  exactly what the tracker reads, a `check_<sport>` and a `fetch_<sport>`, and its docstring and
  `.github/workflows/feed-contract.yml` comment. Check its schedule: 07:30 and 15:30 UTC must come
  before the new sport's games. Add the feed's URLs to `/feed-broke` step 2.
- `tools/pre_push.py`: `(Command, GAME_HOURS)` in `TRACKERS`, so a push during its games is a no-go.
- `tools/journal_report.py`: its line wording (and any `DISPLAY_NAME:` decision line worth
  reporting), with a test in `tests/test_journal_report.py`.
- The night-time tools (`start_extras.py`, `auto_fetch.py`, `fetch_night.sh`, `/post-game`) cover
  NHL and Liiga only. Extend them only once the new tracker's probe should run every game night,
  and keep `tests/test_tools.py`'s "the real trackers still have what it reads" test in step.
- `tools/issue_check.py`'s `AREA_LABELS` and a GitHub label of the same name, if the sport gets
  issues of its own. Creating the label is outward-facing: ask first.
- `CLAUDE.md`'s Architecture section gets the new tracker's modules. Propose that edit; don't make it.

## 6. Security

A tracker posts feed text through `send_message`, and `next <team>` sends user text towards the
feed. Both are on CLAUDE.md's list: run `/audit-change` on the new files before the first push.

## 7. Done means a real game night

1. The full suite, lint, and coverage of the new modules.
2. Push with `/pre-push`, never during another tracker's games. It restarts the bot.
3. Start the probe before the games, start the tracker by hand in a channel that has it (a test
   channel first, if there is one), and afterwards compare the probe log with the channel's lines:
   every GOAL, retraction and FINAL against the official result.
4. The evidence (counts, a short UTC timeline) on the issue, through `/issue-update`. Mismatches
   go to `/repro-feed-bug`. Turn `AUTO_START` on only after clean nights.
