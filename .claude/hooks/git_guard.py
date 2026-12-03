"""PreToolUse hook for Claude Code's Bash tool: the git rules CLAUDE.md states, enforced.

- A push, or merging a pull request, deploys to production and can restart the live bot. It is refused
  unless /pre-push has given a go for exactly what goes out (the marker file below), and then still
  asks Heikki in Claude Code's own permission dialog, so his confirmation never rests on Claude alone.
- DEPLOY.md, logs, the fetch config and .env must never be committed. They are gitignored, so they can
  only get in with `git add -f` or a changed .gitignore; a commit is refused while one of them is staged,
  however it got there.

Runs on the system python3 (3.9 on macOS), so it works without the project's venv: standard library
and 3.9 syntax only. Reads the hook's JSON on stdin; prints a decision as JSON, or nothing to let the
command through.
"""

import fnmatch
import json
import os
import re
import subprocess
import sys

# Written by /pre-push after Heikki confirms its verdict: the commit about to be pushed (`git rev-parse
# HEAD`), or `pr N` for a pull request about to be merged. Inside .git, so it can never be committed.
MARKER = os.path.join(".git", "claude-pre-push-go")

NEVER_COMMIT = ("DEPLOY.md", "*.log", "tools/fetch_night.conf", ".env")

# A command word starts the string or follows a separator; git may carry options before its subcommand.
# Not a backtick: issue and commit text quotes `git push` in Markdown far more often than a command
# substitution would use the old backtick form.
_START = r"(?:^|[;&|(]|\$\(|\n)\s*(?:\S+=\S*\s+)*"
# A heredoc's body is text handed to a command (an issue comment, a commit message), never run itself.
_HEREDOC_BODY = re.compile(r"(<<-?\s*(['\"]?)(\w+)\2[^\n]*\n).*?^\s*\3\s*$", re.S | re.M)
_GIT_OPTS = r"(?:\s+(?:-C|-c)\s+\S+|\s+--?[\w-]+(?:=\S+)?)*"
PUSH = re.compile(_START + r"git" + _GIT_OPTS + r"\s+push\b")
COMMIT = re.compile(_START + r"git" + _GIT_OPTS + r"\s+commit\b")
ADD = re.compile(_START + r"git" + _GIT_OPTS + r"\s+add\b(?P<rest>[^;&|\n]*)")
MERGE = re.compile(_START + r"gh\s+pr\s+merge\b(?P<rest>[^;&|\n]*)")


def forbidden(paths):
    """The paths, of those given, that must never be committed."""
    return [p for p in paths
            if any(fnmatch.fnmatch(p, pat) or fnmatch.fnmatch(os.path.basename(p), pat) for pat in NEVER_COMMIT)]


def merged_pr(rest):
    """The pull request number a `gh pr merge` names, or None (gh then takes the current branch's)."""
    m = re.search(r"(?:^|\s)#?(\d+)\b", rest)
    return m.group(1) if m else None


def decide(command, head, marker, staged):
    """(decision, reason) for a Bash command, or None to let it through. Pure, for the tests.

    head: the current commit; marker: the marker file's text or None; staged: the staged paths, or None
    when the command does not commit (then the index was not read)."""
    go = (marker or "").strip()
    command = _HEREDOC_BODY.sub(r"\1", command)
    if PUSH.search(command):
        if not go:
            return "deny", ("A push to main deploys and can restart the bot: run /pre-push first. Its go "
                            "writes " + MARKER + ".")
        if go != head:
            return "deny", ("/pre-push gave its go for " + go[:12] + ", but HEAD is now " + head[:12] + ": "
                            "run /pre-push again for what goes out now.")
        return "ask", "/pre-push gave its go for " + head[:12] + ". Push it (a production deploy)?"
    m = MERGE.search(command)
    if m:
        pr = merged_pr(m.group("rest"))
        if pr is None:
            return "deny", "Name the pull request's number in `gh pr merge`, so the /pre-push go can be matched."
        if go != "pr " + pr:
            return "deny", ("Merging #" + pr + " is a push to main: run /pre-push for it first. Its go "
                            "writes `pr " + pr + "` to " + MARKER + ".")
        return "ask", "/pre-push gave its go for #" + pr + ". Merge it (a production deploy)?"
    for m in ADD.finditer(command):
        bad = forbidden([a.strip("'\"") for a in m.group("rest").split() if not a.startswith("-")])
        if bad:
            return "deny", "Never committed, so never added: " + ", ".join(bad) + "."
    if staged is not None:
        bad = forbidden(staged)
        if bad:
            return "deny", ("Staged files that must never be committed: " + ", ".join(bad) + ". Unstage them "
                            "with `git restore --staged <path>`.")
    return None


def _git(*args):
    out = subprocess.run(("git",) + args, capture_output=True, text=True, timeout=10)
    return out.stdout if out.returncode == 0 else ""


def main():
    try:
        payload = json.load(sys.stdin)
    except ValueError:
        return 0
    command = (payload.get("tool_input") or {}).get("command") or ""
    if "git" not in command and "gh" not in command:
        return 0
    os.chdir(os.environ.get("CLAUDE_PROJECT_DIR") or ".")
    head = _git("rev-parse", "HEAD").strip()
    try:
        with open(MARKER) as f:
            marker = f.read()
    except OSError:
        marker = None
    staged = _git("diff", "--cached", "--name-only", "-z").split("\0") if COMMIT.search(command) else None
    if staged is not None:
        staged = [p for p in staged if p]
    result = decide(command, head, marker, staged)
    if result:
        decision, reason = result
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": decision,
                                                 "permissionDecisionReason": reason}}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
