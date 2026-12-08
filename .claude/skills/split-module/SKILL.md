---
name: split-module
description: Split a module or fold a repeated pattern into one place as a move-only refactor, the way CLAUDE.md ("Refactoring is triggered, not scheduled") asks - propose it first, never inside a feature or fix, move the code and its tests unchanged into a new module or mixin, prove it is a pure move, keep tools/ working, and time it away from a live-tracker change still being verified. Use when a module in src/ passes about 600 lines, a pattern appears a third time, Heikki types /split-module, or asks to split or break up a module.
---

# Splitting a module (move only)

A move-only commit is safe to review only if it really changes nothing, so the whole skill is about
keeping the commit's lines identical to what they were, just somewhere else. Earlier splits to
copy: `nhl_goal_format.py`, `nhl_final.py`, `liiga_goal_ledger.py` (`git log -i --grep="move only"`
and `--grep=Split`).

## 1. Propose, don't start

The trigger is a module past about 600 lines, or a third copy of a pattern. When one turns up in
the middle of other work, finish that work first and propose the split separately. Never fold it
into a feature or a fix. The proposal is a few lines:

- the module and its line count (`wc -l src/*.py | sort -n | tail`), or the three copies;
- what moves: one job, named the way CLAUDE.md's Architecture section names the existing mixins
  (for example "the FINAL line, attendance, the end-of-slate list");
- where it goes: a new mixin module next to its siblings (`<sport>_<job>.py`), or an existing seam
  (`LiveTrackerCommand`, `ScoreboardMixin`, `TeamNextMixin`) when the code is shared across sports;
- the timing (step 2).

Wait for Heikki's yes before moving anything.

## 2. Timing

- Not right before a live-tracker change is verified against real games. If an issue is waiting
  for a game night to confirm a tracker fix (the pinned tracking issue's "Next steps" says which),
  the split waits until that night has been checked with `/post-game`. Otherwise a regression
  that night could come from either change.
- The split changes `src/`, so its push restarts the bot. `/pre-push` decides when it can go out.
- Commit it on its own, with nothing else waiting in the same push if possible, so a bad night
  points at one commit.

## 3. Move

- Cut the methods, constants or functions unchanged: same names, same bodies, same order, same
  comments. Don't rename, reformat, reword a message, tidy an import or fix a bug on the way. Note
  anything you notice and do it in a later commit (or an issue).
- The only new lines allowed are the new module's docstring and imports, the class line, and the
  old class's base list (the mixin goes into it, placed so the MRO resolves as before; a mixin that
  overrides a `LiveTrackerCommand` method must come ahead of it, as `SUBCOMMANDS` mixins do).
- Move the tests that cover the moved code into `tests/test_<new module>.py`, also unchanged.
  Shared builders stay in `tests/conftest.py` and the `*_test_helpers.py` modules. Plain helpers
  can be imported from the old test file, but a fixture the moved tests take as an argument
  can't: ruff reads the import plus the argument as a redefinition (F811). Move that fixture,
  unchanged, to `tests/conftest.py` (the Liiga split did this with `liiga_command` and
  `FIXED_NOW`).
- **Patch targets follow the code.** The tests patch by module path (`patch("liiga_scoreboard.time.monotonic")`,
  `patch("irc_bot.socket.socket")`). When moved code uses a patched name, every patch of it moves
  to the new module's path. That is the one kind of test line allowed to change; list each one in
  the commit message.
- **`tools/` imports tracker internals** (CLAUDE.md, "`tools/`" lists them). A method that moves to
  a mixin still works through the command class, but a module-level function, constant or
  timezone that `tools/` imports by name from the old module breaks. Check with
  `grep -rn "from <old module> import\|<old module>\." tools/` and update the imports in the same
  commit.
- The `tools/` probes also reuse `_fetch_scores`, `_fetch_play_by_play` and the others by name, so
  a move must not rename them.

## 4. Prove it's a pure move

    git add <the old and new modules and test files>     # a new file shows in the diff only once staged
    git diff --cached --stat
    git diff --cached --color-moved=dimmed-zebra
    .venv/bin/ruff check src tests tools
    .venv/bin/pytest -q

Read the diff: everything except the new headers, imports, base lists and patch targets should
show as moved. Then commit, and run the same check `/pre-push` will:

    .venv/bin/python tools/pre_push.py

Its move check reports every line the commit removed but didn't add back anywhere, and the
other way round. Anything other than docstrings, imports, class lines and patch targets means
something changed: fix that before the push, don't explain it away.

Also check that coverage on the touched modules didn't drop (`.venv/bin/pytest
--cov=src --cov-report=term-missing`), since tests left behind in the old test file still run but
might no longer be next to the code they cover.

## 5. Commit and follow up

- The subject ends in `(move only)`. `tools/pre_push.py` looks for that to run its move check.
- The message says why (the line count or the three copies), what job moved where, which tests
  moved, which patch targets and `tools/` imports changed, the old module's new line count, and
  "No behaviour change." (see `137a1cf`).
- If CLAUDE.md's Architecture section lists the old module's jobs, propose the line it needs; never
  edit CLAUDE.md without confirmation.
- If a split was tied to an issue, update it with `/issue-update`.
