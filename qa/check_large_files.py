"""Find files too large for the repository. qa/lint.sh runs this.

    python qa/check_large_files.py LIST

LIST holds the files to check, NUL-separated, relative to the current directory, the root of a git
working tree. Prints each file over MAX_KB, with its size, and exits 1 if there is any.

Sizes are what git stores, whatever attributes claim. A file counts at the size of its blob in the
index, if it has one, and at its size on disk, unless git would store it through Git LFS: marked
``filter=lfs``, with Git LFS set up, which stores a small pointer in its place. A file marked for
LFS without Git LFS set up is stored whole, so it counts whole; and a large blob already staged
counts though the file has shrunk on disk since.

uv.lock is left out, at any depth: uv writes it, nothing can make it smaller, and an ML project's
runs past MAX_KB.
"""

import os
import stat
import subprocess
import sys
from pathlib import Path

MAX_KB = 500
EXEMPT = frozenset({"uv.lock"})


def main(argv: list[str] | None = None) -> int:
    """Check the files LIST names, and print each one too large.

    Parameters
    ----------
    argv
        The command-line arguments, without the program name: the path of LIST. By default, the
        script's own.

    Returns
    -------
    int
        The exit status: 0 if there are none, 1 otherwise, or if git fails.
    """
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1:
        print("usage: check_large_files.py LIST", file=sys.stderr)
        return 2
    listed = (os.fsdecode(raw) for raw in Path(args[0]).read_bytes().split(b"\0") if raw)
    paths = sorted({p for p in listed if p.rpartition("/")[2] not in EXEMPT})
    try:
        sizes = _staged(paths)
        for path, size in _on_disk(paths).items():
            sizes[path] = max(size, sizes.get(path, 0))
    except subprocess.CalledProcessError as e:
        print(f"check_large_files.py: {e}\n{os.fsdecode(e.stderr).strip()}", file=sys.stderr)
        return 1
    large = {path: size for path, size in sizes.items() if size > MAX_KB * 1024}
    for path, size in sorted(large.items()):
        print(f"{path}: {-(-size // 1024)} KB, over {MAX_KB} KB")
    if large:
        print("Large files stay in the repository's history for good. Keep data, outputs and model")
        print("weights out of git (README.md, Experiments says where they go), or use Git LFS.")
    return 1 if large else 0


# The size of each file's blob in the index, if it has one; the largest, for a file in a merge
# conflict. Submodules are left out.
def _staged(paths: list[str]) -> dict[str, int]:
    wanted = set(paths)
    blobs: dict[str, list[bytes]] = {}
    for entry in _git("ls-files", "-z", "--stage").split(b"\0"):
        meta, _, name = entry.partition(b"\t")  # mode, object id, stage; then the path
        path = os.fsdecode(name)
        if path in wanted and not meta.startswith(b"160000 "):
            blobs.setdefault(path, []).append(meta.split(b" ")[1])
    ids = sorted({oid for oids in blobs.values() for oid in oids})
    out = _git("cat-file", "--batch-check=%(objectname) %(objectsize)", stdin=b"\n".join(ids))
    found = {}
    for line in out.splitlines():
        oid, _, size = line.partition(b" ")
        if size.isdigit():  # not "missing", as an intent-to-add entry's can be
            found[oid] = int(size)
    return {path: max(found.get(oid, 0) for oid in oids) for path, oids in blobs.items()}


# The size of each regular file on disk, but for those git would store through Git LFS.
def _on_disk(paths: list[str]) -> dict[str, int]:
    lfs = _through_lfs(paths)
    sizes = {}
    for path in paths:
        try:
            info = os.lstat(path)
        except OSError:
            continue  # gone: nothing to store
        if stat.S_ISREG(info.st_mode) and path not in lfs:
            sizes[path] = info.st_size
    return sizes


# The files marked filter=lfs, if Git LFS is set up to clean them: git stores its pointer.
def _through_lfs(paths: list[str]) -> set[str]:
    if not paths or not _git("config", "--get-regexp", r"^filter\.lfs\.(clean|process)$", ok=1):
        return set()
    out = _git(
        "check-attr",
        "-z",
        "--stdin",
        "filter",
        stdin=b"".join(os.fsencode(p) + b"\0" for p in paths),
    )
    fields = out.split(b"\0")
    return {
        os.fsdecode(path)
        for path, _, value in zip(fields[0::3], fields[1::3], fields[2::3], strict=False)
        if value == b"lfs"
    }


def _git(*args: str, stdin: bytes = b"", ok: int = 0) -> bytes:
    run = subprocess.run(["git", *args], input=stdin, capture_output=True, check=False)
    if run.returncode not in {0, ok}:
        raise subprocess.CalledProcessError(run.returncode, ["git", *args], stderr=run.stderr)
    return run.stdout


if __name__ == "__main__":
    sys.exit(main())
