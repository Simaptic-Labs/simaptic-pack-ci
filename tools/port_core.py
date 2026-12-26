"""Port core (``private-main``) commits that touch moved script paths into the
pack repos (spec R9). Entry point: ``tools/port-from-core``.

    port-from-core <core repo> <commit-range> --packs-dir DIR [--packs-yaml PATH]
                   [--ci-repo DIR] [--flipped powershell,python] [--patch-dir DIR]

For each non-merge commit in the range, every path under
``server/src/simaptic/server/modules/`` and ``server/src/simaptic/server/data/module_source/`` is mapped:

- ``modules/<lang>/<cat>/...`` to ``pack/modules/<lang>/<cat>/...`` of the pack
  whose ``packs.yaml`` roots hold it (longest root wins);
- ``data/module_source/<p>`` to ``pack/module_source/<p>`` of every pack whose
  tree holds ``<p>``; if ``<p>`` is in ``shared-sources.yaml`` it also goes to
  every pack the manifest lists, and the manifest gets a patch of its own.

Each affected pack gets one local branch ``port/<first-sha>`` holding one
commit per core commit (original author, date and message, with a
``Ported-from-core: <sha>`` trailer). The manifest patch is a branch of the same
name in ``--ci-repo``. A pack's patch is the core patch limited to that pack's
paths, with its header paths rewritten, applied with ``git am``. Afterwards every
path the branch changed must lie under ``pack/``, or the branch is deleted
and the pack fails.

Languages not in ``--flipped`` (default powershell,python) stay authoritative
in core until their flip (BOF until 5b): their paths are reported as skipped
and produce nothing. A path that maps to no pack is reported as unmapped and
the exit status is 1; the mapped paths are still ported. Nothing is pushed.
A shared file also needs the manifest branch merged and a sync branch
(``sync_shared.py``) for the pack locks.
"""

import argparse
import hashlib
import subprocess
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "ci"))

from _gitutil import (  # noqa: E402
    CIError,
    branch_worktree,
    git,
    tree_files,
)
from ci_common import report  # noqa: E402

CORE_MODULES = "server/src/simaptic/server/modules/"
CORE_SOURCE = "server/src/simaptic/server/data/module_source/"
MANIFEST = "shared-sources.yaml"


def repo_name(pack: str) -> str:
    return f"simaptic-pack-{pack}"


def load_packs(path: Path) -> dict[str, list[str]]:
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    packs = {p["name"]: list(p["roots"]) for p in data.get("packs", [])}
    if not packs:
        raise CIError(f"{path}: no packs")
    return packs


def language(roots: list[str]) -> str:
    return roots[0].split("/")[0]


def owning_pack(packs: dict[str, list[str]], rel: str) -> str | None:
    best, best_len = None, -1
    for name, roots in packs.items():
        for root in roots:
            if (rel == root or rel.startswith(root + "/")) and len(root) > best_len:
                best, best_len = name, len(root)
    return best


class Mapper:
    """Maps core paths to ``{pack: pack path}`` and collects skips and misses."""

    def __init__(self, packs, holders, manifest, flipped):
        self.packs, self.holders, self.manifest = packs, holders, manifest
        self.flipped = flipped

    def map(self, path: str):
        """``(targets, shared_rel, note)``: ``targets`` is ``{pack: path}``;
        ``note`` is ``('skipped'|'unmapped', reason)`` or None."""
        if path.startswith(CORE_MODULES):
            rel = path[len(CORE_MODULES) :]
            lang = rel.split("/")[0]
            if lang not in self.flipped:
                return {}, None, ("skipped", f"{lang} is still authoritative in core")
            pack = owning_pack(self.packs, rel)
            if pack is None:
                return {}, None, ("unmapped", "no pack in packs.yaml has this root")
            return {pack: f"pack/modules/{rel}"}, None, None
        rel = path[len(CORE_SOURCE) :]
        entry = self.manifest.get(rel)
        names = set(entry["packs"]) if entry else set()
        names |= self.holders.get(rel, set())
        live = {n for n in names if language(self.packs[n]) in self.flipped}
        if not live:
            if names:
                return {}, None, ("skipped", "held only by packs not yet flipped")
            return (
                {},
                None,
                (
                    "unmapped",
                    "no pack holds this source file (assign it in packs.yaml)",
                ),
            )
        return (
            {n: f"pack/module_source/{rel}" for n in sorted(live)},
            rel if entry else None,
            None,
        )


