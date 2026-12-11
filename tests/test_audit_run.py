"""The /audit-change skill's script (.claude/skills/audit-change/audit_run.py), against a small stand-in for the
generic security-audit skill: CI has none, and the script only reads a few marked sections of it. No git, no
node: validation is switched off and init's git call is replaced."""
import importlib.util
import json
import pathlib

import pytest

SCRIPT = pathlib.Path(__file__).resolve().parent.parent / ".claude" / "skills" / "audit-change" / "audit_run.py"
_spec = importlib.util.spec_from_file_location("audit_run", SCRIPT)
audit_run = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(audit_run)

HUNTING = """# Hunting
#### Core hunting method — include
```text
METHOD TEXT
```
#### Promotion procedure — copy
```text
PROMOTION TEXT
```
#### Core validation rules — include
```text
RULES TEXT
```
## Structured hunter result
```json
{"units": []}
```
RESULT RULES
## Parent consolidation
## Coverage-critic waves
```json
{"missing_units": []}
```

The critic checks for CRITIC CHECKS.

The parent rejects things.
"""
VALIDATION = """#### Candidate-verifier prompt

```text
VERIFIER TEXT
```

Copy this promotion procedure verbatim into every candidate-verifier prompt:

```text
VERIFIER PROMOTION
```

For `needs_validation`, require it to check:

1. RECORD CHECK

Each verifier returns one object.
"""
ATTACK = """# Classes
**Injection** (subagent_type: `general`)
INJECTION TEXT
**Access control** (subagent_type: `general`)
ACCESS TEXT
"""
COMPANION = """# Resource
## Core discipline (include in every agent prompt)
DISCIPLINE TEXT
## Failure classes
**Reachable fatal error or deadlock**
FATAL TEXT
## Universal moves (apply)
MOVES TEXT
## Validation rules (apply)
VALIDATION RULES TEXT
"""


def branch(verdict):
    return {"type": "object", "properties": {"verdict": {"const": verdict}}}


@pytest.fixture
def skill(tmp_path):
    d = tmp_path / "skill"
    d.mkdir()
    (d / "HUNTING.md").write_text(HUNTING)
    (d / "VALIDATION-AND-REPORTING.md").write_text(VALIDATION)
    (d / "ATTACK-CLASSES.md").write_text(ATTACK)
    (d / "RESOURCE.md").write_text(COMPANION)
    schema = {"items": {"oneOf": [branch("confirmed"), branch("needs_validation"), branch("rejected")]}}
    (d / "report-schema.json").write_text(json.dumps(schema))
    return str(d)


def unit(owner, surface, **extra):
    u = {"owner": owner, "surface_ref": surface, "boundary_ref": "src/x.py#f", "attack_class_ref": "ATTACK-CLASSES.md#Injection",
         "surface": surface, "boundary": "b", "attack_class": "whether ...", "starting_paths": ["src/x.py"],
         "ordinary": "ATTACK-CLASSES.md#Injection", "companions": []}
    u.update(extra)
    return u


def prior_unit(surface, status="covered"):
    refs = {"surface": surface, "boundary": "old", "subsystem": audit_run.QUICK, "attack_class": "ATTACK-CLASSES.md#Injection"}
    return {"coverage_id": audit_run.coverage_id(refs), "canonical_refs": refs, "surface": surface, "boundary": "old",
            "subsystem": "s", "attack_class": "a", "starting_paths": [], "ordinary_attack_class_block": None,
            "selected_companion_blocks": [], "excluded_blocks": [], "status": status}


@pytest.fixture
def run(tmp_path, skill, monkeypatch):
    root = tmp_path / "runs"
    (root / "run-3").mkdir(parents=True)
    (root / "run-3" / "coverage-ledger.json").write_text(json.dumps([prior_unit("old surface")]))
    answers = {("rev-parse", "--short", "HEAD"): "abc1234", ("status", "--porcelain"): ""}
    monkeypatch.setattr(audit_run, "git", lambda *a: answers.get(a, "abc1234 a change" if a[0] == "log" else "src/x.py"))
    path = audit_run.init("base1", "HEAD", "the change", root=str(root), skill_dir=skill)
    spec = {"exclusions": [{"block": "CLIENT-SIDE.md#Core discipline", "reason": "no browser"}],
            "units": [unit("hunt-a", "text from users"),
                      unit("hunt-a", "the reply", attack_class_ref="RESOURCE.md#Reachable fatal error or deadlock",
                           ordinary=None, companions=["RESOURCE.md#Core discipline", "RESOURCE.md#Reachable fatal error or deadlock",
                                                      "RESOURCE.md#Universal moves", "RESOURCE.md#Validation rules"]),
                      unit("hunt-b", "the file")]}
    (pathlib.Path(path) / "units.json").write_text(json.dumps(spec))
    (pathlib.Path(path) / "architecture.md").write_text("ARCHITECTURE TEXT")
    return path


