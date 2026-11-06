# my_project

One-line description of the project. Requires Python 3.14+.

<!-- template:start -->
## Using this template

This section is about the template. Initializing a project deletes it.

1. Once, in this repository's settings (Settings > General), tick **Template repository**.
2. For each project, click **Use this template** > **Create a new repository**, and fill in its description. On the new repository's first push, [template-init.yml](.github/workflows/template-init.yml) runs [init_project.py](.github/template/init_project.py), which replaces the placeholders below; the workflow then checks the result with `qa/lint.sh` and `qa/test.sh` and commits it as "Template init". Wait for that commit (the Actions tab shows the run, and the run's summary lists what is left to do by hand), then clone.
3. Without Actions, run the script yourself, then commit. In a clone of the new repository, start at the second line. In a copy of the files, start with `git init -b main`: CI runs on pushes to `main`, and a plain `git init` may name the branch `master`.

   ```sh
   git init -b main
   uv run --no-project .github/template/init_project.py --repo alice/graph-diff --description "Diffs of graphs."
   git add -A && git commit -m "Template init"
   ```

| Placeholder | Template value | Replaced with |
|---|---|---|
| Package name | `my_project`, and `my-project` in `uv.lock` | the repository name in lowercase, with runs of other characters turned into `_` (`graph-diff` gives `graph_diff`), or `--name`. `src/my_project/` is renamed to match, and `uv.lock` gets the name's `-` form (`graph-diff`). |
| Description | `One-line description of the project.` | the repository's description, or `--description`. In `src/<package>/__init__.py` it becomes the docstring: on one line if it fits, otherwise below the summary line "The `<package>` package.". Without one it stays, and the script lists where. |
| Repository | `<user>/<repo>` | the repository, or `--repo` |

The script also deletes this section and `.github/template/`, and stops without changing anything if the placeholders are already gone. Last, it runs `uv lock` to check `uv.lock` against the new name; if that fails, it puts every file back, itself included, so a run either finishes or leaves the checkout as it was. Afterwards `git grep --untracked -nE 'my_project|my-project'` should find nothing.

- If the repository name does not make a valid package name, which must be both a Python identifier and a distribution name (ASCII, starting and ending with a letter or digit: `2048-solver`, `.research` and `éclair` do not make one), the workflow fails and changes nothing. Run the script yourself with `--name`.
- If the initialized project fails `qa/lint.sh` or `qa/test.sh` (a description with characters ruff flags in a docstring, say), the workflow fails and commits nothing. Run the script yourself, fix what the checks report, and commit.
- A push with the workflow's own token does not start other workflows, so CI does not run on the "Template init" commit. It runs on your next push to `main` or pull request, or from the Actions tab (CI > Run workflow).

What stays manual. This section goes at init, so the script ends by printing this list, with the values it finds, and the workflow puts it in the run's summary:

| What | Template value | Where |
|---|---|---|
| Author and license | Milos Vujasinovic, MIT | `pyproject.toml` (`authors`, `license`), `LICENSE` (the copyright line, year included), `CITATION.cff` (`authors`, `license`) |
| Version | `0.1.0` | `pyproject.toml` (`version`), `CITATION.cff` (`version`) |
| Python version | 3.14 (3.14.10 exactly) | `.python-version` (an exact release: uv and the workflows read it), `pyproject.toml` (`requires-python`, `[tool.mypy] python_version`, `[tool.pylint.main] py-version`), then `uv lock`; this README and `.claude/CLAUDE.md`. Pinned versions (below) says how to move to a newer release |
| Git hooks | off in every clone | `git config core.hooksPath .githooks` in each clone, as Setup says |
| Template init | `.github/workflows/template-init.yml` | delete it once it has run, if you like: it does nothing afterwards |
<!-- template:end -->

## Install

```sh
pip install git+https://github.com/<user>/<repo>
```

## Setup

