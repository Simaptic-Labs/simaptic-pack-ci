"""generate job: ``generate.py <pack dir> --simaptic-ce <checkout> [--prune]
[--artifact]`` (spec R3).

Runs ``DATABASE_USE=sqlite pytest src/simaptic/test/test_pack_generation.py
--runslow --pack <pack dir>/pack`` from the Simaptic checkout's ``server/``
directory (a uv project) under ``uv run``. That test installs
the pack as a local plugin into a throwaway install copy that has core's
``data/module_source/`` left out and the replaced core modules dropped, and its
read audit fails any access under a ``module_source`` directory other than the
installed pack's own. It changes nothing under the checkout.

``--prune`` additionally deletes, in the checkout itself, the pack's moved
module trees and the whole ``server/src/simaptic/server/data/module_source/``.
Use it only in CI, on a throwaway checkout.

``--artifact`` says the positional argument is an *extracted release tarball*
(a plugin root: ``plugin.yaml`` at its top, with ``modules/`` and
``module_source/`` siblings), not a pack repository. The pytest --pack value
is then that extracted directory itself, not a ``pack/`` subdirectory. Use
this with the release job's packaged tarball so the generate step exercises
the exact artifact a user installs.
"""

import argparse
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from ci_common import CIError, pack_root, report  # noqa: E402

# Core's Python project (a uv project) lives under server/; TEST is relative to it.
SERVER = "server"
TEST = "src/simaptic/test/test_pack_generation.py"


def prune(plugin_root: Path, simaptic_ce: Path) -> None:
    """Remove the pack's modules from core and the whole core module_source tree.

    ``plugin_root`` is the directory holding plugin.yaml (a pack repo's pack/ or
    an extracted release tarball's top), not the pack repo root. In both
    layouts its ``modules/`` subdirectory holds the module YAMLs we remove
    from core.
    """
    modules = plugin_root / "modules"
    core_modules = simaptic_ce / SERVER / "src/simaptic/server/modules"
    for path in modules.rglob("*"):
        if path.suffix in {".yaml", ".yml", ".py"} and path.is_file():
            (core_modules / path.relative_to(modules)).unlink(missing_ok=True)
    shutil.rmtree(
        simaptic_ce / SERVER / "src/simaptic/server/data/module_source",
        ignore_errors=True,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("pack_dir", type=Path)
    parser.add_argument("--simaptic-ce", required=True, type=Path)
    parser.add_argument("--prune", action="store_true")
    parser.add_argument(
        "--artifact",
        action="store_true",
        help="treat pack_dir as an extracted release tarball (plugin root), "
        "not a pack repo; pytest's --pack is then pack_dir itself",
    )
    args = parser.parse_args(argv)
    repo, simaptic_ce = args.pack_dir.resolve(), args.simaptic_ce.resolve()
    if args.artifact:
        # Extracted release tarball: plugin.yaml sits at the top of pack_dir.
        if not (repo / "plugin.yaml").is_file():
            return report(
                [f"--artifact expects {repo}/plugin.yaml (extracted release tarball)"]
            )
        root = repo
    else:
        try:
            root = pack_root(repo)
        except CIError as e:
            return report([str(e)])
    if not (simaptic_ce / SERVER / TEST).is_file():
        return report(
            [
                f"{simaptic_ce / SERVER / TEST} not found: "
                "is --simaptic-ce a simaptic-ce checkout?"
            ]
        )
    if args.prune:
        prune(root, simaptic_ce)
    env = {**os.environ, "DATABASE_USE": "sqlite"}
    result = subprocess.run(
        [
            "uv",
            "run",
            "--project",
            str(simaptic_ce / SERVER),
            "--no-sync",
            "pytest",
            TEST,
            "--runslow",
            # "--pack=PATH", not "--pack PATH": pytest parses the option before
            # conftest registers it, so the separate value would count as a path
            # argument, move the rootdir off the checkout and skip pytest.ini
            # (TEST_MODE, testpaths) and its test database.
            f"--pack={root}",
            "-p",
            "no:cacheprovider",
            "-rfE",
            "--tb=short",
        ],
        cwd=simaptic_ce / SERVER,
        env=env,
        check=False,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        errors="replace",
    )
    sys.stdout.write(result.stdout)
    if not result.returncode:
        return 0
    return report(
        [f"pack generation failed (pytest exit {result.returncode})"]
        + failure_lines(result.stdout)
    )


def failure_lines(output: str, limit: int = 30) -> list[str]:
    """The lines that say why pytest failed: the FAILED/ERROR summary and the
    ``E`` lines of each traceback (an audit violation or a generation error)."""
    lines = [
        line.rstrip()
        for line in output.splitlines()
        if line.startswith(("FAILED ", "E  ")) or re.match(r"ERROR \S+::", line)
    ]
    return lines[:limit] or [
        "pytest printed no FAILED/ERROR lines: see its output above"
    ]


if __name__ == "__main__":
    sys.exit(main())
