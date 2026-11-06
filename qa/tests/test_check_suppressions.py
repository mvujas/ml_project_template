"""qa/check_suppressions.py: every inline suppression and skipped test is flagged, nothing else."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "check_suppressions.py"

FLAGGED = {
    "noqa": "x = 1  # noqa\n",
    "noqa with codes": "x = 1  # noqa: E501, F401\n",
    "noqa without a space": "x = 1  #noqa:E501\n",
    "noqa in capitals": "x = 1  # NOQA\n",
    "noqa later in a comment": "x = 1  # long, but fine; noqa\n",
    "noqa on its own line": "# noqa\nx = 1\n",
    "type: ignore": "x: int = 'a'  # type: ignore\n",
    "type: ignore with a code": "x: int = 'a'  # type: ignore[assignment]\n",
    "type:ignore without a space": "x: int = 'a'  # type:ignore\n",
    "pylint": "x = 1  # pylint: disable=invalid-name\n",
    "pylint without a space": "x = 1  # pylint:disable=all\n",
    "ruff file-level": "# ruff: noqa\nx = 1\n",
    "ruff with codes": "# ruff: noqa: E501\nx = 1\n",
    "mypy": "# mypy: ignore-errors\nx = 1\n",
    "pyright": "x = 1  # pyright: ignore\n",
    "isort: skip": "import os  # isort: skip\n",
    "isort: skip_file": "# isort: skip_file\nimport os\n",
    "isort: off": "# isort: off\nimport os\n",
    "after a tokenize error": "x = (\n    1  # noqa\n",
    "after a syntax error": "def f(:\n    return 1  # type: ignore\n",
    "no_type_check": "from typing import no_type_check\n\n\n@no_type_check\ndef f(): ...\n",
    "typing.no_type_check": "import typing\n\n\n@typing.no_type_check\ndef f(): ...\n",
    "no_type_check renamed": (
        "from typing import no_type_check as unchecked\n\n\n@unchecked\ndef f(): ...\n"
    ),
    "no_type_check on a class": "import typing as t\n\n\n@t.no_type_check\nclass C: ...\n",
    "no_type_check on an async def": (
        "from typing import no_type_check\n\n\n@no_type_check\nasync def f(): ...\n"
    ),
    "no_type_check_decorator": (
        "from typing import no_type_check_decorator\n\n\n@no_type_check_decorator\ndef d(): ...\n"
    ),
    # Skipped and xfailed tests.
    "pytest.mark.skip": "import pytest\n\n\n@pytest.mark.skip(reason='later')\ndef test(): ...\n",
    "pytest.skip()": "import pytest\n\n\ndef test():\n    pytest.skip('later')\n",
    "pytest.mark.xfail": "import pytest\n\n\n@pytest.mark.xfail\ndef test(): ...\n",
    "pytest.xfail()": "import pytest\n\n\ndef test():\n    pytest.xfail('later')\n",
    "mark imported": "from pytest import mark\n\n\n@mark.skip\ndef test(): ...\n",
    "pytest renamed": "import pytest as pt\n\n\n@pt.mark.xfail(strict=True)\ndef test(): ...\n",
    "skipif that always skips": (
        "import pytest\n\n\n@pytest.mark.skipif(True, reason='no GPU')\ndef test(): ...\n"
    ),
    "unittest.skip": "import unittest\n\n\n@unittest.skip('later')\ndef test(): ...\n",
    "unittest.skipIf": "import unittest\n\n\n@unittest.skipIf(1, 'later')\ndef test(): ...\n",
    "expectedFailure": (
        "from unittest import expectedFailure\n\n\n@expectedFailure\ndef test(): ...\n"
    ),
    "skipTest": "def test(self):\n    self.skipTest('later')\n",
    "SkipTest raised": "import unittest\n\n\ndef test():\n    raise unittest.SkipTest('later')\n",
    "marker added by name": "def test(request):\n    request.applymarker('xfail')\n",
}
# In a conftest.py only: what leaves tests out of the run.
FLAGGED_IN_CONFTEST = {
    "collect_ignore": 'collect_ignore = ["test_slow.py"]\n',
    "collect_ignore_glob": 'collect_ignore_glob = ["*_slow.py"]\n',
    "pytest_ignore_collect": (
        "def pytest_ignore_collect(collection_path, config):\n    return True\n"
    ),
    "a hook that drops tests": (
        "def pytest_collection_modifyitems(items):\n"
        "    items[:] = [item for item in items if 'slow' not in item.name]\n"
    ),
    "a hook that deselects tests": (
        "def pytest_collection_modifyitems(config, items):\n"
        "    config.hook.pytest_deselected(items=items[:1])\n"
    ),
}

ALLOWED = {
    "docstring": '"""Never write # noqa or # type: ignore here."""\n',
    "string": 'HELP = "add # noqa to silence it"\n',
    "f-string": 'NAME = "x"\nHELP = f"{NAME}  # type: ignore"\n',
    "bytes": 'DATA = b"# pylint: disable=all"\n',
    "skipif for missing hardware": (
        "import shutil\n\nimport pytest\n\n\n"
        '@pytest.mark.skipif(shutil.which("nvidia-smi") is None, reason="needs a GPU")\n'
        "def test_gpu() -> None:\n    pass\n"
    ),
    "skipif on a string": (
        "import pytest\n\n\n"
        "@pytest.mark.skipif(\"sys.platform == 'win32'\", reason='POSIX only')\n"
        "def test_posix() -> None:\n    pass\n"
    ),
    "skipif that never skips": (
        "import pytest\n\n\n@pytest.mark.skipif(False, reason='')\ndef test(): ...\n"
    ),
    "importorskip": 'import pytest\n\ntorch = pytest.importorskip("torch")\n',
    "words without a colon": "# ruff and mypy run in CI; pylint too. Type checks ignore nothing.\n",
    "isort: on": "# isort: on\nimport os\n",
    "no_type_check called, not as a decorator": (
        "import typing\n\n\ndef f(): ...\n\n\nUNCHECKED = typing.no_type_check(f)\n"
    ),
    "no_type_check in a name": "def no_type_check_in_ci() -> bool:\n    return True\n",
    "collect_ignore outside a conftest.py": 'collect_ignore = ["test_slow.py"]\n',
}
ALLOWED_IN_CONFTEST = {
    "a hook that reorders tests": (
        "def pytest_collection_modifyitems(items):\n    items.sort(key=lambda item: item.name)\n"
    ),
    "a fixture": "import pytest\n\n\n@pytest.fixture\ndef data() -> list[int]:\n    return [1]\n",
}


