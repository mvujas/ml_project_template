#!/bin/sh
# Unit tests, in one place. The test job of .github/workflows/ci.yml and the Claude Code Stop hook
# (.claude/hooks/qa-gate.sh) both run this script, from the project root.
# Runs tests/unit only (testpaths in pyproject.toml); benchmarks run on demand:
#   pytest tests/benchmarks
# -c: pytest reads only pyproject.toml, so a stray pytest.toml or pytest.ini, which it would
# otherwise read first, cannot override it. pytest is the project's .venv's, run by absolute path
# in a fixed environment, once .venv is known to hold what uv.lock pins for the tests: the
# project's dependencies and the test group, as CI's test job installs them (see qa/venv.sh).

. "$(dirname "$0")/venv.sh"
venv_require python pytest
venv_synced --no-default-groups --group test --inexact
exec "$venv/bin/pytest" -c pyproject.toml "$@"
