"""Nightly lag report: ``lag_report.py --packs-dir DIR [--ci-repo DIR]``.

Lists every pack repo whose lock records an ``simaptic-pack-ci`` commit older
than the head of ``--ci-repo`` *and* whose shared files differ from the
manifest at that head (spec R4: "packs whose lock lags the manifest's head").
A pack whose recorded commit is merely older but has the same entries is
current. Exit 0 always (it reports); 1 only on unreadable input.
"""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "ci"))

from _gitutil import CIError, git  # noqa: E402
from ci_common import plugin_config, read_lock, report  # noqa: E402
from drift import manifest_at  # noqa: E402
from sync_shared import pack_repos  # noqa: E402


def lagging(packs_dir: Path, ci_repo: Path) -> list[str]:
    head = git(ci_repo, "rev-parse", "HEAD").stdout.strip()
    manifest = manifest_at(ci_repo, head)
    if manifest is None:
        raise CIError(f"no shared-sources.yaml at simaptic-pack-ci {head}")
    out = []
    for repo in pack_repos(packs_dir):
        name, lock = plugin_config(repo)["name"], read_lock(repo)
        mine = {
            rel: e["sha256"]
            for rel, e in manifest.items()
            if name in (e.get("packs") or [])
        }
        if (lock.get("files") or {}) != mine:
            out.append(f"{name}: lock (simaptic-pack-ci {lock.get('simaptic_pack_ci') or lock.get('empire_pack_ci')}) "
                       f"lags manifest head {head}")
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--packs-dir", required=True, type=Path)
    parser.add_argument(
        "--ci-repo", type=Path, default=Path(__file__).resolve().parent.parent
    )
    args = parser.parse_args(argv)
    try:
        lines = lagging(args.packs_dir, args.ci_repo)
    except CIError as e:
        return report([str(e)])
    for line in lines:
        print(f"lag: {line}")
    print(f"{len(lines)} pack(s) lag the manifest head")
    return 0


if __name__ == "__main__":
    sys.exit(main())
