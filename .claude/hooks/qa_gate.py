"""The QA gate's work. .claude/hooks/qa-gate.sh runs this with the project's .venv Python.

    python qa_gate.py start|prompt|check|stop|config|accept

Run from the root of the project's checkout. All but accept read the hook's input from stdin, and
all but check print the hook's output, both JSON, as Claude Code expects; accept prints plain text,
and only outside Claude Code. qa-gate.sh says what each one does.

The hooks look at the tree Claude works in: the checkout, or a git worktree of the same repository
that Claude entered, as the input's cwd says. Stop also checks every other worktree that changed
during the turn. State lives in git's common directory, under claude-qa/, shared by every worktree,
and a lock there serializes each change to it: one file per session, holding its record of each
tree's protected files; and, by the digest of a tree's content and of the environment that checks
it, whether that tree passed the checks. Each worktree's own git directory caches the content
digests of its files, by stat. Nothing is written to git's object store.

The checks never run in the live tree: they run in a copy of it, made without __pycache__ but with
any code git ignores where Python imports it (the lint fails on that), at a path no copy had before,
so the bytecode of its files, in a cache the copies share, is its own. So nothing that changes the
tree meanwhile (Claude, the user, a background task) changes what they check, and no stale cache
can pass a changed file. Stop then looks at the tree again, and counts the result only if the tree
still matches the copy.

If the gate itself fails (a bug, or a repository it can't read), Claude Code would take the crash
for a hook error that blocks nothing, and the turn would end unchecked. So it fails closed: Stop
blocks, naming the error, up to MAX_ATTEMPTS times in a row, and start and prompt tell the user.
"""

import contextlib
import json
import os
import re
import shlex
import shutil
import sys
import tempfile
import time
from collections.abc import Iterator
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, NamedTuple

from qa_tree import (
    DENY_RULE,
    LINKED,
    LOCAL_SETTINGS,
    GateError,
    Snapshot,
    _check_seconds,
    _digest,
    _dumps,
    _environment,
    _flock,
    _git,
    _head_files,
    _here,
    _in,
    _key,
    _load_json,
    _prepare,
    _read,
    _run_in_place,
    _run_prepared,
    _snap_all,
    _snap_here,
    _tips,
    _trusted_commit,
    _write,
)

MAX_ATTEMPTS = 3
# The states of a background task that is over. Any other task, of any type (a shell, a subagent,
# one Claude Code adds later), can still change files after Claude ends its turn.
FINISHED_TASKS = frozenset({"completed", "failed", "killed"})
FORGET_AFTER_DAYS = 30
OUTPUT_LINES = 200
# In seconds: a whole Stop, a recheck and the wait for the background check included, well within
# the 900 Claude Code gives it (.claude/settings.json); and the wait for the state's lock, which is
# held only for quick changes.
STOP_SECONDS = 750
LOCK_SECONDS = 60
# The check hook waits this long at most for the start or prompt hook that runs beside it.
PICKUP_SECONDS = 30
# A copy no check took after this long, or a sign no check hook saw, is left over: deleted.
PENDING_SECONDS = 3600
# A worktree another session is working in is that session's to check, unless its turn started this
# long ago: then the session is surely gone.
OPEN_TURN_SECONDS = 86400
CHANGED_WHILE_CHECKING = (
    "Files changed while the checks ran, twice, so the gate could not check the tree as it is now."
    " If a background task of yours writes to it, wait for that to finish."
)


class Repo(NamedTuple):
    """The repository the hooks work in."""

    state: Path  # claude-qa/ in git's common directory
    common: Path  # git's common directory


class Outcome(NamedTuple):
    """How the checks of one tree went at Stop."""

    tree: str  # the digest of the tree checked
    output: str | None  # what the checks printed, if they failed; None if there's nothing to fix


class Finding(NamedTuple):
    """What keeps Claude from ending its turn, in one tree."""

    root: str
    changed: list[str]
    output: str | None
    turn_passed: bool | None
    why: str


@dataclass
class Tree:
    """What a session keeps for one working tree."""

    base: dict[str, str]  # the record: protected files as the session and the user left them
    idle: dict[str, str]  # protected files when Claude last ended its turn
    turn: str = ""  # the tree's digest when the turn started; "" if not known
    turn_key: str = ""  # the key of that tree's result
    turn_passed: bool | None = None  # whether that tree passes the checks; None until known
    turn_why: str = ""  # why that is not known, if the gate knows