The development environment is a `.venv` with the dev tools, plus the hooks that run the checks for you. [uv](https://docs.astral.sh/uv/getting-started/installation/) manages it: uv 0.13.6 exactly, the version `pyproject.toml` requires (any other stops at once; Pinned versions says how to install it):

```sh
git clone git@github.com:<user>/<repo>.git && cd <repo>
uv sync                                     # .venv: the package (editable), linters and pytest
git config core.hooksPath .githooks         # turn on the git hooks
source .venv/bin/activate                   # or put `uv run` before each command
qa/lint.sh && qa/test.sh                    # check the setup: both should pass
```

`uv sync` installs the versions pinned in `uv.lock`, with the exact Python release in `.python-version`: uv's own build of it, never Homebrew's, conda's or the system's, downloaded the first time (about 30 MB). `qa/lint.sh` and `qa/test.sh` run the tools in `.venv` by path, even when it isn't activated, never one found elsewhere on `PATH` (conda's pytest, say); in a git worktree without its own `.venv`, the main checkout's. They stop and say to run `uv sync` if there is no `.venv`, if it lacks a tool, or if it no longer matches `uv.lock` (with no extra, one, or all: `uv sync --locked --check`). That check needs uv on `PATH`, the version `pyproject.toml` requires, as CI and the hooks have it; without uv, or with another version, they stop too. They run in a fixed environment, so your shell can't change their result: variables such as `PYTEST_ADDOPTS`, `PYTHONPATH` or `RUFF_*` are dropped, and the time zone (UTC), locale, hash seed and the numeric libraries' thread counts (1) are set.

Lint: `qa/lint.sh`. Unit tests: `qa/test.sh`. Benchmarks run only on demand: `pytest tests/benchmarks`, which exits 5 (no tests collected) while the folder is empty.

### Hooks

All hooks run the tools in `.venv`, so set it up first.

- **Git hooks** (`.githooks/`): `pre-commit` runs `qa/lint.sh` on a copy of the whole index: every file the commit will hold, changed or not, without your unstaged edits and untracked files. There is no push hook: CI runs the unit tests on every pull request and push to `main`. A clone does not turn the hooks on, so run `git config core.hooksPath .githooks` once in every clone (and again after `git init`). `git config core.hooksPath` should then print `.githooks`.
- **Claude Code hooks** (`.claude/settings.json`, which runs the scripts in `.claude/hooks/`): Claude Code loads them from the project, so there is nothing to set up. After Claude edits a Python file or notebook, `format.sh` sorts its imports and formats it. When Claude ends a turn, `qa-gate.sh` runs both checks if files changed during the turn, and checks the protected files (see Code quality). When you send a prompt, it copies the tree, unless it is known whether the tree passes the checks, and finds out in the background, on the copy, so the prompt doesn't wait. If Claude enters a git worktree of the project, the hooks work on that worktree. In a git worktree without its own `.venv` they use the main checkout's, and if only the worktree has one, that; with no `.venv` at all they switch themselves off, and the gate says so.
- **VS Code** (`.vscode/`): formats Python files and notebooks with ruff on save, sorts their imports, and takes `.venv` as the interpreter. When you open the folder, it offers to install the extensions this needs.
- **CI** (`.github/workflows/ci.yml`): runs on GitHub on every pull request and push to `main`, with nothing to set up. Besides both checks, it builds the sdist and the wheel twice and fails unless both builds are the same, byte for byte (`qa/build.sh`); then checks the wheel holds every file under `src/` and runs the unit tests against it, installed in a fresh environment (`qa/test_wheel.sh`), so a build that leaves code out fails there. It also audits the workflows and shell scripts (`qa/audit.sh`: zizmor, actionlint, shellcheck, and check-jsonschema on `dependabot.yml` and `CITATION.cff`), which you can run yourself. Everything it runs is pinned (Pinned versions, below).

## Dependencies

Add a dependency with `uv add <package>` (a tool for the checks: `uv add --group lint <package>`, or `--group test`; run those in your own terminal, since the Claude Code gate protects the groups, as Code quality says). It updates `pyproject.toml` and `uv.lock` and installs the package in `.venv`; commit both files. CI installs exactly what `uv.lock` pins, and fails if the lock is out of date: after editing `pyproject.toml` by hand, run `uv lock`. `uv lock --upgrade` moves every package to the newest version the bounds allow. Dependabot proposes lock updates once a month, but not quite the same ones: only releases at least 7 days old, and never the pins `uv.lock` cannot hold (Pinned versions, below).

