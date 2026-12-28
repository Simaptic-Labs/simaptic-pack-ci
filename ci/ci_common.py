"""Helpers shared by the pack CI job scripts.

Every script is ``main(argv) -> int``: 0 when the pack passes, 1 after printing
one ``error: ...`` line per problem to stderr. ``<pack dir>`` is a pack
*repository* root: it holds ``pack/`` (the plugin root), ``shared-sources.lock``
and ``CHANGELOG.md``. Only the standard library and PyYAML are used, so the
scripts run under the Simaptic checkout's uv environment or any Python with
PyYAML.
"""

import hashlib
import re
import sys
from pathlib import Path

import yaml

VERSION = re.compile(r"\d+\.\d+\.\d+")
TAG = re.compile(r"v(\d+\.\d+\.\d+)")
SHA256 = re.compile(r"[0-9a-f]{64}")
COMMIT = re.compile(r"[0-9a-f]{40}")
# A registry entry's tar_url: the asset's API URL or its download URL.
API_ASSET_URL = re.compile(
    r"https://api\.github\.com/repos/(Simaptic-Labs/[A-Za-z0-9._-]+)/releases/assets/\d+"
)
DOWNLOAD_URL = re.compile(
    r"https://github\.com/(Simaptic-Labs/[A-Za-z0-9._-]+)/releases/download/v[A-Za-z0-9._-]+/[A-Za-z0-9._-]+\.tar\.gz"
)
ASSET_URL_FORMS = (
    "https://api.github.com/repos/Simaptic-Labs/<repo>/releases/assets/<id> or "
    "https://github.com/Simaptic-Labs/<repo>/releases/download/<tag>/<file>.tar.gz"
)
# Simaptic's slugify (server/src/simaptic/server/utils/string_util.py): the plugin id.
_SLUG = re.compile(r"[/_\-\s]")


class CIError(Exception):
    """A problem a job reports as one ``error:`` line."""


def report(problems: list[str]) -> int:
    """Print ``problems`` to stderr; 1 when there are any, else 0."""
    for problem in problems:
        print(f"error: {problem}", file=sys.stderr)
    return 1 if problems else 0


def asset_repo(url: str) -> str | None:
    """``Simaptic-Labs/<repo>`` when ``url`` is a release-asset URL, else None."""
    m = API_ASSET_URL.fullmatch(url) or DOWNLOAD_URL.fullmatch(url)
    return m.group(1) if m else None


def plugin_id(name: str) -> str:
    return _SLUG.sub("_", name).lower()


def version_key(version: str) -> tuple[int, int, int]:
    if not VERSION.fullmatch(version):
        raise CIError(f"version {version!r} is not X.Y.Z")
    major, minor, patch = (int(part) for part in version.split("."))
    return major, minor, patch


def sha256_file(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def load_yaml(path: Path):
    try:
        return yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as e:
        raise CIError(f"{path}: cannot read as YAML: {e}") from e


def pack_root(repo: Path) -> Path:
    root = Path(repo) / "pack"
    if not (root / "plugin.yaml").is_file():
        raise CIError(f"{root}/plugin.yaml not found: not a pack repository")
    return root


def plugin_config(repo: Path) -> dict:
    config = load_yaml(pack_root(repo) / "plugin.yaml")
    if not isinstance(config, dict) or not config.get("name"):
        raise CIError("pack/plugin.yaml has no name")
    return config


def pack_kind(repo: Path) -> str:
    """``plugin`` when plugin.yaml sets ``main`` and no ``modules_dir``, else ``modules``."""
    config = plugin_config(repo)
    if config.get("main") and not config.get("modules_dir"):
        return "plugin"
    return "modules"


def read_lock(repo: Path) -> dict:
    path = Path(repo) / "shared-sources.lock"
    if not path.is_file():
        raise CIError(f"{path} not found")
    lock = load_yaml(path)
    if not isinstance(lock, dict):
        raise CIError(f"{path} is not a mapping")
    return lock
