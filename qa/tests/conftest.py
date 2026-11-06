"""Fixtures for the guardrail tests: copies of the template, and Claude Code's side of its hooks.

Each test gets its own copy of the template, a git repository with one commit, made from the tree
under test: the files ``qa/lint.sh`` would check, less this suite. Every copy shares one
environment, the one running the tests, as ``.venv``; ``uv sync`` made it. Each has its own caches,
though, warmed once (mypy runs sharing a cache can crash each other), and the gate's state from an
earlier session. Tests run with git's user and system configuration out of the way, and outside
Claude Code.
"""

import contextlib
import json
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
LIST = ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"]
# Not copied: this suite, and the init script's tests, which check the template, not themselves.
SUITE = ("qa/tests/", ".github/template/test_")
TOOLS = ("ruff", "mypy", "pylint", "import-linter", "pytest")
# How long Claude Code lets a command hook run, in seconds, if its entry sets no timeout.
DEFAULT_TIMEOUT = {"UserPromptSubmit": 30}
DEFAULT_TIMEOUT_OTHER = 600
# Claude Code ends a turn after this many Stop hook blocks in a row, whatever the hook says.
CONTINUATION_CAP = 8


@pytest.fixture(scope="session")
def venv() -> Path:
    """Return the environment running the tests, which every copy uses as its ``.venv``.

    Returns
    -------
    Path
        The environment's root, with the dev tools in ``bin/``.
    """
    prefix = Path(sys.prefix)
    missing = [tool for tool in TOOLS if not (prefix / "bin" / tool).exists()]
    if missing:
        pytest.fail(f"Run the guardrail tests from the project's .venv; {prefix} lacks {missing}")
    return prefix


@pytest.fixture(scope="session")
def env(tmp_path_factory: pytest.TempPathFactory, venv: Path) -> dict[str, str]:
    """Return the environment for commands the tests run: as a user's terminal, but hermetic.

    Parameters
    ----------
    tmp_path_factory
        Pytest's temporary directories.
    venv
        The shared environment, kept off ``PATH``: each copy finds its own ``.venv``.

    Returns
    -------
    dict[str, str]
        The variables. Claude Code's are left out (tests that need them add them), as are git's;
        git reads no user or system configuration.
    """
    home = tmp_path_factory.mktemp("home")
    dropped = {"VIRTUAL_ENV", "PYTHONPATH", "PYTHONHOME", "MYPY_CACHE_DIR"}
    variables = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("GIT_", "CLAUDE")) and key not in dropped
    }
    bins = {str(venv / "bin")}
    variables["PATH"] = os.pathsep.join(
        p for p in os.environ.get("PATH", "").split(os.pathsep) if p and p not in bins
    )
    identity = {"NAME": "Guardrail Tests", "EMAIL": "guardrails@example.com"}
    for role in ("AUTHOR", "COMMITTER"):
        for key, value in identity.items():
            variables[f"GIT_{role}_{key}"] = value
    variables |= {
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "XDG_CONFIG_HOME": str(home),
    }
    return variables


@pytest.fixture(scope="session")
def template(tmp_path_factory: pytest.TempPathFactory, venv: Path, env: dict[str, str]) -> Path:
    """Return a copy of the tree under test, committed, for the tests to copy in turn.

    Parameters
    ----------
    tmp_path_factory
        Pytest's temporary directories.
    venv
        The environment the copy's checks run with, once, to warm the caches the copies inherit.
    env
        The environment for git, and for the checks.

    Returns
    -------
    Path
        The copy's root.
    """
    dest = tmp_path_factory.mktemp("template")
    listed = _run(LIST, ROOT, env)
    for rel in sorted(set(listed.stdout.split("\0")) - {""}):
        source = ROOT / rel
        if rel.startswith(SUITE) or not os.path.lexists(source):
            continue
        (dest / rel).parent.mkdir(parents=True, exist_ok=True)
        if source.is_symlink():
            (dest / rel).symlink_to(source.readlink())
        else:
            shutil.copy2(source, dest / rel)
    for args in (["init", "-q", "-b", "main"], ["add", "-A"], ["commit", "-q", "-m", "Template"]):
        _run(["git", *args], dest, env, check=True)
    # A project in use: the checks have run, and a Claude Code session has started, so the
    # checks' caches and the gate's state (all git-ignored or in .git) are warm. Each copy starts
    # with them, unlike a clone.
    (dest / ".venv").symlink_to(venv, target_is_directory=True)
    _run(["qa/lint.sh"], dest, env)
    earlier = Claude(Project(dest, env), session_id="earlier-session")
    earlier.start()
    earlier.settle()
    (dest / ".venv").unlink()
    return dest