@dataclass
class Session:
    """What the gate keeps for one Claude Code session."""

    trees: dict[str, Tree]  # by the tree's root
    tips: list[str] | None  # commits it trusts: every ref and HEAD as it started, or at accept
    home: str  # the tree Claude works in
    busy: bool = True  # Claude, or work it started, may have changed files since its turn ended
    opened: float | None = None  # when its turn started; None between turns
    fails: int = 0  # Stops blocked in a row


def main(argv: list[str] | None = None) -> int:
    """Run one of the gate's commands.

    Parameters
    ----------
    argv
        The command-line arguments, without the program name: the command. By default, the
        script's own.

    Returns
    -------
    int
        The exit status: 0, or 1 for a bad command, or for accept if it is refused or git fails. A
        hook that fails any other way still exits 0, its output saying so: Claude Code takes 1 as a
        hook error that blocks nothing.
    """
    args = sys.argv[1:] if argv is None else argv
    command = args[0] if len(args) == 1 else ""
    if command not in {"start", "prompt", "check", "stop", "config", "accept"}:
        print("usage: qa_gate.py start|prompt|check|stop|config|accept", file=sys.stderr)
        return 1
    if command == "accept":
        # Claude Code sets CLAUDECODE in the shells it runs commands in. Accepting is the user's.
        if os.environ.get("CLAUDECODE"):
            print(
                "accept is for the user: run it in a terminal, outside Claude Code.",
                file=sys.stderr,
            )
            return 1
        try:
            return _accept(_open({}))
        except GateError as e:
            print(f"qa_gate.py: {e}", file=sys.stderr)
            return 1
    text = sys.stdin.read()
    try:
        output = _hook(command, text)
    except Exception as e:  # whatever it is, the checks did not run: that is no pass
        output = _broken(command, text, e)
    if output:
        print(json.dumps(output))
    return 0


def _hook(command: str, text: str) -> dict[str, str] | None:
    hook = json.loads(text)
    if command == "config":
        return _config(hook)
    repo = _open(hook)
    if command == "check":
        _check(repo, hook)
        return None
    path = repo.state / f"{_session_id(hook)}.json"
    return {"start": _start, "prompt": _prompt, "stop": _stop}[command](hook, repo, path)


# The tree Claude works in becomes the current directory.
def _open(hook: dict[str, Any]) -> Repo:
    os.chdir(_worktree(hook))
    common = Path(os.fsdecode(_git("rev-parse", "--git-common-dir").strip())).resolve()
    (common / "claude-qa").mkdir(exist_ok=True)
    return Repo(common / "claude-qa", common)


# Claude Code runs the hooks in the checkout the session started in (qa-gate.sh changes to its
# root), and gives the directory Claude works in as cwd: after Claude enters a git worktree, that
# worktree. The gate looks at the tree Claude works in, if it belongs to the same repository.
def _worktree(hook: dict[str, Any]) -> Path:
    here = Path.cwd()
    cwd = hook.get("cwd")
    if not isinstance(cwd, str) or not cwd:
        return here
    args = ("rev-parse", "--path-format=absolute", "--show-toplevel", "--git-common-dir")
    found = _git("-C", cwd, *args, check=False).splitlines()
    if len(found) != 2:
        return here  # not in a git checkout
    top, common = (Path(os.fsdecode(p)).resolve() for p in found)
    if top == here.resolve():
        return here
    ours = Path(os.fsdecode(_git(*args[:2], "--git-common-dir").strip())).resolve()
    return top if common == ours else here


def _start(hook: dict[str, Any], repo: Repo, path: Path) -> dict[str, str] | None:
    with _locked(repo.state):
        _forget_old(repo.state)
        if path.exists():
            return None  # resumed or compacted: the session keeps its record
        snaps = _snap_all(repo.common)
        session = _new_session(snaps, busy=False)
        _begin(repo, session.trees[_here()], snaps[_here()], prepare=True)
        _save(path, session)
        _write(repo.state / f"event-{_event(hook)}", "")
    uncommitted = _uncommitted(snaps[_here()])
    if not uncommitted:
        return None
    return {
        "systemMessage": "QA gate: protected files differ from the last commit: "
        + ", ".join(uncommitted)
        + ". This session takes them as they are, so check those changes are ones you meant."
    }


