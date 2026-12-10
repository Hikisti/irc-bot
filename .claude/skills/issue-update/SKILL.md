---
name: issue-update
description: Update, open or close a GitHub issue of this repository the way CLAUDE.md ("GitHub issues") asks - session notes as a comment, the `## Status` section rewritten when the state changes, the issue's line in the pinned tracking issue kept in step, one priority and at most one area label, nothing that names the server or quotes chat, and confirmation before creating or closing. Use whenever an issue's state changes (started, fixed, committed, deployed, seen live, parked, decided, closed), when notes worked out in a session belong on an issue, when a new problem needs an issue, when /post-game's drafts are approved, or when Heikki types /issue-update.
---

# Issue update

The repository is public. Everything posted is permanent and indexed, and the issues are the only
record that outlives a session: notes left in the chat are lost.

The tracking issue is the pinned one (`tools/issue_check.py` finds it). Its lists hold one line per
issue, in the order of work, under `## High`, `## Medium` and `## Low`.

## 1. Before starting on an issue

    git log --oneline --grep="#N"
    gh issue view N --comments

A stale description once made finished work look undone: read what the commits say before the
issue's own text, and trust them over it.

## 2. Draft

Write each piece to a file in the scratchpad with the Write tool, not in a shell heredoc. That way
there is no quoting to get wrong, and the push guard never mistakes quoted commands for real ones.

- **Comment**: the session's notes in full: analysis, research, a plan, measured data, a decision
  and its reasons, evidence from a night (counts, short UTC timelines). Write it for someone who
  was not in the session.
- **Status**: where the issue stands *now*, dated, replacing the old text rather than adding to it.
  One short paragraph, for example: `Fixed and deployed 2026-11-30 (3c3f874); open until a Liiga
  game day has run with it.` or `Decided 2026-11-11: ...; closed as not planned.` A comment never
  replaces the Status rewrite.
- **Tracking line**: the full checklist line, `- [ ] #N <title-like summary>. <state, dated>.`,
  updated the same way. Tick it (`- [x]`) when the issue closes, with `Closed <date>: <why>.`
  appended, and drop the issue from any waiting list in the tracking issue's other sections.
- **A new issue**: title, a description ending in `## Status`, one `priority:` label and at most
  one area label (`nhl`, `liiga`, `pesis`, `imdb`; none if nothing fits), and a tracking line under
  its priority's section.
  - `priority: high`: a visible error in a channel that has already happened.
  - `priority: medium`: noticeable, but less severe or less frequent.
  - `priority: low`: cosmetic, rare, a feature for later, no date pressure.

  A bug also gets `bug`, and a feature `enhancement`.

Journal and log excerpts lose their host prefixes, process ids, nicks, user addresses and any
chat. Write `the server` or `the bot's service`, never their names. Nothing from `DEPLOY.md` goes
on GitHub.

## 3. Scan the drafts

    .venv/bin/python tools/issue_check.py scan DRAFT.md [...]

It reports lines that carry a value from the gitignored `tools/fetch_night.conf`, an IP address, a
journal host prefix, an IRC `nick!user@host` or a home directory path, without repeating the value.
Fix every hit, then scan again. Also reread the drafts yourself, since the scan knows only those
patterns.

## 4. Confirm, where needed

- **Creating or closing an issue** is outward-facing: show the draft and ask first. A "yes" covers
  that issue only.
- **Comments, Status rewrites and tracking lines** need no confirmation. Post them in the same
  session without waiting to be asked. The exception is `/post-game`: there, nothing is posted until
  Heikki answers the night's drafts.

## 5. Post

    gh issue comment N --body-file COMMENT.md
    .venv/bin/python tools/issue_check.py status N STATUS.md > BODY.md && gh issue edit N --body-file BODY.md
    .venv/bin/python tools/issue_check.py track N LINE.md [N2 LINE2.md ...] [--section Low] > TRACKING.md && gh issue edit <tracking> --body-file TRACKING.md

`status` and `track` only print the new body; read it before posting it. Both start from the live
body on GitHub, so give `track` every changed line in one run: two runs before a post keep only
the second one's line. `track` needs `--section` only for an issue that has no line yet, and puts
it at the end of that section's list. If the
priority of an issue changes, move its line to the new section, and add a comment with the reasons.

A new issue:

    gh issue create --title "..." --body-file NEW.md --label bug --label "priority: high" --label nhl

A closing (after the Status and the ticked line are posted):

    gh issue close N --reason completed        # or --reason "not planned"

## 6. Check, and say what was posted

    .venv/bin/python tools/issue_check.py check N [...]

This checks labels, the Status section, and the issue's tracking line and whether it is ticked.
Without numbers it checks every issue. Then say in the reply what was posted where: the comment's
link, which Status and tracking lines changed, and what was opened or closed.