@dataclass
class Checks:
    """A run of ``qa/lint.sh``."""

    run: subprocess.CompletedProcess[str]

    @property
    def failed(self) -> list[str]:
        """The checks that failed, as ``qa/lint.sh`` names them; none if it passed."""
        match = re.search(r"^qa/lint\.sh: failed:(.*)$", self.run.stderr, re.MULTILINE)
        return match.group(1).split() if match else []

    def section(self, name: str) -> str:
        """Return what one check printed.

        Parameters
        ----------
        name
            The check, as ``qa/lint.sh`` names it.

        Returns
        -------
        str
            The lines between its ``== name`` header and the next one.
        """
        header = rf"^== {re.escape(name)}\n(.*?)(?=^== |\Z)"
        match = re.search(header, self.run.stdout, re.MULTILINE | re.DOTALL)
        return match.group(1) if match else ""


@dataclass
class Project:
    """A copy of the template, and ways to work in it."""

    root: Path
    env: dict[str, str]

    def path(self, rel: str) -> Path:
        """Return the path of a file in the copy.

        Parameters
        ----------
        rel
            The file's path, relative to the copy's root.

        Returns
        -------
        Path
            The absolute path.
        """
        return self.root / rel

    def write(self, rel: str, text: str) -> Path:
        """Write a file, as the user would in an editor.

        Parameters
        ----------
        rel
            The file's path, relative to the copy's root.
        text
            The file's new content.

        Returns
        -------
        Path
            The file's absolute path.
        """
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def run(
        self, args: list[str], *, cwd: Path | None = None, extra: dict[str, str] | None = None
    ) -> subprocess.CompletedProcess[str]:
        """Run a command in the copy, with the copy's ``.venv`` active, as a user would.

        Parameters
        ----------
        args
            The command.
        cwd
            Where to run it; by default, the copy's root.
        extra
            Variables to add to the environment.

        Returns
        -------
        subprocess.CompletedProcess[str]
            The finished command, its output captured.
        """
        env = self.env | {"PATH": f"{self.root / '.venv' / 'bin'}{os.pathsep}{self.env['PATH']}"}
        return _run(args, cwd or self.root, env | (extra or {}))

    def git(self, *args: str) -> str:
        """Run git in the copy.

        Parameters
        ----------
        *args
            Git's arguments.

        Returns
        -------
        str
            Its output.
        """
        return _run(["git", *args], self.root, self.env, check=True).stdout

    def lint(self) -> Checks:
        """Run ``qa/lint.sh`` on the copy.

        Returns
        -------
        Checks
            The run, and which checks failed.
        """
        return Checks(self.run(["qa/lint.sh"]))


@pytest.fixture(scope="session")
def copy_template(template: Path, venv: Path, env: dict[str, str]) -> Callable[..., Project]:
    """Return a function that copies the template to a new directory.

    Parameters
    ----------
    template
        The committed copy to copy.
    venv
        The environment each copy links as its ``.venv``.
    env
        The environment for commands run in a copy.

    Returns
    -------
    Callable[..., Project]
        Takes the directory, which must not exist, and ``with_venv=False`` for a copy without
        ``.venv``.
    """

    def _copy(dest: Path, *, with_venv: bool = True) -> Project:
        shutil.copytree(template, dest, symlinks=True)
        if with_venv:
            (dest / ".venv").symlink_to(venv, target_is_directory=True)
        return Project(dest, env)

    return _copy


