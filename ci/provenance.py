"""Check vendored-source provenance and license files (BOF ``src/`` and C#
``pack/module_source/csharp/``), and render the
"Sources and licenses" README table.

A pack that vendors upstream C sources under ``src/<dir>/`` carries an
``UPSTREAM.yaml`` at the repo root recording where each source came from,
the exact upstream commit the copy matches, its license and any local
differences. For every ``src/<dir>/`` the pack either keeps upstream's
verbatim ``LICENSE`` file (when upstream has one) or a short ``NOTICE``
explaining the source origin when no upstream license exists. The pack
``README.md`` carries a generated "Sources and licenses" table listing
each source, its upstream, the pinned short commit and the license, kept
in sync with ``UPSTREAM.yaml`` through this module's ``sources_table``.

``check(repo)`` returns one ``error: ...`` string per problem (``[]`` when
clean); ``sources_table(repo)`` returns the table body the README's
``<!-- sources:start -->`` / ``<!-- sources:end -->`` delimiters bracket.

The CLI mirrors ``validate.py``: ``provenance.py <pack repo>`` exits 0 when
clean and 1 after printing each problem to stderr.
"""

import argparse
import hashlib
import re
import sys
import urllib.request
from pathlib import Path
from typing import Callable

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
import references  # noqa: E402
from ci_common import CIError, load_yaml, plugin_config, report  # noqa: E402
from package import CSHARP_PREBUILT_PREFIX  # noqa: E402

COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")
START = "<!-- sources:start -->"
END = "<!-- sources:end -->"
TABLE_HEADER = (
    "| Source | Upstream | Commit | License |\n"
    "|---|---|---|---|\n"
)
REFERENCE_HEADER = (
    "| Assembly | Source | License | Author |\n"
    "|---|---|---|---|\n"
)
REFERENCE_KEYS = {"location", "nuget", "committed", "license", "author"}


def _load_upstream(repo: Path) -> tuple[dict, list[str]]:
    """Return (sources_dict, problems)."""
    problems: list[str] = []
    up_path = repo / "UPSTREAM.yaml"
    if not up_path.is_file():
        return {}, [f"{repo.name}: UPSTREAM.yaml is missing"]
    try:
        data = yaml.safe_load(up_path.read_text()) or {}
    except yaml.YAMLError as exc:
        return {}, [f"UPSTREAM.yaml: YAML error: {exc}"]
    sources = data.get("sources")
    if not isinstance(sources, dict) or not sources:
        return {}, ["UPSTREAM.yaml: missing or empty 'sources' mapping"]
    return sources, problems


def _load_references(repo: Path) -> list:
    """The UPSTREAM.yaml ``references:`` list (``[]`` when absent or unreadable;
    ``_load_upstream`` reports an unreadable file)."""
    try:
        data = yaml.safe_load((repo / "UPSTREAM.yaml").read_text()) or {}
    except (OSError, yaml.YAMLError):
        return []
    refs = data.get("references") if isinstance(data, dict) else None
    return refs if refs is not None else []


# Where a pack keeps vendored upstream source: BOF packs under ``src/<dir>/``,
# C# packs under ``pack/module_source/csharp/<lib>/`` (the engine's
# ``--source-root``). The first that exists is the pack's source base.
SOURCE_BASES = ("src", "pack/module_source/csharp")
LICENSE_NAMES = ("LICENSE", "LICENSE.txt", "LICENSE.md", "COPYING")


def _source_base(repo: Path) -> str | None:
    for base in SOURCE_BASES:
        if (repo / base).is_dir():
            return base
    return None


def has_sources(repo: Path) -> bool:
    """Whether the pack vendors upstream source that provenance applies to."""
    return _source_base(Path(repo)) is not None


def _src_dirs(repo: Path, base: str) -> list[str]:
    """Vendored-source directories under ``base``.

    The CI-built ``csharp/prebuilt/`` artifact directory (restored before
    validate) is build output, not vendored source, so it is skipped.
    """
    built = Path(CSHARP_PREBUILT_PREFIX.rstrip("/"))
    return sorted(
        p.name
        for p in (repo / base).iterdir()
        if p.is_dir() and p.relative_to(repo) != built
    )


