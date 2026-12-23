"""drift job: ``drift.py <pack dir> [--ci-repo DIR]`` (spec R4).

- Each file in the lock's ``files`` must hash to the lock's sha256.
- The lock must equal ``shared-sources.yaml`` read at the ``simaptic_pack_ci``
  commit the lock records (``git show <sha>:shared-sources.yaml`` in
  ``--ci-repo``), not at a branch head or the caller's pin. The comparison is
  mandatory: a recorded commit with no manifest fails.
"""

import argparse
import subprocess
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))

from ci_common import (  # noqa: E402
    COMMIT,
    SHA256,
    CIError,
    pack_root,
    plugin_config,
    read_lock,
    report,
    sha256_file,
)

MANIFEST = "shared-sources.yaml"
LOCK_KEY = "simaptic_pack_ci"
LOCK_KEY_LEGACY = "empire_pack_ci"


def _lock_ci_sha(lock: dict) -> str | None:
    """Read the pack-ci commit SHA from the lock, accepting both the current
    and the legacy key name."""
    return lock.get(LOCK_KEY) or lock.get(LOCK_KEY_LEGACY)


def manifest_at(ci_repo: Path, sha: str) -> dict | None:
    """The manifest at ``sha``; None when that commit has no manifest."""
    if not COMMIT.fullmatch(str(sha)):
        raise CIError(f"lock {LOCK_KEY} {sha!r} is not a full commit SHA")
    kind = subprocess.run(
        ["git", "-C", str(ci_repo), "cat-file", "-t", f"{sha}^{{commit}}"],
        capture_output=True,
        text=True,
        check=False,
    )
    if kind.returncode:
        raise CIError(
            f"lock {LOCK_KEY} {sha} is not a commit of {ci_repo} "
            "(fetch full history)"
        )
    shown = subprocess.run(
        ["git", "-C", str(ci_repo), "show", f"{sha}:{MANIFEST}"],
        capture_output=True,
        text=True,
        check=False,
    )
    if shown.returncode:
        return None
    return yaml.safe_load(shown.stdout) or {}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("pack_dir", type=Path)
    parser.add_argument(
        "--ci-repo",
        type=Path,
        default=Path(__file__).resolve().parent.parent,
        help="simaptic-pack-ci checkout with full history (default: this one)",
    )
    args = parser.parse_args(argv)
    repo = args.pack_dir.resolve()
    try:
        source_dir = pack_root(repo) / "module_source"
        name = plugin_config(repo)["name"]
        lock = read_lock(repo)
    except CIError as e:
        return report([str(e)])
    files = lock.get("files") or {}
    problems = []
    if not isinstance(files, dict):
        return report(["shared-sources.lock: files is not a mapping"])
    for rel, digest in sorted(files.items()):
        path = source_dir / rel
        if not SHA256.fullmatch(str(digest)):
            problems.append(f"lock: {rel}: {digest!r} is not a sha256")
        elif not path.is_file():
            problems.append(f"lock lists {rel}, which is not in pack/module_source/")
        elif sha256_file(path) != digest:
            problems.append(f"{rel} differs from the lock (drifted from shared source)")
    ci_sha = _lock_ci_sha(lock)
    try:
        manifest = manifest_at(args.ci_repo.resolve(), ci_sha)
    except CIError as e:
        return report(problems + [str(e)])
    if manifest is None:
        problems.append(
            f"no {MANIFEST} at simaptic-pack-ci {ci_sha} "
            "(the lock must record a commit that holds the manifest)"
        )
        return report(problems)
    mine = {
        rel: entry["sha256"]
        for rel, entry in manifest.items()
        if name in (entry.get("packs") or [])
    }
    for rel in sorted(set(mine) | set(files)):
        if rel not in mine:
            problems.append(f"lock lists {rel}, which the manifest does not share with {name}")
        elif rel not in files:
            problems.append(f"manifest shares {rel} with {name}; the lock omits it")
        elif files[rel] != mine[rel]:
            problems.append(f"lock sha256 of {rel} differs from the manifest")
    return report(problems)


if __name__ == "__main__":
    sys.exit(main())
