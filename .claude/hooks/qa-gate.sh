#!/bin/sh
# Claude Code hooks (registered in .claude/settings.json) that hold the agent to the project's QA.
#
#   qa-gate.sh start    SessionStart: record the protected files as the session finds them, and
#                       warn the user about any that differ from the last commit.
#   qa-gate.sh prompt   UserPromptSubmit: whatever changed in them since Claude's last turn ended is
#                       the user's doing, so it joins the record. If the tree is not known to pass or
#                       fail the checks, copy it, before Claude can change it, for check.
#   qa-gate.sh check    SessionStart and UserPromptSubmit, in the background ("async"), so nothing
#                       waits for it: run the checks on that copy and record the result. Stop reads
#                       it to tell whether the turn started from a passing tree, waiting for it if
#                       it must.
#   qa-gate.sh stop     Stop: Claude may end its turn only if the working tree passes qa/lint.sh and
#                       qa/test.sh and the protected files match the record. If not, it is sent
#                       back to work, up to 3 times; then it may stop, and the user is told why.
#                       If the turn started from a tree that fails them (or was not seen to pass),
#                       the failures may not be Claude's, so it is sent back once, to fix its own
#                       and report the rest. A protected change Claude made stays flagged on later
#                       turns until it is reverted or accepted.
#   qa-gate.sh config   ConfigChange: keep a mid-turn change to protected settings from taking
#                       effect.
#   qa-gate.sh accept   For the user, in a terminal: accept the protected files as they are now.
#
# Protected: QA and tool configuration, hooks, CI, agent instructions, the guardrail settings in
# .claude/settings.local.json, and the git settings that decide which files the checks see.
# pyproject.toml counts only for [tool.*], [build-system] and [dependency-groups], and uv.lock only
# for the pins of those groups, so a dependency the user approved (`uv add`) passes. The checks run
# on a copy of the tree, only if it changed this turn and has not been seen to pass in this
# environment; trees are compared by content, so touching a file changes nothing. The hooks look at
# the tree Claude works in: the project's checkout, or a git worktree of it that Claude entered; Stop
# also checks every other worktree that changed during the turn. qa_gate.py and qa_tree.py, next to
# this script, do the work.

here=$(cd "$(dirname "$0")" && pwd) || exit 1
root=$(git -C "${CLAUDE_PROJECT_DIR:-.}" rev-parse --show-toplevel) || exit 1
cd "$root" || exit 1
[ "$1" = accept ] || input=$(cat)

# The .venv with the dev tools: this checkout's; in a git worktree without one, the main
# checkout's; failing both, that of the worktree of this repository Claude works in (the input's
# cwd, read without Python, which may be the only one there is).
has_tools() { [ -x "$1/bin/python" ] && [ -x "$1/bin/ruff" ] && [ -x "$1/bin/pytest" ]; }
venv=$root/.venv
[ -d "$venv" ] || venv=$(cd "$(git rev-parse --git-common-dir)/.." && pwd)/.venv
if ! has_tools "$venv"; then
    cwd=$(printf '%s\n' "$input" | sed -n 's/.*"cwd" *: *"\([^"\\]*\)".*/\1/p' | head -n 1)
    ours=$(git rev-parse --path-format=absolute --git-common-dir)
    if [ -n "$cwd" ] && top=$(git -C "$cwd" rev-parse --show-toplevel 2>/dev/null) &&
        [ "$(git -C "$cwd" rev-parse --path-format=absolute --git-common-dir)" = "$ours" ] &&
        has_tools "$top/.venv"; then
        venv=$top/.venv
    fi
fi
if ! has_tools "$venv"; then
    off="QA gate off: no .venv with the dev tools. Set it up as README.md says."
    case $1 in
        start | stop) echo "{\"systemMessage\": \"$off\"}" ;;
        accept) echo "$off" >&2 ;;
    esac
    exit 0
fi

# qa/lint.sh and qa/test.sh find the .venv of the tree they check themselves (qa/venv.sh).
# qa_gate.py accept refuses to run inside Claude Code: accepting is the user's call.
if [ "$1" = accept ]; then
    exec "$venv/bin/python" "$here/qa_gate.py" "$@"
fi
printf '%s\n' "$input" | "$venv/bin/python" "$here/qa_gate.py" "$@"
