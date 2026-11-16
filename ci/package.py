"""package job: ``package.py <pack dir> --tag vX.Y.Z --out <dir>`` (spec R3).

Writes ``<id>-<version>.tar.gz`` and ``<id>-<version>.tar.gz.sha256`` into
``--out``. The archive root is the plugin root (the contents of ``pack/``, so
the registry entry needs no ``subdirectory``): sorted regular-file members, no
``.git``, fixed owner and mtime, so the same tree gives the same bytes. The
members and their contents and modes are then checked against
``git archive <tag> pack/``.
"""

import argparse
import gzip
import hashlib
import io
import subprocess
import sys
import tarfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from ci_common import TAG, CIError, plugin_config, plugin_id, report  # noqa: E402

PREFIX = "pack/"


def _git(repo: Path, *args: str, text: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=text,
        check=False,
    )


def tracked_files(repo: Path) -> list[str]:
    listing = _git(repo, "ls-files", "-z", "--", "pack").stdout
    return sorted(p for p in listing.split("\0") if p)


def build(repo: Path, out: Path) -> bytes:
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w", format=tarfile.PAX_FORMAT) as tar:
        for rel in tracked_files(repo):
            path = repo / rel
            if path.is_symlink() or not path.is_file():
                raise CIError(f"{rel} is not a regular file")
            info = tarfile.TarInfo(rel[len(PREFIX) :])
            data = path.read_bytes()
            info.size = len(data)
            info.mode = 0o755 if path.stat().st_mode & 0o111 else 0o644
            info.mtime = 0
            info.uid = info.gid = 0
            info.uname = info.gname = ""
            tar.addfile(info, io.BytesIO(data))
    buffer = io.BytesIO()
    with gzip.GzipFile(fileobj=buffer, mode="wb", mtime=0) as gz:
        gz.write(raw.getvalue())
    out.write_bytes(buffer.getvalue())
    return buffer.getvalue()


def _members(tar: tarfile.TarFile, strip: str) -> dict[str, tuple[str, int]]:
    found = {}
    for member in tar.getmembers():
        if not member.isfile():
            continue
        data = tar.extractfile(member).read()
        found[member.name.removeprefix(strip)] = (
            hashlib.sha256(data).hexdigest(),
            member.mode & 0o111,
        )
    return found


def check_against_git(repo: Path, tag: str, archive: bytes) -> list[str]:
    exported = _git(repo, "archive", "--format=tar", tag, "pack/", text=False)
    if exported.returncode:
        return [f"git archive {tag} pack/ failed: {exported.stderr.decode().strip()}"]
    with tarfile.open(fileobj=io.BytesIO(exported.stdout)) as tar:
        expected = _members(tar, PREFIX)
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tar:
        actual = _members(tar, "")
    problems = [f"{n}: in git archive {tag}, not in the tarball" for n in expected.keys() - actual.keys()]
    problems += [f"{n}: in the tarball, not in git archive {tag}" for n in actual.keys() - expected.keys()]
    problems += [
        f"{n}: differs from git archive {tag}"
        for n in sorted(expected.keys() & actual.keys())
        if expected[n] != actual[n]
    ]
    return sorted(problems)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("pack_dir", type=Path)
    parser.add_argument("--tag", required=True)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args(argv)
    repo = args.pack_dir.resolve()
    try:
        config = plugin_config(repo)
        version = str(config.get("version", ""))
        match = TAG.fullmatch(args.tag)
        if not match or match[1] != version:
            return report([f"tag {args.tag!r} does not equal v{version}"])
        if _git(repo, "rev-parse", "--verify", "-q", f"refs/tags/{args.tag}").returncode:
            return report([f"tag {args.tag} does not exist in {repo}"])
        if _git(repo, "status", "--porcelain", "--", "pack").stdout.strip():
            return report(["pack/ has uncommitted changes; package a clean tag"])
        args.out.mkdir(parents=True, exist_ok=True)
        name = f"{plugin_id(config['name'])}-{version}.tar.gz"
        archive = build(repo, args.out / name)
        problems = check_against_git(repo, args.tag, archive)
    except CIError as e:
        return report([str(e)])
    if problems:
        return report(problems)
    digest = hashlib.sha256(archive).hexdigest()
    (args.out / f"{name}.sha256").write_text(f"{digest}  {name}\n")
    print(f"{name} sha256 {digest}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