- **torch:** PyPI's Linux torch pulls in several GB of CUDA libraries, which CI has no GPU for, so the torch example in `pyproject.toml` gives CI PyTorch's CPU-only build. Claude can't set this up for you: the workflows, `uv.lock` and the `[tool.uv]` tables are protected, and the change needs your approval. In your own terminal:
  1. In `pyproject.toml`, add `"torch>=2.15"` to `dependencies`, uncomment the example and the `conflicts` line in `[tool.uv]`. The example's comment says what torchvision and torchaudio need.
  2. `uv lock`, then `uv sync`.
  3. In `.github/workflows/ci.yml` and `publish.yml`, add `--extra cpu` to every `uv sync` (`uv sync --locked --extra cpu`, `uv sync --locked --extra cpu --no-default-groups --group test`) and after the wheel in each `qa/test_wheel.sh` line (`qa/test_wheel.sh dist/*.whl --extra cpu`).
  4. Commit `pyproject.toml`, `uv.lock` and both workflows together, so CI never runs one without the others.
- **Untyped libraries:** if you subclass an untyped library's classes, uncomment the `[[tool.mypy.overrides]]` example in `pyproject.toml`, so mypy checks your subclasses against its method signatures.

### Pinned versions

Everything the checks and builds run is pinned to one version, so a commit gives the same results on your machine and in CI, today and later:

| What | Pinned in | Moved by |
|---|---|---|
| Packages: the project's dependencies, each group's tools (`lint`, `test`, `release`, `tools`, `notebooks`) and all they need | `uv.lock`, with their hashes | Dependabot, monthly, or `uv lock --upgrade` |
| GitHub Actions | each `uses:`, by commit SHA | Dependabot, monthly |
| uv | `pyproject.toml` (`[tool.uv] required-version`), and the `version` of each `astral-sh/setup-uv` step in `.github/workflows` | you |
| Python | `.python-version`: an exact release, and uv's own build of it (`python-preference = "only-managed"`) | you |
| setuptools, the build backend | `pyproject.toml`: `[build-system] requires`, and `[tool.uv] build-constraint-dependencies` with its hashes | you |
| The CI runner | each job's `runs-on` (`ubuntu-24.04`, never `ubuntu-latest`) | you |

The tools outside the dev group run from `uv.lock` too, each in an environment of its own: twine in `publish.yml`, the audit's tools in `qa/audit.sh`, nbstripout (Experiments). The guardrail tests (`qa/tests/test_pins.py`) fail if two copies of a pin disagree, or if a workflow or script runs a tool with `uvx`, outside the lock.

Move a pin by hand, in your terminal (Claude Code may not edit these files), then run the checks and commit the files together:

