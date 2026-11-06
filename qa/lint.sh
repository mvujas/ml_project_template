#!/bin/sh
# All lint checks, in one place. .githooks/pre-commit, the lint job of .github/workflows/ci.yml
# and the Claude Code Stop hook (.claude/hooks/qa-gate.sh) all run this script, so a change here
# reaches all three.
#
#   qa/lint.sh            check the working tree: tracked files, plus new files git does not ignore
#   qa/lint.sh LIST       check the files named in LIST (NUL-separated, relative to the current
#                         directory); the pre-commit hook passes its copy of the staged files, and
#                         the Claude Code gate its copy of the working tree
#
# Run it from the root of the tree to check (the hook and the gate run it in their copies). Every
# check reads that one list: no tool looks for files itself, so no ignore file (.gitignore, .ignore)
# or exclude setting can hide one from it. Code git ignores fails the "ignored" check below. Every
# tool reads only that tree's pyproject.toml, or .importlinter, so a stray config file the tool
# would otherwise read first, such as a ruff.toml or .pylintrc.toml, cannot override it.
#
# Runs every check even after one fails, then exits non-zero if any failed. The tools are the
# project's .venv's, run by absolute path in a fixed environment, once .venv is known to match
# uv.lock (see qa/venv.sh).

. "$(dirname "$0")/venv.sh"
venv_require python ruff mypy pylint import-linter
venv_synced
bin=$venv/bin

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
trap 'exit 1' INT TERM

