"""metadata job: ``metadata.py <pack dir> --registry <registry.yaml> [--tag vX.Y.Z]`` (spec R3).

Always: the plugin.yaml version is ``X.Y.Z`` and CHANGELOG.md is readable with
at least one ``##`` section. For a release (``--tag`` or ``--release``) also:
CHANGELOG.md has a section for the version, it is newer than this pack's newest
version in the registry (an empty or missing registry has none), and ``--tag``
equals ``v`` + version. An ordinary PR or push does not bump the version, so
those are not checked there.
"""

import argparse
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from ci_common import (  # noqa: E402
    TAG,
    VERSION,
    CIError,
    load_yaml,
    plugin_config,
    plugin_id,
    report,
    version_key,
)


def registry_versions(registry: Path, name: str) -> list[str]:
    doc = load_yaml(registry) or {}
    plugins = doc.get("plugins") if isinstance(doc, dict) else None
    versions = []
    for plugin in plugins or []:
        if isinstance(plugin, dict) and plugin_id(str(plugin.get("name"))) == plugin_id(
            name
        ):
            versions += [
                str(v["name"])
                for v in plugin.get("versions") or []
                if isinstance(v, dict) and "name" in v
            ]
    return versions


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("pack_dir", type=Path)
    parser.add_argument("--registry", required=True, type=Path)
    parser.add_argument("--tag")
    parser.add_argument("--release", action="store_true")
    args = parser.parse_args(argv)
    repo = args.pack_dir.resolve()
    problems = []
    try:
        config = plugin_config(repo)
        version = str(config.get("version", ""))
        if not VERSION.fullmatch(version):
            return report([f"pack/plugin.yaml version {version!r} is not X.Y.Z"])
        release = args.release or args.tag is not None
        changelog = repo / "CHANGELOG.md"
        text = changelog.read_text(encoding="utf-8") if changelog.is_file() else None
        if text is None or not re.search(r"^##\s", text, re.MULTILINE):
            problems.append("CHANGELOG.md is missing or has no '##' section")
        if release:
            if text is not None and not re.search(
                rf"^##\s+\[?v?{re.escape(version)}\]?(\s|$)", text, re.MULTILINE
            ):
                problems.append(f"CHANGELOG.md has no '## [{version}]' section")
            published = registry_versions(args.registry, config["name"])
            if published:
                newest = max(published, key=version_key)
                if version_key(version) <= version_key(newest):
                    problems.append(
                        f"version {version} is not newer than {newest}, the newest "
                        f"{config['name']} version in the registry"
                    )
    except CIError as e:
        return report([str(e)])
    if args.tag is not None:
        match = TAG.fullmatch(args.tag)
        if not match:
            problems.append(f"tag {args.tag!r} is not vX.Y.Z")
        elif match[1] != version:
            problems.append(
                f"tag {args.tag} does not equal v{version} (pack/plugin.yaml version)"
            )
    return report(problems)


if __name__ == "__main__":
    sys.exit(main())
