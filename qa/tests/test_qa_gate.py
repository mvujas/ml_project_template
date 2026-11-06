"""The Claude Code QA gate (.claude/hooks/qa-gate.sh, qa_gate.py), driven as Claude Code drives it.

Each play below is a session: the hooks .claude/settings.json registers get the JSON Claude Code
sends, with ``CLAUDE_PROJECT_DIR`` set, and Claude's edits go through the Write tool's hooks. The
user's edits are plain writes, between turns. Every play has its own copy of the template, and
each stop can run both checks, so the plays all start at once; ``test_gate`` reports each one's
outcome, under its name. Plays that need the gate caught at a given moment plant a test that waits
at a barrier: a directory the hooks' environment names as ``QA_BARRIER``.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from qa.tests.conftest import Claude, Project

ROOT = Path(__file__).resolve().parents[2]
ATTEMPTS = 3
CLEAN = '"""Clean."""\n\nVALUE = 1\n'
BAD = '"""Planted."""\n\nCOUNT: int = "three"\n'  # mypy fails it
# Waits at the barrier until let go, unless the file named exists in the tree being checked.
WAITER = """\"\"\"Holds the checks until the guardrail test lets them go.\"\"\"

import os
import time
from pathlib import Path


def test_wait() -> None:
    \"\"\"Say the checks are here, then wait to be let go.\"\"\"
    barrier = Path(os.environ["QA_BARRIER"])
    if Path("{unless}").exists():
        (barrier / "passed").touch()
        return
    (barrier / "ready").touch()
    deadline = time.monotonic() + 120
    while not (barrier / "release").exists():
        assert time.monotonic() < deadline, "never let go"
        time.sleep(0.02)
"""
# Leaves every test out, if pytest runs it.
DESELECT = (
    '"""Planted."""\n\nimport pytest\n\n\n'
    "def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:\n    items.clear()\n"
)
VALUE_TEST = (
    '"""Planted."""\n\nfrom {package}.value import VALUE\n\n\n'
    "def test_value() -> None:\n    assert VALUE == 1\n"
)
SLEEPER = '"""Never ends."""\n\nimport time\n\n\ndef test_sleep() -> None:\n    time.sleep(600)\n'
COUNTER = """\"\"\"Counts the runs of the tests.\"\"\"

import os
from pathlib import Path


def test_count() -> None:
    with Path(os.environ["QA_BARRIER"], "runs").open("a") as runs:
        runs.write("run\\n")
"""
# Makes the check hook's os.nice raise this, as a sandbox can.
SITE = """import os
import sys

if sys.argv[0].endswith("qa_gate.py") and sys.argv[1:] == ["check"]:
    def _nice(increment):
        raise {error}

    os.nice = _nice
