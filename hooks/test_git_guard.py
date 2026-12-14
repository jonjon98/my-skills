"""Tests for git_guard.py. Run: python3 -m unittest discover hooks"""

import json
import pathlib
import subprocess
import sys
import tempfile
import unittest

SCRIPT = pathlib.Path(__file__).with_name("git_guard.py")


def run_hook(mode, payload):
    result = subprocess.run(
        [sys.executable, str(SCRIPT), mode],
        input=json.dumps(payload), capture_output=True, text=True,
    )
    return result


def decision(result):
    if not result.stdout.strip():
        return "allow"
    return json.loads(result.stdout)["hookSpecificOutput"]["permissionDecision"]


class RepoTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = self.tmp.name
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.email", "test@example.invalid")
        self.git("config", "user.name", "test")

    def tearDown(self):
        self.tmp.cleanup()

    def git(self, *args):
        subprocess.run(["git", *args], cwd=self.repo, check=True, capture_output=True)

    def commit(self, message):
        path = pathlib.Path(self.repo, f"file{len(list(pathlib.Path(self.repo).iterdir()))}")
        path.write_text("x")
        self.git("add", path.name)
        self.git("commit", "-q", "-m", message)

    def bash(self, mode, command):
        payload = {"tool_name": "Bash", "cwd": self.repo, "tool_input": {"command": command}}
        return run_hook(mode, payload)


class PreToolUseTest(RepoTestCase):
    def test_staging_everything_is_denied(self):
        for command in ("git add -A", "git add .", "git add --all", "cd sub && git add ."):
            with self.subTest(command=command):
                self.assertEqual(decision(self.bash("pre", command)), "deny")

    def test_staging_by_name_is_allowed(self):
        self.assertEqual(decision(self.bash("pre", "git add src/a.ts README.md")), "allow")

    def test_push_to_default_branch_asks(self):
        self.commit("batman")
        for command in ("git push", "git push origin HEAD", "git push -u origin main",
                        "git push origin feat/x:main"):
            with self.subTest(command=command):
                self.assertEqual(decision(self.bash("pre", command)), "ask")

    def test_force_push_asks(self):
        self.assertEqual(decision(self.bash("pre", "git push --force-with-lease origin feat/x")), "ask")

    def test_push_to_feature_branch_is_allowed(self):
        self.commit("batman")
        self.assertEqual(decision(self.bash("pre", "git push -u origin feat/x")), "allow")

    def test_pr_body_with_attribution_is_denied(self):
        command = 'gh pr create --title t --body "Body\n\nGenerated with Claude Code"'
        self.assertEqual(decision(self.bash("pre", command)), "deny")
        payload = {"tool_name": "mcp__t3-code__pull_request_create",
                   "tool_input": {"body": "Body\n\nCo-Authored-By: Bot <b@x>"}}
        self.assertEqual(decision(run_hook("pre", payload)), "deny")

    def test_pr_body_that_mentions_the_rule_is_allowed(self):
        payload = {"tool_name": "mcp__t3-code__pull_request_create",
                   "tool_input": {"body": 'No Co-Authored-By trailers, no "Generated with" lines.'}}
        self.assertEqual(decision(run_hook("pre", payload)), "allow")


class PostToolUseTest(RepoTestCase):
    def check_commit(self, message):
        self.commit(message)
        return self.bash("post", "git commit -q -m x")

    def test_root_batman_commit_passes(self):
        self.assertEqual(self.check_commit("batman").returncode, 0)

    def test_conventional_commit_passes(self):
        self.commit("batman")
        self.assertEqual(self.check_commit("fix(ui): add b").returncode, 0)

    def test_bad_commits_are_flagged(self):
        self.commit("batman")
        cases = {
            "Added C.": "is not `<type>: <summary>`",
            "feat: Add d": "capital letter",
            "fix: add e.": "ends with a period",
            "fix: " + "a" * 73: "the limit is 72",
            "chore: add f\n\nCo-Authored-By: Bot <b@x>": "AI attribution",
        }
        for message, problem in cases.items():
            with self.subTest(message=message):
                result = self.check_commit(message)
                self.assertEqual(result.returncode, 2)
                self.assertIn(problem, result.stderr)

    def test_commit_in_another_directory_is_checked(self):
        self.commit("batman")
        self.commit("Bad subject")
        payload = {"tool_name": "Bash", "cwd": "/",
                   "tool_input": {"command": f"cd {self.repo} && git commit -m x"}}
        self.assertEqual(run_hook("post", payload).returncode, 2)

    def test_other_commands_are_ignored(self):
        self.commit("Bad subject")
        self.assertEqual(self.bash("post", "git status").returncode, 0)


if __name__ == "__main__":
    unittest.main()
