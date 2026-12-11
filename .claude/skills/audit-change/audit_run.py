"""The mechanical half of a scoped security audit of this repository (see SKILL.md next to this file): the run
directory, the coverage ledger, the agents' prompts, recording their results and closing the run. What to look
for (architecture.md and units.json) is written by Claude; this only assembles and checks.

    python3 audit_run.py init --base <ref> [--head HEAD] --scope "what the change is"
    python3 audit_run.py prompts <run-dir>        # after architecture.md and units.json are written
    python3 audit_run.py record <run-dir>         # after hunter-results/<owner>.json are saved
    python3 audit_run.py critic <run-dir>
    python3 audit_run.py apply-critic <run-dir>   # after critic-final.json is saved
    python3 audit_run.py verifier <run-dir> <fingerprint>
    python3 audit_run.py close <run-dir>          # after findings.json is written

Standard library only. It reads the generic security-audit skill (its HUNTING.md, VALIDATION-AND-REPORTING.md,
companion files, report-schema.json and validators) and never runs repository code.
"""
import argparse
import json
import os
import re
import subprocess
import sys
import unicodedata
import urllib.parse

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
SKILL_DIR = os.path.expanduser("~/.claude/skills/security-audit")
RUNS_ROOT = os.path.expanduser("~/security-audit-skill/irc-bot")
QUICK = "profile/quick/all-in-scope-subsystems"
BUDGET = 15
FINAL_CRITIC_ID = "critic-final"
AGENT_ID = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
# Read by no agent: secrets and server details (CLAUDE.md, "GitHub issues").
NEVER_READ = ".env, DEPLOY.md or tools/fetch_night.conf"


class AuditError(Exception):
    pass


# --- identities -------------------------------------------------------------------------------------------

def enc(text):
    return urllib.parse.quote(text.encode("utf-8"), safe="-._~")


def coverage_id(refs):
    return "::".join(enc(refs[k]) for k in ("surface", "boundary", "subsystem", "attack_class"))


MAX_REF_CHARS = 1024


def ref_problem(value):
    """Why `value` is not a canonical reference the ledger validator accepts (its isCanonicalRef), or None."""
    if not isinstance(value, str) or not value:
        return "empty or not text"
    if len(value) > MAX_REF_CHARS:
        return f"{len(value)} characters, over {MAX_REF_CHARS}: name the object, put the question in the reason"
    if value.strip() != value:
        return "leading or trailing whitespace"
    if any(unicodedata.category(c) in ("Cc", "Cf", "Zl", "Zp") for c in value):
        return "a control, format or line-separator character"
    if not any(not c.isspace() for c in value):
        return "only whitespace"
    if unicodedata.normalize("NFC", value) != value:
        return "not in Unicode NFC form"
    return None


# --- the generic skill's text -----------------------------------------------------------------------------

def _read(skill_dir, name):
    with open(os.path.join(skill_dir, name), encoding="utf-8") as f:
        return f.read()


def _section(pattern, text, what):
    m = re.search(pattern, text, re.S)
    if not m:
        raise AuditError(f"the security-audit skill changed: {what} not found")
    return m


def hunting_parts(skill_dir):
    h = _read(skill_dir, "HUNTING.md")
    result = _section(r"## Structured hunter result.*?```json\n(.*?)```(.*?)## Parent consolidation", h, "the hunter result")
    return {
        "method": _section(r"#### Core hunting method.*?```text\n(.*?)```", h, "the hunting method").group(1),
        "promotion": _section(r"#### Promotion procedure.*?```text\n(.*?)```", h, "the promotion procedure").group(1),
        "rules": _section(r"#### Core validation rules.*?```text\n(.*?)```", h, "the validation rules").group(1),
        "result_json": result.group(1),
        "result_text": result.group(2).strip(),
        "critic_json": _section(r"## Coverage-critic waves.*?```json\n(.*?)```", h, "the critic contract").group(1),
        "critic_text": _section(r"```json\n.*?```\n\n(The critic checks for.*?)\n\nThe parent rejects", h,
                                "the critic's checks").group(1),
    }


