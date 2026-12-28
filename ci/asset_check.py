"""Asset check: a registry entry's release tarball was built from its tagged commit.

``check_asset`` fetches the entry's ``tar_url``, pins its sha256, checks that its
``plugin.yaml`` declares this pack and version, and compares it with
``git archive v<version> pack/`` in the pack repository (``package.py``'s check).
The tag's origin is checked separately, in ``release_origin.py``.
"""

import hashlib
import io
import sys
import tarfile
from collections.abc import Callable
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))

from package import (  # noqa: E402
    check_against_git,
    declared_built_paths,
    undeclared_reference_problems,
)

PLUGIN_YAML = "plugin.yaml"  # the pack root in the tarball (``pack/`` is stripped)


def _plugin_problems(archive: bytes, pack: str, version: str) -> list[str]:
    try:
        with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tar:
            member = next(
                (m for m in tar.getmembers() if m.name == PLUGIN_YAML and m.isfile()),
                None,
            )
            if member is None:
                return [f"{PLUGIN_YAML}: not in the tarball"]
            doc = yaml.safe_load(tar.extractfile(member).read())
    except (tarfile.TarError, OSError, EOFError, yaml.YAMLError) as exc:
        return [f"{PLUGIN_YAML}: cannot read the tarball: {exc}"]
    if not isinstance(doc, dict):
        return [f"{PLUGIN_YAML}: not a mapping"]
    problems = []
    for key, want in (("name", pack), ("version", version)):
        if str(doc.get(key)) != want:
            problems.append(
                f"{PLUGIN_YAML}: {key} is {doc.get(key)!r}, "
                f"the registry entry is {want!r}"
            )
    return problems


def check_asset(
    entry: dict,
    pack: str,
    version: str,
    pack_repo: Path,
    fetch: Callable[[str], bytes],
) -> list[str]:
    """Problems with the entry's tarball; empty when it matches the pack's tag."""
    archive = fetch(entry["tar_url"])
    digest = hashlib.sha256(archive).hexdigest()
    if digest != entry["sha256"]:
        return [
            f"sha256: tarball is {digest}, the registry entry says {entry['sha256']}"
        ]
    problems = _plugin_problems(archive, pack, version)
    if problems:
        return problems
    return check_against_git(
        pack_repo, f"v{version}", archive, built_names=declared_built_paths(archive)
    ) + undeclared_reference_problems(archive)
