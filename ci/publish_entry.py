"""publish job's entry writer (spec R5):

    publish_entry.py --asset-url URL --sha256 HEX --pack-yaml pack/plugin.yaml \\
        --registry <registry.yaml> [--modules-json modules.json]

Appends the schema 2 version entry for the pack's plugin.yaml version to the
registry file (creating the plugin entry if needed), prints the diff, and
exits. It never commits or pushes: the workflow opens the PR.
"""

import argparse
import copy
import difflib
import json
import re
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))

from ci_common import (  # noqa: E402
    SHA256,
    VERSION,
    CIError,
    load_yaml,
    plugin_id,
    report,
)

ASSET_URL = re.compile(
    r"https://api\.github\.com/repos/BC-SECURITY/[A-Za-z0-9._-]+/releases/assets/\d+"
)


def add_entry(
    registry: dict,
    config: dict,
    asset_url: str,
    sha256: str,
    modules: list[str] | None = None,
) -> dict:
    version = str(config.get("version", ""))
    if not VERSION.fullmatch(version):
        raise CIError(f"plugin.yaml version {version!r} is not X.Y.Z")
    registry["schema_version"] = 2
    plugins = registry.setdefault("plugins", [])
    plugin = next(
        (
            p
            for p in plugins
            if plugin_id(str(p.get("name"))) == plugin_id(config["name"])
        ),
        None,
    )
    if plugin is None:
        plugin = {
            "name": config["name"],
            "description": config.get("description", ""),
            "authors": config.get("authors", []),
            "versions": [],
        }
        plugins.append(plugin)
    versions = plugin.setdefault("versions", [])
    if any(str(v.get("name")) == version for v in versions):
        raise CIError(f"{config['name']} {version} is already in the registry")
    new = {
        "name": version,
        "tar_url": asset_url,
        "sha256": sha256,
        "plugin_api": config.get("plugin_api", 1),
    }
    dependencies = config.get("dependencies")
    if dependencies and not config.get("modules_dir"):
        # A metapackage (empire-default): core recognises it by an entry that
        # lists no modules/parsers/main in `contents` and exact-pin
        # dependencies (plugin_registry_service._listed_metapackage), so the key
        # is omitted and the dependencies are copied exactly from plugin.yaml.
        new["dependencies"] = copy.deepcopy(dependencies)
    else:
        new["contents"] = ["modules"]
        if dependencies:
            # A content pack's dependencies must reach the entry too: core
            # refuses a staged plugin whose plugin.yaml lists dependencies the
            # entry lacks, and the resolver installs from the entry. `contents`
            # lists modules, so it is never taken for a metapackage.
            new["dependencies"] = copy.deepcopy(dependencies)
        if modules:
            # Lets the server tell which pack ships a module without
            # downloading it. Never written for a metapackage.
            new["modules"] = list(modules)
    versions.append(new)
    return registry


def read_modules(path: Path) -> list[str]:
    try:
        modules = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise CIError(f"{path} is not readable JSON: {e}") from e
    if not isinstance(modules, list) or not all(
        isinstance(m, str) and m for m in modules
    ):
        raise CIError(f"{path} must be a JSON list of non-empty strings")
    return modules


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--asset-url", required=True)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--pack-yaml", required=True, type=Path)
    parser.add_argument("--registry", required=True, type=Path)
    parser.add_argument(
        "--modules-json",
        type=Path,
        help="JSON list of the pack's module ids (ci/list_modules.py output)",
    )
    args = parser.parse_args(argv)
    problems = []
    if not ASSET_URL.fullmatch(args.asset_url):
        problems.append(
            "asset URL must be https://api.github.com/repos/BC-SECURITY/<repo>"
            f"/releases/assets/<id>, not {args.asset_url!r}"
        )
    if not SHA256.fullmatch(args.sha256):
        problems.append("sha256 must be 64 lowercase hex digits")
    if problems:
        return report(problems)
    try:
        config = load_yaml(args.pack_yaml)
        if not isinstance(config, dict) or not config.get("name"):
            raise CIError(f"{args.pack_yaml} has no name")
        before = (
            args.registry.read_text(encoding="utf-8") if args.registry.is_file() else ""
        )
        loaded = load_yaml(args.registry) if before.strip() else None
        modules = read_modules(args.modules_json) if args.modules_json else None
        registry = add_entry(
            loaded or {}, config, args.asset_url, args.sha256, modules=modules
        )
    except CIError as e:
        return report([str(e)])
    after = yaml.safe_dump(registry, sort_keys=False, default_flow_style=False)
    args.registry.write_text(after, encoding="utf-8")
    sys.stdout.writelines(
        difflib.unified_diff(
            before.splitlines(keepends=True),
            after.splitlines(keepends=True),
            "registry.yaml (before)",
            "registry.yaml (after)",
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