def result(ids, disposition="covered", **extra):
    units = []
    for cid in ids:
        units.append({"coverage_id": cid, "disposition": disposition, "reviewed_paths": ["src/x.py", "src/y.py"],
                      "checks": [{"agent_id": "hunt-a", "reviewed_paths": ["src/x.py"], "invariant": "i",
                                  "method": "source", "result": "r", "artifact": None}],
                      "candidate_fingerprints": extra.get("fingerprints", []), "unresolved": []})
    return {"units": units, "candidates": extra.get("candidates", []), "hardening": ["a note"], "uncovered": []}


def save_results(run, results):
    for agent, data in results.items():
        (pathlib.Path(run) / "hunter-results" / f"{agent}.json").write_text(json.dumps(data))


def test_coverage_id_encodes_every_ref_without_loss():
    refs = {"surface": "!jäähyt arg", "boundary": "a/b#c", "subsystem": audit_run.QUICK, "attack_class": "X.md#Y z"}
    assert audit_run.coverage_id(refs) == (
        "%21j%C3%A4%C3%A4hyt%20arg::a%2Fb%23c::profile%2Fquick%2Fall-in-scope-subsystems::X.md%23Y%20z")


def test_init_numbers_the_run_and_records_the_prior_ledger(run):
    meta = json.loads((pathlib.Path(run) / "run-metadata.json").read_text())
    assert pathlib.Path(run).name == "run-4"
    assert meta["prior_ledger_used"].endswith("run-3/coverage-ledger.json")
    assert meta["source_ref"]["base"] == "base1" and meta["profile"] == "quick" and meta["budget"] == 15
    assert json.loads((pathlib.Path(run) / "schema-rejected.json").read_text())["properties"]["verdict"]["const"] == "rejected"


def test_prompts_assign_units_carry_the_prior_ledger_and_copy_the_blocks(run, skill):
    owners = audit_run.prompts(run, skill_dir=skill, check=False)
    assert {a: len(ids) for a, ids in owners.items()} == {"hunt-a": 2, "hunt-b": 1}
    ledger = json.loads((pathlib.Path(run) / "coverage-ledger.json").read_text())
    assert [u["status"] for u in ledger].count("in_progress") == 3
    carried = [u for u in ledger if u["status"] == "out_of_scope"]
    assert len(carried) == 1 and carried[0]["prior_status"] == "prior_covered_same_source"
    assert "only: the change" in carried[0]["unresolved"][0]
    prompt = (pathlib.Path(run) / "prompt-hunt-a.md").read_text()
    for text in ("ARCHITECTURE TEXT", "INJECTION TEXT", "DISCIPLINE TEXT", "FATAL TEXT", "MOVES TEXT", "METHOD TEXT",
                 "PROMOTION TEXT", "RULES TEXT", "RESULT RULES", "CLIENT-SIDE.md#Core discipline: no browser",
                 "Agent ID: `hunt-a`", "DEPLOY.md"):
        assert text in prompt, text
    assert "ACCESS TEXT" not in prompt
    assert owners["hunt-b"][0] in prompt  # the peer's unit, not to be duplicated
    assert (pathlib.Path(run) / "agents" / "hunt-a" / "scratch").is_dir()


def test_a_missing_block_is_named(run, skill):
    spec_path = pathlib.Path(run) / "units.json"
    spec = json.loads(spec_path.read_text())
    spec["units"][0]["companions"] = ["RESOURCE.md#No such class"]
    spec_path.write_text(json.dumps(spec))
    with pytest.raises(audit_run.AuditError, match="RESOURCE.md#No such class"):
        audit_run.prompts(run, skill_dir=skill, check=False)


def test_two_units_with_the_same_refs_are_refused(run, skill):
    spec_path = pathlib.Path(run) / "units.json"
    spec = json.loads(spec_path.read_text())
    spec["units"].append(unit("hunt-b", "text from users"))
    spec_path.write_text(json.dumps(spec))
    with pytest.raises(audit_run.AuditError, match="same canonical references"):
        audit_run.prompts(run, skill_dir=skill, check=False)