def _check(paths: list[Path], tmp_path: Path) -> subprocess.CompletedProcess[str]:
    listing = tmp_path / "files"
    listing.write_bytes(b"\0".join(bytes(p) for p in paths))
    return subprocess.run(
        [sys.executable, str(SCRIPT), str(listing)],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )


def _notebook(*cells: tuple[str, str]) -> str:
    return json.dumps(
        {
            "cells": [
                {"cell_type": kind, "metadata": {}, "source": source.splitlines(keepends=True)}
                | ({"execution_count": None, "outputs": []} if kind == "code" else {})
                for kind, source in cells
            ],
            "metadata": {},
            "nbformat": 4,
            "nbformat_minor": 5,
        }
    )


@pytest.mark.parametrize("source", FLAGGED.values(), ids=FLAGGED.keys())
def test_flags(source: str, tmp_path: Path) -> None:
    path = tmp_path / "module.py"
    path.write_text(source)
    run = _check([path], tmp_path)
    assert run.returncode == 1, run.stdout
    assert f"{path}:" in run.stdout


@pytest.mark.parametrize("source", ALLOWED.values(), ids=ALLOWED.keys())
def test_allows(source: str, tmp_path: Path) -> None:
    path = tmp_path / "module.py"
    path.write_text(source)
    run = _check([path], tmp_path)
    assert run.returncode == 0, run.stdout
    assert run.stdout == ""


@pytest.mark.parametrize("source", FLAGGED_IN_CONFTEST.values(), ids=FLAGGED_IN_CONFTEST.keys())
def test_flags_in_a_conftest(source: str, tmp_path: Path) -> None:
    path = tmp_path / "tests" / "conftest.py"
    path.parent.mkdir()
    path.write_text(source)
    run = _check([path], tmp_path)
    assert run.returncode == 1, run.stdout
    assert f"{path}:" in run.stdout