def rewrite_patch(patch: str, mapping: dict[str, str]) -> str:
    """Rewrite ``a/<core path>``/``b/<core path>`` in the diff headers of a
    format-patch to the pack path. Refuses a C-quoted header (a path with a
    quote, backslash or control character), which this rewrite cannot place."""
    out, in_header = [], False
    for line in patch.split("\n"):
        if line.startswith("diff --git "):
            in_header = True
            if '"' in line:
                raise CIError(f"cannot port a quoted path header: {line}")
            for old, new in mapping.items():
                line = line.replace(f"a/{old}", f"a/{new}").replace(
                    f"b/{old}", f"b/{new}"
                )
        elif in_header and line.startswith(("--- ", "+++ ")):
            if line[4:].startswith('"'):
                raise CIError(f"cannot port a quoted path header: {line}")
            for old, new in mapping.items():
                line = line.replace(f"a/{old}", f"a/{new}", 1).replace(
                    f"b/{old}", f"b/{new}", 1
                )
        elif line.startswith(("@@", "GIT binary patch", "Binary files")):
            in_header = False
        out.append(line)
    return "\n".join(out)


def check_inside_pack(work: Path, base: str, pack: str) -> None:
    """Every path the ported commits touch must be under ``pack/``."""
    names = git(work, "diff", "--name-only", "-z", f"{base}..HEAD").stdout
    outside = [p for p in names.split("\0") if p and not p.startswith("pack/")]
    if outside:
        raise CIError(
            f"{pack}: ported commits touch paths outside pack/: {', '.join(outside)}"
        )


def commits_in(core: Path, rng: str) -> list[str]:
    if ".." not in rng:
        rng = f"{rng}^!"
    out = git(core, "rev-list", "--reverse", "--no-merges", rng).stdout
    return out.split()


def touched(core: Path, sha: str) -> list[str]:
    out = git(
        core,
        "diff-tree",
        "--no-commit-id",
        "--name-only",
        "-r",
        "--no-renames",
        "-z",
        sha,
        "--",
        CORE_MODULES.rstrip("/"),
        CORE_SOURCE.rstrip("/"),
    ).stdout
    return [p for p in out.split("\0") if p]


def run(core, rng, packs_dir, packs_yaml, ci_repo, flipped, patch_dir=None):
    core, packs_dir, ci_repo = Path(core), Path(packs_dir), Path(ci_repo)
    packs = load_packs(packs_yaml)
    manifest = {}
    if (ci_repo / MANIFEST).is_file():
        manifest = yaml.safe_load((ci_repo / MANIFEST).read_text()) or {}
    holders: dict[str, set[str]] = {}
    for name in packs:
        repo = packs_dir / repo_name(name)
        if not (repo / ".git").exists():
            continue
        prefix = "pack/module_source/"
        for f in tree_files(repo):
            if f.startswith(prefix):
                holders.setdefault(f[len(prefix) :], set()).add(name)
    mapper = Mapper(packs, holders, manifest, flipped)
    commits = commits_in(core, rng)
    if not commits:
        print("no commits in range")
        return 0
    first = commits[0]
    branch = f"port/{first}"
    per_pack: dict[str, list[tuple[str, dict[str, str]]]] = {}
    manifest_edits: list[tuple[str, str, str]] = []  # (sha, rel, core path)
    unmapped, skipped = [], []
    for sha in commits:
        by_pack: dict[str, dict[str, str]] = {}
        for path in touched(core, sha):
            targets, shared, note = mapper.map(path)
            if note:
                (unmapped if note[0] == "unmapped" else skipped).append(
                    f"{sha[:12]} {path}: {note[1]}"
                )
                continue
            for pack, target in targets.items():
                by_pack.setdefault(pack, {})[path] = target
            if shared:
                manifest_edits.append((sha, shared, path))
        for pack, mapping in by_pack.items():
            per_pack.setdefault(pack, []).append((sha, mapping))

    for line in skipped:
        print(f"skipped: {line}")
    for line in unmapped:
        print(f"unmapped: {line}", file=sys.stderr)
    problems = []
    created = []
    for pack in sorted(per_pack):
        repo = packs_dir / repo_name(pack)
        if not (repo / ".git").exists():
            problems.append(f"{pack}: no repository at {repo}")
            continue
        try:
            with branch_worktree(repo, branch) as work:
                base = git(work, "rev-parse", "HEAD").stdout.strip()
                for sha, mapping in per_pack[pack]:
                    raw = git(
                        core,
                        "-c",
                        "core.quotepath=off",
                        "format-patch",
                        "-1",
                        "--stdout",
                        "--binary",
                        "--no-renames",
                        sha,
                        "--",
                        *[f":(literal){p}" for p in mapping],
                        text=False,
                    ).stdout
                    text = rewrite_patch(
                        raw.decode("utf-8", "surrogateescape"), mapping
                    )
                    data = text.encode("utf-8", "surrogateescape")
                    if patch_dir:
                        pd = Path(patch_dir) / pack
                        pd.mkdir(parents=True, exist_ok=True)
                        (pd / f"{sha}.patch").write_bytes(data)
                    applied = git(work, "am", "--keep-cr", input=data, check=False)
                    if applied.returncode:
                        git(work, "am", "--abort", check=False)
                        err = applied.stderr.decode("utf-8", "replace").strip()
                        raise CIError(f"{pack}: core {sha[:12]} does not apply: {err}")
                    git(
                        work,
                        "commit",
                        "-q",
                        "--amend",
                        "--no-edit",
                        "--trailer",
                        f"Ported-from-core: {sha}",
                    )
                check_inside_pack(work, base, pack)
            created.append(pack)
            print(f"{pack}: created {branch} ({len(per_pack[pack])} commit(s))")
        except CIError as e:
            problems.append(str(e))
    if manifest_edits:
        try:
            _manifest_branch(core, ci_repo, branch, manifest_edits, manifest)
            created.append(MANIFEST)
            print(f"{MANIFEST}: created {branch} in {ci_repo}")
        except CIError as e:
            problems.append(str(e))
    if not created and not problems and not unmapped:
        print("nothing to port: no commit in range touches a moved path")
    if unmapped:
        problems.append(f"{len(unmapped)} path(s) map to no pack (listed above)")
    return report(problems)


