"""Register the git hooks in ~/.claude/settings.json. Safe to re-run.

Replaces any earlier git_guard entries and keeps every other setting.
The command skips itself when the script is missing, so a broken link
never blocks every Bash call.
"""

import json
import pathlib

SETTINGS = pathlib.Path.home() / ".claude" / "settings.json"
SCRIPT = "$HOME/.claude/hooks/git_guard.py"
PR_TOOLS = "mcp__t3-code__pull_request_create|mcp__t3-code__pull_request_update"
ENTRIES = {
    "PreToolUse": ("Bash|" + PR_TOOLS, "pre"),
    "PostToolUse": ("Bash", "post"),
}


def command(mode):
    return f'f="{SCRIPT}"; [ -f "$f" ] || exit 0; python3 "$f" {mode}'


def is_git_guard(entry):
    return any("git_guard.py" in hook.get("command", "") for hook in entry.get("hooks", []))


def main():
    settings = json.loads(SETTINGS.read_text()) if SETTINGS.exists() else {}
    hooks = settings.setdefault("hooks", {})
    for event, (matcher, mode) in ENTRIES.items():
        kept = [entry for entry in hooks.get(event, []) if not is_git_guard(entry)]
        hook = {"type": "command", "command": command(mode), "timeout": 15}
        hooks[event] = kept + [{"matcher": matcher, "hooks": [hook]}]
    SETTINGS.parent.mkdir(parents=True, exist_ok=True)
    SETTINGS.write_text(json.dumps(settings, indent=2) + "\n")
    print(f"hooks {SETTINGS}")


if __name__ == "__main__":
    main()
