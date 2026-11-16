"""Rehearsal helper: ``local_registry.py --repos <dir> --assets <dir> --registry
<file>``.

For each pack repository in ``--repos`` (``empire-pack-*-sponsors``, plus
``empire-default-sponsors``) that has a ``v<version>`` tag, runs ``package.py``
into ``--assets`` and appends a schema 2 entry whose ``tar_url`` is the tarball's
absolute ``file://`` URL (core refuses a relative one in a ``location:`` input
registry). Existing entries are kept and never changed, so re-running adds only
new versions. For a registry kept on one machine before real release assets
exist; the cut takes it with ``--local-rehearsal``. Nothing is committed or
pushed.
"""

import argparse
import copy
import hashlib
import sys
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "ci"))

import package as package_job  # noqa: E402
import publish_entry  # noqa: E402
from ci_common import CIError, plugin_config, plugin_id  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--repos", required=True, type=Path)
    parser.add_argument("--assets", required=True, type=Path)
    parser.add_argument("--registry", required=True, type=Path)
    args = parser.parse_args(argv)
    registry = (
        yaml.safe_load(args.registry.read_text()) if args.registry.is_file() else None
    ) or {"schema_version": 2, "plugins": []}
    for repo in sorted(args.repos.iterdir()):
        if not (repo / "pack/plugin.yaml").is_file():
            continue
        config = plugin_config(repo)
        version = str(config["version"])
        name = f"{plugin_id(config['name'])}-{version}.tar.gz"
        present = any(
            p["name"] == config["name"]
            and any(str(v["name"]) == version for v in p["versions"])
            for p in registry["plugins"]
        )
        if present:
            continue
        status = package_job.main(
            [str(repo), "--tag", f"v{version}", "--out", str(args.assets)]
        )
        if status:
            return status
        archive = (args.assets / name).resolve()
        digest = hashlib.sha256(archive.read_bytes()).hexdigest()
        try:
            publish_entry.add_entry(
                registry, copy.deepcopy(config), archive.as_uri(), digest
            )
        except CIError as e:
            print(f"error: {e}", file=sys.stderr)
            return 1
    args.registry.write_text(yaml.safe_dump(registry, sort_keys=False))
    print(f"{args.registry}: {len(registry['plugins'])} plugins")
    return 0


if __name__ == "__main__":
    sys.exit(main())