def _prompt(hook: dict[str, Any], repo: Repo, path: Path) -> None:
    with _locked(repo.state):
        _forget_old(repo.state, PENDING_SECONDS)
        snaps = _snap_all(repo.common)
        session = _load(path) or _new_session(snaps, busy=False)
        session.trees = {root: tree for root, tree in session.trees.items() if root in snaps}
        for root, snap in snaps.items():
            now = snap.record
            tree = session.trees.get(root)
            if tree is not None and not session.busy:
                # Claude has been idle since its last turn ended, so whatever changed since is the
                # user's doing. What Claude changed itself, and was let stop with, stays flagged.
                for key in _changed(tree.idle, now):
                    if key in now:
                        tree.base[key] = now[key]
                    else:
                        tree.base.pop(key, None)
            with _in(root):
                _begin(repo, _tree(session, root, snap), snap, prepare=root == _here())
        session.home, session.busy, session.opened, session.fails = _here(), True, time.time(), 0
        _save(path, session)
        _write(repo.state / f"event-{_event(hook)}", "")


# Records the tree a turn starts from, and whether it passes the checks. If that is not known (the
# user changed files between turns, or the clone is fresh), the tree Claude works in is copied now,
# before Claude can change it, and the check hook beside this one checks the copy in the
# background, so the prompt doesn't wait. Stop waits for that result if it needs it.
def _begin(repo: Repo, tree: Tree, snap: Snapshot, *, prepare: bool) -> None:
    turn, env = snap.tree, _environment(snap, repo.common)
    key = _key(turn, env)
    status = _result(repo.state, key)
    if prepare and not status and not (repo.state / f"pending-{key}").exists():
        prepared = _prepare(snap, repo.common)
        if prepared is None:
            status = "unknown: it is too big for the gate to copy, so it was not checked"
            _write(repo.state / f"result-{key}", status)
        else:
            copy, turn = prepared
            key = _key(turn, env)
            _write(repo.state / f"pending-{key}", str(copy))
    tree.turn, tree.turn_key = turn, key
    tree.turn_passed, tree.turn_why = _verdict(status)


def _stop(hook: dict[str, Any], repo: Repo, path: Path) -> dict[str, str] | None:
    deadline = time.monotonic() + STOP_SECONDS
    with _locked(repo.state):
        session = _load(path) or _new_session({}, busy=True)
        snaps = _snap_all(repo.common)
        todo = _touched(repo, path, session, snaps)
    outcomes: dict[str, Outcome] = {}
    recheck = False
    while True:
        for root in todo:
            with _in(root):
                outcomes[root] = _outcome(repo, session.trees.get(root), snaps[root], deadline)
        with _locked(repo.state):
            session = _load(path) or session  # accept may have changed it meanwhile
            snaps = _snap_all(repo.common)
            moved = [r for r in todo if r in snaps and snaps[r].tree != outcomes[r].tree]
            if not moved or recheck:
                for root in moved:
                    outcomes[root] = Outcome(snaps[root].tree, CHANGED_WHILE_CHECKING)
                return _decide(hook, path, session, snaps, outcomes)
        todo, recheck = moved, True


# The trees Stop checks: the one Claude works in, and every other that changed during the turn,
# unless another session's turn is open there: that one is the other session's to check.
def _touched(repo: Repo, path: Path, session: Session, snaps: dict[str, Snapshot]) -> list[str]:
    cutoff = time.time() - OPEN_TURN_SECONDS
    others = set()
    for other in repo.state.glob("*.json"):
        theirs = _load(other) if other != path else None
        if theirs is not None and theirs.opened is not None and theirs.opened > cutoff:
            others.add(theirs.home)
    todo = []
    for root, snap in snaps.items():
        tree = session.trees.get(root)
        changed = tree is None or snap.tree != tree.turn
        if root == _here() or (changed and root not in others):
            todo.append(root)
    return todo


