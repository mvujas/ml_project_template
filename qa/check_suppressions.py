"""Find inline suppressions and skipped tests in Python files and notebooks. qa/lint.sh runs this.

    python qa/check_suppressions.py LIST

LIST holds the files to check, NUL-separated; files other than .py, .pyi and .ipynb are skipped.
Prints ``path:line: what`` for each one found (``path:cell N:line: what`` in a notebook) and exits
1 if there is any.

Inline suppressions are not allowed: an exception to a rule belongs in the tool configuration,
where maintainers review it, not next to the code that wants it. Only real comments count, read
with tokenize, so a string or docstring that mentions ``# noqa`` is fine. A pragma counts anywhere
in a comment, not just at its start, since pylint and others read it there too. The
``no_type_check`` decorator counts as well: it turns mypy off for a whole function or class.

Nor may a test be skipped, xfailed or left out of the run to make it pass. These are found in the
syntax tree, under any name they were imported as: pytest's skip and xfail, as markers or calls;
unittest's skip decorators, expectedFailure, SkipTest and skipTest; a marker added by name ("skip",
"xfail"); a skipif that always skips; collect_ignore and collect_ignore_glob in a conftest.py; a
pytest_ignore_collect hook; and a pytest_collection_modifyitems hook that drops tests (reordering
them is fine). Allowed: pytest.mark.skipif, to skip for missing hardware such as a GPU, and
pytest.importorskip, for a missing optional package.
"""

import ast
import io
import json
import os
import re
import sys
import tokenize
from collections.abc import Iterator
from pathlib import Path

PRAGMA = re.compile(
    r"\bnoqa\b|\btype:\s*ignore\b|\b(?:pylint|ruff|mypy|pyright):"
    r"|\bisort:\s*(?:skip_file|skip|off)\b",
    re.IGNORECASE,
)
NO_TYPE_CHECK = frozenset({"no_type_check", "no_type_check_decorator"})
# What skips or xfails a test, by its full name: a name imported from these modules counts too.
SKIPS = frozenset(
    {"pytest.skip", "pytest.xfail", "pytest.mark.skip", "pytest.mark.xfail"}
    | {f"_pytest.outcomes.{name}" for name in ("skip", "xfail", "Skipped", "XFailed")}
    | {
        f"{module}.{name}"
        for module in ("unittest", "unittest.case")
        for name in ("skip", "skipIf", "skipUnless", "expectedFailure", "SkipTest")
    }
)
COLLECT_IGNORE = frozenset({"collect_ignore", "collect_ignore_glob"})
SKIP_MARKS = frozenset({"skip", "xfail"})
# The kinds of finding, each with its own advice.
SUPPRESSION, SKIP = "suppression", "skip"
# IPython magics and shell escapes: not Python, so a notebook cell is parsed without them.
MAGIC = re.compile(r"^\s*[%!]")


def main(argv: list[str] | None = None) -> int:
    """Check the files LIST names, and print each inline suppression found.

    Parameters
    ----------
    argv
        The command-line arguments, without the program name: the path of LIST. By default, the
        script's own.

    Returns
    -------
    int
        The exit status: 0 if there are none (or no files at all), 1 otherwise.
    """
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1:
        print("usage: check_suppressions.py LIST", file=sys.stderr)
        return 2
    found: set[str] = set()  # the kinds found
    # One process reads every file, however many: no batches whose results could be lost.
    for raw in Path(args[0]).read_bytes().split(b"\0"):
        path = os.fsdecode(raw)
        for where, what, kind in _check(path):
            print(f"{path}:{where}: {what}")
            found.add(kind)
    if SUPPRESSION in found:
        print("Inline suppressions are not allowed. Fix the code; exceptions belong in")
        print("pyproject.toml, which only people change.")
    if SKIP in found:
        print("Tests may not be skipped, xfailed or deselected to make them pass. To skip for")
        print("missing hardware, such as a GPU, use pytest.mark.skipif; for a missing optional")
        print("package, pytest.importorskip.")
    return 1 if found else 0


