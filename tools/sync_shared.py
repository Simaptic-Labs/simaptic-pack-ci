"""Sync shared sources into pack repos: ``sync_shared.py --manifest-commit SHA
--packs-dir DIR [--ci-repo DIR] [--source-root DIR]`` (spec R4).

For every pack repo under ``--packs-dir`` that the manifest at ``SHA`` lists
(or whose lock still lists shared files), on a new local branch ``sync/<sha>``:

- write each shared file the manifest assigns to the pack (its content comes
  from ``--source-root``, a ``module_source`` tree such as core's
  ``server/src/simaptic/server/data/module_source``; a file that already has the manifest's
  sha256 needs no source),
- set the lock's ``files`` to the manifest's entries for the pack and its
  ``simaptic_pack_ci`` to ``SHA``,
- move a ``simaptic-pack-ci/.github/workflows/pack.yml@<sha>`` pin in the pack's
  workflows to ``SHA``. A pack that calls ``@v1`` keeps it.

One commit per pack. A pack already in sync gets no branch. Nothing is pushed;
CI turns the branches into PRs only after the flip (S2).
"""

import argparse
import re
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "ci"))

from _gitutil import CIError, branch_exists, branch_worktree, git  # noqa: E402
from ci_common import COMMIT, plugin_config, read_lock, report, sha256_file  # noqa: E402
from drift import MANIFEST, manifest_at  # noqa: E402

PIN = re.compile(
    r"(Simaptic-Labs/simaptic-pack-ci/\.github/workflows/pack\.yml@)[0-9a-f]{40}"
)


def resolve_commit(ci_repo: Path, rev: str) -> str:
    out = git(ci_repo, "rev-parse", "--verify", "-q", f"{rev}^{{commit}}", check=False)
    sha = out.stdout.strip()
    if out.returncode or not COMMIT.fullmatch(sha):
        raise CIError(f"{rev!r} is not a commit of {ci_repo}")
    return sha


def check_manifest_keys(manifest: dict) -> None:
    for rel in manifest:
        parts = str(rel).split("/")
        if not rel or str(rel).startswith("/") or ".." in parts or "" in parts:
            raise CIError(f"{MANIFEST}: unsafe path {rel!r}")


def pack_repos(packs_dir: Path):
    for repo in sorted(Path(packs_dir).iterdir()):
        if (repo / "pack" / "plugin.yaml").is_file() and (repo / ".git").exists():
            yield repo


def sync_pack(repo: Path, sha: str, manifest: dict, source_root: Path | None):
    """Create ``sync/<sha>`` in ``repo``; returns a status string."""
    name = plugin_config(repo)["name"]
    lock = read_lock(repo)
    mine = {
        rel: entry["sha256"]
        for rel, entry in sorted(manifest.items())
        if name in (entry.get("packs") or [])
    }
    if not mine and not lock.get("files"):
        return "not listed in the manifest"
    branch = f"sync/{sha}"
    if branch_exists(repo, branch):
        return f"branch {branch} already exists"
    status = git(repo, "status", "--porcelain").stdout.strip()
    if status:
        raise CIError(f"{repo} has uncommitted changes; commit or stash them")
    pack = repo / "pack" / "module_source"
    writes = {}
    for rel, digest in mine.items():
        target = pack / rel
        if target.is_file() and sha256_file(target) == digest:
            continue
        if source_root is None or not (Path(source_root) / rel).is_file():
            raise CIError(
                f"{name}: {rel} must change to sha256 {digest[:12]} but no copy "
                "was found (pass --source-root, or port the change first)"
            )
        if sha256_file(Path(source_root) / rel) != digest:
            raise CIError(
                f"{name}: --source-root copy of {rel} does not match the manifest"
            )
        writes[rel] = (Path(source_root) / rel).read_bytes()
    new_lock = dict(lock, simaptic_pack_ci=sha, files=mine)
    with branch_worktree(repo, branch) as work:
        for rel, data in writes.items():
            target = work / "pack" / "module_source" / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        (work / "shared-sources.lock").write_text(
            yaml.safe_dump(new_lock, sort_keys=True, default_flow_style=False)
        )
        for wf in sorted((work / ".github" / "workflows").glob("*.yml")):
            wf.write_text(PIN.sub(rf"\g<1>{sha}", wf.read_text()))
        git(work, "add", "-A")
        if not git(work, "status", "--porcelain").stdout.strip():
            raise _NoChange
        git(
            work,
            "commit",
            "-q",
            "-m",
            f"chore: sync shared sources to simaptic-pack-ci {sha[:12]}\n\n"
            f"simaptic-pack-ci manifest commit: {sha}\n"
            f"shared files: {', '.join(mine) or '(none)'}",
        )
    return f"created {branch}"


class _NoChange(Exception):
    pass


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--manifest-commit", required=True)
    parser.add_argument("--packs-dir", required=True, type=Path)
    parser.add_argument(
        "--ci-repo", type=Path, default=Path(__file__).resolve().parent.parent
    )
    parser.add_argument("--source-root", type=Path)
    args = parser.parse_args(argv)
    problems = []
    try:
        sha = resolve_commit(args.ci_repo, args.manifest_commit)
        manifest = manifest_at(args.ci_repo, sha)
        if manifest is None:
            raise CIError(f"no {MANIFEST} at simaptic-pack-ci {sha}")
        check_manifest_keys(manifest)
    except CIError as e:
        return report([str(e)])
    for repo in pack_repos(args.packs_dir):
        try:
            try:
                result = sync_pack(repo, sha, manifest, args.source_root)
            except _NoChange:
                result = "already in sync (no branch)"
        except CIError as e:
            problems.append(str(e))
            continue
        print(f"{repo.name}: {result}")
    return report(problems)


if __name__ == "__main__":
    sys.exit(main())