def _manifest_branch(core, ci_repo, branch, edits, manifest):
    """One commit per core commit on ``branch`` of ``ci_repo`` that sets the
    manifest sha256 of each shared file the commit touched."""
    with branch_worktree(ci_repo, branch) as work:
        path = work / MANIFEST
        data = yaml.safe_load(path.read_text()) or {}
        for sha in dict.fromkeys(e[0] for e in edits):
            changed = []
            for _, rel, core_path in (e for e in edits if e[0] == sha):
                if git(
                    core, "cat-file", "-e", f"{sha}:{core_path}", check=False
                ).returncode:
                    raise CIError(
                        f"core {sha[:12]} deletes shared file {rel}; remove it "
                        "from the manifest by hand"
                    )
                raw = _blob(core, sha, core_path)
                data[rel]["sha256"] = hashlib.sha256(raw).hexdigest()
                changed.append(rel)
            path.write_text(yaml.safe_dump(data, sort_keys=True))
            git(work, "add", MANIFEST)
            git(
                work,
                "commit",
                "-q",
                "-m",
                f"chore: shared source {', '.join(changed)} changed in core\n\n"
                f"Ported-from-core: {sha}",
            )


def _blob(core: Path, sha: str, path: str) -> bytes:
    return subprocess.run(
        ["git", "-C", str(core), "show", f"{sha}:{path}"],
        capture_output=True,
        check=True,
    ).stdout


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("core", type=Path)
    parser.add_argument("commit_range")
    parser.add_argument("--packs-dir", required=True, type=Path)
    parser.add_argument(
        "--packs-yaml",
        type=Path,
        default=Path(__file__).resolve().parent.parent / "packs.yaml",
        help="pack inventory (default: the snapshot of core's packs.yaml in this repo)",
    )
    parser.add_argument(
        "--ci-repo", type=Path, default=Path(__file__).resolve().parent.parent
    )
    parser.add_argument("--flipped", default="powershell,python")
    parser.add_argument("--patch-dir", type=Path)
    args = parser.parse_args(argv)
    try:
        return run(
            args.core,
            args.commit_range,
            args.packs_dir,
            args.packs_yaml,
            args.ci_repo,
            set(args.flipped.split(",")),
            args.patch_dir,
        )
    except CIError as e:
        return report([str(e)])


if __name__ == "__main__":
    sys.exit(main())