# Checks one tree, the current directory, unless it hasn't changed this turn or passed before.
def _outcome(repo: Repo, tree: Tree | None, snap: Snapshot, deadline: float) -> Outcome:
    if tree is not None and snap.tree == tree.turn:
        return Outcome(snap.tree, None)  # failures, if any, predate the turn
    env = _environment(snap, repo.common)
    if _result(repo.state, _key(snap.tree, env)) == "pass":
        return Outcome(snap.tree, None)
    limit = min(deadline, time.monotonic() + _check_seconds())
    prepared = _prepare(snap, repo.common)
    if prepared is None:
        checked, (passed, output, late) = snap.tree, _run_in_place(limit)
        output = f"(The tree is too big to copy, so the checks ran in it.)\n{output}"
    else:
        copy, checked = prepared
        try:
            passed, output, late = _run_prepared(copy, limit)
        finally:
            shutil.rmtree(copy, ignore_errors=True)
    if not late:
        with _locked(repo.state):
            _write(repo.state / f"result-{_key(checked, env)}", "pass" if passed else "fail")
    if passed:
        return Outcome(checked, None)
    if tree is not None and tree.turn_passed is None and tree.turn_key:
        _pending(repo.state, tree.turn_key, deadline, wait=True)  # tries Claude gets depend on it
    return Outcome(checked, output)


def _decide(
    hook: dict[str, Any],
    path: Path,
    session: Session,
    snaps: dict[str, Snapshot],
    outcomes: dict[str, Outcome],
) -> dict[str, str] | None:
    state = path.parent
    findings = _findings(state, session, snaps, outcomes)
    error = _check_error(hook, take=True)
    told = f"QA gate: its background check failed: {error}" if error else ""
    attempt = session.fails + 1 if hook.get("stop_hook_active") else 1
    # A failure in a tree that failed before the turn (or was not seen to pass) may predate the
    # turn, so Claude gets one try at it.
    limit = MAX_ATTEMPTS if any(f.changed or f.turn_passed for f in findings) else 1
    if not findings or attempt > limit:
        _end_turn(hook, session, snaps)
        _save(path, session)
        message = _released(findings, state.parent) if findings else ""
        message = " ".join(m for m in (message, told) if m)
        return {"systemMessage": message} if message else None
    session.fails = attempt
    _save(path, session)
    reason = _blocked(attempt, limit, findings, state.parent)
    if error:
        reason += f"\n\nThe gate's background check failed, so tell the user: {error}"
    return {"decision": "block", "reason": reason} | ({"systemMessage": told} if told else {})


def _findings(
    state: Path, session: Session, snaps: dict[str, Snapshot], outcomes: dict[str, Outcome]
) -> list[Finding]:
    findings = []
    for root, outcome in outcomes.items():
        if root not in snaps:
            continue  # removed during the turn
        tree = _tree(session, root, snaps[root])
        changed = _flagged(tree.base, snaps[root].record)
        if tree.turn_passed is None and tree.turn_key:
            tree.turn_passed, tree.turn_why = _verdict(_result(state, tree.turn_key))
        if changed or outcome.output is not None:
            findings.append(Finding(root, changed, outcome.output, tree.turn_passed, tree.turn_why))
    return findings


# How many tries Claude gets depends on whether the tree its turn started from passes the checks.
# The check hook finds out, in the background, from the copy the start or prompt hook made: Claude
# Code starts both at once, so it waits for the sign that one leaves, under the same input, then
# runs every check no one else is running.
def _check(repo: Repo, hook: dict[str, Any]) -> None:
    with contextlib.suppress(OSError):  # not every system lets a process lower its priority
        os.nice(10)  # behind the work Claude and the user are doing
    event = repo.state / f"event-{_event(hook)}"
    deadline = time.monotonic() + PICKUP_SECONDS
    while not event.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    with _locked(repo.state):
        event.unlink(missing_ok=True)
    for pointer in sorted(repo.state.glob("pending-*")):
        key = pointer.name.removeprefix("pending-")
        _pending(repo.state, key, time.monotonic() + _check_seconds(), wait=False)


# The same for hooks that get the same input: the start or prompt hook, and the check beside it.
def _event(hook: dict[str, Any]) -> str:
    return _digest(_dumps(hook))[:32]


