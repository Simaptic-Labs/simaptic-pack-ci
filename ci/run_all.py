"""Local runner: ``run_all.py <pack dir> --simaptic-ce <checkout> --registry <registry.yaml>``.

Runs validate, drift, generate and metadata over one pack repository, in that
order, and keeps going after a failure so every problem is listed. Exit 1 when
any job failed. ``--skip JOB`` omits a job (repeatable). It is what
``tools/module_packs/rehearse.sh`` calls per pack repo; package and publish
need a release tag and the network, so they run only in the workflow.
"""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import drift  # noqa: E402
import generate  # noqa: E402
import metadata  # noqa: E402
import validate  # noqa: E402

JOBS = ("validate", "drift", "generate", "metadata")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("pack_dir", type=Path)
    parser.add_argument("--simaptic-ce", required=True, type=Path)
    parser.add_argument("--registry", required=True, type=Path)
    parser.add_argument(
        "--ci-repo",
        type=Path,
        default=Path(__file__).resolve().parent.parent,
        help="simaptic-pack-ci checkout the drift job reads the manifest from",
    )
    parser.add_argument("--skip", action="append", default=[], choices=JOBS)
    args = parser.parse_args(argv)
    pack, simaptic_ce = str(args.pack_dir), str(args.simaptic_ce)
    calls = {
        "validate": lambda: validate.main([pack, "--simaptic-ce", simaptic_ce]),
        "drift": lambda: drift.main([pack, "--ci-repo", str(args.ci_repo)]),
        "generate": lambda: generate.main([pack, "--simaptic-ce", simaptic_ce]),
        "metadata": lambda: metadata.main([pack, "--registry", str(args.registry)]),
    }
    failed = []
    for job in JOBS:
        if job in args.skip:
            print(f"== {job}: skipped")
            continue
        print(f"== {job}")
        if calls[job]():
            failed.append(job)
    print(f"{args.pack_dir.name}: " + (f"FAILED {', '.join(failed)}" if failed else "ok"))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
