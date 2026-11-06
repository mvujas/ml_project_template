"""The QA gate's view of a working tree, for qa_gate.py, which imports what it needs from here.

How the tree looks: its files' content digests, cached by stat; the protected files, and the git
settings that decide what the checks see. How it is checked: copied into a temporary directory
(without __pycache__, symlinks to files outside it replaced by those files), and the checks run in
the copy, under a time limit. The helpers are the gate's own, private to it, so they keep their
leading underscores here: the gate is split in two only to keep each file a readable size.
"""

import contextlib
import fcntl
import hashlib
import json
import os
import re
import shutil
import signal
import stat
import subprocess
import tempfile
import time
import tomllib
from collections.abc import Iterator
from pathlib import Path
from typing import IO, Any, NamedTuple

# Protected: QA and tool configuration, hooks, CI, agent instructions. Keep these, the Edit deny
# rules in .claude/settings.json and the list in .claude/CLAUDE.md in step. Only files git sees
# count, as for the checks: git ignores Claude Code's worktrees (.claude/worktrees/). Names and
# directories match in any case: on a case-insensitive file system (macOS's, by default), a new
# claude.md is CLAUDE.md.
PROTECTED_DIRS = (".claude/", ".githooks/", ".github/", "qa/")
PROTECTED_NAMES = frozenset(
    {
        "setup.cfg",
        "setup.py",
        "tox.ini",
        "pytest.ini",
        ".pytest.ini",
        "pytest.toml",
        ".pytest.toml",
        "mypy.ini",
        ".mypy.ini",
        "ruff.toml",
        ".ruff.toml",
        ".pylintrc",
        "pylintrc",
        "pylintrc.toml",
        ".pylintrc.toml",
        ".importlinter",
        ".gitattributes",
        "uv.lock",
        "CLAUDE.md",
        "CLAUDE.local.md",
        "AGENTS.md",
    }
)
FOLDED_DIRS = tuple(d.casefold() for d in PROTECTED_DIRS)
FOLDED_NAMES = frozenset(n.casefold() for n in PROTECTED_NAMES | {"pyproject.toml"})
WORKTREES = ".claude/worktrees/"
# Claude Code writes this file itself when the user allows a command for good, so only its settings
# that switch guardrails off count: hooks, environment variables, the permission mode, and deny
# rules taken away (one added only narrows what Claude may do).
LOCAL_SETTINGS = ".claude/settings.local.json"
LOCAL_KEYS = ("disableAllHooks", "hooks", "env")
DENY_RULE = f"{LOCAL_SETTINGS} [permissions.deny] "
LINKED = " (what it links to)"
# Git settings that decide which files the checks see, and whether the git hooks run.
GIT_CONFIG = {
    "core.hookspath": "core.hooksPath",
    "core.excludesfile": "core.excludesFile",
    "core.attributesfile": "core.attributesFile",
}
# The checks run on a copy of the tree. One with more than this in files isn't copied: the prompt
# records it as unknown (a turn starting from it gets one try at failures), and Stop checks it in
# place, with caches of its own, then makes sure nothing changed while the checks ran.
COPY_LIMIT = 100 * 2**20
# In seconds. Claude Code gives Stop 900 (.claude/settings.json), and a hook it stops blocks
# nothing, so the gate stops its own checks first: lint and tests together get this long (and a
# whole Stop gets STOP_SECONDS, in qa_gate.py). QA_GATE_CHECK_SECONDS can lower it, for tests, never
# raise it.
CHECK_SECONDS = 600
# A file changed less than this long ago (in ns) can change again without its stat changing, on a
# file system with coarse timestamps, so its stat is not cached: it is read again next time.
RACY_NS = 2 * 10**9


class GateError(Exception):
    """Git failed, so the gate can't see the working tree."""


class Snapshot(NamedTuple):
    """A working tree as the gate sees it."""

    tree: str  # changes with every file the checks see (by content) and with git's settings
    files: dict[str, str]  # digest of each protected file, or protected part of one, by content
    settings: dict[str, str]  # digest of each git setting in GIT_CONFIG, and of the files it names
    qa: str  # digest of qa/'s files, for the environment's fingerprint

    @property
    def record(self) -> dict[str, str]:
        """Everything protected, as a record keeps it."""
        return self.files | self.settings


