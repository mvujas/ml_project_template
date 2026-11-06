#!/bin/sh
# Builds the package's sdist and wheel into DIR, reproducibly: the same tree gives the same bytes,
# whenever, in whatever folder and by whoever it is built (on one operating system: another may
# compress differently). To show it, it builds everything twice, from two copies of the tree at
# different paths, a second apart, and fails unless both builds are identical. The test job of
# .github/workflows/ci.yml and the build job of publish.yml build with this; publish.yml uploads
# what it builds.
#
#   qa/build.sh DIR        e.g. qa/build.sh dist && qa/test_wheel.sh dist/*.whl
#
# DIR must be empty or not exist yet, so it ends up holding this build and nothing older. What is
# built is what qa/lint.sh checks: the files git tracks, plus new files it does not ignore, copied
# out of the checkout, so nothing else in it (build/, a stale *.egg-info) gets into the build. The
# wheel is built from the sdist, as installing from source would, so a file the sdist leaves out is
# missing from the wheel too, where qa/test_wheel.sh finds it. What makes two builds the same:
#   - uv, Python and setuptools are pinned exactly (pyproject.toml, .python-version);
#   - SOURCE_DATE_EPOCH is the time of the commit checked out: setuptools dates the wheel's
#     files with it;
#   - the sdist's tar and gzip headers, which setuptools fills from the files' times, the clock,
#     the umask and the user, are written again: every entry dated SOURCE_DATE_EPOCH, owned by 0,
#     mode 644 (755 if executable), in name order. The files in it are left as they are;
#   - umask 022, so the files the builds write get the same modes.
# Run it from the root of the checkout, with uv and git on PATH. It runs in the same fixed
# environment as the other checks (qa/env.sh).

. "$(dirname "$0")/env.sh"
set -eu
if [ $# -ne 1 ]; then
    echo "usage: qa/build.sh DIR" >&2
    exit 2
fi
if [ -e "$1" ] && [ -n "$(ls -A "$1")" ]; then
    echo "qa/build.sh: $1 is not empty: remove what is in it, or build into another folder." >&2
    exit 2
fi
umask 022
mkdir -p "$1"
out=$(cd "$1" && pwd -P)
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
trap 'exit 1' INT TERM
if ! SOURCE_DATE_EPOCH=$(git log -1 --format=%ct 2>/dev/null) || [ -z "$SOURCE_DATE_EPOCH" ]; then
    echo "qa/build.sh: no commit yet, and the build is dated by the commit's time: commit first." >&2
    exit 1
fi
export SOURCE_DATE_EPOCH
git ls-files -z --cached --others --exclude-standard >"$tmp/files"

# Python's part, run by the Python in .python-version: copying the tree, rewriting the sdist's
# headers, and comparing the builds.
cat >"$tmp/build.py" <<'EOF'
import gzip
import hashlib
import io
import os
import shutil
import sys
import tarfile
from pathlib import Path


# copy LIST DEST TIMES: the files in LIST (NUL-separated) into DEST; with their times if TIMES is
# "keep", else dated now.
def copy(listing, dest, times):
    for name in sorted(set(Path(listing).read_bytes().split(b"\0")) - {b""}):
        rel = os.fsdecode(name)
        if not os.path.lexists(rel) or (os.path.isdir(rel) and not os.path.islink(rel)):
            continue  # deleted but not yet staged, or a submodule
        target = Path(dest, rel)
        target.parent.mkdir(parents=True, exist_ok=True)
        if os.path.islink(rel):
            target.symlink_to(os.readlink(rel))
        elif times == "keep":
            shutil.copy2(rel, target)
        else:
            shutil.copy(rel, target)


# sdist SDIST DIR: SDIST again, into DIR, with fixed headers.
def sdist(path, dest):
    epoch = int(os.environ["SOURCE_DATE_EPOCH"])
    tar = io.BytesIO()
    # PAX, as setuptools writes it. Times in whole seconds need no extended header of their own.
    new = tarfile.open(fileobj=tar, mode="w", format=tarfile.PAX_FORMAT)
    with tarfile.open(path) as old, new:
        for member in sorted(old.getmembers(), key=lambda m: m.name):
            data = old.extractfile(member) if member.isfile() else None
            member.mtime = epoch
            member.uid = member.gid = 0
            member.uname = member.gname = ""
            member.mode = 0o755 if member.isdir() or member.mode & 0o111 else 0o644
            member.pax_headers = {}
            new.addfile(member, data)
    # filename="": no name in the gzip header, which would otherwise hold the output's path.
    with open(Path(dest, Path(path).name), "wb") as f:
        with gzip.GzipFile(filename="", mode="wb", fileobj=f, mtime=epoch) as gz:
            gz.write(tar.getvalue())


# same DIR DIR: the two builds hold the same files, byte for byte; their hashes are printed.
def same(one, two):
    def digests(folder):
        built = [*Path(folder).glob("*.tar.gz"), *Path(folder).glob("*.whl")]
        return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in built}

    first, second = digests(one), digests(two)
    for name in sorted(first.keys() | second.keys()):
        print(f"{first.get(name, '(missing)')}  {name}")
        if first.get(name) != second.get(name):
            print(f"{second.get(name, '(missing)')}  {name}, built again: it differs")
    if first != second:
        sys.exit("qa/build.sh: two builds of the same tree differ: the build is not reproducible.")
    epoch = os.environ["SOURCE_DATE_EPOCH"]
    print(f"Built twice, the same both times (SOURCE_DATE_EPOCH={epoch}).")


{"copy": copy, "sdist": sdist, "same": same}[sys.argv[1]](*sys.argv[2:])
EOF
py() {
    uv run --no-project python -I "$tmp/build.py" "$@"
}

# build NAME TIMES: copy the tree to $tmp/NAME, build its sdist, write it again with fixed headers
# into $tmp/NAME.dist, and build the wheel from that. The copy's pyproject.toml, read from the
# current directory, gives the build its pinned setuptools, for the wheel too.
build() {
    py copy "$tmp/files" "$tmp/$1" "$2"
    (
        cd "$tmp/$1"
        uv build --quiet --no-sources --sdist --out-dir "$tmp/$1.sdist"
        mkdir "$tmp/$1.dist"
        py sdist "$tmp/$1.sdist"/*.tar.gz "$tmp/$1.dist"
        uv build --quiet --no-sources --wheel --out-dir "$tmp/$1.dist" "$tmp/$1.dist"/*.tar.gz
    )
}

build one keep
sleep 1  # so anything taken from the clock differs
build second now
py same "$tmp/one.dist" "$tmp/second.dist"
cp "$tmp/one.dist"/*.tar.gz "$tmp/one.dist"/*.whl "$out/"
