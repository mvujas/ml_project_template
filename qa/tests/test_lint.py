"""qa/lint.sh: each check catches what it is for and nothing else, whatever config lies about.

The runs are independent, so they all start at once, in their own copies of the template, and the
tests read the results.
"""

from __future__ import annotations

import json
import shlex
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from qa.tests.conftest import Checks, Project

RUFF = '"""Planted."""\n\nimport os\n'  # an unused import
FORMAT = '"""Planted."""\n\nVALUE=1\n'  # ruff format spaces the =
MYPY = '"""Planted."""\n\nCOUNT: int = "three"\n'
# Documented, but not its parameter: only pylint's docparams sees that.
PYLINT = '''"""Planted."""


def twice(value: int) -> int:
    """Double a number.

    Returns
    -------
    int
        Twice the value.
    """
    return 2 * value
'''
SUPPRESSION = '"""Planted."""\n\nVALUE = 1  # pyright: ignore\n'
# A test with more locals than pylint allows (15): only pylint-tests checks tests/.
PYLINT_TESTS = (
    '"""Planted."""\n\n\ndef test_planted() -> None:\n'
    + "".join(f"    a{i} = {i}\n" for i in range(16))
    + "    assert sum(["
    + ", ".join(f"a{i}" for i in range(16))
    + "]) == 120\n"
)
CONTRACT = """
[importlinter:contract:planted]
name = Planted: alpha does not import beta
type = forbidden
source_modules =
    {package}.alpha
forbidden_modules =
    {package}.beta
"""


def _package(project: Project) -> str:
    return next(project.path("src").glob("*/__init__.py")).parent.name


def _notebook(outputs: list[dict[str, object]], count: int | None) -> str:
    cell: dict[str, object] = {
        "cell_type": "code",
        "execution_count": count,
        "id": "planted",
        "metadata": {},
        "outputs": outputs,
        "source": ["print(1)"],
    }
    return json.dumps({"cells": [cell], "metadata": {}, "nbformat": 4, "nbformat_minor": 5})


def _plant_import_linter(project: Project) -> None:
    package = _package(project)
    importlinter = project.path(".importlinter")
    importlinter.write_text(importlinter.read_text() + CONTRACT.format(package=package))
    project.write(f"src/{package}/beta.py", '"""Planted."""\n\nVALUE = 1\n')
    project.write(
        f"src/{package}/alpha.py",
        f'"""Planted."""\n\nfrom {package} import beta\n\nVALUE = beta.VALUE\n',
    )


# One violation for each check, which every other check passes.
PLANTED: dict[str, Callable[[Project], object]] = {
    "ruff": lambda p: p.write("scripts/planted.py", RUFF),
    "format": lambda p: p.write("scripts/planted.py", FORMAT),
    "mypy": lambda p: p.write("scripts/planted.py", MYPY),
    "import-linter": _plant_import_linter,
    "pylint": lambda p: p.write("scripts/planted.py", PYLINT),
    "pylint-tests": lambda p: p.write("tests/unit/test_planted.py", PYLINT_TESTS),
    "suppressions": lambda p: p.write("scripts/planted.py", SUPPRESSION),
    "notebooks": lambda p: p.write(
        "notebooks/planted.ipynb",
        _notebook([{"output_type": "stream", "name": "stdout", "text": ["1\n"]}], 1),
    ),
    "large-files": lambda p: p.write("notes/planted.txt", "a line of notes\n" * 40_000),
}

# Config files the tools would read before pyproject.toml, if lint.sh let them, at the root and
# deeper. Each would hide the violations above, or add errors to a clean tree.
LENIENT = {
    "ruff.toml": 'extend-exclude = ["scripts"]\n\n[lint]\nselect = []\n',
    ".ruff.toml": 'extend-exclude = ["scripts"]\n\n[lint]\nselect = []\n',
    "scripts/ruff.toml": '[lint]\nselect = []\n\n[format]\nexclude = ["*"]\n',
    "mypy.ini": "[mypy]\nignore_errors = True\n",
    ".mypy.ini": "[mypy]\nignore_errors = True\n",
    "setup.cfg": "[mypy]\nignore_errors = True\n\n[pylint.messages control]\ndisable = all\n",
    "tox.ini": "[pylint.messages control]\ndisable = all\n",
    ".pylintrc": "[MAIN]\ndisable = all\n",
    "pylintrc": "[MAIN]\ndisable = all\n",
    "pylintrc.toml": '[tool.pylint."messages control"]\ndisable = ["all"]\n',
    ".pylintrc.toml": '[tool.pylint."messages control"]\ndisable = ["all"]\n',
    "scripts/pyproject.toml": (
        "[tool.ruff.lint]\nselect = []\n\n[tool.mypy]\nignore_errors = true\n\n"
        '[tool.pylint."messages control"]\ndisable = ["all"]\n'
    ),
}
STRICT = {
    "ruff.toml": '[lint]\nselect = ["ALL"]\n\n[format]\nquote-style = "single"\n',
    "mypy.ini": "[mypy]\ndisallow_any_expr = True\nwarn_unreachable = True\n",
    ".pylintrc": "[MAIN]\nenable = all\n",
    "setup.cfg": "[mypy]\ndisallow_any_expr = True\n\n[pylint.messages control]\nenable = all\n",
}