def _check(path: str) -> Iterator[tuple[str, str, str]]:
    try:
        if path.endswith((".py", ".pyi")):
            conftest = Path(path).name == "conftest.py"
            found = _check_source(Path(path).read_bytes(), conftest=conftest)
            for line, what, kind in sorted(found):
                yield str(line), what, kind
        elif path.endswith(".ipynb"):
            yield from _check_notebook(Path(path).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError) as e:
        yield "1", f"cannot be read: {e}", ""


def _check_notebook(text: str) -> Iterator[tuple[str, str, str]]:
    try:
        cells = json.loads(text)["cells"]
    except (ValueError, KeyError, TypeError) as e:
        yield "1", f"not a readable notebook: {e!r}", ""
        return
    for number, cell in enumerate(cells, start=1):
        if cell.get("cell_type") != "code":
            continue
        source = cell.get("source", "")
        source = "".join(source) if isinstance(source, list) else str(source)
        for line, what, kind in sorted(_check_source(source.encode("utf-8"), notebook=True)):
            yield f"cell {number}:{line}", what, kind


def _check_source(
    source: bytes, *, notebook: bool = False, conftest: bool = False
) -> Iterator[tuple[int, str, str]]:
    for line, what in _check_comments(source):
        yield line, what, SUPPRESSION
    if notebook:
        lines = source.decode("utf-8").splitlines()
        source = "\n".join("" if MAGIC.match(line) else line for line in lines).encode("utf-8")
    try:
        tree = ast.parse(source)
    except SyntaxError, ValueError:
        return  # ruff reports it
    for line, what in _check_decorators(tree):
        yield line, what, SUPPRESSION
    for line, what in _check_skips(tree, conftest=conftest):
        yield line, what, SKIP


def _check_comments(source: bytes) -> Iterator[tuple[int, str]]:
    seen = set()
    last = 1
    try:
        for token in tokenize.tokenize(io.BytesIO(source).readline):
            last = token.end[0]
            if token.type == tokenize.COMMENT and PRAGMA.search(token.string):
                seen.add(token.start[0])
                yield token.start[0], token.string
    except tokenize.TokenError, SyntaxError:
        # Not valid Python from here on. Read the rest line by line, taking anything after a #
        # as a comment: a suppression there must not slip through.
        lines = source.decode("utf-8", errors="replace").splitlines()
        for number, line in enumerate(lines[last - 1 :], start=last):
            comment = line[line.find("#") :] if "#" in line else ""
            if number not in seen and PRAGMA.search(comment):
                yield number, comment


# Decorators only: @no_type_check, @typing.no_type_check, or a name it was imported as.
def _check_decorators(tree: ast.Module) -> Iterator[tuple[int, str]]:
    names = set(NO_TYPE_CHECK)
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            names |= {a.asname or a.name for a in node.names if a.name in NO_TYPE_CHECK}
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            for decorator in node.decorator_list:
                target = decorator.func if isinstance(decorator, ast.Call) else decorator
                if (isinstance(target, ast.Name) and target.id in names) or (
                    isinstance(target, ast.Attribute) and target.attr in NO_TYPE_CHECK
                ):
                    yield decorator.lineno, f"@{ast.unparse(target)}"


def _check_skips(tree: ast.Module, *, conftest: bool) -> Iterator[tuple[int, str]]:
    names = _imported(tree)
    for node in ast.walk(tree):
        what = None
        if isinstance(node, (ast.Name, ast.Attribute)):
            what = _skip_name(node, names, conftest=conftest)
        elif isinstance(node, ast.Call):
            what = _skip_call(node, names)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            what = _skip_hook(node)
        if what is not None and isinstance(node, (ast.expr, ast.stmt)):
            yield node.lineno, what


