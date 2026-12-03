---
name: feed-broke
description: What to do when the feed contract check (tools/feed_contract.py, the Feed contract check workflow at 07:30 and 15:30 UTC) fails or a tracker suddenly misreads the NHL or Liiga feed - tell an outage from a change of shape, confirm the change against the live feed, find every place in src/ and tools/ that reads the field, judge what the bot does tonight, and either fix it defensively before the games or file an issue. Use when Heikki says the feed check failed or forwards its notification, when a run of that workflow is red, or when a field the trackers read looks renamed or gone.
---

# A feed changed shape

The feeds are unofficial and change without notice (CLAUDE.md, "Architecture"). The check runs
twice a day, so that a change shows up hours before a game night instead of during one. Nothing
here pushes; a fix still goes through `/pre-push`.

## 1. Which run, and which kind of failure

    gh run list --workflow feed-contract.yml --limit 5
    gh run view <id> --log-failed

The log has one line per problem:

- `::error title=Feed shape changed::<feed>: <path>: missing in N of M` (or `expected int, got str
  in N of M`, or `endpoint gone: ... HTTP 404`). The check exits 1: **the shape changed**.
- `::warning title=Feed unreachable::...`, and no error lines. The check exits 2: **an outage**
  (a timeout, a connection error, an HTTP 5xx). The run is red as well.

An outage is not a change. Run the check again locally a little later:

    .venv/bin/python tools/feed_contract.py

The same lines print locally with `SHAPE` and `DOWN` instead of the GitHub annotations. If the
outage is still there near game time, say so; the trackers already survive a failed poll.

## 2. Confirm the change against the live feed

Run the check locally first: a CDN can serve one stale or odd response, and a second run that
passes means it was a one-off (note it on the run, nothing more). If it fails again, look at the
real response for the path it names:

- NHL: `https://api-web.nhle.com/v1/schedule/<date>`, `/score/<date>`, and
  `/gamecenter/<id>/play-by-play` (dates are US Eastern).
- Liiga: `https://www.liiga.fi/api/v2/games?tournament=runkosarja&season=<season>&date=<date>`.

    curl -s '<url>' | jq '<the path, e.g. .games[0].homeTeam>'

Read the counts in the problem line:

- `missing in 14 of 14`: the field is gone, or renamed. Look for its new name next to where it was.
- `missing in 1 of 14`: only some items lack it. Look at what is special about them: a postponed
  game, an all-star or preseason game (`gameType`), a goal taken off by video review. That may be
  a new kind of item rather than a change, and the spec then needs the field marked optional
  (`?`) or the item filtered out, not a new reader in the bot.
- `expected int, got str`: same field, new type (a number now sent as a string, or a flag).

## 3. Who reads it

    grep -rn '"<last key>"' src/ tools/

Use the path's last key, e.g. `"spectators"` for `liiga game (ended): spectators`. The same key can
sit in several objects (`gameTime` is the Liiga game's clock and also a goal event's time), so keep
only the readers of the object the problem line names (`liiga game` against `liiga goal event`). For each reader,
work out what it does with the field gone or changed. The code is meant to be defensive, so the
usual result is not a crash but a quieter failure: a line without its attendance, a goal never
announced, a FINAL that waits forever, or a `now` board with a wrong status. Say which, per reader.

Readers in `tools/` (the probes, `goal_check.py`, `journal_report.py`'s expectations) matter too,
because the morning `/post-game` check depends on them.

## 4. Tonight's games

    .venv/bin/python tools/pre_push.py

Its games section lists today's games per tracker as live, soon, later or over.

- **A tracker that will misreport tonight, with its games still later**: fix it now (step 5), so
  that the push and its restart land before the first game. Name the deadline: the first start
  minus the time `/pre-push` needs.
- **Games already live**: don't push a tracker change mid-slate (CLAUDE.md, "Deployment"). Say
  what the channel will see tonight, prepare the fix, and push after the slate.
- **No harm tonight** (a field only a tool reads, an optional detail, no games): file the issue
  and fix it in the normal way.

## 5. The fix

- Read the new shape **and** keep the old one: `game.get("newName", game.get("oldName"))`, or
  whatever fits, as the Liiga ledger already does for the scorer's id (`scorerPlayer.playerId` or
  `scorerPlayerId`). A feed that switches back then still works. Never tighten a check "for
  cleanliness".
- Update the spec in `tools/feed_contract.py` to the field the code now reads, and the trimmed
  payloads in `tests/test_feed_contract.py`. The check must pass on the new shape, and still fail on
  a payload that lacks both names.
- Add the tracker test from a payload trimmed from the live response (no names beyond the public
  sports data).
- If a tracker internal that `tools/` reuses changes name, update `tools/` as CLAUDE.md lists.
- Lint, the full suite, then run `.venv/bin/python tools/feed_contract.py` live. It must pass.

## 6. Record it

Use `/issue-update`: a new issue if the change isn't fixed this session, or a comment if it is.
Include:

- the failed run's date;
- the problem lines;
- the old and new shape, as a few lines of trimmed JSON;
- the readers and what each would have done;
- what was changed.

The priority is `high` only if a channel has already shown the error. Otherwise use `medium` for
a tracker and `low` for a tool. The area label is `nhl` or `liiga`.