def _check_entry(label: str, entry: dict, src_dir: Path) -> list[str]:
    problems: list[str] = []
    # Required and allowed keys.  Flagging unknown keys catches typos like
    # `respository:` for `repository:`; any new schema addition must be added
    # to allowed.
    required = ("repo", "commit", "path", "license", "author", "differs")
    allowed = set(required) | {"rename_map", "excluded"}
    for key in required:
        if key not in entry:
            problems.append(f"{label}: UPSTREAM.yaml missing key {key!r}")
    for key in sorted(set(entry) - allowed):
        problems.append(f"{label}: UPSTREAM.yaml has unknown key {key!r}")
    repo_url = entry.get("repo", "")
    if not isinstance(repo_url, str) or not repo_url.startswith("https://"):
        problems.append(f"{label}: repo must be an https:// URL")
    commit = entry.get("commit", "")
    if not isinstance(commit, str) or not COMMIT_RE.fullmatch(commit):
        problems.append(f"{label}: commit must be a 40-char hex sha (got {commit!r})")
    lic = entry.get("license", "")
    if not isinstance(lic, str) or not lic:
        problems.append(f"{label}: license must be a non-empty SPDX id or 'none'")
    for key in ("differs", "excluded"):
        value = entry.get(key, None)
        if value is not None and not isinstance(value, list):
            problems.append(f"{label}: {key} must be a list")
    # LICENSE vs NOTICE requirement depends on license value.
    if isinstance(lic, str) and lic:
        if lic == "none":
            if not (src_dir / "NOTICE").is_file():
                problems.append(
                    f"{label}: license is 'none' so {label}/NOTICE must "
                    "exist (naming author, upstream URL and commit, and that "
                    "the source is redistributed with attribution)"
                )
        else:
            if not any((src_dir / n).is_file() for n in LICENSE_NAMES):
                problems.append(
                    f"{label}: license {lic} requires {label}/LICENSE "
                    "(verbatim copy of upstream's license file, under its "
                    f"upstream name: one of {', '.join(LICENSE_NAMES)})"
                )
    return problems


def _entry_source(entry: dict):
    """A ``references:`` entry's source as ``("nuget", str)`` or
    ``("committed", {kind: value})`` (``None`` when neither is set)."""
    if entry.get("nuget") is not None:
        return ("nuget", entry["nuget"])
    if entry.get("committed") is not None:
        return ("committed", entry["committed"])
    return None


def _module_source(entry: dict):
    """The same shape from a module YAML pinned reference's ``Source``."""
    source = entry.get("Source") or {}
    if source.get("NuGet") is not None:
        return ("nuget", source["NuGet"])
    committed = source.get("Committed")
    if isinstance(committed, dict):
        return (
            "committed",
            {k.lower(): v for k, v in committed.items() if v is not None},
        )
    return None


def _pinned_module_references(repo: Path) -> list[tuple[str, dict]]:
    modules = repo / "pack" / "modules"
    found = []
    if not modules.is_dir():
        return found
    for path in sorted(modules.rglob("*")):
        if not (path.is_file() and path.suffix in {".yaml", ".yml"}):
            continue
        try:
            raw = load_yaml(path)
        except CIError:
            continue
        for entry in references.pinned_references(raw):
            found.append((path.relative_to(repo).as_posix(), entry))
    return found


