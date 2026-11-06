#!/bin/sh
# Tests a built wheel as its users get it: first, that it holds every file under src/; then
# installed in a fresh environment outside the checkout, and imported from there, never from src/.
# A build that leaves the package out, or part of it, passes qa/lint.sh, qa/test.sh and
# `twine check`, but fails here. The test job of .github/workflows/ci.yml and the build job of
# publish.yml run this on the wheel they build.
#
#   qa/test_wheel.sh WHEEL [OPTION...]    e.g. qa/build.sh dist && qa/test_wheel.sh dist/*.whl
#
# Run it from the root of the checkout the wheel was built from, with uv and git on PATH. The
# environment gets the versions uv.lock pins, for the project's dependencies and the test group;
# OPTIONs go to that `uv sync`, so give the same extras CI's does (--extra cpu with the torch
# example, say). The package names come from the wheel itself. It runs in the same fixed
# environment as the other checks (qa/env.sh).

. "$(dirname "$0")/env.sh"
set -eu
if [ $# -lt 1 ] || [ ! -f "$1" ]; then
    echo "usage: qa/test_wheel.sh WHEEL [OPTION...]" >&2
    exit 2
fi
wheel=$(cd "$(dirname "$1")" && pwd -P)/$(basename "$1")
shift
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
trap 'exit 1' INT TERM
env=$tmp/venv

# Every file under src/ that git tracks or would add must be in the wheel, as it is there: each
# module, subpackage and data file. A build leaves out a folder without __init__.py, or a data file
# nothing names, without a word, and the unit tests may never import it. A file that should not
# ship is listed, with why, in pyproject.toml's [tool.qa] wheel-exclude. The Python is the one in
# .python-version; -I: nothing imported from the checkout.
git ls-files -z --cached --others --exclude-standard -- src >"$tmp/src"
uv run --no-project python -I - "$wheel" "$tmp/src" <<'EOF'
import os
import sys
import tomllib
import zipfile
from pathlib import Path, PurePosixPath

wheel, listing = sys.argv[1], Path(sys.argv[2])
with open("pyproject.toml", "rb") as f:
    excluded = tomllib.load(f).get("tool", {}).get("qa", {}).get("wheel-exclude", [])
checked, missing, differ = 0, [], []
with zipfile.ZipFile(wheel) as z:
    held = set(z.namelist())
    for name in sorted(set(listing.read_bytes().split(b"\0")) - {b""}):
        rel = PurePosixPath(os.fsdecode(name))
        inside = rel.relative_to("src")  # its path in the wheel
        if not Path(rel).is_file() or any(inside.full_match(p) for p in excluded):
            continue  # deleted but not yet staged, or not to ship
        checked += 1
        if str(inside) not in held:
            missing.append(str(rel))
        elif z.read(str(inside)) != Path(rel).read_bytes():
            differ.append(str(rel))
if missing:
    print(f"{wheel} leaves out these files under src/:", *missing, sep="\n  ")
    print(
        "A folder is a package only with an __init__.py, and a file other than a module ships only"
        " if [tool.setuptools.package-data] in pyproject.toml names it. Fix the build"
        " configuration; a file that should not ship goes in [tool.qa] wheel-exclude, with why."
    )
if differ:
    print(f"{wheel} holds these files under src/, but not as they are now:", *differ, sep="\n  ")
    print("Test a wheel built from this tree: qa/build.sh DIR, then qa/test_wheel.sh DIR/*.whl")
if missing or differ:
    sys.exit(1)
print(f"src/: the wheel holds all {checked} files, as they are")
EOF

# Everything but the project, which the wheel stands in for; then check the wheel's own
# requirements are met.
UV_PROJECT_ENVIRONMENT=$env uv sync --locked --no-install-project --no-default-groups \
    --group test "$@"
uv pip install --python "$env/bin/python" --no-deps "$wheel"
uv pip check --python "$env/bin/python"

# Each package or module the wheel installs must import, from the environment. -I: not from the
# current directory, nor PYTHONPATH.
"$env/bin/python" -I - "$wheel" "$env" <<'EOF'
import importlib
import sys
import zipfile
from pathlib import Path

wheel, env = sys.argv[1], Path(sys.argv[2]).resolve()
names = set()
for entry in zipfile.ZipFile(wheel).namelist():
    top, _, rest = entry.partition("/")
    if top.endswith((".dist-info", ".data")):
        continue
    if rest == "__init__.py":
        names.add(top)
    elif not rest and top.endswith(".py"):
        names.add(top.removesuffix(".py"))
if not names:
    sys.exit(f"{wheel}: the wheel holds no package or module. Check the build configuration.")
for name in sorted(names):
    where = Path(importlib.import_module(name).__file__).resolve()
    if not where.is_relative_to(env):
        sys.exit(f"{name} was imported from {where}, not from the installed wheel")
    print(f"{name}: imported from the installed wheel")
EOF

# The unit tests, against the installed wheel: -I keeps the checkout off sys.path, and
# `-o pythonpath=` drops [tool.pytest]'s src/. -p no:cacheprovider: nothing written to the checkout.
"$env/bin/python" -I -m pytest -c pyproject.toml -o pythonpath= -p no:cacheprovider
