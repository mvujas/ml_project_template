"""The pins uv.lock cannot hold, which neither Dependabot nor ``uv lock --upgrade`` moves, agree.

uv's version is written in pyproject.toml and in every workflow's setup-uv step; the build backend's
in ``[build-system]`` and in the build constraints; Python's in .python-version and in the tool
settings. README.md (Pinned versions) says how to move each. These tests read the tree under test.
"""

import re
import tomllib
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = sorted((ROOT / ".github" / "workflows").glob("*.yml"))
EXACT = re.compile(r"==(\d+\.\d+\.\d+)")


def _pyproject() -> dict[str, Any]:
    return tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))


def _setup_uv_versions(path: Path) -> list[str | None]:
    """Return the ``version`` input of each astral-sh/setup-uv step, None where there is none."""
    lines = path.read_text(encoding="utf-8").splitlines()
    versions: list[str | None] = []
    for i, line in enumerate(lines):
        if "uses: astral-sh/setup-uv@" not in line:
            continue
        keys = len(line) - len(line.lstrip(" -"))  # how far the step's own keys are indented
        version = None
        for later in lines[i + 1 :]:
            if later.strip() and len(later) - len(later.lstrip()) < keys:
                break  # the next step, or the job's end
            found = re.match(r"\s+version:\s*\"?([^\"\s#]+)", later)
            if found:
                version = found.group(1)
        versions.append(version)
    return versions


def test_uv_is_pinned_exactly_and_every_workflow_installs_that_version() -> None:
    required = _pyproject()["tool"]["uv"]["required-version"]
    pinned = EXACT.fullmatch(required)
    assert pinned, f"[tool.uv] required-version must be ==X.Y.Z, not {required!r}"
    steps = {path.name: _setup_uv_versions(path) for path in WORKFLOWS}
    assert any(steps.values()), "no astral-sh/setup-uv step found"
    for name, versions in steps.items():
        assert versions == [pinned.group(1)] * len(versions), (name, versions)


def test_python_is_pinned_to_a_patch_release_of_the_version_the_tools_target() -> None:
    pinned = (ROOT / ".python-version").read_text(encoding="utf-8").strip()
    assert re.fullmatch(r"\d+\.\d+\.\d+", pinned), f".python-version must be X.Y.Z, not {pinned!r}"
    minor = pinned.rsplit(".", 1)[0]
    config = _pyproject()
    assert config["project"]["requires-python"] == f">={minor}"
    assert config["tool"]["mypy"]["python_version"] == minor
    assert config["tool"]["pylint"]["main"]["py-version"] == minor
    assert config["tool"]["uv"]["python-preference"] == "only-managed"


def test_the_build_backend_is_pinned_exactly_with_its_hashes() -> None:
    config = _pyproject()
    requires = config["build-system"]["requires"]
    assert len(requires) == 1
    backend = re.fullmatch(r"([A-Za-z0-9._-]+)==([^=<>!~,; ]+)", requires[0])
    assert backend, f"[build-system] requires must be one exact pin, not {requires!r}"
    constraints = config["tool"]["uv"]["build-constraint-dependencies"]
    entries = [c for c in constraints if isinstance(c, dict) and c["requirement"] == requires[0]]
    assert len(entries) == 1, f"no build constraint for {requires[0]}, with its hashes"
    assert entries[0]["hashes"]
    assert all(re.fullmatch(r"sha256:[0-9a-f]{64}", h) for h in entries[0]["hashes"])


def test_every_job_runs_on_a_named_release_of_its_runner() -> None:
    runs_on = re.compile(r"^\s*runs-on:\s*(\S+)", re.MULTILINE)
    labels = [
        (path.name, label)
        for path in WORKFLOWS
        for label in runs_on.findall(path.read_text(encoding="utf-8"))
    ]
    assert labels
    floating = [(name, label) for name, label in labels if label.endswith("-latest")]
    assert not floating, f"runner labels that move on their own: {floating}"


def test_no_workflow_or_shell_script_runs_a_tool_outside_the_lock() -> None:
    # uvx and `uv tool run` resolve the newest version at each run; `uv run --with` adds packages
    # the lock does not cover.
    scripts = [*WORKFLOWS, *(ROOT / "qa").glob("*.sh"), *(ROOT / ".githooks").iterdir()]
    scripts += [*(ROOT / ".claude" / "hooks").glob("*.sh")]
    floating = re.compile(r"\buvx\b|\buv tool\b|\buv run\b[^\n]*\s--with\b")
    found = [
        f"{path.relative_to(ROOT)}:{number}: {line.strip()}"
        for path in scripts
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if floating.search(line) and not line.lstrip().startswith("#")
    ]
    assert not found, "\n".join(found)