def test_record_counts_only_the_files_checks_cite(run, skill):
    owners = audit_run.prompts(run, skill_dir=skill, check=False)
    save_results(run, {"hunt-a": result(owners["hunt-a"]), "hunt-b": result(owners["hunt-b"])})
    assert audit_run.record(run, skill_dir=skill, check=False) == []
    ledger = {u["coverage_id"]: u for u in json.loads((pathlib.Path(run) / "coverage-ledger.json").read_text())}
    u = ledger[owners["hunt-b"][0]]
    assert u["status"] == "covered" and u["reviewed_paths"] == ["src/x.py"]
    assert "src/y.py" in u["_parent_note"] and u["_hardening"] == ["a note"]


def test_record_refuses_a_result_with_the_wrong_units(run, skill):
    owners = audit_run.prompts(run, skill_dir=skill, check=False)
    save_results(run, {"hunt-a": result(owners["hunt-a"][:1]), "hunt-b": result(owners["hunt-b"])})
    with pytest.raises(audit_run.AuditError, match="hunt-a returned units"):
        audit_run.record(run, skill_dir=skill, check=False)


def test_record_refuses_a_local_check(run, skill):
    owners = audit_run.prompts(run, skill_dir=skill, check=False)
    bad = result(owners["hunt-b"])
    bad["units"][0]["checks"][0]["method"] = "local"
    save_results(run, {"hunt-a": result(owners["hunt-a"]), "hunt-b": bad})
    with pytest.raises(audit_run.AuditError, match="source-only"):
        audit_run.record(run, skill_dir=skill, check=False)


def test_a_candidate_goes_to_its_own_verifier_and_blocks_closing(run, skill):
    owners = audit_run.prompts(run, skill_dir=skill, check=False)
    candidate = {"fingerprint": "x:root-cause", "proposed_verdict": "needs_validation", "title": "t"}
    covered, flagged = result(owners["hunt-a"][:1]), result(owners["hunt-a"][1:], "candidate", fingerprints=["x:root-cause"])
    hunt_a = {"units": covered["units"] + flagged["units"], "candidates": [candidate], "hardening": [], "uncovered": []}
    save_results(run, {"hunt-a": hunt_a, "hunt-b": result(owners["hunt-b"])})
    assert audit_run.record(run, skill_dir=skill, check=False) == [candidate]
    agent = audit_run.verifier(run, "x:root-cause", skill_dir=skill)
    prompt = (pathlib.Path(run) / f"prompt-{agent}.md").read_text()
    assert agent == "verify-x-root-cause"
    for text in ("VERIFIER TEXT", "VERIFIER PROMOTION", "RECORD CHECK", "DISCIPLINE TEXT", "VALIDATION RULES TEXT", '"x:root-cause"'):
        assert text in prompt, text
    (pathlib.Path(run) / "findings.json").write_text("[]")
    for name in ("REPORT.md", "FINDINGS-DETAIL.md", "NEEDS-VALIDATION.md"):
        (pathlib.Path(run) / name).write_text("x")
    with pytest.raises(audit_run.AuditError, match="x:root-cause"):
        audit_run.close(run, skill_dir=skill, check=False)


def test_the_quick_critics_work_is_deferred_and_closing_marks_the_run_complete(run, skill):
    owners = audit_run.prompts(run, skill_dir=skill, check=False)
    save_results(run, {"hunt-a": result(owners["hunt-a"]), "hunt-b": result(owners["hunt-b"])})
    audit_run.record(run, skill_dir=skill, check=False)
    audit_run.critic(run, skill_dir=skill)
    prompt = (pathlib.Path(run) / "prompt-critic-final.md").read_text()
    assert "CRITIC CHECKS" in prompt and "a note" in prompt
    critic_says = {"missing_units": [{"surface": "s2", "boundary": "b2", "attack_class": "c2", "reason": "gap"}],
                   "reassign_ids": [owners["hunt-b"][0]], "resolved_prior_leads": [], "stop": False}
    (pathlib.Path(run) / "critic-final.json").write_text(json.dumps(critic_says))
    audit_run.apply_critic(run, skill_dir=skill, check=False)
    ledger = {u["coverage_id"]: u for u in json.loads((pathlib.Path(run) / "coverage-ledger.json").read_text())}
    reassigned = ledger[owners["hunt-b"][0]]
    assert reassigned["status"] == "deferred" and reassigned["wave"] == 2 and reassigned["attempts"][0]["status"] == "covered"
    assert sum(u["status"] == "deferred" for u in ledger.values()) == 2
    (pathlib.Path(run) / "findings.json").write_text("[]")
    for name in ("REPORT.md", "FINDINGS-DETAIL.md", "NEEDS-VALIDATION.md"):
        (pathlib.Path(run) / name).write_text("x")
    audit_run.close(run, skill_dir=skill, check=False)
    assert json.loads((pathlib.Path(run) / "run-metadata.json").read_text())["run_status"] == "complete"