class Plan(NamedTuple):
    """How to run the checks."""

    files: Path | None  # the files to lint, NUL-separated; None for those git lists
    lint_env: dict[str, str]
    test_env: dict[str, str]
    # Held while lint runs: mypy runs that share a cache can crash each other.
    lock: Path | None


# The checks of a copy _prepare made, in it. Returns whether they passed, their output, and whether
# they ran out of time.
def _run_prepared(copy: Path, deadline: float) -> tuple[bool, str, bool]:
    info = json.loads((copy / "info.json").read_text())
    # Bytecode in a cache every copy's checks share, so the dependencies' is compiled once. A
    # copy's own files have a path no other copy had, so no .pyc can stand in for a changed one;
    # theirs goes with the copy.
    pycache = Path(info["pycache"])
    test_env = os.environ | {"PYTHONPYCACHEPREFIX": str(pycache)}
    # As the pre-commit hook runs qa/lint.sh in its copy: git's settings from this repository, and
    # a mypy cache that outlives the copy, so third-party modules stay fast. The copy's new path
    # makes mypy check the project's own files afresh.
    lint_env = test_env | {
        "GIT_DIR": info["git_dir"],
        "GIT_WORK_TREE": ".",
        "MYPY_CACHE_DIR": info["mypy_cache"],
    }
    plan = Plan(copy / "files", lint_env, test_env, Path(info["mypy_lock"]))
    try:
        return _run_checks(copy / "tree", deadline, plan)
    finally:
        _forget_copies(pycache, copy)


# Drops the bytecode of this copy's files from the shared cache, and of any copy gone already (its
# gate stopped before it could).
def _forget_copies(pycache: Path, copy: Path) -> None:
    for place in {copy, copy.resolve()}:
        shutil.rmtree(pycache / place.relative_to(place.anchor), ignore_errors=True)
        mirror = pycache / place.parent.relative_to(place.anchor)
        for stale in mirror.glob("qa-gate-*"):
            if not (place.parent / stale.name).exists():
                shutil.rmtree(stale, ignore_errors=True)


# A tree too big to copy is checked where it is, with caches of its own, which start cold.
def _run_in_place(deadline: float) -> tuple[bool, str, bool]:
    with tempfile.TemporaryDirectory(prefix="qa-gate-") as tmp:
        test_env = os.environ | {"PYTHONPYCACHEPREFIX": str(Path(tmp, "pycache"))}
        lint_env = test_env | {"MYPY_CACHE_DIR": str(Path(tmp, "mypy"))}
        return _run_checks(Path.cwd(), deadline, Plan(None, lint_env, test_env, None))


def _run_checks(where: Path, deadline: float, plan: Plan) -> tuple[bool, str, bool]:
    passed, output, late = True, "", False
    lint = ["qa/lint.sh", *([str(plan.files)] if plan.files else [])]
    for command, env in ((lint, plan.lint_env), (["qa/test.sh"], plan.test_env)):  # both always
        code, text = None, ""
        with contextlib.ExitStack() as stack:
            lock = plan.lock if command is lint else None
            if lock is None or _flock(stack.enter_context(open(lock, "a")), deadline):
                code, text = _run(command, where, env, deadline)
        if code is None:
            late = True
            text += (
                f"\n{command[0]} did not finish in time, so the gate stopped it: the checks get"
                f" {_check_seconds():.0f} s together.\n"
            )
        passed = passed and code == 0
        output += text
    return passed, output, late