if [ $# -gt 0 ]; then
    cp -- "$1" "$tmp/listed" || exit 1
elif ! git ls-files -z --cached --others --exclude-standard >"$tmp/listed"; then
    echo "qa/lint.sh: git can't list the files to check. Run it in a git checkout." >&2
    exit 1
fi
xargs -0 sh -c 'for f; do [ -f "$f" ] && printf "%s\0" "$f"; done' sh <"$tmp/listed" >"$tmp/files"
# Which files each check reads, in one pass.
# - ruff: the files it would pick itself (its default include). Python files, stubs and
#   notebooks; ruff check also reads its config files, and ruff format the Python in Markdown.
# - mypy: Python files and stubs, by absolute path: mypy trusts a cached module whose path, size
#   and mtime (whole seconds) all match, which two pre-commit copies made in the same second can
#   share. A path into a fresh copy never matches, so files are compared by content. Errors still
#   print relative paths.
# - pylint: Python files, not stubs; tests apart, without its docstring-matching checks (see
#   pyproject.toml, [tool.pylint.parameter_documentation]). Tests: tests/, and the guardrail
#   tests (qa/selftest.sh). Paths start with ./, since pylint takes a file named -x for an option.
# - notebooks: ruff, with relaxed rules (pyproject.toml), and the suppression and output checks
#   below. Mypy and pylint do not read them: notebooks are for exploration, and code that matters
#   moves to src/, where every check applies.
touch "$tmp/ruff" "$tmp/format" "$tmp/mypy" "$tmp/pylint" "$tmp/pylint-tests" "$tmp/ipynb"
xargs -0 sh -c 'd=$1 here=$2
shift 2
for f; do
    case $f in
        *.py | *.pyi | *.ipynb)
            printf "%s\0" "$f" >>"$d/ruff"
            printf "%s\0" "$f" >>"$d/format" ;;
        pyproject.toml | */pyproject.toml | ruff.toml | */ruff.toml | .ruff.toml | */.ruff.toml)
            printf "%s\0" "$f" >>"$d/ruff" ;;
        *.md) printf "%s\0" "$f" >>"$d/format" ;;
    esac
    case $f in *.py | *.pyi) printf "%s/%s\0" "$here" "$f" >>"$d/mypy" ;; esac
    case $f in
        tests/*.py | qa/tests/*.py | .github/template/test_*.py)
            printf "./%s\0" "$f" >>"$d/pylint-tests" ;;
        *.py) printf "./%s\0" "$f" >>"$d/pylint" ;;
    esac
    case $f in *.ipynb) printf "%s\0" "$f" >>"$d/ipynb" ;; esac
done' sh "$tmp" "$(pwd -P)" <"$tmp/files"

# Notebooks are committed without outputs or execution counts: outputs bloat the history and can
# hold data that should not be public, and both make every diff noisy.
no_notebook_outputs() {
    xargs -0 -r "$bin/python" -I -c '
import json, sys
dirty = []
for path in sys.argv[1:]:
    try:
        with open(path, encoding="utf-8") as f:
            cells = json.load(f)["cells"]
    except (OSError, ValueError, KeyError) as e:
        sys.exit(f"{path}: not a readable notebook: {e!r}")
    if any(c.get("outputs") or c.get("execution_count") is not None for c in cells):
        dirty.append(path)
if dirty:
    print("Notebooks with outputs or execution counts:", *dirty, sep="\n  ")
    print("Clear them: uv run --locked --isolated --only-group notebooks nbstripout NOTEBOOK...")
    sys.exit(1)
' <"$tmp/ipynb"
}

# Code git ignores, in the folders that hold code: if untracked, no check sees it, yet Python
# imports it and pytest runs it (an ignored conftest.py can deselect every test); if tracked, tools
# that look for files themselves skip it. Ignored by any .gitignore, .git/info/exclude or git's
# global excludes file. Jupyter's checkpoints are left out.
no_ignored_code() {
    git ls-files -z --others --ignored --exclude-standard -- src tests scripts notebooks \
        >"$tmp/ignored" &&
        git ls-files -z --cached --ignored --exclude-standard -- src tests scripts notebooks \
            >>"$tmp/ignored" || return 1
    xargs -0 sh -c 'for f; do case $f in */.ipynb_checkpoints/*) ;;
        *.py | *.pyi | *.ipynb) printf "  %s\n" "$f" ;; esac; done' sh <"$tmp/ignored" \
        >"$tmp/hidden"
    [ -s "$tmp/hidden" ] || return 0
    echo "Code that git ignores, in folders Python imports from and pytest runs:"
    cat "$tmp/hidden"
    echo "Delete it, move it out of src/, tests/, scripts/ and notebooks/, or change the ignore"
    echo "rule (git check-ignore -v FILE names it)."
    return 1
}

failed=""
check() {
    name=$1
    shift
    echo "== $name"
    "$@" || failed="$failed $name"
}

# Explicit files, so --no-force-exclude: ruff checks each one, whatever exclude settings say (the
# defaults leave out folders named venv, dist or site-packages, at any depth). On GitHub Actions,
# its findings show as annotations on the diff.
style=full
[ "${GITHUB_ACTIONS:-}" = true ] && style=github
check "ruff" sh -c 'xargs -0 -r "$1" check --config pyproject.toml --ignore-noqa \
    --no-force-exclude --output-format "$2" -- <"$3"' sh "$bin/ruff" "$style" "$tmp/ruff"
# One layout, ruff's, so diffs show changes rather than style. The Claude Code hook
# (.claude/hooks/format.sh) and VS Code (.vscode/settings.json) format as files are saved.
check "format" sh -c 'xargs -0 -r "$1" format --check --config pyproject.toml --no-force-exclude \
    -- <"$2" || { echo "Format them with: uv run ruff format FILE..."; exit 1; }' sh "$bin/ruff" \
    "$tmp/format"
check "mypy" sh -c 'xargs -0 -r "$1" --config-file pyproject.toml -- <"$2"' sh "$bin/mypy" \
    "$tmp/mypy"
check "import-linter" env PYTHONPATH=src "$bin/import-linter" lint --no-logo --config .importlinter
check "pylint" sh -c 'xargs -0 -r "$1" --rcfile pyproject.toml --score=n <"$2"' sh "$bin/pylint" \
    "$tmp/pylint"
check "pylint-tests" sh -c 'xargs -0 -r "$1" --rcfile pyproject.toml --score=n \
    --disable=parameter_documentation <"$2"' sh "$bin/pylint" "$tmp/pylint-tests"
# Inline suppressions are not allowed: an exception to a rule belongs in the tool configuration,
# where maintainers review it, not next to the code that wants it. Nor are skipped, xfailed or
# deselected tests, but for pytest.mark.skipif and pytest.importorskip. One process reads every
# file in the list (see the script).
check "suppressions" "$bin/python" -I qa/check_suppressions.py "$tmp/files"
check "notebooks" no_notebook_outputs
# No file over 500 KB, as git stores it; uv.lock aside (see the script).
check "large-files" "$bin/python" -I qa/check_large_files.py "$tmp/files"
check "ignored" no_ignored_code

if [ -n "$failed" ]; then
    echo "qa/lint.sh: failed:$failed" >&2
    exit 1
fi
echo "qa/lint.sh: all checks passed"