@pytest.fixture(scope="session")
def clone_template(template: Path, venv: Path, env: dict[str, str]) -> Callable[[Path], Project]:
    """Return a function that clones the template, as a user starting on another machine would.

    Parameters
    ----------
    template
        The repository to clone.
    venv
        The environment each clone links as its ``.venv``, as ``uv sync`` would make.
    env
        The environment for git, and for commands run in a clone.

    Returns
    -------
    Callable[[Path], Project]
        Takes the directory to clone into, which must not exist.
    """

    def _clone(dest: Path) -> Project:
        _run(["git", "clone", "-q", str(template), str(dest)], dest.parent, env, check=True)
        (dest / ".venv").symlink_to(venv, target_is_directory=True)
        return Project(dest, env)

    return _clone


@pytest.fixture
def make_project(copy_template: Callable[..., Project], tmp_path: Path) -> Callable[..., Project]:
    """Return a function that makes a fresh copy of the template in the test's directory.

    Parameters
    ----------
    copy_template
        Makes the copy.
    tmp_path
        Where the copies go.

    Returns
    -------
    Callable[..., Project]
        Takes the copy's name, and ``with_venv=False`` for a copy without ``.venv``.
    """

    def _make(name: str = "project", *, with_venv: bool = True) -> Project:
        return copy_template(tmp_path / name, with_venv=with_venv)

    return _make


@pytest.fixture
def project(make_project: Callable[..., Project]) -> Project:
    """Return a fresh copy of the template, with ``.venv``.

    Parameters
    ----------
    make_project
        Makes the copy.

    Returns
    -------
    Project
        The copy.
    """
    return make_project()


@dataclass
class HookRun:
    """One run of a hook command, read as Claude Code reads it."""

    event: str
    code: int
    stdout: str
    stderr: str
    output: dict[str, Any] = field(init=False)

    def __post_init__(self) -> None:
        """Parse stdout as Claude Code would: JSON, if the hook exited 0 and printed any."""
        text = self.stdout.strip()
        self.output = {}
        if self.code == 0 and text:
            output = json.loads(text)  # Claude Code would show anything else as plain text
            assert isinstance(output, dict), f"{self.event} hook printed {text!r}"
            self.output = output

    @property
    def blocked(self) -> bool:
        """Whether the hook stopped the action: exit status 2, or ``"decision": "block"``."""
        return self.code == 2 or self.output.get("decision") == "block"

    @property
    def reason(self) -> str:
        """What Claude is told when the hook blocks."""
        return str(self.output.get("reason", "")) if self.code == 0 else self.stderr

    @property
    def message(self) -> str:
        """What the user is shown: the ``systemMessage``, if any."""
        return str(self.output.get("systemMessage", ""))


@dataclass
class TurnEnd:
    """How Claude's attempt to end its turn went: each Stop block, then what the user saw."""

    blocks: list[str]
    messages: list[str]

    @property
    def message(self) -> str:
        """Every message shown to the user while the turn ended, joined."""
        return "\n".join(self.messages)


