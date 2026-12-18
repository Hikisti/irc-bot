---
name: pre-push
description: The checks before a git push to main (or merging a pull request, a Dependabot bump included), which deploys to production and may restart the live bot - what goes out, whether the deploy restarts the bot, which games are on or about to start, whether a move-only commit really only moved lines, server details or issue numbers in the outgoing diff, lint and the full suite - ending in a go / no-go for Heikki to confirm; also the monthly re-lock of the dependency locks, which Dependabot no longer covers. Use whenever a push (or merging a PR to main) is about to happen, when Heikki types /pre-push, asks whether it is safe to push now, or asks to re-lock or upgrade the dependency locks.
---

# Pre-push check

A push to `main` is a production deploy (CLAUDE.md, "Deployment"): when it changes anything the
bot runs, the bot restarts, leaves and rejoins every channel and stops every running tracker. This
skill never pushes by itself. It ends with a verdict, and the push happens only after Heikki
confirms it in his reply to that verdict - an earlier "push it" does not cover a no-go.

## 1. Run the checks

    .venv/bin/python tools/pre_push.py

It fetches `origin/main` and only reads: the open pull requests (`gh pr list`), the outgoing
commits, the restart decision (the repo's own `.github/needs-restart.sh`, against the commit the
last successful deploy's log says the bot runs),
today's games for every tracker (each tracker's own `_fetch_today_items`), a move check for every
commit whose subject says "move only", everything that goes out (added lines, the commits' full
messages, the changed file paths) scanned for server details (values from the gitignored
`tools/fetch_night.conf`, plus IP addresses), and the added lines scanned for issue numbers in CLAUDE.md.
Exit 1 means it found something to look at; read the whole output either way.

Then run lint and the full suite on what is about to go out (CI would refuse a failing push, but
only after the push has been made):

    .venv/bin/ruff check src tests tools
    .venv/bin/pytest -q -n auto

(`-n auto` runs the suite in parallel, as CI does.)

## 2. Read the results

- **Open pull requests** - always mention each one, even when there is nothing to push (CLAUDE.md:
  merging one is a push). "could not be listed" means check `gh pr list` by hand.
- **Nothing to push** - say so (and any open pull requests) and stop.
- **Restart: no** - games do not matter: the server only pulls the files. Still a production
  action, so still ask.
