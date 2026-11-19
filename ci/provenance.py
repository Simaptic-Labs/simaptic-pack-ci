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
import re
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ci_common import report  # noqa: E402
from package import CSHARP_PREBUILT_PREFIX  # noqa: E402

COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")
START = "<!-- sources:start -->"
END = "<!-- sources:end -->"
TABLE_HEADER = (
    "| Source | Upstream | Commit | License |\n"
    "|---|---|---|---|\n"
)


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
    return TABLE_HEADER + "\n".join(rows) + "\n"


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
    return report(check(args.repo))


if __name__ == "__main__":
    sys.exit(main())