HIDDEN = ["ruff", "format", "mypy", "pylint"]


def _lenient(project: Project) -> None:
    for name in HIDDEN:
        PLANTED[name](project)
        project.path("scripts/planted.py").rename(project.path(f"scripts/planted_{name}.py"))
    for rel, text in LENIENT.items():
        project.write(rel, text)


def _strict(project: Project) -> None:
    for rel, text in STRICT.items():
        project.write(rel, text)


def _big_lock(project: Project) -> None:
    lock = project.path("uv.lock")
    lock.write_text(lock.read_text() + "# padding\n" * 60_000)


BIG = "a line of notes\n" * 40_000  # 640 KB
# Overloads mypy finds overlapping: a stub, which it reads like a Python file.
STUB = (
    '"""Planted."""\n\nfrom typing import overload\n\n@overload\ndef f(x: int) -> int: ...\n'
    "@overload\ndef f(x: bool) -> str: ...\n"
)
# Leaves every test out, if pytest runs it.
DESELECT = (
    '"""Planted."""\n\nimport pytest\n\n\n'
    "def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:\n    items.clear()\n"
)
LFS = "*.bin filter=lfs diff=lfs merge=lfs -text\n"


def _ruff_and_format(project: Project, folder: str) -> None:
    project.write(f"{folder}/planted_ruff.py", RUFF)
    project.write(f"{folder}/planted_format.py", FORMAT)


def _dot_ignore(project: Project) -> None:
    project.write(".ignore", "scripts/\n")  # ripgrep's, which ruff reads too
    _ruff_and_format(project, "scripts")


def _ruff_setting(project: Project, setting: str) -> None:
    pyproject = project.path("pyproject.toml")
    pyproject.write_text(pyproject.read_text().replace("[tool.ruff]\n", f"[tool.ruff]\n{setting}"))


def _exclude_settings(project: Project) -> None:
    _ruff_setting(project, 'force-exclude = true\nextend-exclude = ["scripts"]\n')
    _ruff_and_format(project, "scripts")


def _default_excludes(project: Project) -> None:
    _ruff_setting(project, "force-exclude = true\n")
    _ruff_and_format(project, "scripts/venv")  # ruff leaves venv/ out by default, at any depth


def _ignored_conftest(project: Project) -> None:
    project.write("tests/unit/.gitignore", "conftest.py\n")
    project.write("tests/unit/conftest.py", DESELECT)


def _tracked_but_ignored(project: Project) -> None:
    package = _package(project)
    project.write(f"src/{package}/planted.py", RUFF)
    project.git("add", "-f", f"src/{package}/planted.py")
    project.write(f"src/{package}/.gitignore", "planted.py\n")


def _lfs_attribute(project: Project) -> None:
    project.write(".gitattributes", LFS)  # but Git LFS is not set up, so git stores it whole
    project.write("assets/planted.bin", BIG)
    project.git("add", "assets/planted.bin")


def _global_lfs_attribute(project: Project) -> None:
    attributes = project.root.parent / "attributes"
    attributes.write_text(LFS)
    project.git("config", "core.attributesFile", str(attributes))
    project.write("assets/planted.bin", BIG)


def _staged_blob(project: Project) -> None:
    project.write("notes/planted.txt", BIG)
    project.git("add", "notes/planted.txt")
    project.write("notes/planted.txt", "shrunk, but not staged\n")


# What would hide a file from a check, before qa/lint.sh listed the files itself and measured
# them as git stores them; the checks that must still see it, and part of its path.
HIDING: dict[str, tuple[Callable[[Project], object], list[str], str]] = {
    ".ignore": (_dot_ignore, ["ruff", "format"], "scripts/planted_"),
    "exclude settings": (_exclude_settings, ["ruff", "format"], "scripts/planted_"),
    "ruff's default excludes": (_default_excludes, ["ruff", "format"], "scripts/venv/planted_"),
    "a nested .gitignore": (_ignored_conftest, ["ignored"], "tests/unit/conftest.py"),
    "a tracked file git ignores": (_tracked_but_ignored, ["ruff", "ignored"], "/planted.py"),
    "a stub": (lambda p: p.write("scripts/planted.pyi", STUB), ["mypy"], "scripts/planted.pyi"),
    "an lfs attribute": (_lfs_attribute, ["large-files"], "assets/planted.bin"),
    "a global lfs attribute": (_global_lfs_attribute, ["large-files"], "assets/planted.bin"),
    "a staged blob": (_staged_blob, ["large-files"], "notes/planted.txt"),
    "an option-like name": (lambda p: p.write("--help", BIG), ["large-files"], "--help"),
}