def _reference_problems(repo: Path, refs: list) -> list[str]:
    problems: list[str] = []
    if not isinstance(refs, list):
        return ["UPSTREAM.yaml: 'references' must be a list"]
    declared: dict[str, tuple] = {}
    for i, entry in enumerate(refs):
        if not isinstance(entry, dict):
            problems.append(f"UPSTREAM.yaml: references[{i}] must be a mapping")
            continue
        label = f"UPSTREAM.yaml: reference {entry.get('location', i)!r}"
        for key in sorted(set(entry) - REFERENCE_KEYS):
            problems.append(f"{label} has unknown key {key!r}")
        for key in ("location", "license", "author"):
            if not isinstance(entry.get(key), str) or not entry[key]:
                problems.append(f"{label}: {key} must be a non-empty string")
        if (entry.get("nuget") is None) == (entry.get("committed") is None):
            problems.append(f"{label}: needs exactly one of nuget or committed")
        committed = entry.get("committed")
        if committed is not None and not (
            isinstance(committed, dict)
            and len(committed) == 1
            and set(committed) <= {"upstream", "tlbimp"}
        ):
            problems.append(
                f"{label}: committed must be a mapping with exactly one of "
                "upstream or tlbimp"
            )
        if isinstance(entry.get("location"), str):
            declared[entry["location"]] = (entry, _entry_source(entry))
    pinned: dict[str, tuple[str, object]] = {}
    for label, entry in _pinned_module_references(repo):
        location = entry.get("Location")
        if isinstance(location, str):
            pinned.setdefault(location, (label, _module_source(entry)))
    for location, (label, source) in sorted(pinned.items()):
        if location not in declared:
            problems.append(
                f"UPSTREAM.yaml: no references entry for {location!r} (pinned in {label})"
            )
        elif declared[location][1] != source:
            problems.append(
                f"UPSTREAM.yaml: reference {location!r} source differs from "
                f"the one pinned in {label}"
            )
    for location in sorted(set(declared) - set(pinned)):
        problems.append(
            f"UPSTREAM.yaml: reference {location!r} is not pinned by any module YAML"
        )
    return problems


def upstream_reference_problems(
    repo: Path, get: Callable[[str], bytes]
) -> list[str]:
    """Compare each committed ``upstream:`` reference with the upstream file.

    Only references whose ``<repo>@<commit>`` matches a ``sources:`` entry are
    checked; ``get`` fetches a raw.githubusercontent.com URL.
    """
    repo = Path(repo)
    sources, _ = _load_upstream(repo)
    pinned_at = {
        (str(e.get("repo", "")).rstrip("/").replace("https://github.com/", ""), e.get("commit"))
        for e in sources.values()
        if isinstance(e, dict)
    }
    problems: list[str] = []
    for entry in _load_references(repo):
        committed = entry.get("committed") if isinstance(entry, dict) else None
        spec = committed.get("upstream") if isinstance(committed, dict) else None
        if not isinstance(spec, str):
            continue
        slug, at, rest = spec.partition("@")
        commit, colon, path = rest.partition(":")
        if not (at and colon and slug and commit and path):
            problems.append(
                f"UPSTREAM.yaml: reference {entry.get('location')!r}: committed.upstream "
                "must be '<repo>@<commit>:<path>'"
            )
            continue
        if (slug, commit) not in pinned_at:
            continue
        label = f"UPSTREAM.yaml: reference {entry.get('location')!r}"
        try:
            source_dir = plugin_config(repo).get("module_source_dir") or "module_source"
        except CIError as e:
            problems.append(str(e))
            break
        local = repo / "pack" / source_dir / "references" / entry["location"]
        if not local.is_file():
            problems.append(f"{label}: committed file {local.relative_to(repo)} is missing")
            continue
        url = f"https://raw.githubusercontent.com/{slug}/{commit}/{path}"
        try:
            upstream = get(url)
        except Exception as e:  # noqa: BLE001 - any fetch failure is a problem line
            problems.append(f"{label}: cannot fetch {url}: {e}")
            continue
        if hashlib.sha256(local.read_bytes()).hexdigest() != hashlib.sha256(upstream).hexdigest():
            problems.append(f"{label}: committed file differs from upstream {url}")
    return problems


def _reference_source_cell(entry: dict) -> str:
    kind = _entry_source(entry)
    if kind is None:
        return ""
    if kind[0] == "nuget":
        return f"NuGet `{kind[1]}`"
    committed = kind[1]
    if not isinstance(committed, dict):
        return f"`{committed}`"
    return ", ".join(f"{k} `{v}`" for k, v in committed.items())