def validation_parts(skill_dir):
    v = _read(skill_dir, "VALIDATION-AND-REPORTING.md")
    return {
        "verifier": _section(r"#### Candidate-verifier prompt\n\n```text\n(.*?)```", v, "the verifier prompt").group(1),
        "promotion": _section(r"Copy this promotion procedure verbatim into every candidate-verifier prompt:\n\n```text\n(.*?)```",
                              v, "the verifier promotion procedure").group(1),
        "record_checks": _section(r"(For `needs_validation`, require it to check:\n\n.*?)\n\nEach verifier returns", v,
                                  "the quick-profile record checks").group(1),
    }


def block(skill_dir, ref):
    """An attack-class block verbatim: a `## heading` section or a `**bold**` class with its text."""
    name_file, name = ref.split("#", 1)
    text = _read(skill_dir, name_file)
    m = re.search(r"(## " + re.escape(name) + r".*?)(?=\n## |\Z)", text, re.S)
    if not m:
        m = re.search(r"(\*\*" + re.escape(name) + r"\*\*[^\n]*\n.*?)(?=\n\*\*[A-Z]|\n## |\Z)", text, re.S)
    if not m:
        raise AuditError(f"block {ref} not found in the security-audit skill")
    return m.group(1).strip()


def schema_branches(skill_dir):
    """{verdict: its branch of report-schema.json}, as the agents get them."""
    schema = json.loads(_read(skill_dir, "report-schema.json"))
    branches = {}
    for branch in schema["items"]["oneOf"]:
        verdict = branch.get("properties", {}).get("verdict", {}).get("const")
        if verdict:
            branches[verdict] = json.dumps(branch, indent=1, ensure_ascii=False)
    for verdict in ("confirmed", "needs_validation", "rejected"):
        if verdict not in branches:
            raise AuditError(f"report-schema.json has no {verdict} branch")
    return branches


def validate(run, what, skill_dir=SKILL_DIR):
    script = {"ledger": "validate-coverage-ledger.cjs", "findings": "validate-findings.cjs"}[what]
    target = {"ledger": "coverage-ledger.json", "findings": "findings.json"}[what]
    done = subprocess.run(["node", os.path.join(skill_dir, script), os.path.join(run, target)],
                          capture_output=True, text=True)
    print(done.stdout.strip() or done.stderr.strip())
    if done.returncode != 0:
        raise AuditError(f"{target} does not validate")


# --- files ------------------------------------------------------------------------------------------------

def load(run, name):
    with open(os.path.join(run, name), encoding="utf-8") as f:
        return json.load(f)