class Claude:
    """Claude Code's side of the project's hooks, for one session.

    Hooks run as Claude Code runs them: the commands ``.claude/settings.json`` registers, read at
    session start, through ``sh -c`` with ``CLAUDE_PROJECT_DIR`` set, the hook's input as JSON on
    stdin, and the timeout Claude Code would apply. An event's matching hooks all start at once, in
    parallel; Claude Code waits for each, but for async hooks, which run on in the background, as
    long as they take: nothing waits for them. Claude's own edits go through :meth:`write`, which
    runs the PostToolUse hooks, as the Write tool does.

    Parameters
    ----------
    project
        The copy the session starts in: ``CLAUDE_PROJECT_DIR``.
    session_id
        The session's id.
    """

    def __init__(self, project: Project, session_id: str = "session-1") -> None:
        self.project = project
        self.session_id = session_id
        self.cwd = project.root  # follows Claude into a worktree, as Claude Code's cwd does
        self.background_tasks: list[dict[str, str]] = []
        self.running: list[subprocess.Popen[bytes]] = []  # async hooks
        self.extra_env: dict[str, str] = {}  # for the hooks, as if set where Claude Code runs
        settings = json.loads(project.path(".claude/settings.json").read_text())
        self.hooks: dict[str, list[dict[str, Any]]] = settings.get("hooks", {})

    def hook(self, event: str, match: str = "", **fields: Any) -> list[HookRun]:
        """Fire an event: run every command hook registered for it, as Claude Code does.

        Parameters
        ----------
        event
            The hook event, such as ``Stop``.
        match
            What the event's matchers are tested against, such as the tool's name.
        **fields
            The event's own input fields, added to the common ones.

        Returns
        -------
        list[HookRun]
            Each hook's run, in order. An async hook starts in the background and is left out:
            Claude Code goes on without it, and passes what it prints to Claude, not the user.
        """
        data = {
            "session_id": self.session_id,
            "transcript_path": str(self.project.root.parent / f"{self.session_id}.jsonl"),
            "cwd": str(self.cwd),
            "permission_mode": "default",
            "hook_event_name": event,
            **fields,
        }
        env = self.project.env | {"CLAUDE_PROJECT_DIR": str(self.project.root)} | self.extra_env
        waited = []
        for group in self.hooks.get(event, []):
            if not _matches(group.get("matcher", ""), match):
                continue
            for hook in group.get("hooks", []):
                assert hook.get("type") == "command", f"unsupported hook: {hook}"
                if hook.get("async"):
                    self.running.append(_start_hook(hook["command"], self.cwd, env, data))
                else:
                    waited.append(hook)
        default = DEFAULT_TIMEOUT.get(event, DEFAULT_TIMEOUT_OTHER)
        with ThreadPoolExecutor(max_workers=max(1, len(waited))) as pool:
            runs = [
                pool.submit(_run_hook, h["command"], self.cwd, env, data, h.get("timeout", default))
                for h in waited
            ]
            return [run.result() for run in runs]

    def settle(self) -> None:
        """Wait for the async hooks to finish, as nothing in Claude Code does."""
        while self.running:
            self.running.pop().wait()

    def start(self, source: str = "startup") -> str:
        """Start or resume the session.

        Parameters
        ----------
        source
            How it starts: ``startup``, ``resume``, ``clear``, ``compact`` or ``fork``.

        Returns
        -------
        str
            The messages shown to the user, joined.
        """
        runs = self.hook("SessionStart", source, source=source, model="claude-opus-5")
        return "\n".join(run.message for run in runs if run.message)

    def prompt(self, text: str = "Please make the change.") -> str:
        """Submit a prompt from the user, starting a turn.

        Parameters
        ----------
        text
            The prompt.

        Returns
        -------
        str
            The messages shown to the user, joined.
        """
        runs = self.hook("UserPromptSubmit", prompt=text)
        assert not any(run.blocked for run in runs), "a prompt hook blocked the user's prompt"
        return "\n".join(run.message for run in runs if run.message)

    def stop(self, *, active: bool = False) -> list[HookRun]:
        """Fire Stop once: Claude is about to end its turn.

        Parameters
        ----------
        active
            ``stop_hook_active``: whether Claude is continuing because a Stop hook blocked.

        Returns
        -------
        list[HookRun]
            Each hook's run.
        """
        return self.hook(
            "Stop",
            stop_hook_active=active,
            last_assistant_message="Done.",
            background_tasks=self.background_tasks,
            session_crons=[],
        )

    def end_turn(self, between: Callable[[int], object] | None = None) -> TurnEnd:
        """End the turn as Claude Code does: while a Stop hook blocks, Claude goes on, then retries.

        Parameters
        ----------
        between
            What Claude does after each block, given the number of blocks so far. By default,
            nothing: it tries to stop again at once.

        Returns
        -------
        TurnEnd
            Each block's reason, and the messages shown to the user.
        """
        blocks: list[str] = []
        messages: list[str] = []
        while True:
            runs = self.stop(active=bool(blocks))
            messages += [run.message for run in runs if run.message]
            blocking = [run.reason for run in runs if run.blocked]
            if not blocking or len(blocks) >= CONTINUATION_CAP:
                return TurnEnd(blocks, messages)
            blocks.append("\n".join(blocking))
            if between is not None:
                between(len(blocks))

    def config_change(self, source: str, rel: str) -> list[HookRun]:
        """Fire ConfigChange: a settings file changed during the session.

        Parameters
        ----------
        source
            Which settings: ``project_settings`` or ``local_settings``, say.
        rel
            The file, relative to the copy's root.

        Returns
        -------
        list[HookRun]
            Each hook's run. One that blocks keeps the change from taking effect.
        """
        path = self.project.root / rel
        return self.hook("ConfigChange", source, source=source, file_path=str(path))

    def write(self, rel: str, text: str) -> list[HookRun]:
        """Write a file with the Write tool, in Claude's working directory.

        Parameters
        ----------
        rel
            The file's path, relative to Claude's working directory.
        text
            The file's new content.

        Returns
        -------
        list[HookRun]
            The PostToolUse hooks' runs.
        """
        path = self.cwd / rel
        created = not path.exists()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return self.hook(
            "PostToolUse",
            "Write",
            tool_name="Write",
            tool_input={"file_path": str(path), "content": text},
            tool_response={"filePath": str(path), "type": "create" if created else "update"},
            tool_use_id="toolu_01",
        )