- **Restart: YES** with a game `live` or `soon` - **no-go**. Say when the slate is over (the last
  game's start plus its hours: NHL 4, Liiga 3.5, pesis 3) and offer to wait. Liiga and NHL start
  themselves (`AUTO_START`), so "nobody started the tracker" is no exemption. Pesis trackers are
  started by hand; a `soon` pesis match may already be tracked.
- **Restart: YES**, games only `over` or `later` - fine to push. Mention the next start, and that
  the server's own security updates restart the bot around 06:00-07:00 UTC anyway.
- **"the bot's commit: -"** (no readable deploy log) - the script asks `needs-restart.sh` with no
  commit, which always says restart; treat it as a restart.
- **A schedule not readable** - say which; with a restart, no-go until it reads or Heikki decides.
- **Move check** - a commit that claims to be move-only may differ only in module docstrings,
  imports, class lines, and test patch targets that follow the moved code to its new module (the
  commit message lists them; see `/split-module`). Any other changed line (a method body, a message) means it is not
  move-only: report the lines and do not push it under that subject.
- **Server details** - no-go. Name the file and line, or the commit whose message carries it (the
  script does not print the value); fix the commit (`git commit --amend`, or reword it before the
  push), never push it "to clean up later": the repo is public and a push is permanent.
- **Issue numbers in CLAUDE.md** - fine only where they explain a why that stays true; otherwise
  rewrite in terms of modules and behaviours before pushing.
- **Lint or tests failing** - no-go; fix first.

## 3. Report

A few lines, then wait:

    Open pull requests: #91 Bump ruff (Dependabot, 2 d old).
    Push: 2 commits (137a1cf split of the NHL GOAL line, 6db924a CLAUDE.md).
    Restart: YES (src/nhl_command.py, src/nhl_goal_format.py).
    Games: NHL live now (20:30 UTC), 2 at 23:00, last at 03:00 -> clear from about 07:00 UTC.
    Move check 137a1cf: only headers, imports and the class line changed.
    Server details: none. Lint and 1803 tests: pass.
    -> No-go now. Push after 07:00 UTC?

## 4. The go

A hook (`.claude/hooks/git_guard.py`) refuses `git push` and `gh pr merge` until this skill has given
its go, and then still asks in Claude Code's permission dialog. Only after Heikki confirms the
verdict, write the go for exactly what was checked, then push or merge:

    git rev-parse HEAD > .git/claude-pre-push-go     # a push
    echo "pr 98" > .git/claude-pre-push-go           # merging pull request #98

The hook compares it with HEAD (or the pull request's number), so a commit made after the check
needs this skill again. Never write the go without Heikki's confirmation of this verdict.

After a confirmed push, follow the deploy (`gh run watch` on the CI/CD run) and report the restart
line from its log (`restart: ...` or `no restart needed: ...`). A push that changed a live tracker
still needs its first real game checked; say which.

## 5. Merging a Dependabot pull request

Merging is a push to `main`, so steps 1-4 apply. Step 1's script checks the local commits, not the
pull request, so answer these from the pull request itself:

    gh pr view N --json title,body,files,headRefName
    gh pr diff N
    gh pr checks N

- **What it bumps.** The pip group can bump several packages in one pull request: go through each.
  The Actions group changes `.github/workflows/`, which is the deploy pipeline. A pip pull request that
  touches anything other than the lock and `.in` files, `.github/workflows/ci-cd.yml` or
  `tools/lock_check.py` above all, is read line by line: those run from the pull request and decide its
  own Lock check verdict.
- **Restart.** Read it from the files: a merge that touches `requirements.txt` restarts the bot. One
  that touches only `requirements-dev.txt` / `requirements-dev.in` (ruff, pytest) or `.github/`
  does not (`.github/needs-restart.sh`, the same safe list). Then apply step 2's games rules.
- **The changelog.** Dependabot puts the release notes in the body. For each runtime package, look
  for a breaking change, a dropped Python version, or a change in what the bot uses: `yfinance` is
  `!stock`, `pycoingecko` is `!crypto`, `requests` and `beautifulsoup4` are every fetch and the
  link titles. A major version bump of `requests` (or of what it pulls in for HTTP, such as
  `urllib3`) is a scoped security audit first (CLAUDE.md, "Methodology on every change").
- **The locks.** All three locks (`requirements.txt`, `requirements-dev.txt`, `requirements-tools.txt`) are
  hashed pip-compile output. A bump of pip-tools or its dependencies in the tools lock is checked by `main`'s
  pip-tools until it is merged, and checks every lock after that, so read its release notes as for a runtime
  package. In the diff, check:
  - every pin keeps its `--hash` lines;
  - the header's command is unchanged;
  - a directly imported package is bumped in its `.in` file too (`requirements.in` or
    `requirements-dev.in` pins it), or the next pip-compile would undo the bump;
  - a runtime package moves to the same version and hashes in both locks
    (`tests/test_requirements.py` checks this).

  CI on the pull request installs each lock with `--require-hashes --only-binary=:all:`, the way
  the server does, and runs the tests. Merge only after `gh pr checks N` is green.

  Since the `.in` files exist, Dependabot reads them and checks only the packages they name (its
  2026-12-11 run's log: `"dependency-type":"direct"`, nine packages checked), and compiles with its
  own pip-tools (7.6.1 then, against our pinned 7.7.0). The lock check compares packages, versions and
  hashes, not formatting, so a lock compiled by another pip-tools passes as long as the pins come out
  the same. A version update never bumps a package the `.in` files don't name; only a security
  update does. If a pull request leaves an `.in` file or the dev lock behind, don't merge it. Close
  it, then make the same bump by hand: edit the `.in` file and run each lock's header command,
  `requirements.txt` first (CLAUDE.md, "Commands"). That becomes an ordinary commit and push.
- **The report** adds a line per pull request, e.g.
  `PR #98 Bump ruff 0.17.5 -> 0.17.6: dev only, no restart; changelog: lint fixes only; checks green.`
- **The go** is `pr N` (step 4), then `gh pr merge N --merge`, the merge-commit style of the earlier
  bumps.
- **After the merge,** `origin/main` has moved. Before pushing local commits, run
  `git pull --rebase` and run this skill again for what is left to push. Follow the deploy as for a
  push. After a runtime bump, try the affected command live (a real `!stock` after `yfinance`).

## 6. The monthly re-lock

Dependabot bumps only what the `.in` files name (section 5), so the packages only the locks list
(pandas, urllib3, idna, soupsieve and the rest) stay where the last compile left them until a
security update moves one. Once a month, early in the month, upgrade them by hand.

1. Re-lock, in this order (the dev lock is constrained by `requirements.txt`), each with its
   header's command plus `--upgrade`, run from `.venv-tools`:

       .venv-tools/bin/pip-compile --upgrade --generate-hashes --output-file=requirements.txt --strip-extras requirements.in
       .venv-tools/bin/pip-compile --upgrade --generate-hashes --output-file=requirements-dev.txt --strip-extras requirements-dev.in
       .venv-tools/bin/pip-compile --upgrade --allow-unsafe --generate-hashes --output-file=requirements-tools.txt --strip-extras requirements-tools.in

   The `.in` pins hold, so only packages the `.in` files don't name move. A package that should
   move too is Dependabot's job, or an edit to its `.in` file first.
2. Read the diff package by package, as for a Dependabot pull request (section 5): a major version
   of anything `requests` uses (`urllib3`, `idna`, `charset-normalizer`, `certifi`) is a scoped
   security audit first, and a package a command leans on (`pandas`, through `yfinance`, for
   `!stock`) gets its changelog read.
3. Check that the server can install it, the way the deploy does, then the lock check:

       .venv/bin/pip install --dry-run --require-hashes --only-binary=:all: -r requirements.txt -r requirements-dev.txt
       .venv-tools/bin/python tools/lock_check.py

   A package with no wheel for the server fails the first; pin it back in the `.in` file and
   re-lock rather than relax `--only-binary`.
4. Update `.venv` from the new locks, then lint, the full suite, and the commands the bumps touch
   live (`!stock`, a link title, `!liiga now`). If `requirements-tools.txt` changed, rebuild
   `.venv-tools` from it too.
5. One commit, `Locks: monthly re-lock (<month>)`, listing every version change. It changes
   `requirements.txt`, so the push restarts the bot: steps 1-4 of this skill, on a morning
   without tracked games. The next one is due a month after the last:
   `git log -1 --format=%cs --grep="monthly re-lock"`.
