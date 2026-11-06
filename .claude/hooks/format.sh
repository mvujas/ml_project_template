#!/bin/sh
# Claude Code PostToolUse hook (registered in .claude/settings.json for Edit, Write and
# NotebookEdit): after Claude writes a Python file or notebook, sort its imports and format it, as
# `uv run ruff format` and VS Code on save would. Layout then never sends Claude back at the
# turn-end gate, which still runs the full checks.
#
# It only tidies, so it never blocks: it prints nothing and exits 0 whatever happens. It skips
# files outside this repository (its git worktrees count as inside), files other than .py, .pyi
# and .ipynb, and checkouts without the .venv tools.

# The session's checkout and its .venv; a git worktree without one uses the main checkout's, as in
# qa-gate.sh, and failing both, the .venv of the worktree of this repository Claude works in (the
# input's cwd).
input=$(cat)
start=$(git -C "${CLAUDE_PROJECT_DIR:-.}" rev-parse --path-format=absolute --show-toplevel \
    --git-common-dir 2>/dev/null) || exit 0
repo=$(printf '%s\n' "$start" | sed -n 2p)
venv=$(printf '%s\n' "$start" | sed -n 1p)/.venv
[ -d "$venv" ] || venv=$(dirname "$repo")/.venv
if [ ! -x "$venv/bin/python" ]; then
    cwd=$(printf '%s\n' "$input" | sed -n 's/.*"cwd" *: *"\([^"\\]*\)".*/\1/p' | head -n 1)
    out=$(git -C "${cwd:-.}" rev-parse --path-format=absolute --show-toplevel --git-common-dir \
        2>/dev/null) || exit 0
    [ "$(printf '%s\n' "$out" | sed -n 2p)" = "$repo" ] || exit 0
    venv=$(printf '%s\n' "$out" | sed -n 1p)/.venv
fi
[ -x "$venv/bin/python" ] || exit 0

# The file, from the hook's JSON input on stdin: tool_input.file_path, or notebook_path for
# NotebookEdit. Resolved, so its path inside the checkout can be worked out below.
file=$(printf '%s\n' "$input" | "$venv/bin/python" -c '
import json, os, sys
tool = json.load(sys.stdin).get("tool_input") or {}
path = tool.get("file_path") or tool.get("notebook_path") or ""
if path and "\n" not in path:
    print(os.path.realpath(path))
' 2>/dev/null) || exit 0
case $file in
    *.py | *.pyi | *.ipynb) ;;
    *) exit 0 ;;
esac

# The checkout that holds the file must be this repository's: the main one or a worktree, which
# uses its own .venv if it has one.
out=$(git -C "$(dirname "$file")" rev-parse --path-format=absolute --show-toplevel \
    --git-common-dir 2>/dev/null) || exit 0
[ "$(printf '%s\n' "$out" | sed -n 2p)" = "$repo" ] || exit 0
top=$(printf '%s\n' "$out" | sed -n 1p)
[ -x "$top/.venv/bin/ruff" ] && venv=$top/.venv
[ -x "$venv/bin/ruff" ] || exit 0
cd "$top" || exit 0
rel=${file#"$top"/}

# Imports first, then layout, in the order ruff's docs give. --no-force-exclude: whatever exclude
# settings say, as qa/lint.sh checks every file.
"$venv/bin/ruff" check --config pyproject.toml --select I --fix --no-force-exclude --exit-zero \
    --quiet -- "$rel" >/dev/null 2>&1
"$venv/bin/ruff" format --config pyproject.toml --no-force-exclude --quiet -- "$rel" \
    >/dev/null 2>&1
exit 0
