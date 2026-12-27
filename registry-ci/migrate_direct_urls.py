"""One-time migration: convert API asset URLs to direct download URLs.

    migrate_direct_urls.py --registry <registry.yaml> [--dry-run]

Reads GITHUB_TOKEN from the environment (needed to look up asset metadata).
For each tar_url that uses the API format, looks up the release asset to find
its tag and filename, then rewrites the URL to the direct download format.
"""

import argparse
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "ci"))

import yaml  # noqa: E402
from gh_api import GhApi  # noqa: E402

_API_ASSET = re.compile(
    r"https://api\.github\.com/repos/(Simaptic-Labs/[A-Za-z0-9._-]+)/releases/assets/(\d+)"
)


def migrate_entry(api: GhApi, entry: dict) -> str | None:
    """Return the direct URL for an API-format tar_url, or None if already direct."""
    url = entry.get("tar_url", "")
    m = _API_ASSET.fullmatch(url)
    if not m:
        return None
    repo, asset_id = m.group(1), m.group(2)
    asset = api.get(f"/repos/{repo}/releases/assets/{asset_id}")
    return asset["browser_download_url"]


def migrate(api: GhApi, registry: dict) -> int:
    """Rewrite all API tar_urls in place. Returns the count of changed entries."""
    changed = 0
    for plugin in registry.get("plugins", []):
        for version in plugin.get("versions", []):
            direct = migrate_entry(api, version)
            if direct:
                print(f"  {plugin['name']} {version['name']}: {version['tar_url']}")
                print(f"    -> {direct}")
                version["tar_url"] = direct
                changed += 1
    return changed


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--registry", required=True, type=Path)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)
    token = os.environ.get("GITHUB_TOKEN", "")
    if not token:
        print("GITHUB_TOKEN is not set", file=sys.stderr)
        return 2
    api = GhApi(token)
    data = yaml.safe_load(args.registry.read_text(encoding="utf-8"))
    changed = migrate(api, data)
    print(f"\n{changed} entries migrated")
    if not args.dry_run and changed:
        args.registry.write_text(
            yaml.safe_dump(data, sort_keys=False, default_flow_style=False),
            encoding="utf-8",
        )
        print(f"wrote {args.registry}")
    elif args.dry_run:
        print("(dry run, no file written)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
