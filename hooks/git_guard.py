#!/usr/bin/env python3
"""Claude Code hooks that enforce the git rules in ~/.claude/CLAUDE.md.

  pre   PreToolUse: refuse `git add -A/./--all`; ask before a push to
        main/master or a force-push; refuse PR bodies with AI attribution.
  post  PostToolUse (Bash): check the commit a `git commit` just made.

Usage: git_guard.py pre|post  (hook JSON on stdin)
"""

import json
import os
import re
import shlex
import subprocess
import sys
import time

COMMIT_TYPES = ("feat", "fix", "chore", "docs", "test", "build")
SUBJECT = re.compile(
    r"^(?:" + "|".join(COMMIT_TYPES) + r")(?:\([a-z0-9._/-]+\))?!?: (?P<summary>.+)$"
)
ATTRIBUTION = re.compile(
    r"^[\s>*-]*co-authored-by:|generated with \[?claude", re.IGNORECASE | re.MULTILINE
)
DEFAULT_BRANCHES = {"main", "master"}
FORCE_FLAGS = {"-f", "--force", "--force-with-lease", "--force-if-includes"}
RECENT_COMMIT_SECONDS = 120


def main() -> None:
    mode = sys.argv[1]
    event = json.load(sys.stdin)
    if mode == "pre":
        pre_tool_use(event)
    elif mode == "post":
        post_tool_use(event)


# PreToolUse


def pre_tool_use(event: dict) -> None:
    tool = event.get("tool_name", "")
    tool_input = event.get("tool_input") or {}
    if tool == "Bash":
        check_bash(tool_input.get("command", ""), event.get("cwd"))
    elif tool.endswith("pull_request_create") or tool.endswith("pull_request_update"):
        check_pr_body(tool_input.get("body") or "")


def check_bash(command: str, cwd: str | None) -> None:
    for words in git_invocations(command):
        subcommand, args = words[0], words[1:]
        if subcommand == "add" and stages_everything(args):
            decide("deny", "Stage files by name, not with `git add -A`, `.` or `--all`.")
        if subcommand == "push":
            reason = risky_push(args, cwd)
            if reason:
                decide("ask", reason)
    if re.search(r"\bgh\s+pr\s+(create|edit)\b", command) and ATTRIBUTION.search(command):
        decide("deny", "PR bodies carry no AI attribution (Co-Authored-By, Generated with).")


def stages_everything(args: list[str]) -> bool:
    return any(arg in ("-A", "--all", ".", ":/") for arg in args)


def risky_push(args: list[str], cwd: str | None) -> str | None:
    if FORCE_FLAGS & set(args) or any(arg.startswith("+") for arg in args):
        return "Force-push rewrites pushed history. Confirm before it runs."
    targets = [arg.split(":")[-1] for arg in args if not arg.startswith("-")][1:]
    if not targets:
        targets = [current_branch(cwd)]
    branches = {current_branch(cwd) if t == "HEAD" else t.removeprefix("refs/heads/") for t in targets}
    if DEFAULT_BRANCHES & branches:
        return "This pushes to the default branch. Confirm before it runs."
    return None


def check_pr_body(body: str) -> None:
    if ATTRIBUTION.search(body):
        decide("deny", "PR bodies carry no AI attribution (Co-Authored-By, Generated with).")


def decide(decision: str, reason: str) -> None:
    output = {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": decision,
            "permissionDecisionReason": reason,
        }
    }
    print(json.dumps(output))
    sys.exit(0)


# PostToolUse


def post_tool_use(event: dict) -> None:
    if event.get("tool_name") != "Bash":
        return
    command = (event.get("tool_input") or {}).get("command", "")
    commit_dirs = [repo_dir for repo_dir, words in git_invocations_with_dir(command, event.get("cwd"))
                   if words[0] == "commit" and "--dry-run" not in words]
    for repo_dir in commit_dirs:
        problems = commit_problems(repo_dir)
        if problems:
            sys.stderr.write(
                "The commit just made breaks the commit rules:\n- "
                + "\n- ".join(problems)
                + "\nIf it is not pushed yet, reword it with `git commit --amend`.\n"
            )
            sys.exit(2)


def commit_problems(repo_dir: str | None) -> list[str]:
    log = git(repo_dir, "log", "-1", "--format=%P%x00%ct%x00%B")
    if log is None:
        return []
    parents, committed_at, message = log.split("\x00", 2)
    is_recent = time.time() - int(committed_at) < RECENT_COMMIT_SECONDS
    is_merge = len(parents.split()) > 1
    if not is_recent or is_merge:
        return []
    subject = message.strip().splitlines()[0] if message.strip() else ""
    is_root = not parents.strip()
    return subject_problems(subject, is_root) + attribution_problems(message)


def subject_problems(subject: str, is_root: bool) -> list[str]:
    if is_root and subject == "batman":
        return []
    match = SUBJECT.match(subject)
    if not match:
        types = ", ".join(COMMIT_TYPES)
        return [f"Subject `{subject}` is not `<type>: <summary>` with type one of {types}."]
    summary = match.group("summary")
    problems = []
    if summary[0].isupper():
        problems.append("Summary starts with a capital letter; use lowercase imperative.")
    if len(summary) > 72:
        problems.append(f"Summary is {len(summary)} characters; the limit is 72.")
    if summary.endswith("."):
        problems.append("Summary ends with a period.")
    return problems


def attribution_problems(message: str) -> list[str]:
    if ATTRIBUTION.search(message):
        return ["Message carries AI attribution (Co-Authored-By or Generated with)."]
    return []


# Command parsing


def git_invocations(command: str) -> list[list[str]]:
    return [words for _, words in git_invocations_with_dir(command, None)]


def git_invocations_with_dir(command: str, cwd: str | None) -> list[tuple[str | None, list[str]]]:
    """Each `git <subcommand> ...` in a shell command, with the directory it runs in."""
    found = []
    directory = cwd
    for segment in re.split(r"&&|\|\||;|\||\n", command):
        words = split_words(segment)
        if not words:
            continue
        if words[0] == "cd" and len(words) > 1:
            directory = resolve_dir(directory, words[1])
            continue
        if words[0] != "git":
            continue
        git_dir, rest = strip_git_options(words[1:], directory)
        if rest:
            found.append((git_dir, rest))
    return found


def strip_git_options(words: list[str], directory: str | None) -> tuple[str | None, list[str]]:
    index = 0
    while index < len(words) and words[index].startswith("-"):
        if words[index] in ("-C", "-c") and index + 1 < len(words):
            if words[index] == "-C":
                directory = resolve_dir(directory, words[index + 1])
            index += 2
        else:
            index += 1
    return directory, words[index:]


def resolve_dir(base: str | None, path: str) -> str:
    return os.path.join(base or os.getcwd(), os.path.expanduser(path))


def split_words(segment: str) -> list[str]:
    try:
        return shlex.split(segment, comments=True)
    except ValueError:
        return segment.split()


def current_branch(cwd: str | None) -> str:
    return git(cwd, "rev-parse", "--abbrev-ref", "HEAD") or ""


def git(cwd: str | None, *args: str) -> str | None:
    try:
        result = subprocess.run(
            ["git", *args], cwd=cwd, capture_output=True, text=True, timeout=10
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return result.stdout.strip() if result.returncode == 0 else None


if __name__ == "__main__":
    main()
