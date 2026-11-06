#!/bin/sh
# Lints what qa/lint.sh does not: the GitHub workflows, the shell scripts, and the YAML files GitHub
# reads. The audit job of .github/workflows/ci.yml runs this, and so does publish.yml before a
# release.
#
#   qa/audit.sh
#
# - zizmor: the workflows and dependabot.yml, for security problems; offline, and with every
#   ignore comment and configuration file disregarded
# - actionlint: the workflows' syntax and expressions, and shellcheck on each `run:` script
# - shellcheck: every shell script git tracks or would add: *.sh, and files whose first line runs
#   a shell
# - check-jsonschema: .github/dependabot.yml and CITATION.cff, against the schemas it ships with
#
# The tools are the versions uv.lock pins (the tools group in pyproject.toml), installed in a
# temporary environment, so .venv stays as it is and no other copy on PATH is used. Their
# settings come from here, not from the environment or a config file: an exception to a rule is
# made below, where it is reviewed, never in a comment next to the code. The first run builds
# actionlint-py, which downloads actionlint from its GitHub release (checked against the sha256
# the package holds); later runs take it from uv's cache.
#
# Runs every check even after one fails, then exits non-zero if any failed. Run it from the root of
# the checkout, with uv and git on PATH. It runs in the same fixed environment as the other checks
# (qa/env.sh).

. "$(dirname "$0")/env.sh"
set -eu
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
trap 'exit 1' INT TERM
UV_PROJECT_ENVIRONMENT=$tmp/venv uv sync --locked --only-group tools --quiet
bin=$tmp/venv/bin
# Variables the tools would otherwise read: shellcheck's options, zizmor's config file, and a
# GitHub token, which would turn on zizmor's online audits.
unset SHELLCHECK_OPTS ZIZMOR_CONFIG GH_TOKEN GITHUB_TOKEN ZIZMOR_GITHUB_TOKEN

# The shell scripts: *.sh (qa/env.sh and qa/venv.sh, sourced, declare their shell in a directive), and
# files whose first line runs sh, bash, dash, ksh or ash (.githooks/pre-commit).
git ls-files -z --cached --others --exclude-standard >"$tmp/files"
"$bin/python" -I - "$tmp/files" >"$tmp/scripts" <<'EOF'
import os
import re
import sys
from pathlib import Path

SHEBANG = re.compile(rb"#!\s*(?:\S*/)?(?:env\s+)?(?:sh|bash|dash|ksh|ash)\b")
for name in sorted(set(Path(sys.argv[1]).read_bytes().split(b"\0")) - {b""}):
    path = Path(os.fsdecode(name))
    if path.is_symlink() or not path.is_file():
        continue
    with path.open("rb") as f:
        first = f.readline()
    if path.suffix == ".sh" or SHEBANG.match(first):
        sys.stdout.buffer.write(name + b"\0")
EOF

failed=""
check() {
    name=$1
    shift
    echo "== $name"
    "$@" || failed="$failed $name"
}

# --offline: no GitHub API, so the result depends only on the files. --no-ignores: an
# `# zizmor: ignore[...]` comment does not hide a finding. --strict-collection: a file it cannot
# parse fails, rather than being skipped with a warning. Default persona: no findings expected to
# be false.
check "zizmor" "$bin/zizmor" --offline --no-config --no-ignores --strict-collection --no-progress .
# The shellcheck it runs on each `run:` script is the pinned one; pyflakes (for `shell: python`
# steps) is off, since nothing pins it. -config-file=/dev/null: no .github/actionlint.yaml (which
# could, say, declare self-hosted runner labels) changes the rules. It finds the workflows through
# git.
check "actionlint" "$bin/actionlint" -config-file=/dev/null -shellcheck="$bin/shellcheck" -pyflakes=
# --norc: no .shellcheckrc, here or in a parent folder or the home directory, changes the rules.
# -x, with SCRIPTDIR: follow `. "$(dirname "$0")/venv.sh"` to the file it sources.
# Excluded, everywhere:
#   SC2016 (info) "Expressions don't expand in single quotes": `sh -c '... "$1" ...' sh ARG`
#          hands the child shell its script in single quotes on purpose, so the child expands
#          $1, not this shell; qa/lint.sh does this throughout.
check "shellcheck" sh -c 'xargs -0 "$1" --norc --external-sources --source-path=SCRIPTDIR \
    --exclude=SC2016 <"$2"' sh "$bin/shellcheck" "$tmp/scripts"
check "check-jsonschema" sh -c '
    "$1" --builtin-schema vendor.dependabot .github/dependabot.yml &&
    "$1" --builtin-schema vendor.citation-file-format CITATION.cff' sh "$bin/check-jsonschema"

if [ -n "$failed" ]; then
    echo "qa/audit.sh: failed:$failed" >&2
    exit 1
fi
echo "qa/audit.sh: all checks passed"