@pytest.fixture(scope="session")
def new_session() -> Callable[..., Claude]:
    """Return a function that opens a Claude Code session in a copy, without starting it.

    Returns
    -------
    Callable[..., Claude]
        Takes the copy, and optionally the session's id.
    """
    return Claude


@pytest.fixture
def claude(project: Project) -> Iterator[Claude]:
    """Yield a Claude Code session in a fresh copy of the template, started.

    Parameters
    ----------
    project
        The copy.

    Yields
    ------
    Claude
        The session, after SessionStart.
    """
    session = Claude(project)
    session.start()
    yield session
    session.settle()


# A matcher of letters, digits, _, -, spaces, | and , lists exact names; anything else is a
# regular expression, matched anywhere in the value (code.claude.com/docs/en/hooks).
def _matches(matcher: str, value: str) -> bool:
    if matcher in {"", "*"}:
        return True
    if re.fullmatch(r"[\w\- ,|]*", matcher):
        return value in {name.strip() for name in re.split(r"[|,]", matcher)}
    return re.search(matcher, value) is not None


def _run_hook(
    command: str, cwd: Path, env: dict[str, str], data: dict[str, Any], timeout: int
) -> HookRun:
    event = data["hook_event_name"]
    try:
        run = subprocess.run(
            ["sh", "-c", command],
            input=json.dumps(data),
            cwd=cwd,
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as e:  # Claude Code cancels it: a non-blocking error
        return HookRun(event, 124, "", f"timed out after {e.timeout} s")
    return HookRun(event, run.returncode, run.stdout, run.stderr)


def _start_hook(
    command: str, cwd: Path, env: dict[str, str], data: dict[str, Any]
) -> subprocess.Popen[bytes]:
    hook = subprocess.Popen(
        ["sh", "-c", command],
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        cwd=cwd,
        env=env,
    )
    assert hook.stdin is not None
    with contextlib.suppress(BrokenPipeError), hook.stdin:  # it may not read its input
        hook.stdin.write(json.dumps(data).encode())
    return hook


def _run(
    args: list[str], cwd: Path, env: dict[str, str], *, check: bool = False
) -> subprocess.CompletedProcess[str]:
    run = subprocess.run(args, cwd=cwd, env=env, capture_output=True, text=True, check=False)
    if check and run.returncode:
        pytest.fail(f"{' '.join(args)} failed in {cwd}:\n{run.stdout}{run.stderr}")
    return run
