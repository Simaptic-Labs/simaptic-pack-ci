"""Pinned reference assembly rules (mirrors SimapticCompiler ``ReferenceAssembly.ValidatePinned``).

A C# module YAML lists reference assemblies under ``csharp.ReferenceAssemblies``
and ``csharp.ReferenceSourceLibraries[*].ReferenceAssemblies``. An entry is
*pinned* iff it has any of ``Source``, ``Sha256``, ``Deploy``; a pinned entry
needs all three. Unpinned entries are ignored.
"""

import re
from pathlib import Path

from ci_common import SHA256, plugin_config, sha256_file
from package import tracked_files

PIN_KEYS = ("Source", "Sha256", "Deploy")
DEPLOYS = ("Merge", "EmbedInterop", "OsProvided")


def _csharp(raw) -> dict:
    csharp = raw.get("csharp") if isinstance(raw, dict) else None
    return csharp if isinstance(csharp, dict) else {}


def _entries(raw) -> list:
    csharp = _csharp(raw)
    entries = list(csharp.get("ReferenceAssemblies") or [])
    for library in csharp.get("ReferenceSourceLibraries") or []:
        if isinstance(library, dict):
            entries += list(library.get("ReferenceAssemblies") or [])
    return entries


def _is_pinned(entry) -> bool:
    return isinstance(entry, dict) and any(entry.get(k) is not None for k in PIN_KEYS)


def pinned_references(raw: dict) -> list[dict]:
    return [e for e in _entries(raw) if _is_pinned(e)]


def _blank(value) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def _entry_problems(label: str, entry: dict) -> list[str]:
    if any(entry.get(k) is None for k in PIN_KEYS):
        return [
            f"{label} is partially pinned: Source, Sha256 and Deploy must all be set"
        ]
    problems = []
    source, deploy = entry["Source"], entry["Deploy"]
    if deploy not in DEPLOYS:
        problems.append(f"{label}: Deploy must be one of {', '.join(DEPLOYS)}")
    if not isinstance(source, dict):
        return problems + [f"{label}: Source must be a mapping"]
    nuget, committed = source.get("NuGet"), source.get("Committed")
    if _blank(nuget) == (committed is None):
        return problems + [f"{label}: Source must have exactly one of NuGet or Committed"]
    if not _blank(nuget):
        parts = str(nuget).split("@")
        if len(parts) != 2 or not all(parts):
            problems.append(f"{label}: Source.NuGet must be '<id>@<version>'")
        if _blank(source.get("Path")):
            problems.append(f"{label}: Source.NuGet requires Source.Path")
    else:
        if not _blank(source.get("Path")):
            problems.append(f"{label}: Source.Path is only valid with Source.NuGet")
        c = committed if isinstance(committed, dict) else {}
        if _blank(c.get("Upstream")) == _blank(c.get("Tlbimp")):
            problems.append(
                f"{label}: Source.Committed must have exactly one of Upstream or Tlbimp"
            )
        if deploy != "EmbedInterop":
            problems.append(f"{label}: Committed sources require Deploy: EmbedInterop")
    sha = entry["Sha256"]
    if not isinstance(sha, str) or not SHA256.fullmatch(sha):
        problems.append(f"{label}: Sha256 must be 64 lowercase hex characters")
    return problems


def _location_problems(label: str, entry: dict) -> list[str]:
    location = entry.get("Location")
    if not isinstance(location, str) or not location:
        return [f"{label}: Location is required"]
    path = location
    if "\\" in path:
        return [f"{label}: Location {location!r} must use '/' separators, not backslashes"]
    if path.startswith("/") or ".." in path.split("/") or re.match(r"^[A-Za-z]:", path):
        return [f"{label}: Location {location!r} must be relative with no '..'"]
    problems = []
    if not path.lower().endswith(".dll"):
        problems.append(f"{label}: Location {location!r} must end with .dll")
    source = entry.get("Source")
    if isinstance(source, dict):
        nuget = source.get("NuGet")
        if not _blank(nuget):
            parts = str(nuget).split("@")
            if len(parts) == 2 and all(parts):
                prefix = f"nuget/{parts[0]}/{parts[1]}/"
                if not path.startswith(prefix):
                    problems.append(
                        f"{label}: Location {location!r} must start with {prefix}"
                    )
        elif source.get("Committed") is not None and not path.startswith("com/"):
            problems.append(f"{label}: Location {location!r} must start with com/")
    return problems


def reference_problems(module_id: str, raw: dict) -> list[str]:
    pinned = pinned_references(raw)
    if not pinned:
        return []
    csharp = _csharp(raw)
    problems = []
    versions = csharp.get("CompatibleDotNetVersions") or []
    if not isinstance(versions, list) or len(versions) != 1:
        problems.append(
            f"{module_id}: a module with pinned references must list exactly one "
            "CompatibleDotNetVersions entry"
        )
    for entry in pinned:
        label = f"{module_id}: reference assembly {entry.get('Name')!r}"
        entry_problems = _entry_problems(label, entry)
        problems += entry_problems
        if entry.get("Source") is not None:
            problems += _location_problems(label, entry)
        if entry.get("Deploy") == "Merge" and csharp.get("MergeReferences") is not True:
            problems.append(f"{label}: Deploy: Merge requires csharp.MergeReferences: true")
    return problems


def location_conflicts(modules: list[tuple[str, dict]]) -> list[str]:
    seen: dict[str, tuple[str, dict]] = {}
    problems = []
    for module_id, raw in modules:
        for entry in pinned_references(raw):
            location = entry.get("Location")
            if not isinstance(location, str):
                continue
            first = seen.setdefault(location, (module_id, entry))
            if first[1].get("Sha256") != entry.get("Sha256") or first[1].get(
                "Source"
            ) != entry.get("Source"):
                problems.append(
                    f"{module_id}: reference Location {location!r} conflicts with "
                    f"{first[0]} (different Sha256 or Source)"
                )
    return problems


def tracked_dll_problems(repo: Path, modules: list[tuple[str, dict]]) -> list[str]:
    source_dir = plugin_config(repo).get("module_source_dir") or "module_source"
    com = f"pack/{source_dir}/references/com/"
    # Only the C# areas hold reference assemblies; a .dll elsewhere in
    # module_source is a module payload (e.g. invoke_ntsd's ntsdexts_x64.dll).
    # Same scope as package.check_no_binaries.
    csharp_areas = (f"pack/{source_dir}/csharp/", f"pack/{source_dir}/references/")
    committed = {}
    for _, raw in modules:
        for entry in pinned_references(raw):
            source = entry.get("Source")
            if (
                isinstance(source, dict)
                and source.get("Committed") is not None
                and isinstance(entry.get("Location"), str)
            ):
                committed[f"pack/{source_dir}/references/{entry['Location']}"] = entry
    problems = []
    for path in tracked_files(repo):
        if not path.lower().endswith(".dll") or not path.startswith(csharp_areas):
            continue
        if not path.startswith(com):
            problems.append(
                f"{path}: tracked .dll must live under {com} (NuGet references are "
                "fetched in CI, never committed)"
            )
        elif path not in committed:
            problems.append(f"{path}: tracked .dll is not the Location of a Committed entry")
        elif sha256_file(Path(repo) / path) != committed[path].get("Sha256"):
            problems.append(f"{path}: sha256 does not match the Committed entry's Sha256")
    return problems
