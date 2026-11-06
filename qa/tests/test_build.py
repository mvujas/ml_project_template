"""qa/build.sh builds the same bytes every time, and qa/test_wheel.sh finds what a build left out.

Each test builds in its own copy of the template, with the uv on PATH and its cache, so it needs
setuptools there, as ``uv sync`` leaves it, or the network.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from qa.tests.conftest import Project


def _package(project: Project) -> str:
    return next(project.path("src").glob("*/__init__.py")).parent.name


def _build(project: Project) -> list[str]:
    run = project.run(["qa/build.sh", "dist"])
    assert run.returncode == 0, run.stdout + run.stderr
    assert "the same both times" in run.stdout
    return sorted(p.name for p in project.path("dist").iterdir())


def _test_wheel(project: Project) -> tuple[int, str]:
    wheel = next(project.path("dist").glob("*.whl"))
    run = project.run(["qa/test_wheel.sh", str(wheel)])
    return run.returncode, run.stdout + run.stderr


def test_builds_of_one_commit_in_two_checkouts_are_identical(
    make_project: Callable[..., Project],
) -> None:
    one, two = make_project("one"), make_project("two")
    names = _build(one)
    assert names == _build(two)
    assert any(n.endswith(".tar.gz") for n in names)
    assert any(n.endswith(".whl") for n in names)
    for name in names:
        assert one.path(f"dist/{name}").read_bytes() == two.path(f"dist/{name}").read_bytes()


def test_the_built_wheel_passes(project: Project) -> None:
    _build(project)
    status, output = _test_wheel(project)
    assert status == 0, output
    assert "the wheel holds all" in output


def test_a_subpackage_the_build_leaves_out_fails(project: Project) -> None:
    package = _package(project)
    project.write(f"src/{package}/important/__init__.py", '"""Left out of the build."""\n')
    config = project.path("pyproject.toml")
    find = '[tool.setuptools.packages.find]\nwhere = ["src"]\n'
    assert find in config.read_text()
    config.write_text(
        config.read_text().replace(find, f'{find}exclude = ["{package}.important"]\n')
    )
    _build(project)
    status, output = _test_wheel(project)
    assert status != 0
    assert f"src/{package}/important/__init__.py" in output


def test_a_data_file_fails_unless_shipped_or_excluded(project: Project) -> None:
    package = _package(project)
    project.write(f"src/{package}/table.json", "{}\n")
    _build(project)
    status, output = _test_wheel(project)
    assert status != 0
    assert f"src/{package}/table.json" in output
    config = project.path("pyproject.toml")
    assert "wheel-exclude = []" in config.read_text()
    config.write_text(
        config.read_text().replace("wheel-exclude = []", f'wheel-exclude = ["{package}/*.json"]')
    )
    status, output = _test_wheel(project)
    assert status == 0, output
