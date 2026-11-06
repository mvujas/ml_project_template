"""Replace the template's placeholders in a repository made with GitHub's "Use this template".

.github/workflows/template-init.yml runs this once, on the new repository's first push. To run it
by hand instead, from a clone of the new repository:

    uv run --no-project .github/template/init_project.py --repo alice/graph-diff

It replaces the placeholders in every file git tracks or would add, renames src/my_project/,
removes the README's template section and deletes this folder, printing each change. The package's
docstring gets the description: on one line if it fits, else under a one-line summary. Then it
runs `uv lock` to check uv.lock against the new name, and lists what is left to do by hand. It
changes nothing if the placeholders are already gone or something is in the way, such as a name
that is not a valid package name; and if `uv lock` fails, it puts every file back, this script
included, so a run either finishes or leaves the checkout as it was.
"""

import argparse
import keyword
import re
import shutil
import subprocess
import sys
import textwrap
import tomllib
from pathlib import Path
from typing import Any

PACKAGE = "my_project"
# The project name as uv.lock records it: normalized, with - for _. A lock still holding it fails
# `uv sync --locked`.
DIST = "my-project"
DESCRIPTIONS = ("One-line description of the project.", "one-line description of the project.")
# The README's template-only section, markers included.
SECTION = re.compile(r"<!-- template:start -->.*?<!-- template:end -->\n+", re.DOTALL)
HERE = Path(".github/template")  # this script's folder, relative to the repository root
LINE_LENGTH = 100  # ruff's, in pyproject.toml
# Typographic characters ruff flags in a docstring (RUF002), and the plain ones it suggests.
PLAIN = str.maketrans({"\u2018": "'", "\u2019": "'", "\u2013": "-"})
# The name is the import name and the distribution name both. A distribution name (PEP 508) is ASCII
# letters, digits, and . _ - between them; Python identifiers allow more, such as an initial _ or
# a non-ASCII letter, which uv rejects in pyproject.toml.
DISTRIBUTION = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?", re.ASCII)


def package_name(repo_name: str) -> str:
    """Derive a package name from a repository name: ``graph-diff`` gives ``graph_diff``.

    Parameters
    ----------
    repo_name
        The repository's name, without its owner.

    Returns
    -------
    str
        The name in lowercase, with each run of characters other than a-z and 0-9 turned into
        ``_``. It may still not be a valid package name.
    """
    return re.sub(r"[^a-z0-9]+", "_", repo_name.lower())


def main(argv: list[str] | None = None) -> int:
    """Replace the placeholders in the git checkout that holds the current directory.

    Parameters
    ----------
    argv
        The command-line arguments; by default, the script's own.

    Returns
    -------
    int
        The exit status: 0 on success, 1 if a problem stopped it, in which case it changed
        nothing, or put everything back.
    """
    repo, name, description, summary = _parse_args(argv)
    try:
        root = Path(_git(Path.cwd(), "rev-parse", "--show-toplevel").strip())
    except OSError, subprocess.CalledProcessError:
        return _fail("Not in a git checkout: run this from a clone of the new repository.")
    texts = _text_files(root)
    uv = shutil.which("uv")
    problem = _in_the_way(root, name, texts, uv)
    if problem is not None:
        return _fail(problem)

    sentence = _sentence(description)
    owner, repo_name = repo.split("/")
    values = {
        PACKAGE: name,
        DIST: re.sub(r"[-_.]+", "-", name).lower(),
        "<user>/<repo>": repo,
        "<user>": owner,
        "<repo>": repo_name,
    }
    if sentence is not None:
        values[f'"""{DESCRIPTIONS[0]}"""'] = _docstring(sentence, name)  # the package's
        values |= dict.fromkeys(DESCRIPTIONS, sentence)
    new_texts = _replace(texts, values, name)

    # Everything is checked: from here on, change the files. Until `uv lock` has passed, a failure
    # puts every one back; only then does this folder go.
    locked = False
    try:
        _write(root, new_texts, name)
        locked = _lock(root, uv)
    finally:
        if not locked:
            _undo(root, texts, new_texts, name)
    if not locked:
        return 1
    if (root / HERE).is_dir():
        shutil.rmtree(root / HERE)
        print(f"deleted {HERE}/")

    if sentence is None:
        _description_left(texts, name)
    _manual_steps(root, summary)
    return 0


