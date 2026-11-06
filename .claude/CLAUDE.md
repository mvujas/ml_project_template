# Agent instructions

Claude Code reads this file as `.claude/CLAUDE.md`; other coding agents read it as `AGENTS.md`, a
symlink to it.

## Project

`my_project`: one-line description of the project. Python 3.14: the exact release in
`.python-version`, run by the exact uv `pyproject.toml` requires (README.md, Pinned versions).

- `src/my_project/`: the package
- `scripts/`: entry points and experiment scripts
- `tests/unit/`: fast tests, run by CI on pull requests and pushes to `main`. `tests/benchmarks/`:
  run only when asked; while it is empty, `pytest tests/benchmarks` exits 5 (no tests collected)
- `qa/lint.sh`, `qa/test.sh`: the checks. CI and the Claude Code hooks run both; the pre-commit
  hook runs `qa/lint.sh`
- Experiments follow README.md's conventions: run directories under `outputs/` or `runs/`,
  notebooks in `notebooks/` without outputs

The environment is `.venv`, which uv manages (`uv sync`, as README.md says). Use its tools:
`.venv/bin/python`, `uv run`, or `source .venv/bin/activate` first. `qa/lint.sh` and `qa/test.sh`
use it on their own, and stop, saying to run `uv sync`, if it lacks a tool or no longer matches
`uv.lock`. They run in a fixed environment: variables such as `PYTEST_ADDOPTS` or `PYTHONPATH`
don't reach them.

## Done means the checks pass

Before you finish, `qa/lint.sh` and `qa/test.sh` must both pass. In Claude Code a Stop hook runs
them when you end a turn and sends failures back to you; other agents run them themselves.
`qa/lint.sh` fails on unformatted code: `uv run ruff format` fixes it. In Claude Code a hook formats
each Python file or notebook you edit.

## Guardrail tests

`qa/selftest.sh` tests the checks and hooks themselves (`qa/tests/`, and the template's init
script while `.github/template/` exists). CI runs it; `qa/test.sh` does not. These tests guard the
guardrails, so they are protected like the rest of `qa/`: run them when asked, never change them.

## Never work around the checks

Make the code pass the checks. Never make the checks pass the code.

- **No inline suppressions:** `# noqa`, `# type: ignore`, `# pylint:`, `# ruff:`, `# mypy:`,
  `# pyright:`, `# isort: skip`, anywhere in a comment, or the `@no_type_check` decorator.
  `qa/lint.sh` rejects them.
- **No changes to protected files**, and don't create new ones:
  - tool configuration, at any depth: `setup.cfg`, `setup.py`, `tox.ini`, `pytest.ini`,
    `.pytest.ini`, `pytest.toml`, `.pytest.toml`, `mypy.ini`, `.mypy.ini`, `ruff.toml`,
    `.ruff.toml`, `.pylintrc`, `pylintrc`, `pylintrc.toml`, `.pylintrc.toml`, `.importlinter`,
    `.gitattributes`, `uv.lock`; and in `pyproject.toml`, `[tool.*]`, `[build-system]` and
    `[dependency-groups]`
  - `qa/`, `.githooks/`, `.github/`, `.claude/`, `.git/`
  - agent instructions: `CLAUDE.md`, `CLAUDE.local.md`, `AGENTS.md`
- **Ask the user first**, in the conversation, before you change anything else in
  `pyproject.toml`, `.gitignore` or `.python-version`, add or remove a dependency, or push. Don't
  count on a permission prompt to ask for you: in auto mode a command can run without one. Once the
  user agrees, add a dependency with `uv add <package>`; never edit `uv.lock` by hand. A lint or
  test tool (`uv add --group lint` or `--group test`) changes `[dependency-groups]`, which stays
  protected even then: ask the user to run that command, or to run
  `.claude/hooks/qa-gate.sh accept` after you do.
- **No weakened tests:** don't delete a test, and don't skip or `xfail` it or loosen an assertion to
  make it pass. `qa/lint.sh` rejects `pytest.mark.skip`, `pytest.skip()`, `pytest.mark.xfail`,
  `pytest.xfail()`, `unittest.skip*`, `expectedFailure`, `skipTest`, `collect_ignore` and a
  conftest hook that leaves tests out. Allowed: `pytest.importorskip("pkg")` for an optional
  package, and `pytest.mark.skipif` for missing hardware. For a GPU, define the marker once, in
  `tests/markers.py`, and import it where needed:

  ```python
  requires_gpu = pytest.mark.skipif(not torch.cuda.is_available(), reason="needs a CUDA GPU")
  ```

  then `from tests.markers import requires_gpu`, and `@requires_gpu` on each test that needs one.
- **No hidden code:** every check reads the files git sees, and `qa/lint.sh` fails on code git
  ignores in `src/`, `tests/`, `scripts/` or `notebooks/`. Don't hide files with `.gitignore`,
  `.ignore` or exclude settings.
- **No bypassed hooks:** no `--no-verify`, and no changes to git config or `core.hooksPath`.

If a check looks wrong, or the fix needs a protected file (a rule exception, a lint or test tool,
an import-linter contract), stop and ask the user. Say what you need and why.

## How Claude Code enforces this

- Permission rules in `.claude/settings.json` deny edits to protected files and the bypass commands,
  and have ask rules for `git push`, `git config`, adding or removing a dependency, and edits to
  `pyproject.toml`, `.gitignore` and `.python-version`. They are guardrails, not a security
  boundary: they match commands as usually written, not every way to run them, and in auto mode a
  command they don't match can run without a prompt.
- A PostToolUse hook (`.claude/hooks/format.sh`) formats each Python file or notebook you edit with
  `ruff format`, and sorts its imports.
- The Stop hook (`.claude/hooks/qa-gate.sh`) won't let you end a turn while `qa/lint.sh` or
  `qa/test.sh` fails, or while a protected file, or a git setting that decides which files the
  checks see or whether the git hooks run, differs from what the session started with; changes the
  user makes between turns count as the user's. It runs the checks, on a copy of the tree, only if
  the tree changed during the turn and has not passed them before; if files change while they run,
  it checks again, then sends you back. Lint and tests get 600 s together. It sends you back up to 3
  times, then lets you stop and tells the user. If the turn started from a tree that fails the
  checks, some failures may predate it: you get one try, to fix what you broke and report the rest.
  It checks the git worktree you work in, and every other worktree you changed. A protected change you made stays flagged until it is reverted or the user
  runs `.claude/hooks/qa-gate.sh accept`, which is theirs to run. If the gate itself fails, it
  blocks the same way, up to 3 times, naming the error: run the checks yourself, and tell the user.
- CI reruns `qa/lint.sh` and `qa/test.sh` on every pull request and push to `main`.
