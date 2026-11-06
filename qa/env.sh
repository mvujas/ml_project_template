# shellcheck shell=sh
# (No #! line, since it is sourced: the directive above tells shellcheck the shell.)
# Sourced by the qa/ scripts: a fixed environment, so the checks give the same result whatever the
# caller has set.
#
# Dropped: variables that change what a tool checks, or how. pytest's (PYTEST_ADDOPTS can deselect
# tests, PYTEST_PLUGINS load one), Python's (PYTHONPATH, PYTHONOPTIMIZE, which strips asserts,
# PYTHONWARNINGS), ruff's, mypy's (MYPYPATH), pylint's (PYLINTRC), coverage's, and uv's that point
# it at another project or environment, or leave part of one out. Kept: where caches go
# (MYPY_CACHE_DIR, PYTHONPYCACHEPREFIX, UV_CACHE_DIR), and git's, which the pre-commit hook and the
# Claude Code gate use to point the checks at their copies.

for name in $(env | sed -n 's/^\([A-Za-z_][A-Za-z0-9_]*\)=.*/\1/p'); do
    case $name in
        PYTHONPYCACHEPREFIX | PYTHONDONTWRITEBYTECODE | MYPY_CACHE_DIR) ;;
        PYTHON* | PYTEST_* | PY_IGNORE_IMPORTMISMATCH | RUFF_* | MYPY* | PYLINTRC | COVERAGE_* | \
            VIRTUAL_ENV | UV_PROJECT | UV_PROJECT_ENVIRONMENT | UV_WORKING_DIR | UV_PYTHON | \
            UV_FROZEN | UV_LOCKED | UV_NO_SYNC | UV_DEV | UV_NO_DEV | UV_NO_DEFAULT_GROUPS | \
            UV_NO_EDITABLE | UV_NO_SOURCES | UV_NO_INSTALL_*) unset "$name" ;;
    esac
done

# Set: a fixed hash seed, time zone and locale, so set order, times and text handling don't vary;
# no pytest plugins but those named with -p (every installed one loads otherwise, so the dev
# environment and CI's test-only one would differ); and one thread for the numeric libraries,
# whose parallel sums can round differently from run to run.
PYTHONHASHSEED=0
PYTHONUTF8=1
TZ=UTC
LC_ALL=C.UTF-8
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1
OMP_NUM_THREADS=1
MKL_NUM_THREADS=1
OPENBLAS_NUM_THREADS=1
VECLIB_MAXIMUM_THREADS=1
export PYTHONHASHSEED PYTHONUTF8 TZ LC_ALL PYTEST_DISABLE_PLUGIN_AUTOLOAD OMP_NUM_THREADS \
    MKL_NUM_THREADS OPENBLAS_NUM_THREADS VECLIB_MAXIMUM_THREADS
unset LANGUAGE