def _parse_args(argv: list[str] | None) -> tuple[str, str, str, Path | None]:
    parser = argparse.ArgumentParser(description="Replace the template's placeholders.")
    parser.add_argument("--repo", required=True, help="the new repository, as owner/name")
    parser.add_argument("--name", help="the package name (default: from the repository name)")
    parser.add_argument("--description", default="", help="the project's one-line description")
    parser.add_argument(
        "--summary",
        type=Path,
        help="also append what is left to do by hand to this Markdown file (the workflow passes"
        " $GITHUB_STEP_SUMMARY, so the run's page lists it)",
    )
    args = parser.parse_args(argv)
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", args.repo, re.ASCII):
        parser.error(f"--repo must be owner/name, not {args.repo!r}")
    name = args.name or package_name(args.repo.split("/")[1])
    problem = _name_problem(name)
    if problem is not None:
        given = "" if args.name else f", from the repository name {args.repo.split('/')[1]!r},"
        parser.error(
            f"{name!r}{given} is not a valid package name: {problem}. Choose one with --name."
        )
    return args.repo, name, args.description, args.summary


# Why the name cannot be the package's, or None if it can.
def _name_problem(name: str) -> str | None:
    if not name.isidentifier() or keyword.iskeyword(name):
        return "Python cannot import it"
    if not DISTRIBUTION.fullmatch(name):
        return "it must be ASCII, and start and end with a letter or digit"
    return None


# What stops the run before it changes anything, or None.
def _in_the_way(root: Path, name: str, texts: dict[str, str], uv: str | None) -> str | None:
    if not (root / "src" / PACKAGE).is_dir() and not any(_has_name(t) for t in texts.values()):
        return "No placeholders left: this repository is already initialized."
    if name != PACKAGE and (root / "src" / name).exists():
        return f"src/{name} already exists."
    if uv is None and (root / "uv.lock").is_file():
        return "uv not found, and uv.lock needs it: install it (README.md, Setup), then run again."
    return None


# The description goes into a TOML string and a docstring as is, so it must not need escaping.
def _sentence(description: str) -> str | None:
    text = " ".join(description.split())
    if '"' in text or "\\" in text:
        print('The description contains " or \\, so it is not used.')
        return None
    if not text:
        return None
    return text if text.endswith((".", "!", "?")) else text + "."


# The package's docstring, as ruff's pydocstyle rules (NumPy convention) want it: the description
# alone if it fits on one line, ends with a period and doesn't start with "This"; otherwise a
# one-line summary, then the description wrapped below it.
def _docstring(sentence: str, name: str) -> str:
    text = sentence.translate(PLAIN)
    one_line = f'"""{text}"""'
    if (
        len(one_line) <= LINE_LENGTH
        and text.endswith(".")
        and not re.match(r"this\b", text, re.IGNORECASE)
    ):
        return one_line
    body = textwrap.fill(text, LINE_LENGTH, break_on_hyphens=False)
    return f'"""The {name} package.\n\n{body}\n"""'


# What `git add -A` would commit: tracked files, and new files git does not ignore. Binary files,
# symlinks, .git/ and this folder are left out.
def _text_files(root: Path) -> dict[str, str]:
    listed = _git(root, "ls-files", "-z", "--cached", "--others", "--exclude-standard")
    texts = {}
    for rel in sorted(set(listed.split("\0")) - {""}):
        path = root / rel
        if ".git" in Path(rel).parts or Path(rel).is_relative_to(HERE):
            continue
        if path.is_symlink() or not path.is_file():
            continue
        try:
            text = path.read_bytes().decode("utf-8")
        except UnicodeDecodeError:
            continue
        if "\0" not in text:
            texts[rel] = text
    return texts


# One pass, so no replacement is itself replaced. Where placeholders overlap, the longer one is
# listed first and wins.
def _replace(texts: dict[str, str], values: dict[str, str], name: str) -> dict[str, str]:
    pattern = re.compile("|".join(map(re.escape, values)))
    new_texts = {}
    for rel, text in texts.items():
        new = SECTION.sub("", text) if rel == "README.md" else text
        removed = ", template section removed" if new != text else ""
        new, count = pattern.subn(lambda m: values[m.group()], new)
        if new != text:
            new_texts[rel] = new
            print(f"{_after_rename(rel, name)}: placeholders replaced: {count}{removed}")
    return new_texts