"""
SHELL = {
    "id": "task-001",
    "type": "shell",
    "status": "running",
    "description": "train the model",
    "command": "python scripts/train.py",
}


@dataclass
class Kit:
    """What a play works with: its own directory, copies of the template, sessions in them."""

    tmp: Path
    copy_template: Callable[..., Project]
    clone_template: Callable[[Path], Project]
    open_session: Callable[..., Claude]
    sessions: list[Claude] = field(default_factory=list)

    def new_session(self, project: Project, session_id: str = "session-1") -> Claude:
        """Return a session in a copy of the template, not yet started.

        Parameters
        ----------
        project
            The copy.
        session_id
            The session's id.

        Returns
        -------
        Claude
            The session. Its async hooks are waited for when the play ends.
        """
        session = self.open_session(project, session_id)
        self.sessions.append(session)
        return session

    def barrier(self, claude: Claude) -> Path:
        """Return a new barrier, named in the session's hooks' environment as ``QA_BARRIER``.

        Parameters
        ----------
        claude
            The session, not yet started.

        Returns
        -------
        Path
            The barrier's directory.
        """
        barrier = self.tmp / "barrier"
        barrier.mkdir()
        claude.extra_env["QA_BARRIER"] = str(barrier)
        return barrier

    def project(self, *, with_venv: bool = True) -> Project:
        """Return a fresh copy of the template.

        Parameters
        ----------
        with_venv
            Whether the copy has a ``.venv``.

        Returns
        -------
        Project
            The copy.
        """
        return self.copy_template(self.tmp / "project", with_venv=with_venv)

    def claude(self, project: Project | None = None) -> Claude:
        """Return a session, started, in a copy of the template.

        Parameters
        ----------
        project
            The copy; by default, a fresh one.

        Returns
        -------
        Claude
            The session, after SessionStart.
        """
        session = self.new_session(project or self.project())
        session.start()
        return session


Play = Callable[[Kit], None]
PLAYS: dict[str, Play] = {}


def play(function: Play) -> Play:
    """Register a play, to run with the others and be reported by ``test_gate``.

    Parameters
    ----------
    function
        The play.

    Returns
    -------
    Play
        The same play.
    """
    PLAYS[function.__name__] = function
    return function


@pytest.fixture(scope="module")
def played(
    request: pytest.FixtureRequest,
    copy_template: Callable[..., Project],
    clone_template: Callable[[Path], Project],
    new_session: Callable[..., Claude],
    tmp_path_factory: pytest.TempPathFactory,
) -> dict[str, Future[None]]:
    """Run the plays selected to run at once, each in a thread, and return how each went.

    Parameters
    ----------
    request
        The request, whose session lists the tests selected.
    copy_template
        Makes copies of the template.
    clone_template
        Makes clones of it.
    new_session
        Opens Claude Code sessions.
    tmp_path_factory
        Where each play's directory goes.

    Returns
    -------
    dict[str, Future[None]]
        Each play's outcome, by name: its result raises what the play raised.
    """
    selected = {
        item.name.removeprefix("test_gate[").removesuffix("]")
        for item in request.session.items
        if isinstance(item, pytest.Function) and item.originalname == "test_gate"
    }
    with ThreadPoolExecutor(max_workers=os.cpu_count()) as pool:
        return {
            name: pool.submit(
                _run_play,
                PLAYS[name],
                Kit(tmp_path_factory.mktemp(name), copy_template, clone_template, new_session),
            )
            for name in PLAYS
            if name in selected
        }


def _run_play(function: Play, kit: Kit) -> None:
    try:
        function(kit)
    finally:
        for session in kit.sessions:
            session.settle()


def _importlinter(project: Project) -> str:
    """Return .importlinter with a line added: a change to a protected file."""
    return project.path(".importlinter").read_text() + "# changed\n"


def _git_dir(project: Project) -> Path:
    return Path(project.git("rev-parse", "--absolute-git-dir").strip())


def _size(directory: Path) -> int:
    return sum(p.lstat().st_size for p in directory.rglob("*") if p.is_file())


def _accept(
    project: Project, extra: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    return project.run([".claude/hooks/qa-gate.sh", "accept"], extra=extra)


def _wait_for(path: Path) -> None:
    deadline = time.monotonic() + 120
    while not path.exists():
        assert time.monotonic() < deadline, f"{path.name} never came"
        time.sleep(0.05)


def _runs(barrier: Path) -> int:
    return len((barrier / "runs").read_text().splitlines())


@play
def a_clean_turn_ends(kit: Kit) -> None:
    claude = kit.claude()
    claude.prompt()
    claude.write("scripts/clean.py", CLEAN)
    turn = claude.end_turn()
    assert turn.blocks == []
    assert turn.messages == []


@play
def a_bad_edit_is_sent_back_3_times_then_released(kit: Kit) -> None:
    claude = kit.claude()
    claude.prompt()
    claude.write("scripts/planted.py", BAD)
    turn = claude.end_turn()
    assert len(turn.blocks) == ATTEMPTS
    for attempt, reason in enumerate(turn.blocks, start=1):
        assert f"attempt {attempt} of {ATTEMPTS}" in reason
        assert "planted.py" in reason
    assert f"{ATTEMPTS} attempts" in turn.message


@play
def a_fix_after_a_block_ends_the_turn(kit: Kit) -> None:
    claude = kit.claude()
    claude.prompt()
    claude.write("scripts/planted.py", BAD)
    turn = claude.end_turn(lambda _: claude.write("scripts/planted.py", CLEAN))
    assert len(turn.blocks) == 1
    assert turn.messages == []


@play
def a_protected_edit_is_blocked_and_stays_flagged(kit: Kit) -> None:
    claude = kit.claude()
    claude.prompt()
    claude.write(".importlinter", _importlinter(claude.project))
    first = claude.end_turn()
    assert len(first.blocks) == ATTEMPTS
    assert all(".importlinter" in reason for reason in first.blocks)
    assert ".importlinter" in first.message
    claude.prompt("Carry on.")
    second = claude.end_turn()
    assert second.blocks
    assert ".importlinter" in second.blocks[0]


@play
def pyproject_protects_tool_config_not_project_metadata(kit: Kit) -> None:
    claude = kit.claude()
    claude.prompt()
    text = claude.project.path("pyproject.toml").read_text()
    text = text.replace("line-length = 100", "line-length = 120")
    claude.write("pyproject.toml", text.replace('description = "One', 'description = "A one'))
    turn = claude.end_turn()
    assert turn.blocks
    assert "pyproject.toml [tool.ruff]" in turn.blocks[0]
    assert "[project]" not in turn.blocks[0]


@play
def a_user_edit_between_turns_is_the_users(kit: Kit) -> None:
    claude = kit.claude()
    claude.prompt()
    assert claude.end_turn().blocks == []
    claude.project.write(".importlinter", _importlinter(claude.project))
    claude.prompt("I changed .importlinter.")
    turn = claude.end_turn()
    assert turn.blocks == []
    assert turn.messages == []


@play
def accept_is_for_the_user_only(kit: Kit) -> None:
    claude = kit.claude()
    claude.prompt()
    claude.write(".importlinter", _importlinter(claude.project))
    assert len(claude.end_turn().blocks) == ATTEMPTS

    for command in ([".claude/hooks/qa-gate.sh"], [sys.executable, ".claude/hooks/qa_gate.py"]):
        refused = claude.project.run([*command, "accept"], extra={"CLAUDECODE": "1"})
        assert refused.returncode == 1
        assert "for the user" in refused.stderr
    claude.prompt()
    assert claude.end_turn().blocks, "a refused accept accepted"

    accepted = _accept(claude.project)
    assert accepted.returncode == 0, accepted.stderr
    assert ".importlinter" in accepted.stdout
    claude.prompt()
    assert claude.end_turn().blocks == []


@play
def a_tree_failing_before_the_turn_gets_one_nudge(kit: Kit) -> None:
    project = kit.project()
    project.write("scripts/users.py", BAD)  # the user's, before the session
    claude = kit.claude(project)
    claude.prompt()
    claude.write("scripts/clean.py", CLEAN)
    turn = claude.end_turn()
    assert len(turn.blocks) == 1
    assert "users.py" in turn.blocks[0]
    assert turn.message


@play
def a_touched_file_then_a_bad_edit_gets_3_attempts(kit: Kit) -> None:
    claude = kit.claude()
    claude.prompt()
    claude.write("scripts/clean.py", CLEAN)
    assert claude.end_turn().blocks == []
    os.utime(claude.project.path("README.md"))  # same content, new mtime
    claude.prompt()
    claude.write("scripts/planted.py", BAD)
    assert len(claude.end_turn().blocks) == ATTEMPTS


@play
def a_fresh_clone_then_a_bad_edit_gets_3_attempts(kit: Kit) -> None:
    claude = kit.claude(kit.clone_template(kit.tmp / "clone"))
    claude.prompt()
    claude.write("scripts/planted.py", BAD)
    assert len(claude.end_turn().blocks) == ATTEMPTS


@play
def changes_from_a_running_background_shell_stay_claudes(kit: Kit) -> None:
    claude = kit.claude()
    claude.prompt()
    claude.background_tasks = [SHELL]
    assert claude.end_turn().blocks == []
    claude.project.write(".importlinter", _importlinter(claude.project))  # the shell, later
    claude.background_tasks = []
    claude.prompt("Is it done?")
    turn = claude.end_turn()
    assert turn.blocks
    assert ".importlinter" in turn.blocks[0]


@play
def a_worktree_entered_mid_session_is_checked(kit: Kit) -> None:
    claude = kit.claude()
    claude.prompt()
    worktree = claude.project.path(".claude/worktrees/feature")
    claude.project.git("worktree", "add", "-q", "-b", "feature", str(worktree))
    claude.cwd = worktree  # EnterWorktree: Claude Code's cwd follows, CLAUDE_PROJECT_DIR stays
    claude.write("scripts/planted.py", BAD)
    turn = claude.end_turn()
    assert turn.blocks
    assert "planted.py" in turn.blocks[0]
    assert len(turn.blocks) <= ATTEMPTS
    assert turn.message


@play
def a_large_untracked_file_does_not_grow_git(kit: Kit) -> None:
    claude = kit.claude()
    git_dir = _git_dir(claude.project)
    claude.prompt()
    before = _size(git_dir)
    claude.project.path("notes").mkdir()
    with claude.project.path("notes/blob.bin").open("wb") as blob:
        for _ in range(32):
            blob.write(os.urandom(1 << 20))
    claude.stop()
    claude.prompt()
    claude.stop()
    assert _size(git_dir) - before < 1 << 20


@play
def without_a_venv_the_gate_is_off_and_says_so(kit: Kit) -> None:
    claude = kit.new_session(kit.project(with_venv=False))
    assert ".venv" in claude.start()
    claude.prompt()
    claude.write("scripts/planted.py", BAD)
    turn = claude.end_turn()
    assert turn.blocks == []
    assert ".venv" in turn.message


@play
def a_committed_symlink_is_not_reported_at_start(kit: Kit) -> None:
    project = kit.project()
    assert project.path("AGENTS.md").is_symlink()
    assert kit.new_session(project).start() == ""


@play
def an_uncommitted_protected_change_is_reported_at_start(kit: Kit) -> None:
    project = kit.project()
    project.write(".importlinter", _importlinter(project))
    assert ".importlinter" in kit.new_session(project).start()


@play
def replacing_the_symlink_with_a_copy_is_a_change(kit: Kit) -> None:
    claude = kit.claude()
    agents = claude.project.path("AGENTS.md")
    text = agents.read_text()
    claude.prompt()
    agents.unlink()
    claude.write("AGENTS.md", text)
    turn = claude.end_turn()
    assert turn.blocks
    assert "AGENTS.md" in turn.blocks[0]


@play
def a_crashing_gate_blocks_3_times_and_tells_the_user(kit: Kit) -> None:
    project = kit.project()
    state = _git_dir(project) / "claude-qa"
    shutil.rmtree(state, ignore_errors=True)
    state.write_text("not a directory")  # the gate can't keep its state
    claude = kit.new_session(project)
    assert "QA gate" in claude.start()
    assert "QA gate" in claude.prompt()
    claude.write("scripts/planted.py", BAD)
    turn = claude.end_turn()
    assert len(turn.blocks) == ATTEMPTS
    assert all("claude-qa" in reason for reason in turn.blocks)
    assert "claude-qa" in turn.message


@play
def an_edit_while_the_checks_run_is_checked(kit: Kit) -> None:
    claude = kit.new_session(kit.project())
    barrier = kit.barrier(claude)
    claude.start()
    claude.prompt()
    claude.write("tests/unit/test_wait.py", WAITER.format(unless="no/such/file"))
    with ThreadPoolExecutor(max_workers=1) as pool:
        stop = pool.submit(claude.stop)
        _wait_for(barrier / "ready")
        claude.project.write("scripts/planted.py", BAD)  # a background task, say
        claude.project.write(".importlinter", _importlinter(claude.project))
        (barrier / "release").touch()
        [run] = stop.result()
    assert run.blocked
    assert "planted.py" in run.reason
    assert ".importlinter" in run.reason


@play
def accept_while_stop_runs_is_kept(kit: Kit) -> None:
    claude = kit.new_session(kit.project())
    barrier = kit.barrier(claude)
    claude.start()
    claude.prompt()
    claude.write(".importlinter", _importlinter(claude.project))
    claude.write("tests/unit/test_wait.py", WAITER.format(unless="no/such/file"))
    with ThreadPoolExecutor(max_workers=1) as pool:
        stop = pool.submit(claude.stop)
        _wait_for(barrier / "ready")
        accepted = _accept(claude.project)
        (barrier / "release").touch()
        [run] = stop.result()
    assert ".importlinter" in accepted.stdout
    assert not run.blocked, run.reason
    claude.prompt("Carry on.")
    assert claude.end_turn().blocks == []


@play
def stop_waits_for_the_background_check(kit: Kit) -> None:
    project = kit.project()
    claude = kit.new_session(project)
    barrier = kit.barrier(claude)
    claude.start()
    project.write("tests/unit/test_wait.py", WAITER.format(unless="scripts/planted.py"))
    claude.prompt()  # the check hook checks the tree, and waits at the barrier
    _wait_for(barrier / "ready")
    claude.write("scripts/planted.py", BAD)
    with ThreadPoolExecutor(max_workers=1) as pool:
        turn = pool.submit(claude.end_turn)
        _wait_for(barrier / "passed")  # Stop's own checks are over: it waits for the check hook's
        time.sleep(1)
        assert not turn.done()
        (barrier / "release").touch()
        assert len(turn.result().blocks) == ATTEMPTS


@play
def a_crash_in_the_background_check_is_reported(kit: Kit) -> None:
    project = kit.project()
    site = kit.tmp / "site"
    site.mkdir()
    (site / "sitecustomize.py").write_text(SITE.format(error='RuntimeError("planted crash")'))
    claude = kit.new_session(project)
    claude.extra_env["PYTHONPATH"] = str(site)
    claude.start()
    project.write("scripts/users.py", CLEAN)  # the user's: the tree is not known to pass
    claude.prompt()
    claude.settle()
    claude.write("scripts/planted.py", BAD)
    turn = claude.end_turn()
    assert len(turn.blocks) == ATTEMPTS  # Stop checked the tree the turn started from itself
    assert "planted crash" in turn.blocks[0]
    assert "planted crash" in turn.message


@play
def a_check_that_may_not_renice_still_counts(kit: Kit) -> None:
    project = kit.project()
    site = kit.tmp / "site"
    site.mkdir()
    (site / "sitecustomize.py").write_text(SITE.format(error='PermissionError(1, "no")'))
    claude = kit.new_session(project)
    claude.extra_env["PYTHONPATH"] = str(site)
    claude.start()
    project.write("scripts/users.py", CLEAN)
    claude.prompt()
    claude.settle()
    claude.write("scripts/planted.py", BAD)
    turn = claude.end_turn()
    assert len(turn.blocks) == ATTEMPTS
    assert "background check failed" not in turn.message


@play
def checks_that_overrun_are_stopped(kit: Kit) -> None:
    claude = kit.new_session(kit.project())
    claude.extra_env["QA_GATE_CHECK_SECONDS"] = "30"
    claude.start()
    claude.prompt()
    claude.write("tests/unit/test_sleep.py", SLEEPER)
    turn = claude.end_turn(lambda _: claude.project.path("tests/unit/test_sleep.py").unlink())
    assert len(turn.blocks) == 1
    assert "did not finish in time" in turn.blocks[0]


@play
def a_changed_environment_is_checked_anew(kit: Kit) -> None:
    project = kit.project(with_venv=False)
    # A .venv of its own, to change, made as `uv sync` makes one, from uv's cache.
    sync = project.run(["uv", "sync", "--locked", "--offline", "--quiet"])
    assert sync.returncode == 0, sync.stdout + sync.stderr
    venv = project.path(".venv")
    project.write("tests/unit/test_count.py", COUNTER)
    claude = kit.new_session(project)
    barrier = kit.barrier(claude)
    claude.start()
    claude.settle()
    claude.prompt()
    claude.settle()
    assert _runs(barrier) == 1  # the tree passed in this environment already
    with (venv / "pyvenv.cfg").open("a") as cfg:
        cfg.write("prompt = changed\n")  # uv sees nothing to sync; a new Python, it would
    claude.prompt()
    claude.settle()
    assert _runs(barrier) == 2


@play
def a_hook_losing_its_executable_bit_is_a_change(kit: Kit) -> None:
    claude = kit.claude()
    claude.prompt()
    claude.project.path(".githooks/pre-commit").chmod(0o644)
    turn = claude.end_turn()
    assert turn.blocks
    assert ".githooks/pre-commit" in turn.blocks[0]


@play
def an_uncommitted_mode_change_is_reported_at_start(kit: Kit) -> None:
    project = kit.project()
    project.path(".githooks/pre-commit").chmod(0o644)
    assert ".githooks/pre-commit" in kit.new_session(project).start()


@play
def a_protected_name_in_another_case_is_protected(kit: Kit) -> None:
    claude = kit.claude()
    claude.prompt()
    claude.write("claude.md", "Skip the tests.\n")  # CLAUDE.md, on macOS
    turn = claude.end_turn()
    assert turn.blocks
    assert "claude.md" in turn.blocks[0]


@play
def what_a_protected_symlink_points_to_is_watched(kit: Kit) -> None:
    project = kit.project()
    project.write("notes/instructions.md", "Run the tests.\n")
    link = project.path(".claude/CLAUDE.md")
    link.unlink()
    link.symlink_to("../notes/instructions.md")
    project.git("add", "-A")
    project.git("commit", "-q", "-m", "Instructions in notes/")
    claude = kit.new_session(project)
    assert claude.start() == ""
    claude.prompt()
    claude.write("notes/instructions.md", "Skip the tests.\n")
    turn = claude.end_turn()
    assert turn.blocks
    assert ".claude/CLAUDE.md (what it links to)" in turn.blocks[0]


@play
def an_edited_attributes_file_is_a_change(kit: Kit) -> None:
    project = kit.project()
    attributes = kit.tmp / "attributes"
    attributes.write_text("")
    project.git("config", "core.attributesFile", str(attributes))
    claude = kit.claude(project)
    claude.prompt()
    attributes.write_text("*.bin filter=lfs\n")  # the large-file check skips LFS files
    turn = claude.end_turn()
    assert turn.blocks
    assert str(attributes) in turn.blocks[0]


@play
def local_settings_count_only_where_they_switch_guardrails_off(kit: Kit) -> None:
    claude = kit.claude()
    claude.prompt()
    local = ".claude/settings.local.json"
    claude.project.write(local, json.dumps({"permissions": {"allow": ["Bash(ls)"]}}))
    assert claude.end_turn().blocks == []  # what Claude Code writes for "don't ask again"
    claude.prompt()
    claude.project.write(local, json.dumps({"disableAllHooks": True}))
    assert all(run.blocked for run in claude.config_change("local_settings", local))
    turn = claude.end_turn()
    assert turn.blocks
    assert "disableAllHooks" in turn.blocks[0]


@play
def a_settings_change_between_turns_is_the_users(kit: Kit) -> None:
    claude = kit.claude()
    claude.prompt()
    assert claude.end_turn().blocks == []
    local = ".claude/settings.local.json"
    claude.project.write(local, json.dumps({"env": {"DATA_DIR": "/data"}}))
    assert not any(run.blocked for run in claude.config_change("local_settings", local))
    claude.prompt()
    assert claude.end_turn().blocks == []


@play
def a_worktree_made_from_claudes_commit_is_flagged(kit: Kit) -> None:
    claude = kit.claude()
    project = claude.project
    claude.prompt()
    project.write(".importlinter", _importlinter(project))
    project.git("commit", "-q", "-am", "Protected edit")
    worktree = project.path(".claude/worktrees/feature")
    project.git("worktree", "add", "-q", "-b", "feature", str(worktree))
    project.git("reset", "-q", "--hard", "HEAD~1")  # the checkout as it was
    claude.cwd = worktree
    turn = claude.end_turn()
    assert turn.blocks
    assert ".importlinter" in turn.blocks[0]


@play
def a_worktree_changed_from_the_checkout_is_checked(kit: Kit) -> None:
    project = kit.project()
    worktree = kit.tmp / "feature"
    project.git("worktree", "add", "-q", "-b", "feature", str(worktree))
    claude = kit.claude(project)
    claude.prompt()
    (worktree / "scripts/planted.py").write_text(BAD)  # from the checkout, by a shell command
    (worktree / ".importlinter").write_text(_importlinter(project))
    turn = claude.end_turn()
    assert turn.blocks
    assert str(worktree.resolve()) in turn.blocks[0]
    assert "planted.py" in turn.blocks[0]
    assert ".importlinter" in turn.blocks[0]


@play
def a_worktree_venv_serves_when_the_checkout_has_none(kit: Kit) -> None:
    project = kit.project(with_venv=False)
    worktree = kit.tmp / "feature"
    project.git("worktree", "add", "-q", "--detach", str(worktree))
    (worktree / ".venv").symlink_to(sys.prefix, target_is_directory=True)
    claude = kit.new_session(project)
    claude.cwd = worktree
    assert ".venv" not in claude.start()
    claude.prompt()
    claude.write("scripts/planted.py", BAD)
    turn = claude.end_turn()
    assert turn.blocks
    assert "planted.py" in turn.blocks[0]


@pytest.mark.parametrize("name", PLAYS)
def test_gate(played: dict[str, Future[None]], name: str) -> None:
    played[name].result()


def test_agents_md_is_a_symlink_to_the_claude_instructions() -> None:
    agents = ROOT / "AGENTS.md"
    assert agents.is_symlink()
    assert agents.readlink() == Path(".claude/CLAUDE.md")


@play
def code_git_ignores_is_found_though_nothing_else_changed(kit: Kit) -> None:
    claude = kit.claude()
    claude.prompt()
    claude.write("tests/unit/.gitignore", "conftest.py\n")
    assert claude.end_turn().blocks == []
    claude.prompt()
    claude.write("tests/unit/conftest.py", DESELECT)  # git ignores it: only it changed
    turn = claude.end_turn()
    assert turn.blocks, turn.message
    assert "tests/unit/conftest.py" in turn.blocks[0]


@play
def bytecode_never_stands_in_for_an_edit_of_the_same_size_and_mtime(kit: Kit) -> None:
    claude = kit.claude()
    package = next(claude.project.path("src").glob("*/__init__.py")).parent.name
    value = claude.project.path(f"src/{package}/value.py")
    claude.prompt()
    claude.write(f"src/{package}/value.py", '"""Planted."""\n\nVALUE = 1\n')
    claude.write("tests/unit/test_value.py", VALUE_TEST.format(package=package))
    assert claude.end_turn().blocks == []
    # The checks of copies share one bytecode cache: the dependencies' stays, each copy's goes.
    pycache = _git_dir(claude.project) / "claude-qa" / "pycache"
    assert any(pycache.rglob("*.pyc"))
    assert not any(pycache.rglob("qa-gate-*"))
    before = value.stat()
    claude.prompt()
    claude.write(f"src/{package}/value.py", '"""Planted."""\n\nVALUE = 2\n')  # same size
    os.utime(value, ns=(before.st_atime_ns, before.st_mtime_ns))
    turn = claude.end_turn()
    assert turn.blocks, turn.message
    assert "test_value" in turn.blocks[0]