@pytest.mark.parametrize("source", ALLOWED_IN_CONFTEST.values(), ids=ALLOWED_IN_CONFTEST.keys())
def test_allows_in_a_conftest(source: str, tmp_path: Path) -> None:
    path = tmp_path / "conftest.py"
    path.write_text(source)
    run = _check([path], tmp_path)
    assert run.returncode == 0, run.stdout


def test_reports_the_line(tmp_path: Path) -> None:
    path = tmp_path / "module.py"
    path.write_text('"""Module."""\n\nx = 1\ny = 2  # noqa: F841\n')
    run = _check([path], tmp_path)
    assert f"{path}:4: # noqa: F841" in run.stdout


def test_checks_stub_files(tmp_path: Path) -> None:
    path = tmp_path / "module.pyi"
    path.write_text("x: int  # type: ignore\n")
    assert _check([path], tmp_path).returncode == 1


def test_skips_other_files(tmp_path: Path) -> None:
    paths = [tmp_path / "notes.md", tmp_path / "config.toml", tmp_path / "script.sh"]
    for path in paths:
        path.write_text("# noqa  # type: ignore\n")
    assert _check(paths, tmp_path).returncode == 0


def test_flags_a_pragma_in_a_file_that_is_not_utf8(tmp_path: Path) -> None:
    path = tmp_path / "module.py"
    path.write_bytes(b"x = '\xff'  # noqa\n")
    assert _check([path], tmp_path).returncode == 1


def test_flags_a_notebook_code_cell(tmp_path: Path) -> None:
    path = tmp_path / "analysis.ipynb"
    path.write_text(_notebook(("markdown", "# Analysis"), ("code", "x = 1  # noqa\n")))
    run = _check([path], tmp_path)
    assert run.returncode == 1
    assert f"{path}:cell 2:1:" in run.stdout


def test_flags_a_decorator_in_a_notebook_with_magics(tmp_path: Path) -> None:
    source = "%matplotlib inline\n!ls\nimport typing\n\n\n@typing.no_type_check\ndef f(): ...\n"
    path = tmp_path / "analysis.ipynb"
    path.write_text(_notebook(("code", source)))
    run = _check([path], tmp_path)
    assert run.returncode == 1
    assert f"{path}:cell 1:6: @typing.no_type_check" in run.stdout


def test_flags_a_comment_on_a_magic_line(tmp_path: Path) -> None:
    path = tmp_path / "analysis.ipynb"
    path.write_text(_notebook(("code", "%timeit sum(range(9))  # noqa\n")))
    assert _check([path], tmp_path).returncode == 1


def test_allows_markdown_cells(tmp_path: Path) -> None:
    path = tmp_path / "analysis.ipynb"
    markdown = "Never use `# noqa` or `@no_type_check`."
    path.write_text(_notebook(("markdown", markdown), ("code", "")))
    assert _check([path], tmp_path).returncode == 0


def test_flags_an_unreadable_notebook(tmp_path: Path) -> None:
    path = tmp_path / "analysis.ipynb"
    path.write_text("{not json")
    assert _check([path], tmp_path).returncode == 1


def test_passes_with_no_files(tmp_path: Path) -> None:
    run = _check([], tmp_path)
    assert run.returncode == 0
    assert run.stdout == ""


def test_reads_every_file_of_more_than_5000(tmp_path: Path) -> None:
    paths = []
    for number in range(6000):
        path = tmp_path / f"module_{number}.py"
        path.write_text(f"x = {number}\n")
        paths.append(path)
    paths[-1].write_text("x = 1  # noqa\n")
    run = _check(paths, tmp_path)
    assert run.returncode == 1
    assert f"{paths[-1]}:1:" in run.stdout


def test_needs_one_argument(tmp_path: Path) -> None:
    run = subprocess.run(
        [sys.executable, str(SCRIPT)], cwd=tmp_path, capture_output=True, text=True, check=False
    )
    assert run.returncode == 2
    assert "usage" in run.stderr