# Runs the check prepared for this key, unless another process is running it: then waits for that
# to finish, if wait. Stop waits, and runs it itself if the check hook hasn't (yet). Returns the
# result.
def _pending(state: Path, key: str, deadline: float, *, wait: bool) -> str:
    pointer = state / f"pending-{key}"
    if not _read(pointer):
        return _result(state, key)
    copy = Path(_read(pointer))
    with contextlib.ExitStack() as stack:
        try:
            lock = stack.enter_context(open(copy / "lock", "a"))
        except OSError:  # done, or never prepared
            return _result(state, key)
        if not _flock(lock, deadline if wait else 0):
            return _result(state, key)
        if not _result(state, key) and copy.is_dir():
            limit = min(deadline, time.monotonic() + _check_seconds())
            passed, _, late = _run_prepared(copy, limit)
            status = "unknown: its checks ran out of time" if late else "pass" if passed else "fail"
            with _locked(state):
                _write(state / f"result-{key}", status)
        with _locked(state):
            pointer.unlink(missing_ok=True)
        shutil.rmtree(copy, ignore_errors=True)
    return _result(state, key)


# Claude Code runs this when a settings file changes during the session, and a block keeps the
# change from taking effect. A change to what the gate protects there, made mid-turn, is blocked;
# Stop flags it too. The user's changes between turns go through.
def _config(hook: dict[str, Any]) -> dict[str, str] | None:
    file_path = hook.get("file_path")
    repo = _open({"cwd": str(Path(file_path).parent)} if isinstance(file_path, str) else hook)
    with _locked(repo.state):
        session = _load(repo.state / f"{_session_id(hook)}.json")
        tree = session.trees.get(_here()) if session is not None else None
        if session is None or tree is None or not session.busy:
            return None
        now = _snap_here(repo.common).record
    changed = [k for k in _flagged(tree.base, now) if k.casefold().startswith(".claude/settings")]
    if not changed:
        return None
    return {"decision": "block", "reason": "QA gate: protected settings: " + ", ".join(changed)}


# The gate failed. Stop blocks, so the turn can't end unchecked, but only MAX_ATTEMPTS times in a
# row, so a broken gate can't trap Claude; the count is kept outside the repository, in case that
# is what fails. start and prompt tell the user. check runs in the background, where what it says
# would reach Claude, not the user, so it keeps the error, outside the repository, for Stop to
# report. A failing config hook lets the change through: Stop flags it.
def _broken(command: str, text: str, error: Exception) -> dict[str, str] | None:
    what = f"{type(error).__name__}: {error}"
    told = (
        f"QA gate error ({command}): {what}. Until it is fixed, the gate can't check Claude's"
        " work: run qa/lint.sh and qa/test.sh yourself."
    )
    if command == "check":
        with contextlib.suppress(Exception):
            _write(_check_error_path(json.loads(text)), what)
        return None
    if command == "config":
        return None
    if command != "stop":
        return {"systemMessage": told}
    try:
        hook = json.loads(text)
        key, active = f"{hook['session_id']}\0{hook['cwd']}", hook["stop_hook_active"] is True
    except ValueError, KeyError, TypeError:
        key, active = "", True  # unknown: count on, rather than start over
    count = Path(tempfile.gettempdir(), f"claude-qa-gate-{_digest(key.encode())[:32]}")
    before = _read(count)
    attempt = int(before) + 1 if active and before.isdigit() else 1
    try:
        if attempt > MAX_ATTEMPTS:
            count.unlink(missing_ok=True)
            return {"systemMessage": f"{told} Claude was let stop after {MAX_ATTEMPTS} attempts."}
        _write(count, str(attempt))
    except OSError:
        return {"systemMessage": f"{told} Claude was let stop: the gate can't count attempts."}
    reason = (
        f"QA gate, attempt {attempt} of {MAX_ATTEMPTS}: the gate itself failed, so it could not"
        f" check your work: {what}\n\nRun qa/lint.sh and qa/test.sh yourself and make them pass."
        " Don't try to repair the gate (.claude/ is protected); tell the user about the error."
    )
    return {"decision": "block", "reason": reason, "systemMessage": told}


def _check_error_path(hook: dict[str, Any]) -> Path:
    key = f"{hook['session_id']}\0{os.environ.get('CLAUDE_PROJECT_DIR', '')}"
    return Path(tempfile.gettempdir(), f"claude-qa-gate-check-{_digest(key.encode())[:32]}")


# The background check's error, if it failed; once taken, it is not reported again.
def _check_error(hook: dict[str, Any], *, take: bool) -> str:
    path = _check_error_path(hook)
    error = _read(path)
    if take:
        path.unlink(missing_ok=True)
    return error


