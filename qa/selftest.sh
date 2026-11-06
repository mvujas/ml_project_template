#!/bin/sh
# Tests of the guardrails themselves: qa/lint.sh and the suppression check, the git pre-commit
# hook, the Claude Code hooks, and, while the template's init script is still here, that script.
# The guardrails job of .github/workflows/ci.yml runs this, from the project root. qa/test.sh does
# not: it runs the project's own tests.
#
#   qa/selftest.sh [PYTEST ARGS]
#
# The tests work in copies of the project in temporary directories, all sharing this tree's .venv
# (see qa/venv.sh), so they leave this tree as it was.
# -c: pytest reads only pyproject.toml, as for qa/test.sh; naming the folders overrides its
# testpaths.

. "$(dirname "$0")/venv.sh"
venv_require python pytest
venv_synced
set -- qa/tests "$@"
if [ -d .github/template ]; then
    set -- .github/template "$@"
fi
exec "$venv/bin/pytest" -c pyproject.toml "$@"
