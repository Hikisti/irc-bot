"""The Claude Code hook that guards pushes, merges and commits (.claude/hooks/git_guard.py)."""

import importlib.util
import json
import pathlib
import subprocess
import sys

import pytest

HOOK = pathlib.Path(__file__).resolve().parent.parent / ".claude" / "hooks" / "git_guard.py"
_spec = importlib.util.spec_from_file_location("git_guard", HOOK)
git_guard = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(git_guard)
decide = git_guard.decide

HEAD = "a" * 40


class TestPush:
    @pytest.mark.parametrize("command", [
        "git push", "git push origin main", "cd /x && git push", "git -C . push",
        "FOO=1 git push", "git status; git push --force-with-lease", "echo $(git push)",
    ])
    def test_refused_without_a_go(self, command):
        assert decide(command, HEAD, None, None)[0] == "deny"

    def test_refused_when_the_go_was_for_another_commit(self):
        decision, reason = decide("git push", HEAD, "b" * 40 + "\n", None)
        assert decision == "deny" and "again" in reason

    def test_asks_the_owner_when_the_go_matches_head(self):
        assert decide("git push", HEAD, HEAD + "\n", None)[0] == "ask"

    @pytest.mark.parametrize("command", [
        "git log --oneline origin/main..", "gh pr list", "echo 'never git push here'", "git pushd", "ls",
    ])
    def test_other_commands_pass(self, command):
        assert decide(command, HEAD, None, None) is None

    @pytest.mark.parametrize("command", [
        "cat > notes.md <<'EOF'\n- `git push` is refused\ngit push\ngh pr merge 98\nEOF\ngh issue comment 109 --body-file notes.md",
        "gh issue comment 1 --body \"- `git push` waits for /pre-push\"",
    ])
    def test_text_about_a_push_is_not_a_push(self, command):
        """Seen while building the hook: an issue comment quoting `git push` in Markdown was refused."""
        assert decide(command, HEAD, None, None) is None

    def test_a_push_after_a_heredoc_is_still_seen(self):
        assert decide("cat > a <<EOF\ntext\nEOF\ngit push", HEAD, None, None)[0] == "deny"

    def test_a_commit_message_from_a_heredoc_still_checks_the_index(self):
        command = "git commit -q -F - <<'EOF'\nSubject\n\nBody\nEOF"
        assert decide(command, HEAD, None, ["DEPLOY.md"])[0] == "deny"


class TestMerge:
    def test_refused_without_a_go(self):
        assert decide("gh pr merge 98 --squash", HEAD, None, None)[0] == "deny"

    def test_refused_when_the_go_names_another_pr(self):
        assert decide("gh pr merge 98", HEAD, "pr 97", None)[0] == "deny"

    def test_asks_the_owner_when_the_go_names_this_pr(self):
        assert decide("gh pr merge #98 --merge", HEAD, "pr 98\n", None)[0] == "ask"

    def test_a_merge_without_a_number_is_refused(self):
        assert "number" in decide("gh pr merge --squash", HEAD, "pr 98", None)[1]

    def test_a_push_go_is_not_a_merge_go(self):
        assert decide("gh pr merge 98", HEAD, HEAD, None)[0] == "deny"


class TestNeverCommitted:
    @pytest.mark.parametrize("path", ["DEPLOY.md", "tools/logs/journal_2026-11-27.log", "tools/fetch_night.conf", ".env"])
    def test_a_commit_with_it_staged_is_refused(self, path):
        decision, reason = decide("git commit -m x", HEAD, None, ["src/stock.py", path])
        assert decision == "deny" and path in reason

    def test_a_commit_of_ordinary_files_passes(self):
        assert decide("git commit -m x", HEAD, None, ["src/stock.py", "README.md"]) is None

    @pytest.mark.parametrize("command", [
        "git add -f DEPLOY.md", "git add --force tools/logs/a.log && git commit -m x", "git add 'tools/fetch_night.conf'",
    ])
    def test_adding_it_is_refused(self, command):
        assert decide(command, HEAD, None, None)[0] == "deny"

    def test_adding_ordinary_files_passes(self):
        assert decide("git add src/stock.py tests/test_stock.py", HEAD, None, None) is None


class TestTheScript:
    """The hook as Claude Code runs it: JSON in, a decision (or nothing) out, in a real repository."""

    @pytest.fixture
    def repo(self, tmp_path):
        def git(*args):
            subprocess.run(("git", "-c", "user.name=t", "-c", "user.email=t@t", *args), cwd=tmp_path, check=True,
                           capture_output=True)
        git("init", "-q")
        (tmp_path / "a.txt").write_text("a")
        git("add", "a.txt")
        git("commit", "-qm", "a")
        head = subprocess.run(("git", "rev-parse", "HEAD"), cwd=tmp_path, capture_output=True, text=True).stdout.strip()
        return tmp_path, git, head

    def _run(self, repo_dir, command):
        out = subprocess.run((sys.executable, "-I", str(HOOK)), input=json.dumps({"tool_input": {"command": command}}),
                             capture_output=True, text=True, timeout=30,
                             env={"CLAUDE_PROJECT_DIR": str(repo_dir), "PATH": "/usr/bin:/bin"})
        assert out.returncode == 0, out.stderr
        return json.loads(out.stdout)["hookSpecificOutput"]["permissionDecision"] if out.stdout.strip() else None

    def test_push_needs_the_marker_for_head(self, repo):
        path, _, head = repo
        assert self._run(path, "git push") == "deny"
        (path / ".git" / "claude-pre-push-go").write_text(head + "\n")
        assert self._run(path, "git push") == "ask"

    def test_a_force_added_log_stops_the_commit(self, repo):
        path, git, _ = repo
        (path / "night.log").write_text("x")
        git("add", "-f", "night.log")
        assert self._run(path, "git commit -m x") == "deny"
        assert self._run(path, "git status") is None