# Runs one check in a process group of its own, so that on overrun all of it stops. Returns its
# exit status, None if it ran out of time, and its output.
def _run(
    command: list[str], where: Path, env: dict[str, str], deadline: float
) -> tuple[int | None, str]:
    if deadline <= time.monotonic():
        return None, ""
    with tempfile.TemporaryFile() as out:  # a file, not a pipe: no child left behind can hold it
        try:
            run = subprocess.Popen(
                command,
                cwd=where,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=out,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        except OSError as e:  # deleted, say: a failure, not a reason to let Claude stop
            return 1, f"{command[0]}: {e}\n"
        code: int | None
        try:
            code = run.wait(timeout=deadline - time.monotonic())
        except subprocess.TimeoutExpired:
            code = None
            with contextlib.suppress(ProcessLookupError):
                os.killpg(run.pid, signal.SIGTERM)
                with contextlib.suppress(subprocess.TimeoutExpired):
                    run.wait(timeout=5)
                os.killpg(run.pid, signal.SIGKILL)
            run.wait()
        out.seek(0)
        return code, out.read().decode(errors="replace")


def _check_seconds() -> float:
    try:
        wanted = float(os.environ.get("QA_GATE_CHECK_SECONDS", CHECK_SECONDS))
    except ValueError:
        wanted = CHECK_SECONDS
    return max(1.0, min(wanted, CHECK_SECONDS))


# A result holds for this tree checked in this environment.
def _key(tree: str, environment: str) -> str:
    return _digest(f"{tree}\0{environment}".encode())


# What decides the checks' result besides the tree: the .venv they run with (its Python, and the
# distributions installed in it, by name and version) and qa/'s scripts.
def _environment(snap: Snapshot, common: Path) -> str:
    venv = _venv(common)
    parts = [str((venv / "bin" / "python").resolve()), _read(venv / "pyvenv.cfg"), snap.qa]
    parts += sorted(p.name for p in venv.glob("lib/python*/site-packages/*.dist-info"))
    return _digest("\0".join(parts).encode(errors="surrogateescape"))


# This tree's .venv, or the main checkout's, as qa/venv.sh finds it.
def _venv(common: Path) -> Path:
    return Path(".venv") if Path(".venv").is_dir() else common.parent / ".venv"


# Copies the tree, as the checks see it, into a new temporary directory, for _run_prepared. Returns
# the directory and the copy's tree digest; None if the tree is too big to copy.
def _prepare(snap: Snapshot, common: Path) -> tuple[Path, str] | None:
    paths, hidden = _listed(), _hidden()
    if sum(os.lstat(rel).st_size for rel in paths + hidden if Path(rel).is_file()) > COPY_LIMIT:
        return None
    git_dir = Path(os.fsdecode(_git("rev-parse", "--absolute-git-dir").strip()))
    copy = Path(tempfile.mkdtemp(prefix="qa-gate-"))
    try:
        tree = _copy(sorted(paths + hidden), copy / "tree", snap.settings)
        with contextlib.suppress(FileExistsError):
            (copy / "tree" / ".venv").symlink_to(_venv(common).resolve())
        (copy / "files").write_bytes(b"".join(os.fsencode(rel) + b"\0" for rel in paths))
        info = {
            "git_dir": str(git_dir),
            "mypy_cache": str(Path(".mypy_cache", "qa-gate").resolve()),
            "mypy_lock": str(git_dir / "claude-qa" / "mypy.lock"),
            "pycache": str(common / "claude-qa" / "pycache"),
        }
        (copy / "info.json").write_text(json.dumps(info))
    except BaseException:
        shutil.rmtree(copy, ignore_errors=True)
        raise
    return copy, tree


# Copies the files into dest, keeping their modes, and returns the copy's tree digest, from the
# very bytes copied. A symlink to a file outside what is copied becomes a copy of that file, so the
# copy can't change under the checks.
def _copy(paths: list[str], dest: Path, settings: dict[str, str]) -> str:
    listed, root = set(paths), Path.cwd().resolve()
    entries = {}
    for rel in paths:
        target = dest / rel
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            s = os.lstat(rel)
            if stat.S_ISLNK(s.st_mode):
                entries[rel] = _fingerprint(rel)
                resolved = Path(rel).resolve()
                inside = resolved.relative_to(root) if resolved.is_relative_to(root) else None
                if (inside and inside.as_posix() in listed) or not resolved.is_file():
                    target.symlink_to(Path(rel).readlink())
                else:
                    shutil.copyfile(resolved, target)
            elif stat.S_ISREG(s.st_mode):
                entries[rel] = [
                    "",
                    "exec" if s.st_mode & 0o111 else "file",
                    _copy_file(rel, target),
                ]
                target.chmod(stat.S_IMODE(s.st_mode))
            else:
                target.mkdir()  # a submodule, say: there, but not checked
                entries[rel] = ["", "other", ""]
        except OSError:  # gone since it was listed: missing from the copy too
            entries[rel] = ["", "missing", ""]
    return _tree_digest(settings, entries)


def _copy_file(source: str, target: Path) -> str:
    digest = hashlib.sha256()
    with open(source, "rb") as f, open(target, "wb") as out:
        while chunk := f.read(1 << 20):
            digest.update(chunk)
            out.write(chunk)
    return digest.hexdigest()


# Files are fingerprinted by content, so touching a file, saving it unchanged or cloning the
# repository afresh leaves the tree as it was. Stat is the fast path: a file is read only when its
# stat differs from the one cached with its digest, so a large untracked file costs a stat, not a
# read, until it changes. Protected files are compared by content too, read from disk: the index
# can be told to ignore changes.
def _snapshot(cache: Path, common: Path) -> Snapshot:
    paths = sorted(_listed() + _hidden())
    settings = _git_settings(common)
    data = _load_json(cache / "snapshot")
    known = data.get("entries")
    known = known if isinstance(known, dict) else {}
    entries: dict[str, list[str]] = {}
    for rel in paths:
        entry = known.get(rel)
        stat_key = _stat_key(rel)
        entries[rel] = entry if stat_key and entry and entry[0] == stat_key else _fingerprint(rel)
    tree = _tree_digest(settings, entries)
    # The protected files' digests change only with the tree, so the last ones can be reused.
    files: dict[str, str] = data["files"] if data.get("tree") == tree else {}
    if data.get("tree") != tree:
        listed = set(paths)
        for rel in paths:
            if _is_watched(rel):
                files |= _file_digests(rel, listed)
    if data.get("tree") != tree or entries != known:
        _write(cache / "snapshot", json.dumps({"tree": tree, "files": files, "entries": entries}))
    qa = _dumps({rel: entries[rel][1:] for rel in paths if rel.startswith("qa/")})
    # Read every time: git may ignore it, and then the tree's digest doesn't change with it.
    return Snapshot(tree, files | _local_settings(), settings, _digest(qa))


def _snap_here(common: Path) -> Snapshot:
    git_dir = Path(os.fsdecode(_git("rev-parse", "--absolute-git-dir").strip()))
    (git_dir / "claude-qa").mkdir(exist_ok=True)
    return _snapshot(git_dir / "claude-qa", common)


# Every working tree of the repository, by root: the current one, and each other worktree.
def _snap_all(common: Path) -> dict[str, Snapshot]:
    snaps = {_here(): _snap_here(common)}
    out = _git("worktree", "list", "--porcelain", "-z")
    for record in out.split(b"\0\0"):
        lines = [line.partition(b" ") for line in record.strip(b"\0").split(b"\0")]
        kinds = {kind for kind, _, _ in lines}
        if lines[0][0] != b"worktree" or kinds & {b"bare", b"prunable"}:
            continue
        root = str(Path(os.fsdecode(lines[0][2])).resolve())
        if root not in snaps:
            with contextlib.suppress(OSError, GateError), _in(root):  # gone meanwhile
                snaps[root] = _snap_here(common)
    return snaps


@contextlib.contextmanager
def _in(root: str) -> Iterator[None]:
    here = Path.cwd()
    os.chdir(root)
    try:
        yield
    finally:
        os.chdir(here)


def _here() -> str:
    return str(Path.cwd().resolve())


# What the checks see: tracked files, and new files git does not ignore; no bytecode.
def _listed() -> list[str]:
    listed = _git("ls-files", "-z", "--cached", "--others", "--exclude-standard").split(b"\0")
    paths = {os.fsdecode(p) for p in listed if p}
    return sorted(p for p in paths if "__pycache__" not in p.split("/"))


# Code git ignores in the folders that hold code, as qa/lint.sh's "ignored" check finds it: no
# check reads it, but Python imports it and pytest runs it, and the lint fails on it. So it counts
# in the tree's digest, and the copy holds it, for that check to find. Jupyter's checkpoints aside.
def _hidden() -> list[str]:
    args = ("ls-files", "-z", "--others", "--ignored", "--exclude-standard", "--")
    out = _git(*args, "src", "tests", "scripts", "notebooks").split(b"\0")
    paths = {os.fsdecode(p) for p in out if p}
    return sorted(
        p
        for p in paths
        if p.endswith((".py", ".pyi", ".ipynb")) and ".ipynb_checkpoints" not in p.split("/")
    )


def _tree_digest(settings: dict[str, str], entries: dict[str, list[str]]) -> str:
    tree = hashlib.sha256(_dumps(settings))
    for rel in sorted(entries):
        _, kind, digest = entries[rel]
        tree.update(f"{rel}\0{kind}\0{digest}\0".encode(errors="surrogateescape"))
    return tree.hexdigest()


# A file's stat, as the cache keeps it; "" if it is missing, or changed too recently to trust.
def _stat_key(path: str) -> str:
    try:
        s = os.lstat(path)
    except OSError:
        return ""
    if time.time_ns() - max(s.st_mtime_ns, s.st_ctime_ns) < RACY_NS:
        return ""
    return f"{s.st_mode} {s.st_size} {s.st_mtime_ns} {s.st_ctime_ns} {s.st_ino}"


# A file's stat key, kind and content digest. The stat comes first: if the file changes while it
# is read, the next look finds a different stat and reads it again. A symlink counts by where it
# points and by the content there, which the tools read; its stat doesn't change with that content,
# so it is never cached.
def _fingerprint(path: str) -> list[str]:
    stat_key = _stat_key(path)
    try:
        s = os.lstat(path)
        if stat.S_ISLNK(s.st_mode):
            content = b""
            if Path(path).is_file():
                with open(path, "rb") as f:
                    content = hashlib.file_digest(f, "sha256").digest()
            return ["", "link", _digest(os.fsencode(Path(path).readlink()) + b"\0" + content)]
        if not stat.S_ISREG(s.st_mode):
            return [stat_key, "other", ""]
        with open(path, "rb") as f:
            digest = hashlib.file_digest(f, "sha256").hexdigest()
    except OSError:
        return ["", "missing", ""]
    return [stat_key, "exec" if s.st_mode & 0o111 else "file", digest]


def _is_watched(rel: str) -> bool:
    folded = rel.casefold()
    if folded.startswith(WORKTREES) or folded == LOCAL_SETTINGS:
        return False
    return folded.startswith(FOLDED_DIRS) or folded.rpartition("/")[2] in FOLDED_NAMES


def _file_digests(rel: str, listed: set[str]) -> dict[str, str]:
    path = Path(rel)
    try:
        s = os.lstat(rel)
        if stat.S_ISLNK(s.st_mode):
            return _link_digests(rel, os.fsencode(path.readlink())) | _target_digests(rel, listed)
        if not stat.S_ISREG(s.st_mode):
            return {rel: f"not a file ({stat.S_IFMT(s.st_mode):o})"}
        data = path.read_bytes()
    except OSError:
        return {}  # deleted: missing, so it differs from a record that has it
    return _digests(rel, data, executable=bool(s.st_mode & 0o111))


# A symlink (AGENTS.md -> .claude/CLAUDE.md, say) counts by where it points, as git stores it, so
# it compares equal to the last commit's. Where it points is spelled as Path.readlink gives it,
# which drops a "./" or a trailing "/".
def _link_digests(rel: str, target: bytes) -> dict[str, str]:
    return {rel: _digest(b"symlink to " + os.fsencode(Path(os.fsdecode(target))))}


# What a protected symlink points to counts too, unless that is a protected file the gate watches
# on its own. The last commit doesn't hold it, so it isn't compared with that.
def _target_digests(rel: str, listed: set[str]) -> dict[str, str]:
    target, root = Path(rel).resolve(), Path.cwd().resolve()
    if target.is_relative_to(root):
        inside = target.relative_to(root).as_posix()
        if inside in listed and _is_watched(inside):
            return {}
    try:
        data = target.read_bytes() if target.is_file() else b"not a file"
    except OSError:
        data = b"missing"
    return {rel + LINKED: _digest(data)}


# pyproject.toml and uv.lock are protected in part, where they configure or pin the QA tools.
# The rest is the user's to approve: `uv add` (which asks) changes [project], and the project's
# own entries in uv.lock. Other files count with their executable bit: without it, git skips a hook.
def _digests(rel: str, data: bytes, *, executable: bool) -> dict[str, str]:
    name = rel.rpartition("/")[2].casefold()
    if name == "pyproject.toml" and not rel.casefold().startswith(FOLDED_DIRS):
        return _pyproject_digests(rel, data)
    if name == "uv.lock":
        return {f"{rel} (pins of the dependency groups)": _lock_digest(data)}
    return {rel: _digest(data) + (" executable" if executable else "")}


def _pyproject_digests(rel: str, data: bytes) -> dict[str, str]:
    try:
        doc = tomllib.loads(data.decode())
    except UnicodeDecodeError, tomllib.TOMLDecodeError:
        return {f"{rel} (not valid TOML)": _digest(data)}
    parts: dict[str, Any] = {k: doc[k] for k in ("build-system", "dependency-groups") if k in doc}
    tool = doc.get("tool", {})
    parts |= {f"tool.{k}": v for k, v in tool.items()} if isinstance(tool, dict) else {"tool": tool}
    return {f"{rel} [{key}]": _digest(_dumps(value)) for key, value in parts.items()}


# The packages the dependency groups need, with what those need in turn, as uv.lock pins them.
def _lock_digest(data: bytes) -> str:
    try:
        lock = tomllib.loads(data.decode())
    except UnicodeDecodeError, tomllib.TOMLDecodeError:
        return _digest(data)
    packages: dict[str, list[dict[str, Any]]] = {}
    for package in lock.get("package", []):
        packages.setdefault(package.get("name", ""), []).append(package)
    # The project itself, and any workspace members: not pinned, so not followed.
    local = {"editable", "virtual"}
    projects = [p for ps in packages.values() for p in ps if local & {*p.get("source", {})}]
    groups = [
        [p.get("dev-dependencies"), p.get("metadata", {}).get("requires-dev")] for p in projects
    ]
    todo = [d["name"] for p in projects for g in p.get("dev-dependencies", {}).values() for d in g]
    needed = {p["name"] for p in projects}
    pins = []
    while todo:
        name = todo.pop()
        if name not in needed:
            needed.add(name)
            for package in packages.get(name, []):
                pins.append(package)
                todo += [d["name"] for d in package.get("dependencies", [])]
                extras = package.get("optional-dependencies", {}).values()
                todo += [d["name"] for extra in extras for d in extra]
    return _digest(_dumps([groups, sorted(pins, key=_dumps)]))


# The guardrails .claude/settings.local.json could switch off, as they are now.
def _local_settings() -> dict[str, str]:
    try:
        data = Path(LOCAL_SETTINGS).read_bytes()
    except OSError:
        return {}
    try:
        doc = json.loads(data)
    except ValueError:
        doc = None
    if not isinstance(doc, dict):
        return {f"{LOCAL_SETTINGS} (not a JSON object)": _digest(data)}
    found = {f"{LOCAL_SETTINGS} [{k}]": _digest(_dumps(doc[k])) for k in LOCAL_KEYS if k in doc}
    permissions = doc.get("permissions", {})
    if not isinstance(permissions, dict) or not isinstance(permissions.get("deny", []), list):
        return found | {f"{LOCAL_SETTINGS} [permissions]": _digest(_dumps(permissions))}
    if "defaultMode" in permissions:
        mode = _dumps(permissions["defaultMode"])
        found[f"{LOCAL_SETTINGS} [permissions.defaultMode]"] = _digest(mode)
    return found | {f"{DENY_RULE}{rule}": "a deny rule" for rule in permissions.get("deny", [])}


# The git settings, and the contents of the files they name: the excludes and attributes files,
# global or configured, and the repository's own in .git/info.
def _git_settings(common: Path) -> dict[str, str]:
    settings = {}
    names = "|".join(re.escape(name) for name in GIT_CONFIG)
    home = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config", "git")
    files = {"core.excludesfile": home / "ignore", "core.attributesfile": home / "attributes"}
    config = _git("config", "--type=path", "--get-regexp", f"^({names})$", check=False)
    for line in os.fsdecode(config).split("\n"):
        key, _, value = line.partition(" ")
        if key:
            settings[f"git config {GIT_CONFIG.get(key, key)}"] = _digest(value.encode())
        if key in files:
            files[key] = Path(value)
    paths = [common / "info" / "exclude", common / "info" / "attributes", *files.values()]
    for path in paths:
        with contextlib.suppress(OSError):  # missing: absent, unlike in a record that has it
            key = f".git/info/{path.name}" if path.parent == common / "info" else str(path)
            settings[key] = _digest(path.read_bytes())
    return settings


# The protected files as a commit has them, digested as the gate digests them; None if there is
# no such commit, as before the first.
def _head_files(commit: str) -> dict[str, str] | None:
    if not _git("rev-parse", "-q", "--verify", f"{commit}^{{commit}}", check=False):
        return None
    blobs, modes = {}, {}
    for entry in _git("ls-tree", "-r", "-z", commit).split(b"\0"):
        meta, _, name = entry.partition(b"\t")  # mode, type, object id; then the path
        if meta.split(b" ")[1:2] == [b"blob"] and _is_watched(os.fsdecode(name)):
            blobs[os.fsdecode(name)] = meta.split(b" ")[2]
            modes[os.fsdecode(name)] = meta.split(b" ")[0]
    out = _git("cat-file", "--batch", stdin=b"".join(oid + b"\n" for oid in blobs.values()))
    head: dict[str, str] = {}
    for rel in blobs:
        header, _, out = out.partition(b"\n")
        size = int(header.split(b" ")[2])
        if modes[rel] == b"120000":  # a symlink: the blob holds where it points
            head |= _link_digests(rel, out[:size])
        else:
            head |= _digests(rel, out[:size], executable=modes[rel] == b"100755")
        out = out[size + 1 :]
    return head


# Every commit a ref or a worktree's HEAD points to: what the user has, as a session starts.
def _tips() -> list[str]:
    refs = _git("for-each-ref", "--format=%(objectname)", check=False).split()
    out = _git("worktree", "list", "--porcelain", "-z", check=False).split(b"\0")
    heads = [line.removeprefix(b"HEAD ") for line in out if line.startswith(b"HEAD ")]
    return sorted({os.fsdecode(oid) for oid in refs + heads})


# HEAD, if the session trusts it, or descends from one it trusts; else the one trusted commit it
# descends from; "" if there are several, or none.
def _trusted_commit(tips: list[str] | None) -> str:
    if tips is None or not _git("rev-parse", "-q", "--verify", "HEAD^{commit}", check=False):
        return "HEAD"
    try:
        new = _git(
            "rev-list",
            "--boundary",
            "--stdin",
            stdin=b"HEAD\n" + b"".join(b"^" + tip.encode() + b"\n" for tip in tips),
        ).split()
    except GateError:
        return ""  # can't tell: trust none
    boundary = [oid[1:].decode() for oid in new if oid.startswith(b"-")]
    if not new:
        return "HEAD"
    return boundary[0] if len(boundary) == 1 else ""


# Takes an exclusive lock on the file, waiting until the deadline at most. Returns whether it did.
def _flock(file: IO[str], deadline: float) -> bool:
    while True:
        try:
            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.05)
        else:
            return True


def _load_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text())
    except OSError, ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _read(path: Path) -> str:
    try:
        return path.read_text().strip()
    except OSError:
        return ""


# Write a whole new file, then rename it into place, so a reader never sees half of one.
def _write(path: Path, text: str) -> None:
    new = path.with_name(f"{path.name}.{os.getpid()}")
    new.write_text(text)
    new.replace(path)


def _dumps(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, default=str).encode()


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _git(*args: str, check: bool = True, stdin: bytes | None = None) -> bytes:
    run = subprocess.run(["git", *args], input=stdin, capture_output=True, check=False)
    if check and run.returncode:
        raise GateError(f"git {args[0]} failed: {run.stderr.decode(errors='replace').strip()}")
    return run.stdout if run.returncode == 0 else b""