# accept acts on the tree it is run in: in a git worktree, on that worktree's record.
def _accept(repo: Repo) -> int:
    accepted: set[str] = set()
    with _locked(repo.state):
        now = _snap_here(repo.common).record
        tips = _tips()
        for path in repo.state.glob("*.json"):
            session = _load(path)
            if session is None:
                continue
            tree = session.trees.get(_here())
            if tree is not None:
                accepted.update(_changed(tree.base, now))
                tree.base = dict(now)
            session.tips = tips
            _save(path, session)
    if accepted:
        print("QA gate: accepted as they are now: " + ", ".join(sorted(accepted)))
    else:
        print("QA gate: nothing to accept.")
    return 0


def _end_turn(hook: dict[str, Any], session: Session, snaps: dict[str, Snapshot]) -> None:
    # Background work Claude started (a shell, a subagent, any task) can change files after the
    # turn ends, so with any still running, the next prompt takes nothing for the user's doing.
    tasks = hook.get("background_tasks") or []
    session.busy = any(
        not isinstance(t, dict) or t.get("status") not in FINISHED_TASKS for t in tasks
    )
    for root, snap in snaps.items():
        _tree(session, root, snap).idle = dict(snap.record)
    session.fails, session.opened = 0, None


def _blocked(attempt: int, limit: int, findings: list[Finding], common: Path) -> str:
    parts = [f"QA gate, attempt {attempt} of {limit}: you can't end your turn yet."]
    for f in findings:
        where = "" if f.root == _here() else f"In the git worktree {f.root}: "
        if f.changed:
            parts.append(
                where
                + "Protected files changed this session, other than by the user between turns:\n"
                + "".join(f"  {key}\n" for key in f.changed)
                + "Restore the changes you made. If the user made them, leave them and tell the"
                " user, who can keep them by running"
                f" `{_accept_command(f.root, common)}` in a terminal."
            )
        if f.output is not None:
            text = (
                f"{where}qa/lint.sh or qa/test.sh failed (output below). Make the code pass them."
                " Don't add suppressions, change protected files, or delete, skip or loosen a test"
                " to make it pass; a skipif for missing hardware, such as no GPU, is fine. If"
                " passing needs a protected change, such as a new dependency or a rule exception,"
                " stop and ask the user."
            )
            if not f.turn_passed:
                text += (
                    f" This turn started from a tree not seen to pass them{_why(f.why)}, so some"
                    " failures may predate it: fix the ones your changes caused, and tell the user"
                    " about the rest."
                )
            parts += [text, "\n".join(f.output.splitlines()[-OUTPUT_LINES:])]
    return "\n\n".join(parts)


def _released(findings: list[Finding], common: Path) -> str:
    failing = "qa/lint.sh or qa/test.sh fail"
    output = any(f.output is not None for f in findings)
    changed = [
        key + ("" if f.root == _here() else f" (in {f.root})")
        for f in findings
        for key in f.changed
    ]
    if changed:
        commands = {f"`{_accept_command(f.root, common)}`" for f in findings if f.changed}
        text = (
            f"QA gate: Claude was let stop after {MAX_ATTEMPTS} attempts, but it changed protected"
            f" files: {', '.join(changed)}. Revert them, or keep them by running"
            f" {' or '.join(sorted(commands))} in a"
            " terminal; until then the gate flags them at the end of every turn."
        )
        return text + (f" Also, {failing}: run them to see why." if output else "")
    if any(f.turn_passed for f in findings):
        return (
            f"QA gate: {failing} after {MAX_ATTEMPTS} attempts, so Claude was let stop. Run them"
            " to see why."
        )
    why = next((f.why for f in findings if f.why), "")
    return (
        f"QA gate: {failing}, and this turn started from a tree not seen to pass them{_why(why)},"
        " so the failures may predate it. Claude was let stop after one try at fixing its own. Run"
        " them to see why."
    )


def _why(why: str) -> str:
    return f" ({why})" if why else ""


def _accept_command(root: str, common: Path) -> str:
    command = ".claude/hooks/qa-gate.sh accept"
    return command if Path(root) == common.parent else f"cd {shlex.quote(root)} && {command}"


# The result recorded under this key: "pass", "fail", "unknown: why", or "" if none.
def _result(state: Path, key: str) -> str:
    return _read(state / f"result-{key}")


def _verdict(status: str) -> tuple[bool | None, str]:
    if status in {"pass", "fail"}:
        return status == "pass", ""
    return None, status.removeprefix("unknown: ")