def test_init_on_an_uncommitted_change_takes_its_files_as_the_scope(tmp_path, skill, monkeypatch):
    answers = {("rev-parse", "--short", "HEAD"): "abc1234", ("log", "--format=%h %s", "HEAD..HEAD"): "",
               ("diff", "--name-only", "HEAD..HEAD"): "", ("status", "--porcelain"): " M src/x.py\n?? src/new.py",
               ("diff", "--name-only", "HEAD"): "src/x.py\nREADME.md", ("ls-files", "--others", "--exclude-standard"): "src/new.py"}
    monkeypatch.setattr(audit_run, "git", lambda *a: answers[a])
    path = audit_run.init("HEAD", "HEAD", "the change", root=str(tmp_path / "runs"), skill_dir=skill)
    meta = json.loads((pathlib.Path(path) / "run-metadata.json").read_text())
    assert meta["scope_paths"] == ["README.md", "src/new.py", "src/x.py"]
    assert meta["source_ref"]["uncommitted_paths"] == ["README.md", "src/new.py", "src/x.py"]
    line = audit_run.change_line(meta)
    assert "against the worktree, uncommitted" in line and "src/new.py" in line


def test_a_committed_change_is_described_by_its_commits(run):
    meta = json.loads((pathlib.Path(run) / "run-metadata.json").read_text())
    assert meta["source_ref"]["uncommitted_paths"] == []
    assert "`git diff base1 abc1234`" in audit_run.change_line(meta)


@pytest.mark.parametrize("value, problem", [
    ("ATTACK-CLASSES.md#Business logic", None),
    ("x" * 1025, "over 1024"),
    (" padded", "whitespace"),
    ("a​b", "control, format"),
    ("", "empty"),
    (None, "empty"),
    ("é", "NFC"),
])
def test_ref_problem_mirrors_the_validator(value, problem):
    found = audit_run.ref_problem(value)
    assert (found is None) if problem is None else (problem in found)


def critic_ready(run, skill):
    owners = audit_run.prompts(run, skill_dir=skill, check=False)
    save_results(run, {"hunt-a": result(owners["hunt-a"]), "hunt-b": result(owners["hunt-b"])})
    audit_run.record(run, skill_dir=skill, check=False)
    return pathlib.Path(run) / "coverage-ledger.json"


def test_a_critic_unit_with_a_bad_reference_is_named_and_leaves_the_ledger_alone(run, skill):
    ledger = critic_ready(run, skill)
    before = ledger.read_text()
    critic_says = {"missing_units": [{"surface": "s2", "boundary": "b2", "attack_class": "whether " * 200}],
                   "reassign_ids": []}
    (pathlib.Path(run) / "critic-final.json").write_text(json.dumps(critic_says))
    with pytest.raises(audit_run.AuditError, match="missing unit 1's attack_class.*over 1024"):
        audit_run.apply_critic(run, skill_dir=skill, check=False)
    assert ledger.read_text() == before


def test_a_ledger_the_validator_refuses_is_restored(run, skill, monkeypatch):
    ledger = critic_ready(run, skill)
    before = ledger.read_text()
    (pathlib.Path(run) / "critic-final.json").write_text(json.dumps(
        {"missing_units": [{"surface": "s2", "boundary": "b2", "attack_class": "c2"}], "reassign_ids": []}))

    def refuse(run_dir, what, skill_dir):
        raise audit_run.AuditError("coverage-ledger.json does not validate")
    monkeypatch.setattr(audit_run, "validate", refuse)
    with pytest.raises(audit_run.AuditError, match="restored as it was"):
        audit_run.apply_critic(run, skill_dir=skill, check=True)
    assert ledger.read_text() == before