# Each imported name, by what it names: `import pytest as pt` maps pt to pytest, and
# `from pytest import mark` maps mark to pytest.mark.
def _imported(tree: ast.Module) -> dict[str, str]:
    names = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.partition(".")[0]
                names[alias.asname or top] = alias.name if alias.asname else top
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            names |= {a.asname or a.name: f"{node.module}.{a.name}" for a in node.names}
    return names


# The full name an expression such as pt.mark.skip stands for, if it starts with an imported name.
def _full_name(node: ast.expr, names: dict[str, str]) -> str | None:
    attrs = []
    while isinstance(node, ast.Attribute):
        attrs.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name) and node.id in names:
        return ".".join([names[node.id], *reversed(attrs)])
    return None


def _skip_name(
    node: ast.Name | ast.Attribute, names: dict[str, str], *, conftest: bool
) -> str | None:
    if isinstance(node, ast.Attribute) and node.attr == "skipTest":
        return f"{ast.unparse(node)}: skips a test"
    if conftest and isinstance(node, ast.Name) and node.id in COLLECT_IGNORE:
        return f"{node.id}: leaves test files out of the run"
    if isinstance(node.ctx, ast.Load) and _full_name(node, names) in SKIPS:
        return f"{ast.unparse(node)}: skips or xfails a test"
    return None


def _skip_call(node: ast.Call, names: dict[str, str]) -> str | None:
    func = node.func
    first = node.args[0] if node.args else None
    first = next((k.value for k in node.keywords if k.arg == "condition"), first)
    if not isinstance(first, ast.Constant):
        return None
    # A marker added by name: item.add_marker("skip"), request.applymarker("xfail").
    if isinstance(func, ast.Attribute) and func.attr in {"add_marker", "applymarker"}:
        return f"{ast.unparse(node)}: skips or xfails a test" if first.value in SKIP_MARKS else None
    # A skipif on a constant, not a string pytest evaluates: True skips always.
    if _full_name(func, names) == "pytest.mark.skipif" and not isinstance(first.value, str):
        return f"{ast.unparse(func)}({first.value!r}): skips a test always" if first.value else None
    return None


def _skip_hook(node: ast.FunctionDef | ast.AsyncFunctionDef) -> str | None:
    if node.name == "pytest_ignore_collect":
        return "pytest_ignore_collect hook: leaves test files out of the run"
    if node.name == "pytest_collection_modifyitems" and _drops_items(node):
        return "pytest_collection_modifyitems hook: deselects tests"
    return None


# Whether the hook drops tests: reports them deselected, removes them from `items`, or keeps only
# those a filter passes. Reordering `items` is fine.
def _drops_items(hook: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    for node in ast.walk(hook):
        name = node.id if isinstance(node, ast.Name) else getattr(node, "attr", None)
        method = node.func if isinstance(node, ast.Call) else None
        if name == "pytest_deselected":
            return True
        if (
            isinstance(method, ast.Attribute)
            and _is_items(method.value)
            and method.attr in {"remove", "pop", "clear"}
        ):
            return True
        if isinstance(node, ast.Delete) and any(_is_items_part(t) for t in node.targets):
            return True
        if (
            isinstance(node, ast.Assign)
            and any(_is_items_part(t) for t in node.targets)
            and _filters(node.value)
        ):
            return True
    return False


def _is_items(node: ast.expr) -> bool:
    return isinstance(node, ast.Name) and node.id == "items"


def _is_items_part(node: ast.expr) -> bool:
    return isinstance(node, ast.Subscript) and _is_items(node.value)


def _filters(value: ast.expr) -> bool:
    for node in ast.walk(value):
        if isinstance(node, ast.comprehension) and node.ifs:
            return True
        called = node.func if isinstance(node, ast.Call) else None
        if isinstance(called, ast.Name) and called.id in {"filter", "filterfalse"}:
            return True
    return False


if __name__ == "__main__":
    sys.exit(main())