- **uv:** pick a release at least a week old ([releases](https://github.com/astral-sh/uv/releases)), say 0.14.2. Set `required-version = "==0.14.2"`, and `version: "0.14.2"` in every setup-uv step (`grep -rn 'version: "' .github/workflows` lists them). Install it: `uv self update 0.14.2` if uv's installer put it there, or `pixi global install uv==0.14.2`, `pipx install uv==0.14.2` and so on. Then `uv lock` and `uv sync`.
- **Python:** `uv python list --only-downloads 3.14` shows the newest 3.14 release the pinned uv can install (a newer one may need a newer uv). Put it in `.python-version`, then `uv sync`.
- **setuptools:** `echo 'setuptools==84.3.0' | uv pip compile --generate-hashes --no-header --quiet -` prints the release's hashes. Put the version in `[build-system] requires` and in `build-constraint-dependencies`, with those hashes; then `uv lock`, and `qa/build.sh dist` to build with it.
- **Runner:** change every `runs-on: ubuntu-24.04` to the next release (`ubuntu-26.04`), and watch CI. actionlint (`qa/audit.sh`) rejects a label it does not know yet: actionlint 1.7.12 does not know `ubuntu-26.04`, so that move waits for a newer actionlint-py in `uv.lock`.

## Experiments

- **Outputs:** run directories go under `outputs/` or `runs/` at the repository root. Both are gitignored, like `data/`, `checkpoints/` and model weights (`*.pt`, `*.ckpt`, `*.safetensors`).
- **Notebooks:** in `notebooks/`, committed without outputs (`qa/lint.sh` fails otherwise). Clear them with `uv run --locked --isolated --only-group notebooks nbstripout notebooks/*.ipynb`: the nbstripout `uv.lock` pins, in an environment of its own, so `.venv` stays as it is. Ruff lints and formats them, without its docstring and global-naming rules; mypy and pylint do not. Code that matters moves to `src/`, where all the checks apply.
  - **JupyterLab:** `uv run --with jupyter jupyter lab`. Its kernel imports the package and everything in `.venv`, and Jupyter stays out of the project, and so out of `uv.lock`: it is the newest release each time, which no check depends on.
  - **VS Code:** run `uv add --dev ipykernel` once, in your terminal, and commit `pyproject.toml` and `uv.lock`; then pick `.venv` as the notebook's kernel. Claude can't add it for you: it changes `[dependency-groups]`, which is protected.

### GPU

With the torch example in `pyproject.toml`, `uv sync` installs PyPI's torch: with CUDA on Linux, the usual build (CPU and Apple's MPS) on macOS. CI gets the CPU-only build from `--extra cpu`, once you add it (Dependencies, step 3). On Windows, or for a specific CUDA version, use `uv sync --extra cu132`; for a CUDA version other than 13.2, change `cu132` in `pyproject.toml` to one that [pytorch.org/get-started](https://pytorch.org/get-started/locally/) lists, then `uv lock`.

## Publishing to PyPI

Off by default. [.github/workflows/publish.yml](.github/workflows/publish.yml) can build the package and upload it to PyPI on every published GitHub release, but it skips itself until you set the repository variable `PYPI_PUBLISH` to `true`. Its header lists the one-time setup. The release tag must match `version` in `pyproject.toml` (`v1.2.3` or `1.2.3`), or the upload stops. So must the checks: before anything is uploaded, the release commit must pass every check CI runs (`qa/lint.sh`, `qa/test.sh`, the guardrail tests and `qa/audit.sh`), build the same twice (`qa/build.sh`), and its wheel must hold every file under `src/` and, installed in a fresh environment, import and pass the unit tests (`qa/test_wheel.sh`). The build is dated by the release commit (`SOURCE_DATE_EPOCH`), so `qa/build.sh` rebuilds the uploaded files from it, byte for byte, on the same operating system (another may compress differently).

## Code quality

Every change passes the same checks, whether a person or a coding agent wrote it. They live in `qa/lint.sh` and `qa/test.sh`, and everything below runs those two scripts:

| When | Runs |
|---|---|
| `git commit` | `qa/lint.sh`: ruff, formatting (`ruff format`), mypy (strict), import-linter, complexity and size limits, NumPy-style docstrings that match their signatures, no inline suppressions or skipped tests, notebooks without outputs, no file over 500 KB as git stores it (`uv.lock` aside; a Git LFS file counts as its pointer), no code git ignores |
| Claude Code ends a turn | both, on the working tree, if it changed during the turn and has not passed them already |
| CI, on every pull request and push to `main` | both; a reproducible build (`qa/build.sh`) and its wheel tested (`qa/test_wheel.sh`); the guardrail tests (below); and the audit of the workflows and shell scripts (`qa/audit.sh`) |
| A release, with publishing on | the same, before anything is uploaded |

Every check reads the same files: those git tracks, and new ones it doesn't ignore. No tool looks for files itself, so neither an ignore file (`.ignore`, a nested `.gitignore`) nor a ruff exclude setting can hide one from a check. Code git ignores in `src/`, `tests/`, `scripts/` or `notebooks/` fails the lint instead: Python still imports it and pytest still runs it. A `.pyi` stub is type-checked like a module, and one next to its own `.py` fails mypy (keep the types in the `.py`).

Formatting is ruff's: `uv run ruff format` formats the tree, and `qa/lint.sh` fails on any file it would change. Claude Code formats each Python file or notebook it edits, and VS Code each one you save.

Architecture rules (which parts of the package may import which) go in `.importlinter`, as contracts, once the package grows layers.

Coding agents are held to the same checks without being able to weaken them ([.claude/CLAUDE.md](.claude/CLAUDE.md); `AGENTS.md`, for other agents, is a symlink to it, which a Windows checkout without symlink support gets as a text file holding the path):

- **No shortcuts:** inline suppressions such as `# noqa`, anywhere in a comment, fail the lint. Rule exceptions belong in the config, which only people change. So do skipped, xfailed and deselected tests (`pytest.mark.skip`, `pytest.skip()`, `xfail`, `unittest.skip*`, `collect_ignore`, a deselecting conftest hook); `pytest.mark.skipif`, for missing hardware such as a GPU, and `pytest.importorskip` are allowed, and pytest's summary lists every skip (`-ra`).
- **Permissions** (`.claude/settings.json`): Claude Code may not edit the QA and tool configuration, `uv.lock`, hooks, CI or its own instructions, or run `--no-verify`, `git commit -n`, `git -c` or `git update-index`. Ask rules cover `git push`, `git config`, adding or removing a dependency (`uv add`, `uv remove`, `pip install`), and edits to `pyproject.toml`, `.gitignore` or `.python-version`. Claude Code's docs say a matching ask rule prompts you in every permission mode, auto mode included. But rules match commands as Claude usually writes them, not every way to run a program: `git -C . config` matches no rule, and in auto mode a classifier then decides whether it runs, without asking you. The classifier also decides commands no rule names, and may refuse one, such as `uv lock`; run it yourself then. So these rules are guardrails, not a security boundary, and not a promise that you will be asked: the instructions also tell Claude to ask you first, and the gate below catches protected changes either way.
- **Turn-end gate** (`.claude/hooks/qa-gate.sh`): Claude can't end a turn while lint or tests fail, or while a protected file differs from what the session started with. The checks run on a copy of the tree (so edits made meanwhile, or stale caches, can't change what they check), only if it changed during the turn and has not passed them before with the same `.venv` (its Python and packages) and `qa/`, so a turn that changes nothing ends even if the tree fails them. If files change while the checks run, they run again; if files change again, Claude is sent back. Lint and tests get 600 s together: past that, the gate stops them and sends Claude back. Protected here, by content and executable bit, with names matched in any case (on macOS `claude.md` is `CLAUDE.md`): the files above that Claude may not edit, and what a protected symlink points to, unless that is protected itself; `[tool.*]`, `[build-system]` and `[dependency-groups]` in `pyproject.toml`, and in `uv.lock` only those groups' pins, so a dependency you approved (`uv add <package>`) passes; and the git settings that decide which files the checks see and whether the git hooks run: `.git/info/exclude` and `.git/info/attributes`, `core.hooksPath`, `core.excludesFile` and `core.attributesFile`, and the excludes and attributes files, global or configured; and in `.claude/settings.local.json`, the settings that switch guardrails off (`disableAllHooks`, `hooks`, `env`, the permission mode, deny rules taken away), not the allow rules Claude Code adds when you choose "don't ask again". A mid-turn change to those settings, or to `.claude/settings.json`, doesn't take effect (a ConfigChange hook). Changes you make between turns are yours, not Claude's, and so is nothing Claude's background work (a background shell, a subagent) changes while it runs. A lint or test tool is the exception to approvals: `uv add --group test pytest-cov` changes `[dependency-groups]`, so the gate flags it even when you approved the command. Keep it by running `.claude/hooks/qa-gate.sh accept` in your terminal, or run such an `uv add` there yourself, between turns. After 3 failed attempts it lets Claude stop and tells you why; after one, if the turn started from a tree that fails the checks, since the failures may predate it. Trees are compared by content, so touching a file or a fresh clone doesn't count as a change, and when you have changed files since the checks last ran, they run on a copy of the tree in the background as you send the prompt. It checks the git worktree Claude works in, and every other worktree of the project that changed during the turn, unless another session is working there. A worktree Claude makes is held to the protected files of the newest commit the session trusts (one there when it started, or when you last ran accept), so a protected change Claude committed is flagged there too. A protected change Claude made stays flagged on later turns until you revert it, or keep it by running `.claude/hooks/qa-gate.sh accept` in a terminal. A new session warns you about protected files that differ from the last commit. If the gate itself fails, it blocks Claude the same way, up to 3 times, naming the error, and tells you. If its background check fails, the next Stop tells you and Claude.

### Guardrail tests

`qa/selftest.sh` tests the guardrails themselves: each lint check and the suppression ban, the pre-commit hook, the Claude Code hooks (fed the input Claude Code sends them), the reproducible build and the wheel check, that the pins agree (Pinned versions), and the template's init script until it has run. It works in temporary copies of the project, sharing your `.venv`, and takes a minute or two. CI runs it in its guardrails job; `qa/test.sh` does not. The tests guard the guardrails, so they are protected like the rest of `qa/`.
