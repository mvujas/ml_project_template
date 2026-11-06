# shellcheck shell=sh
# (No #! line, since it is sourced: the directive above tells shellcheck the shell.)
# Sourced by qa/lint.sh, qa/test.sh and qa/selftest.sh: sets the fixed environment (qa/env.sh) and
# finds the project's .venv. The scripts run its tools by absolute path, never one that happens to
# be on PATH (conda's pytest, say, which ignores [tool.pytest]), after two checks this file
# defines: venv_require, that .venv has each tool, and venv_synced, that it holds what uv.lock pins.
# Either failing stops the script, saying to run `uv sync`.
#
# The .venv is the one in the current directory, the root of the tree being checked; or, in a git
# worktree without one, the main checkout's, found from git's common directory. The pre-commit
# hook checks a copy of the staged files, which has none: it finds the main checkout's the same
# way, or links its own checkout's into the copy.

. "$(dirname "$0")/env.sh"

venv=$(pwd -P)/.venv
if [ ! -d "$venv" ] && common=$(git rev-parse --git-common-dir 2>/dev/null); then
    venv=$(cd "$common/.." && pwd -P)/.venv
fi
if [ ! -x "$venv/bin/python" ]; then
    echo "$0: no .venv here or in the main checkout. Run \`uv sync\` (see README.md)." >&2
    exit 1
fi
# First on PATH too, for the commands the tools and tests run themselves.
PATH=$venv/bin:$PATH
export PATH

# venv_require TOOL...: stop unless .venv has each one, in bin/.
venv_require() {
    v_missing=""
    for v_tool; do
        [ -x "$venv/bin/$v_tool" ] || v_missing="$v_missing $v_tool"
    done
    if [ -n "$v_missing" ]; then
        echo "$0: .venv lacks$v_missing. Run \`uv sync\` (see README.md)." >&2
        exit 1
    fi
}

# venv_synced [OPTION...]: stop unless .venv holds what uv.lock pins, as `uv sync OPTION...`
# (exact, unless OPTION has --inexact) would install it, with no extras, one of them, or all. uv
# checks, offline (`uv sync --check`). Without uv on PATH it stops too: the checks never run on a
# .venv nothing has checked. CI and the hooks have uv, as README.md's Setup does.
venv_synced() {
    v_uv=$(command -v uv) || v_uv=""
    case $v_uv in
        /*) ;;
        *)
            echo "$0: uv is not on PATH, so .venv can't be checked against uv.lock. Install uv" \
                "(see README.md), or put it on PATH." >&2
            exit 1
            ;;
    esac
    # The checkout .venv belongs to, whose project it has installed: where it is, or, for a link
    # to another checkout's .venv (from a copy, say), that checkout. Failing that, the checkout its
    # project was installed from: a .venv linked from elsewhere (~/venvs/, say) has no other sign.
    v_real=$(cd "$venv" && pwd -P) || exit 1
    case $v_real in
        */.venv) v_home=${v_real%/.venv} ;;
        *) v_home=$(dirname "$venv") ;;
    esac
    if ! _venv_matches "$v_home" "$@"; then
        v_from=$(_venv_installed_from)
        if [ -z "$v_from" ] || [ "$v_from" = "$v_home" ] || ! _venv_matches "$v_from" "$@"; then
            printf '%s\n' "$v_out" >&2
            echo "$0: .venv does not match uv.lock. Run \`uv sync\` (see README.md), with the" \
                "--extra you use, if any." >&2
            exit 1
        fi
        v_home=$v_from
    fi
    # A copy, or a worktree, using another checkout's .venv: its own uv.lock must match too, but
    # for the project itself, which that .venv has from its own checkout.
    if [ "$(pwd -P)" != "$v_home" ]; then
        case " $* " in
            *" --inexact "*) ;;
            *) set -- "$@" --inexact ;;
        esac
        if ! v_out=$(_venv_check "$(pwd -P)" "$v_extra" --no-install-project "$@" 2>&1); then
            printf '%s\n' "$v_out" >&2
            echo "$0: .venv, $v_home's, does not match this tree's uv.lock. In a git" \
                "worktree, run \`uv sync\` there, to give it a .venv of its own; to commit," \
                "stage uv.lock and pyproject.toml with the changes that need them." >&2
            exit 1
        fi
    fi
}

# _venv_check DIR EXTRA [OPTION...]: whether .venv matches DIR's uv.lock, with EXTRA: none (""),
# all (:all), or one, by name.
_venv_check() {
    v_dir=$1 v_with=$2
    shift 2
    case $v_with in
        "") ;;
        :all) set -- --all-extras "$@" ;;
        *) set -- --extra "$v_with" "$@" ;;
    esac
    UV_PROJECT_ENVIRONMENT=$v_real "$v_uv" sync --project "$v_dir" --locked --check --offline "$@"
}

# _venv_matches HOME [OPTION...]: whether .venv matches HOME's uv.lock, with no extra, one of
# them, or all. Sets v_extra to the one it matched with, and v_out to uv's complaint if none did.
_venv_matches() {
    v_at=$1
    shift
    v_extra=""
    v_out=$(_venv_check "$v_at" "" "$@" 2>&1) && return 0
    for v_try in $(_venv_extras "$v_at") :all; do
        if _venv_check "$v_at" "$v_try" "$@" >/dev/null 2>&1; then
            v_extra=$v_try
            return 0
        fi
    done
    return 1
}

# The extras in DIR's pyproject.toml.
_venv_extras() {
    "$venv/bin/python" -I -c '
import sys, tomllib
with open(sys.argv[1], "rb") as f:
    print(*tomllib.load(f).get("project", {}).get("optional-dependencies", {}))
' "$1/pyproject.toml" 2>/dev/null
}

# The checkout .venv has a project installed from, editable, as `uv sync` installs it: one with a
# uv.lock. Nothing if there are none, or several.
_venv_installed_from() {
    "$venv/bin/python" -I -c '
import json, sys
from pathlib import Path
from urllib.parse import unquote, urlsplit

found = set()
for info in Path(sys.prefix).glob("lib/python*/site-packages/*.dist-info/direct_url.json"):
    try:
        url = json.loads(info.read_text())
    except (OSError, ValueError):
        continue
    if url.get("dir_info", {}).get("editable") and url.get("url", "").startswith("file://"):
        where = Path(unquote(urlsplit(url["url"]).path))
        if (where / "uv.lock").is_file():
            found.add(str(where.resolve()))
if len(found) == 1:
    print(*found)
' 2>/dev/null
}