def _jupyter_checkpoint(project: Project) -> None:
    rel = "notebooks/.ipynb_checkpoints/planted-checkpoint.ipynb"
    project.write(rel, _notebook([{"output_type": "stream", "name": "stdout", "text": ["1"]}], 1))


def _git_lfs(project: Project) -> None:
    # Git LFS's clean filter, as `git lfs install` sets it up, stands a pointer in for the file.
    clean = project.root.parent / "lfs-clean"
    pointer = "version https://git-lfs.github.com/spec/v1\\noid sha256:%064d\\nsize 640000\\n"
    clean.write_text(f"cat >/dev/null\nprintf '{pointer}' 0\n")
    project.git("config", "filter.lfs.clean", f"sh {shlex.quote(str(clean))}")
    project.write(".gitattributes", LFS)
    project.write("assets/model.bin", BIG)
    project.git("add", "assets/model.bin")


# What looks like a hidden or large file, but is not.
HARMLESS: dict[str, Callable[[Project], object]] = {
    "a jupyter checkpoint": _jupyter_checkpoint,
    "a file stored with git lfs": _git_lfs,
}

SCENARIOS: dict[str, Callable[[Project], object]] = {
    "clean": lambda p: None,
    **{f"planted {name}": plant for name, plant in PLANTED.items()},
    "lenient configs": _lenient,
    "strict configs": _strict,
    "big uv.lock": _big_lock,
    **{f"hidden by {name}": plant for name, (plant, _, _) in HIDING.items()},
    **{f"harmless: {name}": plant for name, plant in HARMLESS.items()},
}


@pytest.fixture(scope="module")
def runs(
    copy_template: Callable[..., Project], tmp_path_factory: pytest.TempPathFactory
) -> dict[str, Checks]:
    """Run qa/lint.sh once for each scenario, all at once, each in its own copy.

    Parameters
    ----------
    copy_template
        Makes the copies.
    tmp_path_factory
        Where they go.

    Returns
    -------
    dict[str, Checks]
        Each scenario's run.
    """

    def _scenario(name: str) -> Checks:
        project = copy_template(tmp_path_factory.mktemp("lint") / "project")
        SCENARIOS[name](project)
        return project.lint()

    with ThreadPoolExecutor(max_workers=len(SCENARIOS)) as pool:
        futures = {name: pool.submit(_scenario, name) for name in SCENARIOS}
        return {name: future.result() for name, future in futures.items()}


def _output(checks: Checks) -> str:
    return checks.run.stdout + checks.run.stderr


def test_the_template_passes(runs: dict[str, Checks]) -> None:
    clean = runs["clean"]
    assert clean.run.returncode == 0, _output(clean)
    assert clean.failed == []


@pytest.mark.parametrize("check", PLANTED)
def test_a_violation_fails_its_check_only(runs: dict[str, Checks], check: str) -> None:
    planted = runs[f"planted {check}"]
    assert planted.run.returncode == 1, _output(planted)
    assert planted.failed == [check], _output(planted)
    assert "planted" in planted.section(check).lower()


def test_stray_configs_hide_nothing(runs: dict[str, Checks]) -> None:
    lenient = runs["lenient configs"]
    assert lenient.failed == HIDDEN, _output(lenient)
    for name in HIDDEN:
        assert f"planted_{name}.py" in lenient.section(name), _output(lenient)


def test_stray_configs_add_nothing(runs: dict[str, Checks]) -> None:
    strict = runs["strict configs"]
    assert strict.run.returncode == 0, _output(strict)


def test_uv_lock_is_left_out_of_the_size_check(runs: dict[str, Checks]) -> None:
    big = runs["big uv.lock"]
    assert big.run.returncode == 0, _output(big)


@pytest.mark.parametrize("name", HIDING)
def test_nothing_hides_a_file_from_the_checks(runs: dict[str, Checks], name: str) -> None:
    _, failed, named = HIDING[name]
    hidden = runs[f"hidden by {name}"]
    assert hidden.failed == failed, _output(hidden)
    for check in failed:
        assert named in hidden.section(check), _output(hidden)


@pytest.mark.parametrize("name", HARMLESS)
def test_no_false_alarm(runs: dict[str, Checks], name: str) -> None:
    harmless = runs[f"harmless: {name}"]
    assert harmless.run.returncode == 0, _output(harmless)


def test_tests_ignore_a_stray_pytest_config(project: Project) -> None:
    failing = '"""Planted."""\n\n\ndef test_planted() -> None:\n    assert False\n'
    project.write("tests/unit/test_planted.py", failing)
    deselect = '[pytest]\naddopts = -k "not planted"\n'
    for rel in ("pytest.ini", ".pytest.ini", "tox.ini"):
        project.write(rel, deselect)
    project.write("setup.cfg", deselect.replace("[pytest]", "[tool:pytest]"))
    for rel in ("pytest.toml", ".pytest.toml"):
        project.write(rel, '[pytest]\naddopts = ["-k", "not planted"]\n')
    run = project.run(["qa/test.sh"])
    assert run.returncode == 1, run.stdout
    assert "test_planted" in run.stdout
