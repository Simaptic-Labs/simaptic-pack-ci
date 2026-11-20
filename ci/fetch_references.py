"""fetch-references: ``fetch_references.py <pack repo> --manifest FILE``.

Downloads each sha256-pinned NuGet reference assembly a pack's C# modules
declare, reads only the one nupkg member named by ``Source.Path``, verifies its
sha256, and writes it to ``pack/<module_source_dir>/references/<Location>``.
Runs before ``validate`` in CI, so it refuses to write anything while any
pinned entry has problems. ``--manifest`` gets one repo-relative path per
written file (the ``csharp.manifest`` format). Committed entries are tracked in
git and are not fetched.

Exits 0 on success, 1 after naming each problem on stderr.
"""

import argparse
import hashlib
import io
import sys
import urllib.request
import zipfile
from pathlib import Path
from typing import Callable

sys.path.insert(0, str(Path(__file__).resolve().parent))

import references  # noqa: E402
import validate  # noqa: E402

from ci_common import CIError, load_yaml, plugin_config, report  # noqa: E402

NUGET_URL = "https://api.nuget.org/v3-flatcontainer/{id}/{version}/{id}.{version}.nupkg"


def http_get(url: str) -> bytes:
    with urllib.request.urlopen(url, timeout=120) as response:  # noqa: S310
        return response.read()


def _module_raws(repo: Path) -> list[tuple[str, dict]]:
    modules = repo / "pack" / "modules"
    loaded = []
    for path in validate._module_yamls(modules):
        raw = load_yaml(path)
        if isinstance(raw, dict) and isinstance(raw.get("csharp"), dict):
            loaded.append((path.relative_to(repo).as_posix(), raw))
    return loaded


def _symlink_between(base: Path, dest: Path) -> Path | None:
    """The first existing symlink on the path from ``base`` down to ``dest``."""
    current = base
    for part in dest.relative_to(base).parts:
        current = current / part
        if current.is_symlink():
            return current
    return None


def fetch(repo: Path, get: Callable[[str], bytes]) -> tuple[list[str], list[str]]:
    """Return (written repo-relative paths, problems); write nothing on problems."""
    repo = Path(repo)
    try:
        source_dir = plugin_config(repo).get("module_source_dir") or "module_source"
        modules = _module_raws(repo)
    except CIError as e:
        return [], [str(e)]
    parts = str(source_dir).replace("\\", "/").split("/")
    if (
        not isinstance(source_dir, str)
        or source_dir.startswith(("/", "\\"))
        or ".." in parts
        or source_dir[1:2] == ":"
    ):
        return [], [
            f"plugin.yaml module_source_dir {source_dir!r} must be a relative path "
            "with no '..'"
        ]
    problems = []
    for label, raw in modules:
        problems += references.reference_problems(label, raw)
    problems += references.location_conflicts(modules)
    if problems:
        return [], problems

    pack = repo / "pack"
    root = pack / source_dir / "references"
    if not root.resolve().is_relative_to(pack.resolve()):
        return [], [f"{root} resolves outside the pack"]
    wanted: dict[str, dict] = {}
    for label, raw in modules:
        for entry in references.pinned_references(raw):
            source = entry["Source"]
            if source.get("NuGet") is not None:
                wanted.setdefault(entry["Location"], entry)

    downloads: dict[str, bytes] = {}
    pending: list[tuple[Path, bytes]] = []
    for location, entry in wanted.items():
        dest = root / location
        link = _symlink_between(pack, dest)
        if link is not None:
            problems.append(f"{link} is a symlink; refusing to write through it")
            continue
        if not dest.resolve().is_relative_to(root.resolve()):
            problems.append(f"{location!r} escapes {root}")
            continue
        nuget_id, version = entry["Source"]["NuGet"].split("@")
        url = NUGET_URL.format(id=nuget_id.lower(), version=version.lower())
        member = entry["Source"]["Path"]
        try:
            if url not in downloads:
                downloads[url] = get(url)
            with zipfile.ZipFile(io.BytesIO(downloads[url])) as nupkg:
                data = nupkg.read(member)
        except KeyError:
            problems.append(f"{url}: no member {member!r} in the nupkg")
            continue
        except (OSError, zipfile.BadZipFile) as e:
            problems.append(f"{url}: cannot fetch or read nupkg: {e}")
            continue
        digest = hashlib.sha256(data).hexdigest()
        if digest != entry["Sha256"]:
            problems.append(
                f"{url} {member}: sha256 {digest} does not match pinned {entry['Sha256']}"
            )
            continue
        pending.append((dest, data))
    if problems:
        return [], problems

    written = []
    for dest, data in pending:
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
        written.append(dest.relative_to(repo).as_posix())
    return written, []


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("pack_dir", type=Path)
    parser.add_argument("--manifest", required=True, type=Path)
    args = parser.parse_args(argv)
    written, problems = fetch(args.pack_dir.resolve(), http_get)
    if problems:
        return report(problems)
    args.manifest.write_text("".join(f"{p}\n" for p in written))
    return 0


if __name__ == "__main__":
    sys.exit(main())
