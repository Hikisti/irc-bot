---
name: audit-change
description: Run the scoped security audit CLAUDE.md asks for ("Methodology on every change") on a change to this repository - the generic security-audit skill in its quick profile, limited to the changed files, about 15 agents at most, reports outside the repository, the ledger carried from the last run - with audit_run.py doing the mechanical parts (run directory, metadata from git, ledger, agent prompts, recording results, closing). Use when a change touches code that handles untrusted input (user arguments reaching an outside service, link titles, IRC message handling, send_message), the deploy pipeline, or a major upgrade of the HTTP libraries or Python, when Heikki types /audit-change, or asks for the security audit of a change.
---

# A scoped security audit of a change

The generic `security-audit` skill (`~/.claude/skills/security-audit/`) has the method; this skill
holds this repository's settings for it and a script, `audit_run.py` next to this file, for the parts
that are the same every run. Runs live in `~/security-audit-skill/irc-bot/run-N/`, outside the
repository, and each run carries the previous run's ledger. Read the generic skill's `SKILL.md` once
per session for the rules; the steps below are how they apply here.

The settings (CLAUDE.md): full audit mode, **quick profile**, scoped to the change, **at most 15
agents** (no reconnaissance agents: you write the architecture from source), on a day without tracked
games. This Mac has no OS-enforced sandbox, so no agent runs repository code, and no candidate can be
`confirmed`: the strongest verdict is `needs_validation`. No agent reads `.env`, `DEPLOY.md` or
`tools/fetch_night.conf`.

    S=.claude/skills/audit-change/audit_run.py

## 1. Start the run

    python3 $S init --base <the commit before the change> --scope "<one line: what the change is>"

It makes the next `run-N`, writes `run-metadata.json` (commits, changed paths, dirty or not, the prior
runs and the ledger to carry), and extracts the schema branches. For a change audited before it is
committed (`--base HEAD`), the worktree's changed and untracked files are the scope, and the agents'
prompts tell them to read the worktree diff. Then edit `run-metadata.json`'s `source_ref.note`: what is
pushed or deployed, and what any uncommitted change is.

## 2. Write `architecture.md` and `units.json`

`architecture.md` (about 1,000 words at most), from reading the change: the product in two lines, the
path of untrusted input through the changed code with file and line references, what each new module
does, what earlier runs covered (their `REPORT.md` files), and the execution boundary. The latest
run's file is a model.

`units.json` is where the judgement goes: usually **four units for two hunters** (one per side of the
change, such as input path and output/storage path). Each unit names a surface, the boundary it
crosses, and an attack class, with its question written out in `attack_class` so the hunter knows
what to settle:

    {"exclusions": [{"block": "CLIENT-SIDE.md#Core discipline", "reason": "no browser code"}],
     "not_selected_ordinary": "ATTACK-CLASSES.md blocks not selected (...): why",
     "calibration": "For calibration, say whether the same pattern already exists in <older module> ...",
     "critic_focus": "the lifecycle modes and entry points to check for this change",
     "prior_gap_summary": "what earlier ledgers cover and do not",
     "units": [{"owner": "hunt-input",
                "surface_ref": "...", "boundary_ref": "src/x.py#function", "attack_class_ref": "ATTACK-CLASSES.md#Injection",
                "surface": "who sends what", "boundary": "what protects what",
                "attack_class": "the question: whether ...",
                "starting_paths": ["src/x.py"], "ordinary": "ATTACK-CLASSES.md#Injection",
                "companions": ["RESOURCE-EXHAUSTION-AND-AVAILABILITY.md#Core discipline", "...#Universal moves", "...#Validation rules"]}]}

A companion's chosen class goes with its `Core discipline`, `Universal moves` and `Validation rules`.
The refs are canonical: the same source object gets the same ref in a later run. Every companion file
not selected goes in `exclusions` with the source fact that excludes it.

## 3. Hunt

    python3 $S prompts <run-dir>

It builds the ledger (your units in progress, every earlier unit carried as out of scope), writes one
`prompt-<owner>.md` per hunter, and validates the ledger. Launch the hunters in parallel, in the
background, as `general-purpose` agents told to read their prompt file in full, follow it, and answer
with the one JSON object. Save each answer verbatim as `hunter-results/<owner>.json`, then:

    python3 $S record <run-dir>

It refuses a result that misses or adds a unit, or has a check that isn't source-only. A unit's
reviewed files become what its checks cite; anything else a hunter listed is noted, not counted.

## 4. The final critic

    python3 $S critic <run-dir>

Launch it (`Explore` is enough: it only reads), save its JSON as `critic-final.json`, then
`python3 $S apply-critic <run-dir>`. If a missing unit's `surface`, `boundary` or `attack_class` is not a
canonical reference (a whole question instead of a name, say), it stops and names the field, with the
ledger untouched: move the text into that unit's `reason`, put a short name in its place, and run it again. In the quick profile its missing units and reassignments become
`deferred`, never a second wave: say so in the report.

## 5. Verify each candidate

For each fingerprint in `candidates.json`: `python3 $S verifier <run-dir> <fingerprint>`, launch a fresh
`general-purpose` agent on the prompt it prints, and check its `decision` and record against the
schema. In the quick profile this one reviewer does both candidate validation and the final record
check. Write every decided record to `findings.json` (an empty list when there were none).

## 6. Report and close

Write `REPORT.md` (scope, budget spent, the partial-pass statement, posture, findings or "None",
needs-validation table, hardening notes, coverage counts and the critic's result),
`FINDINGS-DETAIL.md` and `NEEDS-VALIDATION.md`; the latest run's are the model. Then:

    python3 $S close <run-dir>

It refuses while a candidate has no final record or a report file is missing, runs both validators,
and marks the run complete.

## 7. After the run

- **A confirmed or needs-validation lead** is fixed before any public issue describes it. One that
  can't be fixed now goes in an issue without step-by-step detail.
- **Hardening notes** are Heikki's call: list them with what each would change (a reply's wording is
  observable behaviour, so say so first).
- **The issue** of the change gets the result in plain words (`/issue-update`), scanned for server
  details, with no run paths or prompts.
- A note that changes code goes through the usual tests and its own commit, and the next push still
  needs `/pre-push`.
