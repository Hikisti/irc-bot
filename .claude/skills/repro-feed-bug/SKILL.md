---
name: repro-feed-bug
description: Fix a live-tracker bug the feed caused (a wrong, doubled or missing GOAL / NO GOAL / FINAL line in a channel, or an anomaly in a probe log) by first rebuilding the poll sequence from the probe log and journal as a test that fails for the reason in the issue, then fixing, then proving it with a mutation check and a replay of finished games, and posting the evidence on the issue. Use when starting on an NHL or Liiga (or pesis) tracker issue that comes from a real game, when Heikki types /repro-feed-bug, or asks to reproduce what the feed did.
---

# Reproduce a feed bug before fixing it

The trackers' worst bugs came from the feed doing something unusual for a minute: a goal listed
twice, moved to another running score, removed and re-listed, a placeholder figure. A fix that is
written from the issue text alone guesses at the sequence. This skill makes the first test reproduce
what the bot really saw, so the fix is judged against that sequence. It never pushes; CLAUDE.md
("Deployment") and `/pre-push` still apply.

The argument is the issue number. Without one, ask which issue.

## 1. Where the issue stands

    git log --oneline --grep="#N"
    gh issue view N

Read the description's `## Status` and the latest comments. A fix may be deployed already and the
issue only waiting to be seen live; then there is nothing to reproduce, say so and stop.

## 2. The sequence, from the logs

Two sources, both in `tools/logs/` (fetched by `/post-game`; ask for `tools/fetch_night.sh` if
the night is missing):

- **What the bot posted and decided**: `journal_NAME.log`. `tools/journal_report.py` gives the
  GOAL / NO GOAL / FINAL lines per game and the bot's own decision lines (held, not announced
  again, retracting, FINAL source).
- **What the feed did**: `goal_probe_server.log` (NHL, a poll every 20 s: FIRST SEEN, REMOVED,
  DOUBLY LISTED, SCORER / CLOCK / ASSISTS changes, contradicting scores) and
  `liiga_sampler_server.log` (Liiga, every 10 s: `GOALS` identity lines, `FIELD` lines, backwards
  steps). Filter by the game, e.g. `grep 'VAN@DET' tools/logs/goal_probe_server.log`.

Write the sequence down as a short timeline, UTC, one line per feed change that matters, with the
bot's line next to the poll that posted it. The probes poll faster than the bot (the trackers'
`POLL_INTERVAL_SECONDS`, 30 s): the bot saw only some of the probe's states, and which ones depends
on where its polls fell. If the journal's timestamps fix that, use them; otherwise keep every
alignment in mind for step 4.

If the logs do not show the whole sequence (no probe ran that night), say what is missing. The
current official play-by-play (`_fetch_play_by_play`, `tools/goal_check.py`) shows where the feed
ended up, not the path; a test built only from it is a guess and is called one.

## 3. The test

Put it in the test file of the module that made the wrong decision (CLAUDE.md, "Commands"):
the NHL ledger in `tests/test_nhl_goal_ledger.py`, the NHL FINAL in `tests/test_nhl_final.py`, the
Liiga ledger in `tests/test_liiga_command.py`, pesis in its own files. Reuse a sequence harness
there instead of writing a new one:

- NHL: `TestRetraction` (`_pbp`, `_goal`, `_run`, `_goals`, `_retractions`) drives `_poll_once`
  with one play-by-play per poll; `TestEntryToAnnounce` shows a new class borrowing it. Builders:
  `tests/nhl_test_helpers.py` (`goal_play`, `make_pbp`, `make_schedule_game`, `stoppage_play`, ...).
- Liiga: `TestRetractGoneGoals._run` (the first game state is the baseline), `make_game`,
  `goal_event`.
- Pesis: `tests/pesis_test_helpers.py`.

Shape, as in the recent fixes:

- A class whose docstring gives the date, the game, what went out in the channel and what the feed
  did, in two or three sentences. No server details, nicks or addresses.
- `_night()` returning the feeds in order, as the bot saw them, then
  `test_the_night_as_it_happened_...` asserting what the channel should have got (count of GOAL
  lines, the scorer or clock that stayed, no `NO GOAL:`).
- Tests of the rule on its own: the decision as a plain function, called without polling.

Traps:

- A game's FINAL goes out on the second poll in which it is final: poll twice, or seed
  `"final_seen": ()` in the previous state.
- Name the poll constants (`RETRACT_AFTER_MISSING_POLLS`, `REASON_WAIT_POLLS`,
  `INSERTED_GOAL_HOLD_POLLS`, `FINAL_HOLD_POLLS`) instead of writing their values, so a tuned
  constant does not silently change what the test covers.
- No network, no `.env`; a loop on a fake clock or socket has a call limit.

## 4. It must fail, for the right reason

Run the new tests on the unchanged code. The failure must show the bot's wrong line from the
channel (the extra GOAL, the wrong scorer, the `NO GOAL:`). If the test passes, the reproduction is
not yet the night: try the other poll alignments from step 2, a seeded state (a restart, a tracker
started mid-game), or the poll where both entries arrived together. Do not move on to a fix while
the test passes; say what was tried if it cannot be made to fail.

## 5. The fix

CLAUDE.md, "How new code should look here": the decision in a plain function, the feeds treated as
unreliable, no wording change without saying so first. A new decision the bot makes gets a journal
line, and `tools/journal_report.py` then reads it (with a test in `tests/test_journal_report.py`).

## 6. Proof

1. The new tests pass; run the touched module's test file.
2. **Mutation check**: put the old behaviour back (only the fix), the night's test must fail;
   restore, then `find src tests tools -name __pycache__ -prune -exec rm -rf {} +`.
3. **Replay of finished games**: a script in the scratchpad, not the repo, takes every finished
   game of the recent nights (the `/score/{date}` or Liiga games list for the dates in
   `tools/logs/`), and feeds each game's final play-by-play to the tracker goal by goal, one goal
   more per poll, then twice final. Every goal must be announced once, nothing held, nothing
   retracted. Run it with the fix and note the counts (games, goals). The recent commits replayed
   from one night (14 games) to the whole season so far (315). Fetch through the tracker's own
   helpers (`_fetch_scores`, `_fetch_play_by_play`, `_fetch_concurrently`, as `tools/goal_check.py`
   does), not `urllib`: the NHL API answers a bare client with 403. Cache the responses in the
   scratchpad so a rerun after a timeout fetches only what failed.
4. Lint, the full suite, and coverage on the touched modules not lower than before.

## 7. Evidence

- **Commit message** (when asked to commit): the symptom as seen in the channel, the root cause
  with the timeline in brief, why the fix addresses the cause, and the replay counts. Match
  `git log` (e.g. 761662d, 1c87c9d).
- **On the issue**, in the same session: a comment with the timeline (UTC, host prefixes, nicks
  and addresses stripped), the test names, the mutation result and the replay counts, and a
  rewritten `## Status` ("fix ready, not pushed" or "deployed, open until its journal line is
  seen live"). Update its line in the tracking issue the same way. Say in the reply what was
  posted.
- A live-tracker change waits for a day without games to be pushed, and its first real game
  is checked with `/post-game`.
