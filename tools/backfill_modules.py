"""Backfill ``modules`` onto registry versions: ``backfill_modules.py <registry.yaml>``.

For each content-pack version (``contents`` lists ``modules``) with no
``modules``, downloads the archive, checks its sha256 against the entry and
writes the module ids core computes (``module_ids_in_tar``) after ``contents``.
Metapackage versions and versions that already have ``modules`` are untouched.

Run under the Simaptic checkout's environment so core is importable, with a
GitHub token in ``GH_TOKEN`` (or ``gh auth token`` as fallback):

    uv run --project <simaptic-ce>/server --no-sync python tools/backfill_modules.py <registry.yaml>

The file is rewritten with ``yaml.safe_dump(sort_keys=False)``. That is only a
minimal edit if the dump reproduces the input byte-for-byte, so the tool checks
that first and refuses otherwise. Nothing is written unless every version
verified.
"""

import functools
import hashlib
import os
import subprocess
import sys
import tempfile
import urllib.parse
import urllib.request
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "ci"))

from ci_common import CIError, report  # noqa: E402
from gh_api import GhApi, GhApiError  # noqa: E402


@functools.cache
def _client() -> GhApi:
    return GhApi(_token())


def _token() -> str:
    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if token:
        return token
    out = subprocess.run(
        ["gh", "auth", "token"],  # noqa: S607
        capture_output=True,
        text=True,
        check=False,
    )
    if out.returncode or not out.stdout.strip():
        raise CIError("no token: set GH_TOKEN or run gh auth login")
    return out.stdout.strip()


def default_fetch(url: str) -> bytes:
    """Release-asset API URLs go through ``GhApi.download``; ``file://`` is read
    directly (rehearsal registries)."""
    if urllib.parse.urlparse(url).scheme == "file":
        with urllib.request.urlopen(url) as resp:  # noqa: S310 - file:// only
            return resp.read()
    return _client().download(url)


def backfill(path: Path, fetch=default_fetch) -> int:
    """Adds ``modules`` in place; returns how many versions changed."""
    from simaptic.server.core.plugin_validation import (  # noqa: PLC0415
        module_ids_in_tar,
    )

    path = Path(path)
    text = path.read_text(encoding="utf-8")
    doc = yaml.safe_load(text)
    if yaml.safe_dump(doc, sort_keys=False) != text:
        raise CIError(
            f"{path}: yaml.safe_dump(sort_keys=False) does not reproduce the "
            "file byte-for-byte, so a rewrite would not be a minimal edit"
        )
    changed = 0
    for plugin in doc["plugins"]:
        for v in plugin["versions"]:
            if "modules" in v or "modules" not in (v.get("contents") or []):
                continue
            label = f"{plugin['name']} {v['name']}"
            try:
                data = fetch(v["tar_url"])
            except (GhApiError, OSError) as e:
                raise CIError(f"{label}: download failed: {e}") from e
            digest = hashlib.sha256(data).hexdigest()
            if digest != v["sha256"]:
                raise CIError(
                    f"{label}: sha256 {digest} does not match the entry {v['sha256']}"
                )
            with tempfile.TemporaryDirectory() as tmp:
                archive = Path(tmp) / "pack.tar.gz"
                archive.write_bytes(data)
                ids = module_ids_in_tar(archive)
            if not ids:
                # publish_entry omits an empty ``modules``; match it.
                continue
            # Rebuild the version so ``modules`` sits right after ``contents``.
            rebuilt = {}
            for key, value in v.items():
                rebuilt[key] = value
                if key == "contents":
                    rebuilt["modules"] = ids
            v.clear()
            v.update(rebuilt)
            changed += 1
            print(f"{label}: {len(ids)} modules")
    if changed:
        path.write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
    return changed


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1:
        print(__doc__.split("\n")[0], file=sys.stderr)
        return 2
    try:
        n = backfill(Path(args[0]))
    except CIError as e:
        return report([str(e)])
    print(f"{n} versions changed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