def sources_table(repo: Path) -> str:
    """Render the README table body for ``repo/UPSTREAM.yaml``.

    Includes the leading header and ends with a trailing newline. A repo
    without an ``UPSTREAM.yaml`` or a broken one returns ``""`` so that
    ``check`` can report the root cause; the caller never calls
    ``sources_table`` on a repo that failed ``_load_upstream``.
    """
    sources, _ = _load_upstream(repo)
    if not sources:
        return ""
    base = _source_base(Path(repo)) or "src"
    rows = []
    for name in sorted(sources):
        e = sources[name]
        repo_url = str(e.get("repo", "")).rstrip("/")
        slug = repo_url.replace("https://github.com/", "")
        commit = str(e.get("commit", ""))
        short = commit[:7] if commit else ""
        lic = str(e.get("license", ""))
        upstream_cell = f"[{slug}]({repo_url})" if slug else repo_url
        commit_cell = f"[`{short}`]({repo_url}/tree/{commit})" if commit else ""
        rows.append(f"| `{base}/{name}` | {upstream_cell} | {commit_cell} | {lic} |")
    table = TABLE_HEADER + "\n".join(rows) + "\n"
    refs = [r for r in _load_references(Path(repo)) if isinstance(r, dict)]
    if refs:
        ref_rows = [
            f"| `{r.get('location', '')}` | {_reference_source_cell(r)} "
            f"| {r.get('license', '')} | {r.get('author', '')} |"
            for r in sorted(refs, key=lambda r: str(r.get("location", "")))
        ]
        table += (
            "\n### Reference assemblies\n\n"
            + REFERENCE_HEADER
            + "\n".join(ref_rows)
            + "\n"
        )
    return table


def _readme_table_body(repo: Path) -> tuple[str | None, str | None]:
    """Return (body_between_markers, error_or_None).

    Body includes a trailing newline when present. ``None`` body means the
    README or its markers are missing.
    """
    path = repo / "README.md"
    if not path.is_file():
        return None, "README.md: missing"
    text = path.read_text()
    i = text.find(START)
    if i < 0:
        return None, f"README.md: missing {START!r} marker"
    j = text.find(END, i + len(START))
    if j < 0:
        return None, f"README.md: missing {END!r} marker"
    body = text[i + len(START):j].lstrip("\n")
    return body, None


def check(repo: Path) -> list[str]:
    """Return ``[]`` when the pack's provenance is clean; otherwise a list of
    one-line problem descriptions. Only called for packs that actually carry
    vendored sources (``has_sources(repo)``).
    """
    repo = Path(repo).resolve()
    problems: list[str] = []
    sources, load_problems = _load_upstream(repo)
    problems.extend(load_problems)
    if not sources:
        return problems
    base = _source_base(repo)
    src_dirs = _src_dirs(repo, base) if base else []
    base = base or "src"
    entry_names = set(sources)
    # Source dirs missing from UPSTREAM.yaml.
    for name in src_dirs:
        if name not in entry_names:
            problems.append(f"{base}/{name}: no entry in UPSTREAM.yaml")
    # Entries without source dirs.
    for name in sorted(entry_names - set(src_dirs)):
        problems.append(f"UPSTREAM.yaml: entry {name!r} has no {base}/{name}/ directory")
    # Per-entry schema + LICENSE/NOTICE.
    for name in sorted(entry_names & set(src_dirs)):
        problems.extend(
            _check_entry(f"{base}/{name}", sources[name], repo / base / name)
        )
    problems.extend(_reference_problems(repo, _load_references(repo)))
    # README table.
    expected = sources_table(repo)
    body, err = _readme_table_body(repo)
    if err:
        problems.append(err)
    elif body != expected:
        problems.append(
            "README.md: sources table between the sources:start/sources:end markers "
            "is out of date (regenerate with provenance.sources_table(repo))"
        )
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("repo", type=Path, help="the pack repository root")
    args = parser.parse_args(argv)
    problems = check(args.repo)
    problems += upstream_reference_problems(
        args.repo, lambda url: urllib.request.urlopen(url, timeout=60).read()
    )
    return report(problems)


if __name__ == "__main__":
    sys.exit(main())