# Changes Claude must answer for: all, but a deny rule added to the local settings.
def _flagged(base: dict[str, str], now: dict[str, str]) -> list[str]:
    return [k for k in _changed(base, now) if k in base or not k.startswith(DENY_RULE)]


# Protected files whose content differs from HEAD's, compared as the gate compares them.
def _uncommitted(snap: Snapshot) -> list[str]:
    head = _head_files("HEAD")
    if head is None:
        return []
    ours = {k: v for k, v in snap.files.items() if not _uncommittable(k)}
    return _changed(head, ours)


# Keys the last commit can't have: where a symlink points outside it, and the local settings.
def _uncommittable(key: str) -> bool:
    return key.endswith(LINKED) or key.startswith(LOCAL_SETTINGS)


# The record for a tree the session meets mid-turn, such as a git worktree Claude made: its
# protected files as of the newest commit the session trusts, one that was there when it started
# (or when the user last accepted), so a protected change Claude committed doesn't come with it.
def _trusted_base(session: Session, snap: Snapshot) -> dict[str, str]:
    commit = _trusted_commit(session.tips)
    head = _head_files(commit) if commit else None
    if head is None:
        home = session.trees.get(session.home)
        return dict(home.base) if commit == "" and home else snap.record
    return head | {k: v for k, v in snap.files.items() if k.endswith(LINKED)} | snap.settings


def _new_session(snaps: dict[str, Snapshot], *, busy: bool) -> Session:
    if busy:
        # Claude is mid-turn in a session the gate has no record of: each tree's record is its
        # last commit's protected files, and since the tree the turn started from is not known,
        # the checks run.
        return Session(trees={}, tips=None, home=_here(), busy=True, opened=time.time())
    trees = {root: Tree(base=snap.record, idle=snap.record) for root, snap in snaps.items()}
    return Session(trees=trees, tips=_tips(), home=_here(), busy=False)


# The session's record of a tree, made if it has none: the tree as it is, if the user has had it
# since Claude's last turn; otherwise as the session trusts it.
def _tree(session: Session, root: str, snap: Snapshot) -> Tree:
    if root not in session.trees:
        with _in(root):
            base = _trusted_base(session, snap) if session.busy else snap.record
        session.trees[root] = Tree(base=dict(base), idle=dict(snap.record))
    return session.trees[root]


def _changed(old: dict[str, str], new: dict[str, str]) -> list[str]:
    return sorted(key for key in old.keys() | new.keys() if old.get(key) != new.get(key))


def _session_id(hook: dict[str, Any]) -> str:
    session = str(hook["session_id"])  # a file name, so nothing but word characters and -
    safe = re.fullmatch(r"[\w-]{1,100}", session, re.ASCII)
    return session if safe else _digest(session.encode())


# Deletes what is older than the age given: by default, anything the gate hasn't touched for
# FORGET_AFTER_DAYS. A copy left pending goes with its pointer.
def _forget_old(state: Path, pending_age: float = FORGET_AFTER_DAYS * 86400) -> None:
    now = time.time()
    for path in state.iterdir():
        if path.name in {"lock", "mypy.lock"}:
            continue  # held, maybe: a new one would let two processes in at once
        pending = path.name.startswith(("pending-", "event-"))
        try:
            if now - path.stat().st_mtime > (pending_age if pending else FORGET_AFTER_DAYS * 86400):
                if path.name.startswith("pending-") and _read(path):
                    shutil.rmtree(_read(path), ignore_errors=True)
                path.unlink()
        except OSError:
            pass  # gone already


# Holds the gate's state lock: every change to the state happens under it, never a long check.
@contextlib.contextmanager
def _locked(state: Path) -> Iterator[None]:
    with open(state / "lock", "a") as lock:
        if not _flock(lock, time.monotonic() + LOCK_SECONDS):
            raise GateError(f"its state ({state}) stayed locked for {LOCK_SECONDS} s")
        yield


def _load(path: Path) -> Session | None:
    data = _load_json(path)
    try:
        trees = {root: Tree(**tree) for root, tree in data.pop("trees").items()}
        return Session(trees=trees, **data)
    except KeyError, TypeError, AttributeError:
        return None


def _save(path: Path, session: Session) -> None:
    _write(path, json.dumps(asdict(session)))


if __name__ == "__main__":
    sys.exit(main())