def _has_name(text: str) -> bool:
    return PACKAGE in text or DIST in text


def _has_description(text: str) -> bool:
    return any(d in text for d in DESCRIPTIONS)


# Every change the run makes but one: the new texts, and src/'s new name. This folder goes last.
def _write(root: Path, new_texts: dict[str, str], name: str) -> None:
    for rel, new in new_texts.items():
        (root / rel).write_bytes(new.encode("utf-8"))  # bytes: line endings stay as they were
    if name != PACKAGE and (root / "src" / PACKAGE).is_dir():
        (root / "src" / PACKAGE).rename(root / "src" / name)
        print(f"renamed src/{PACKAGE}/ to src/{name}/")


# Puts back what _write changed, as much of it as it got to: src/'s old name, then each file's
# old content, which texts holds as read.
def _undo(root: Path, texts: dict[str, str], new_texts: dict[str, str], name: str) -> None:
    if name != PACKAGE and (root / "src" / name).is_dir() and not (root / "src" / PACKAGE).exists():
        (root / "src" / name).rename(root / "src" / PACKAGE)
    for rel in new_texts:
        (root / rel).write_bytes(texts[rel].encode("utf-8"))
    print("init_project.py: every change is undone.", file=sys.stderr)


# The new name is already written into uv.lock; `uv lock` checks the lock agrees with
# pyproject.toml, and redoes it if not. Without a uv.lock there is nothing to check.
def _lock(root: Path, uv: str | None) -> bool:
    if uv is None or not (root / "uv.lock").is_file():
        return True
    sys.stdout.flush()  # so uv's output comes after ours, not before
    if subprocess.run([uv, "lock"], cwd=root, check=False).returncode != 0:
        _fail("uv lock failed: fix the problem above, then run this again.")
        return False
    print("uv.lock: checked by uv lock")
    return True


def _description_left(texts: dict[str, str], name: str) -> None:
    left = [_after_rename(rel, name) for rel, text in texts.items() if _has_description(text)]
    print(f"The description is still {DESCRIPTIONS[0]!r}. Replace it in: {', '.join(left)}")


# What no placeholder covers, with the values the template came with, read from the files. The
# README's list of it goes with the template section, so this is where a new project sees it.
def _manual_steps(root: Path, summary: Path | None) -> None:
    project = _toml(root / "pyproject.toml").get("project", {})
    authors = ", ".join(str(a.get("name", "?")) for a in project.get("authors", [])) or "?"
    try:
        python = (root / ".python-version").read_text().strip()
    except OSError:
        python = "?"
    steps = [
        f"Author and license, {authors} and {project.get('license', '?')} as the template has"
        " them: pyproject.toml (authors, license), LICENSE (the copyright line, year included),"
        " CITATION.cff (authors, license)",
        f"Version, {project.get('version', '?')}: pyproject.toml (version), CITATION.cff (version)",
        f"Python version, {python}: .python-version, pyproject.toml (requires-python,"
        " [tool.mypy] python_version, [tool.pylint.main] py-version), then `uv lock`; README.md"
        " and .claude/CLAUDE.md",
        "Each clone: set it up as README.md's Setup says, including the git hooks"
        " (`git config core.hooksPath .githooks`), which a clone does not turn on",
        ".github/workflows/template-init.yml: delete it if you like; it does nothing once it has"
        " run",
    ]
    print("Left for you to do by hand:", *steps, sep="\n  - ")
    if summary is not None:
        with summary.open("a", encoding="utf-8") as f:
            f.write("## Left for you to do by hand\n\n" + "".join(f"- {s}\n" for s in steps))


def _toml(path: Path) -> dict[str, Any]:
    try:
        return tomllib.loads(path.read_text(encoding="utf-8"))
    except OSError, tomllib.TOMLDecodeError:
        return {}


def _after_rename(rel: str, name: str) -> str:
    prefix = f"src/{PACKAGE}/"
    return f"src/{name}/{rel.removeprefix(prefix)}" if rel.startswith(prefix) else rel


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, capture_output=True, text=True, check=True
    ).stdout


def _fail(message: str) -> int:
    print(f"init_project.py: {message}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