def save(run, name, data):
    with open(os.path.join(run, name), "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1, ensure_ascii=False)
        f.write("\n")


def write(run, name, text):
    with open(os.path.join(run, name), "w", encoding="utf-8") as f:
        f.write(text)
    print(f"{name}: {len(text.encode('utf-8'))} bytes")


def runs(root=RUNS_ROOT):
    found = []
    for name in os.listdir(root) if os.path.isdir(root) else ():
        m = re.fullmatch(r"run-(\d+)", name)
        if m:
            found.append(int(m.group(1)))
    return sorted(found)


def git(*args):
    return subprocess.run(["git", "-C", REPO, *args], capture_output=True, text=True, check=True).stdout.strip()


def agent_dirs(run, agent):
    if not AGENT_ID.fullmatch(agent):
        raise AuditError(f"{agent!r} is not a canonical agent id")
    for sub in ("scratch", "artifacts"):
        os.makedirs(os.path.join(run, "agents", agent, sub), exist_ok=True)


# --- init -------------------------------------------------------------------------------------------------

def init(base, head, scope, root=RUNS_ROOT, skill_dir=SKILL_DIR):
    numbers = runs(root)
    run = os.path.join(root, f"run-{(numbers[-1] if numbers else 0) + 1}")
    os.makedirs(os.path.join(run, "hunter-results"))
    head_sha = git("rev-parse", "--short", head)
    commits = git("log", "--format=%h %s", f"{base}..{head}").splitlines()
    paths = git("diff", "--name-only", f"{base}..{head}").splitlines()
    dirty = bool(git("status", "--porcelain"))
    # A change audited before it is committed lives only in the worktree: its files are the scope too.
    uncommitted = []
    if dirty:
        tracked = git("diff", "--name-only", "HEAD").splitlines()
        untracked = git("ls-files", "--others", "--exclude-standard").splitlines()
        uncommitted = sorted(set(tracked) | set(untracked))
        paths = sorted(set(paths) | set(uncommitted))
    for verdict, text in schema_branches(skill_dir).items():
        write(run, f"schema-{verdict}.json", text + "\n")
    prior = [os.path.join(root, f"run-{n}") for n in numbers]
    save(run, "run-metadata.json", {
        "run_id": f"irc-bot-{os.path.basename(run)}",
        "repo": "Hikisti/irc-bot",
        "target": REPO,
        "source_ref": {"commit": head_sha, "base": base, "dirty": dirty, "commits": commits,
                       "uncommitted_paths": uncommitted,
                       "note": "fill in: what is pushed or deployed, what the dirty change is"},
        "profile": "quick",
        "scope": scope,
        "scope_paths": paths,
        "budget": BUDGET,
        "budget_plan": {"reconnaissance": 0, "hunters": 2, "final_critic": 1,
                        "verifiers": "1 per candidate (quick: Phase 3 and 5 merged)"},
        "reconnaissance_note": "No reconnaissance agents: a small change on a base earlier runs mapped; the parent "
                               "writes architecture.md from source.",
        "execution_policy": "sandboxed-source-and-local-only",
        "sandbox_available": False,
        "sandbox_note": "No OS-enforced sandbox or trusted promotion code on this host; no target-controlled code "
                        "is executed, so no candidate can reach confirmed.",
        "selected_companion_files": [],
        "prior_runs": prior,
        "prior_ledger_used": os.path.join(prior[-1], "coverage-ledger.json") if prior else None,
        "shared_file_owner": "parent",
        "run_status": "in_progress",
    })
    print(f"\n{run}\ncommits ({len(commits)}):")
    for line in commits:
        print(f"  {line}")
    print("changed paths:")
    for path in paths:
        print(f"  {path}{' (uncommitted)' if path in uncommitted else ''}")
    if dirty:
        print("note: the worktree has uncommitted changes; say in run-metadata.json what they are")
    return run


# --- prompts ----------------------------------------------------------------------------------------------

UNIT_KEYS = ("owner", "surface_ref", "boundary_ref", "attack_class_ref", "surface", "boundary", "attack_class",
             "starting_paths", "ordinary", "companions")


def build_ledger(spec, prior_units, scope_note):
    """The run's ledger: the spec's units planned and owned, every prior unit carried as out_of_scope."""
    prior = {u["coverage_id"]: u for u in prior_units}
    units, owners = [], {}
    for raw in spec["units"]:
        missing = [k for k in UNIT_KEYS if k not in raw]
        if missing:
            raise AuditError(f"units.json: a unit lacks {', '.join(missing)}")
        refs = {"surface": raw["surface_ref"], "boundary": raw["boundary_ref"], "subsystem": QUICK,
                "attack_class": raw["attack_class_ref"]}
        cid = coverage_id(refs)
        if raw["owner"] == FINAL_CRITIC_ID or not AGENT_ID.fullmatch(raw["owner"]):
            raise AuditError(f"units.json: {raw['owner']!r} is not a usable hunter id")
        owners.setdefault(raw["owner"], []).append(cid)
        units.append({
            "coverage_id": cid, "canonical_refs": refs,
            "surface": raw["surface"], "boundary": raw["boundary"],
            "subsystem": "all in-scope subsystems (quick profile)", "attack_class": raw["attack_class"],
            "starting_paths": raw["starting_paths"], "ordinary_attack_class_block": raw["ordinary"],
            "selected_companion_blocks": raw["companions"], "excluded_blocks": spec.get("exclusions", []),
            "prior_status": "prior_covered_changed_source" if cid in prior else "new",
            "attempts": [], "wave": 1, "status": "in_progress", "agent_id": raw["owner"],
            "reviewed_paths": [], "local_checks": [], "result_fingerprints": [], "unresolved": [],
        })
    seeded = {u["coverage_id"] for u in units}
    if len(seeded) != len(units):
        raise AuditError("units.json: two units have the same canonical references")
    carried_status = {"covered": "prior_covered_same_source", "candidate": "prior_needs_validation",
                      "out_of_scope": "prior_out_of_scope", "deferred": "prior_deferred", "blocked": "prior_blocked"}
    for cid, p in prior.items():
        if cid in seeded:
            continue
        u = {k: p[k] for k in ("coverage_id", "canonical_refs", "surface", "boundary", "subsystem", "attack_class",
                               "starting_paths", "ordinary_attack_class_block", "selected_companion_blocks",
                               "excluded_blocks", "lifecycle") if k in p}
        u.update({"prior_status": carried_status.get(p["status"], "prior_covered_changed_source"), "attempts": [],
                  "wave": 1, "status": "out_of_scope", "agent_id": None, "reviewed_paths": [], "local_checks": [],
                  "result_fingerprints": [], "unresolved": [scope_note]})
        units.append(u)
    units.sort(key=lambda u: u["coverage_id"])
    return units, owners


def boundary_text(run, agent, meta, calibration, extra=""):
    return f"""Agent ID: `{agent}`. Scratch (the only place you may write, and only if you need notes): `{run}/agents/{agent}/scratch/`. Retained artifacts: `{run}/agents/{agent}/artifacts/` (parent-owned; never write there). Promotion allowlist: empty (per-file and cumulative byte limit 0), because this host cannot enforce the required sandbox (no memory limit, disk quota or network namespace). Therefore do NOT execute any target-controlled code: no tests, no imports of the target's modules, no python run against the target, no network. You MAY read any file in the repository (cat/grep/sed/git diff/git show/git log are fine), the Python standard library source and the installed packages under {meta['target']}/.venv as documentation of their behaviour (read only; do not run them). Do NOT read {NEVER_READ} (secrets and server details, not needed). Every check you return is `method: "source"` with `artifact: null`. A candidate cannot be `confirmed` in this run; a source-grounded one is `needs_validation` with the missing sandbox as one blocker plus any deployment or third-party fact. {calibration} Never put server addresses, logins, paths or service names in your result.{extra}

Do not edit the target repository. Do not write anywhere except your scratch directory."""


def change_line(meta):
    ref = meta["source_ref"]
    if ref.get("uncommitted_paths"):
        return (f"{meta['target']} (at {ref['commit']}; the reviewed change is `git diff {ref['base']}` against the "
                f"worktree, uncommitted, plus the untracked files among {', '.join(ref['uncommitted_paths'])}: "
                f"{meta['scope']})")
    return (f"{meta['target']} (at {ref['commit']}; the reviewed change is `git diff {ref['base']} {ref['commit']}`: "
            f"{meta['scope']})")


def prompts(run, skill_dir=SKILL_DIR, check=True):
    meta = load(run, "run-metadata.json")
    spec = load(run, "units.json")
    with open(os.path.join(run, "architecture.md"), encoding="utf-8") as f:
        arch = f.read()
    prior_path = meta.get("prior_ledger_used")
    prior_units = load(*os.path.split(prior_path)) if prior_path else []
    scope_note = f"outside this run's scope (only: {meta['scope']})"
    units, owners = build_ledger(spec, prior_units, scope_note)
    if len(owners) + 1 > meta["budget"]:
        raise AuditError("more hunters than the budget allows, with the final critic reserved")
    parts = hunting_parts(skill_dir)
    branches = schema_branches(skill_dir)
    companions = sorted({b.split("#")[0] for u in units if u["status"] == "in_progress"
                         for b in u["selected_companion_blocks"]})
    meta["selected_companion_files"] = companions
    save(run, "run-metadata.json", meta)
    for agent, ids in owners.items():
        mine = [u for u in units if u["coverage_id"] in ids]
        blocks = []
        for u in mine:
            for b in ([u["ordinary_attack_class_block"]] if u["ordinary_attack_class_block"] else []) + u["selected_companion_blocks"]:
                if b not in blocks:
                    blocks.append(b)
        p = [f"Your goal is to find source-grounded security invariant failures in your assigned coverage units of the target repository {change_line(meta)}, and to settle each unit as covered, candidate or blocked. You must return exactly one JSON object matching the structured-result contract at the end of this prompt, with no surrounding prose. Time limit: finish within about 15 minutes.",
             "# Architecture\n\n" + arch, "# Assigned units\n"]
        for u in mine:
            shown = {k: u[k] for k in ("coverage_id", "canonical_refs", "surface", "boundary", "subsystem",
                                       "attack_class", "starting_paths", "ordinary_attack_class_block",
                                       "selected_companion_blocks", "prior_status")}
            p.append("```json\n" + json.dumps(shown, indent=1, ensure_ascii=False) + "\n```")
        p.append("# Selected attack-class blocks (verbatim)\n")
        p += [f"## [{b}]\n\n" + block(skill_dir, b) for b in blocks]
        excluded = sorted({f"- {e['block']}: {e['reason']}" for e in spec.get("exclusions", [])})
        p.append("# Excluded blocks\n" + "\n".join(excluded) + "\n- " + spec.get(
            "not_selected_ordinary", "ATTACK-CLASSES.md blocks not selected: no unit needs them; the final coverage critic checks for gaps"))
        p.append("# Method\n\n```text\n" + parts["method"] + "```\n\n```text\n" + parts["promotion"] + "```")
        p.append("# Validation rules\n\n```text\n" + parts["rules"] + "```")
        peers = "\n".join(f"- {i}" for other, others in owners.items() if other != agent for i in others) or "- none"
        p.append("# Exclusions and peers\n\n" + spec.get("prior_confirmed_exclusions", "Carried same-source prior confirmed exclusions: none.")
                 + "\nPeer-owned current coverage IDs (do not duplicate; report a gap there under `uncovered` only if your own trace needs it):\n" + peers)
        p.append("# Execution boundary, paths and result contract\n\n" + boundary_text(run, agent, meta, spec.get("calibration", ""))
                 + "\n\n## Structured hunter result\n\n```json\n" + parts["result_json"] + "```\n" + parts["result_text"]
                 + "\n\n## Schema branch: confirmed (verbatim)\n```json\n" + branches["confirmed"] + "\n```"
                 + "\n\n## Schema branch: needs_validation (verbatim)\n```json\n" + branches["needs_validation"] + "\n```")
        agent_dirs(run, agent)
        write(run, f"prompt-{agent}.md", "\n\n".join(p))
    save(run, "coverage-ledger.json", units)
    save(run, "assignments.json", owners)
    print(f"{len(units)} units, {sum(u['status'] == 'in_progress' for u in units)} assigned to {', '.join(owners)}")
    if check:
        validate(run, "ledger", skill_dir)
    return owners


# --- record -----------------------------------------------------------------------------------------------

def record(run, skill_dir=SKILL_DIR, check=True):
    """Hunter results into the ledger. A unit's file list becomes the union of its checks' files (what the ledger
    requires); anything a hunter listed that no check cites is noted on the unit, not kept as coverage."""
    units = load(run, "coverage-ledger.json")
    by_id = {u["coverage_id"]: u for u in units}
    owners = load(run, "assignments.json")
    candidates, uncovered = [], []
    for agent, ids in owners.items():
        path = os.path.join(run, "hunter-results", f"{agent}.json")
        if not os.path.exists(path):
            raise AuditError(f"no result saved for {agent} (hunter-results/{agent}.json)")
        result = load(run, os.path.join("hunter-results", f"{agent}.json"))
        returned = [r["coverage_id"] for r in result["units"]]
        if sorted(returned) != sorted(ids):
            raise AuditError(f"{agent} returned units {returned}, assigned {ids}")
        for r in result["units"]:
            u = by_id[r["coverage_id"]]
            if r["disposition"] not in ("covered", "candidate", "blocked"):
                raise AuditError(f"{agent}: disposition {r['disposition']!r}")
            for c in r["checks"]:
                if c.get("method") != "source" or c.get("artifact") is not None or not AGENT_ID.fullmatch(c.get("agent_id", "")):
                    raise AuditError(f"{agent}: a check that is not a source-only check of a canonical agent")
            union = sorted({p for c in r["checks"] for p in c["reviewed_paths"]})
            extra = sorted(set(r["reviewed_paths"]) - set(union))
            if extra:
                u["_parent_note"] = f"the hunter also listed {extra}, which no check cites; not counted as reviewed"
            u.update(status=r["disposition"], reviewed_paths=union, local_checks=r["checks"],
                     result_fingerprints=r.get("candidate_fingerprints", []), unresolved=r.get("unresolved", []))
            u["_hardening"] = result.get("hardening", [])
        candidates += result.get("candidates", [])
        uncovered += result.get("uncovered", [])
    save(run, "coverage-ledger.json", units)
    save(run, "candidates.json", candidates)
    save(run, "uncovered.json", uncovered)
    counts = {}
    for u in units:
        counts[u["status"]] = counts.get(u["status"], 0) + 1
    print(f"ledger: {counts}; candidates: {[c.get('fingerprint') for c in candidates]}; uncovered: {len(uncovered)}")
    if check:
        validate(run, "ledger", skill_dir)
    return candidates


# --- critic, verifier, close ------------------------------------------------------------------------------

def critic(run, skill_dir=SKILL_DIR):
    meta = load(run, "run-metadata.json")
    spec = load(run, "units.json")
    units = load(run, "coverage-ledger.json")
    with open(os.path.join(run, "architecture.md"), encoding="utf-8") as f:
        arch = f.read()
    parts = hunting_parts(skill_dir)
    live = [u for u in units if u["status"] != "out_of_scope"]
    hardening = []
    for u in live:
        for h in u.get("_hardening", []):
            if h not in hardening:
                hardening.append(h)
    fps = {}
    for u in live:
        for f in u["result_fingerprints"]:
            fps.setdefault(f, []).append(u["coverage_id"])
    c = [f"""You are the final coverage critic of a scoped, quick-profile defensive security audit of {change_line(meta)}. You read source but do not write files, run repository code, or use the network. Do not read {NEVER_READ}. Return exactly one JSON object matching the contract at the end, with no surrounding prose. Finish within about 10 minutes.

Check for: entry points the unit set misses, unchecked parallel paths to the same effect, missing lifecycle modes, selected companion classes without a unit, unjustified exclusions (including the ATTACK-CLASSES.md blocks not selected), and units closed without paths/checks. {spec.get('critic_focus', '')} Scope is this change only; report out-of-scope gaps you notice and mark them as such in `reason`. You propose coverage, not findings.""",
         "# Architecture\n\n" + arch, "# In-scope ledger units (with their evidence)\n"]
    for u in live:
        shown = {k: u[k] for k in ("coverage_id", "canonical_refs", "surface", "boundary", "attack_class",
                                   "starting_paths", "selected_companion_blocks", "excluded_blocks", "prior_status",
                                   "status", "agent_id", "reviewed_paths", "local_checks", "result_fingerprints",
                                   "unresolved")}
        c.append("```json\n" + json.dumps(shown, indent=1, ensure_ascii=False) + "\n```")
    c.append("# Current candidate fingerprints and states\n" + ("\n".join(f"- {f}: candidate, units {v}" for f, v in fps.items()) or "None."))
    c.append("# Out-of-scope carried units (canonical refs only)\n" + "\n".join(f"- {u['coverage_id']}" for u in units if u["status"] == "out_of_scope"))
    c.append("# Prior-ledger gap summary\n" + spec.get("prior_gap_summary", "Earlier runs' units are carried as out_of_scope."))
    c.append("# Hunter hardening notes (not findings)\n" + ("\n".join(f"- {h}" for h in hardening) or "None."))
    c.append("# Coverage-critic contract (verbatim)\n\n```json\n" + parts["critic_json"] + "```\n\n" + parts["critic_text"])
    agent_dirs(run, FINAL_CRITIC_ID)
    write(run, "prompt-critic-final.md", "\n\n".join(c))


def apply_critic(run, skill_dir=SKILL_DIR, check=True):
    """Quick profile: the final critic's accepted work is recorded as deferred, never hunted in this run."""
    units = load(run, "coverage-ledger.json")
    verdict = load(run, "critic-final.json")
    for i, m in enumerate(verdict.get("missing_units", []), 1):
        for field in ("surface", "boundary", "attack_class"):
            problem = ref_problem(m.get(field))
            if problem:
                raise AuditError(f"critic-final.json: missing unit {i}'s {field} is not a canonical reference "
                                 f"({problem}); fix it there and run apply-critic again (the ledger is unchanged)")
    with open(os.path.join(run, "coverage-ledger.json"), encoding="utf-8") as f:
        before = f.read()
    by_id = {u["coverage_id"]: u for u in units}
    reason = "quick_profile_final_critic"
    for cid in verdict.get("reassign_ids", []):
        u = by_id.get(cid)
        if u is None or u["status"] not in ("covered", "candidate", "blocked"):
            raise AuditError(f"critic reassigns {cid!r}, which has no terminal evidence")
        u["attempts"].append({k: u[k] for k in ("wave", "status", "agent_id", "reviewed_paths", "local_checks",
                                                "result_fingerprints", "unresolved")} | {"reassignment_reason": "final critic"})
        u.update(wave=u["wave"] + 1, status="deferred", agent_id=None, reviewed_paths=[], local_checks=[],
                 result_fingerprints=[], unresolved=[reason])
    for m in verdict.get("missing_units", []):
        refs = {"surface": m["surface"], "boundary": m["boundary"], "subsystem": QUICK, "attack_class": m["attack_class"]}
        cid = coverage_id(refs)
        if cid in by_id:
            continue
        unit = {"coverage_id": cid, "canonical_refs": refs, "surface": m["surface"], "boundary": m["boundary"],
                "subsystem": "all in-scope subsystems (quick profile)", "attack_class": m["attack_class"],
                "starting_paths": m.get("starting_paths", []), "ordinary_attack_class_block": None,
                "selected_companion_blocks": m.get("selected_companion_blocks", []),
                "excluded_blocks": m.get("excluded_blocks", []), "prior_status": "new", "attempts": [], "wave": 1,
                "status": "deferred", "agent_id": None, "reviewed_paths": [], "local_checks": [],
                "result_fingerprints": [], "unresolved": [f"{reason}: {m.get('reason', '')}"]}
        units.append(unit)
        by_id[cid] = unit
    units.sort(key=lambda u: u["coverage_id"])
    save(run, "coverage-ledger.json", units)
    if check:
        try:
            validate(run, "ledger", skill_dir)
        except AuditError:
            write(run, "coverage-ledger.json", before)
            raise AuditError("the ledger with the critic's work does not validate (see above); "
                             "coverage-ledger.json is restored as it was") from None
    print(f"critic: {len(verdict.get('missing_units', []))} missing unit(s) and "
          f"{len(verdict.get('reassign_ids', []))} reassignment(s) recorded as deferred")


def verifier(run, fingerprint, skill_dir=SKILL_DIR):
    meta = load(run, "run-metadata.json")
    spec = load(run, "units.json")
    units = load(run, "coverage-ledger.json")
    with open(os.path.join(run, "architecture.md"), encoding="utf-8") as f:
        arch = f.read()
    candidate = next((c for c in load(run, "candidates.json") if c.get("fingerprint") == fingerprint), None)
    if candidate is None:
        raise AuditError(f"no candidate {fingerprint!r} in candidates.json")
    agent = "verify-" + re.sub(r"[^a-z0-9]+", "-", fingerprint.lower()).strip("-")[:50]
    v = validation_parts(skill_dir)
    branches = schema_branches(skill_dir)
    linked = [{k: u[k] for k in ("coverage_id", "local_checks", "reviewed_paths")}
              for u in units if fingerprint in u["result_fingerprints"]]
    blocks = []
    for u in units:
        if fingerprint in u["result_fingerprints"]:
            for b in u["selected_companion_blocks"]:
                if b.endswith(("#Core discipline", "#Validation rules")) and b not in blocks:
                    blocks.append(b)
    p = [f"You are the independent verifier `{agent}` of one candidate from a scoped, quick-profile defensive security audit. In a quick run, candidate validation (Phase 3) and final record verification (Phase 5) are merged: you are the one fresh reviewer for this record. Return exactly one JSON object and no surrounding prose. Finish within about 15 minutes.",
         "```text\n" + v["verifier"] + "```",
         "## Final record checks you must also perform (Phase 5, quick profile)\n\n" + v["record_checks"],
         "```text\n" + v["promotion"] + "```",
         "## Execution boundary\n\nTarget: " + change_line(meta) + "\n\n" + boundary_text(
             run, agent, meta, spec.get("calibration", ""),
             " Without the sandbox this candidate cannot become `confirmed`; decide between `needs_validation` and `rejected`."),
         "## Architecture facts\n\n" + arch,
         "## Relevant companion validation blocks (verbatim)\n\n" + ("\n\n".join(block(skill_dir, b) for b in blocks) or "None selected."),
         "## The candidate (hunter's proposal, `proposed_verdict` instead of `verdict`)\n\n```json\n" + json.dumps(candidate, indent=1, ensure_ascii=False) + "\n```",
         "## Linked coverage-unit checks\n\n```json\n" + json.dumps(linked, indent=1, ensure_ascii=False) + "\n```\nArtifacts: none (all checks are source-only).",
         "## Prior records with the same fingerprint\n\n" + spec.get("prior_records", {}).get(fingerprint, "None known."),
         *(f"## Schema branch: {k} (verbatim)\n```json\n{branches[k]}\n```" for k in ("confirmed", "needs_validation", "rejected"))]
    agent_dirs(run, agent)
    write(run, f"prompt-{agent}.md", "\n\n".join(p))
    return agent


def close(run, skill_dir=SKILL_DIR, check=True):
    units = load(run, "coverage-ledger.json")
    findings = load(run, "findings.json")
    open_candidates = {f for u in units if u["status"] == "candidate" for f in u["result_fingerprints"]}
    decided = {f["fingerprint"] for f in findings}
    if open_candidates - decided:
        raise AuditError(f"candidates without a final record: {sorted(open_candidates - decided)}")
    for name in ("REPORT.md", "FINDINGS-DETAIL.md", "NEEDS-VALIDATION.md"):
        if not os.path.exists(os.path.join(run, name)):
            raise AuditError(f"{name} is not written yet")
    if check:
        validate(run, "findings", skill_dir)
        validate(run, "ledger", skill_dir)
    meta = load(run, "run-metadata.json")
    meta["run_status"] = "complete"
    save(run, "run-metadata.json", meta)
    print(f"{os.path.basename(run)} complete: {len(findings)} final record(s)")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="step", required=True)
    p = sub.add_parser("init")
    p.add_argument("--base", required=True)
    p.add_argument("--head", default="HEAD")
    p.add_argument("--scope", required=True)
    for step in ("prompts", "record", "critic", "apply-critic", "close"):
        sub.add_parser(step).add_argument("run")
    p = sub.add_parser("verifier")
    p.add_argument("run")
    p.add_argument("fingerprint")
    args = parser.parse_args(argv)
    try:
        if args.step == "init":
            init(args.base, args.head, args.scope)
        elif args.step == "verifier":
            verifier(args.run, args.fingerprint)
        else:
            {"prompts": prompts, "record": record, "critic": critic, "apply-critic": apply_critic,
             "close": close}[args.step](args.run)
    except AuditError as e:
        print(f"audit_run: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
