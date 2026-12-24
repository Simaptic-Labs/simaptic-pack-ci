"""Self-test of ``ci/provenance.py``: UPSTREAM.yaml schema, licenses/notices,
and the generated "Sources and licenses" README table.

    uv run --project <simaptic-ce>/server --no-sync pytest tests/test_provenance.py -v
"""

import sys
import textwrap
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "ci"))

import provenance  # noqa: E402


SA = "abcdef0123456789abcdef0123456789abcdef01"
SB = "0123456789abcdef0123456789abcdef01234567"

README_MARKERS = (
    "## Sources and licenses\n\n"
    "<!-- sources:start -->\n"
    "{body}"
    "<!-- sources:end -->\n"
)


def _write_repo(tmp_path, upstream, *, src=("alpha", "beta"), readme_body=None, readme_sans_markers=False):
    repo = tmp_path / "pack"
    (repo / "src").mkdir(parents=True)
    for d in src:
        (repo / "src" / d).mkdir()
        (repo / "src" / d / "entry.c").write_text(f"// {d}\n")
    (repo / "UPSTREAM.yaml").write_text(yaml.safe_dump(upstream))
    if readme_body is not None:
        content = "# pack\n\n"
        if not readme_sans_markers:
            content += README_MARKERS.format(body=readme_body)
        else:
            content += readme_body
        (repo / "README.md").write_text(content)
    return repo


def _upstream_clean():
    return {
        "sources": {
            "alpha": {
                "repo": "https://github.com/owner/alpha",
                "commit": SA,
                "path": "src/alpha",
                "license": "MIT",
                "author": "Alpha Author",
                "differs": [],
            },
            "beta": {
                "repo": "https://github.com/owner/beta",
                "commit": SB,
                "path": "",
                "license": "none",
                "author": "Beta Author",
                "differs": [],
            },
        }
    }


def test_clean_repo_passes(tmp_path):
    up = _upstream_clean()
    repo = _write_repo(tmp_path, up)
    (repo / "src/alpha/LICENSE").write_text("alpha-upstream-license\n")
    (repo / "src/beta/NOTICE").write_text(
        "No license file in upstream.\n"
        "Author: Beta Author.\n"
        "Source: https://github.com/owner/beta @ "
        + SB
        + "\nRedistributed with attribution as part of an Empire module pack.\n"
    )
    body = provenance.sources_table(repo)
    (repo / "README.md").write_text(
        "# pack\n\n" + README_MARKERS.format(body=body)
    )
    assert provenance.check(repo) == []


def test_src_dir_without_upstream_entry_fails(tmp_path):
    up = _upstream_clean()
    repo = _write_repo(tmp_path, up, src=("alpha", "beta", "new"))
    (repo / "src/alpha/LICENSE").write_text("alpha-upstream-license\n")
    (repo / "src/beta/NOTICE").write_text("no license upstream\n")
    body = provenance.sources_table(repo)
    (repo / "README.md").write_text(
        "# pack\n\n" + README_MARKERS.format(body=body)
    )
    problems = provenance.check(repo)
    assert len(problems) == 1, problems
    assert "src/new" in problems[0]


def test_bad_commit_fails(tmp_path):
    up = _upstream_clean()
    up["sources"]["alpha"]["commit"] = "abc"
    repo = _write_repo(tmp_path, up)
    (repo / "src/alpha/LICENSE").write_text("alpha-upstream-license\n")
    (repo / "src/beta/NOTICE").write_text("no license upstream\n")
    body = provenance.sources_table(repo)
    (repo / "README.md").write_text(
        "# pack\n\n" + README_MARKERS.format(body=body)
    )
    problems = provenance.check(repo)
    assert any("alpha" in p and "commit" in p for p in problems), problems


def test_missing_license_or_notice_fails(tmp_path):
    up = _upstream_clean()
    repo = _write_repo(tmp_path, up)
    # No LICENSE in src/alpha; No NOTICE in src/beta
    body = provenance.sources_table(repo)
    (repo / "README.md").write_text(
        "# pack\n\n" + README_MARKERS.format(body=body)
    )
    problems = provenance.check(repo)
    # One per missing-file problem.
    assert any("src/alpha" in p and "LICENSE" in p for p in problems), problems
    assert any("src/beta" in p and "NOTICE" in p for p in problems), problems


def test_unknown_key_fails(tmp_path):
    # Typos in schema keys (e.g. "respo" for "repo") would otherwise go silent.
    up = _upstream_clean()
    up["sources"]["alpha"]["respo"] = "https://github.com/typo/repo"
    up["sources"]["alpha"]["bogus"] = 42
    repo = _write_repo(tmp_path, up)
    (repo / "src/alpha/LICENSE").write_text("alpha-upstream-license\n")
    (repo / "src/beta/NOTICE").write_text("no license upstream\n")
    body = provenance.sources_table(repo)
    (repo / "README.md").write_text(
        "# pack\n\n" + README_MARKERS.format(body=body)
    )
    problems = provenance.check(repo)
    assert any("src/alpha" in p and "respo" in p for p in problems), problems
    assert any("src/alpha" in p and "bogus" in p for p in problems), problems


def test_readme_table_out_of_date_fails(tmp_path):
    up = _upstream_clean()
    repo = _write_repo(tmp_path, up)
    (repo / "src/alpha/LICENSE").write_text("alpha-upstream-license\n")
    (repo / "src/beta/NOTICE").write_text("no license upstream\n")
    # README has wrong content between markers.
    (repo / "README.md").write_text(
        "# pack\n\n" + README_MARKERS.format(body="stale table here\n")
    )
    problems = provenance.check(repo)
    assert any("README" in p and "sources table" in p.lower() for p in problems), problems


# --- C# packs: libraries under pack/module_source/csharp/<lib>/ ---------------


def _write_csharp_repo(tmp_path, upstream, libs=("Alpha", "Beta")):
    repo = tmp_path / "cspack"
    base = repo / "pack/module_source/csharp"
    for lib in libs:
        (base / lib).mkdir(parents=True)
        (base / lib / "Entry.cs").write_text(f"// {lib}\n")
    (repo / "UPSTREAM.yaml").write_text(yaml.safe_dump(upstream))
    return repo


def _csharp_upstream():
    up = _upstream_clean()
    up["sources"] = {"Alpha": up["sources"]["alpha"], "Beta": up["sources"]["beta"]}
    up["sources"]["Alpha"]["excluded"] = ["Alpha/References/x.dll"]
    return up


def _finish_csharp(repo):
    base = repo / "pack/module_source/csharp"
    (base / "Alpha/LICENSE.txt").write_text("alpha license\n")
    (base / "Beta/NOTICE").write_text("no license upstream\n")
    (repo / "README.md").write_text(
        "# pack\n\n" + README_MARKERS.format(body=provenance.sources_table(repo))
    )


def test_csharp_lib_dirs_checked(tmp_path):
    repo = _write_csharp_repo(tmp_path, _csharp_upstream())
    _finish_csharp(repo)
    assert provenance.check(repo) == []
    assert "`pack/module_source/csharp/Alpha`" in provenance.sources_table(repo)


def test_csharp_lib_without_upstream_entry_fails(tmp_path):
    repo = _write_csharp_repo(tmp_path, _csharp_upstream(), libs=("Alpha", "Beta", "Gamma"))
    _finish_csharp(repo)
    problems = provenance.check(repo)
    assert any("pack/module_source/csharp/Gamma" in p and "no entry" in p for p in problems)


def test_csharp_lib_missing_license_fails(tmp_path):
    repo = _write_csharp_repo(tmp_path, _csharp_upstream())
    _finish_csharp(repo)
    (repo / "pack/module_source/csharp/Alpha/LICENSE.txt").unlink()
    problems = provenance.check(repo)
    assert any("Alpha" in p and "LICENSE" in p for p in problems)


def test_excluded_must_be_a_list(tmp_path):
    up = _csharp_upstream()
    up["sources"]["Alpha"]["excluded"] = "x.dll"
    repo = _write_csharp_repo(tmp_path, up)
    _finish_csharp(repo)
    assert any("excluded must be a list" in p for p in provenance.check(repo))


def test_has_sources(tmp_path):
    assert provenance.has_sources(_write_csharp_repo(tmp_path, _csharp_upstream()))
    assert not provenance.has_sources(tmp_path / "empty")


def test_csharp_prebuilt_artifact_dir_is_not_vendored_source(tmp_path):
    repo = _write_csharp_repo(tmp_path, _csharp_upstream())
    _finish_csharp(repo)
    prebuilt = repo / "pack/module_source/csharp/prebuilt"
    prebuilt.mkdir()
    (prebuilt / "RunCoff.exe").write_bytes(b"MZ")
    assert provenance.check(repo) == []
    assert "prebuilt" not in provenance.sources_table(repo)


def test_other_unlisted_csharp_dir_still_fails_beside_prebuilt(tmp_path):
    repo = _write_csharp_repo(tmp_path, _csharp_upstream(), libs=("Alpha", "Beta", "Gamma"))
    _finish_csharp(repo)
    (repo / "pack/module_source/csharp/prebuilt").mkdir()
    problems = provenance.check(repo)
    assert any("csharp/Gamma" in p and "no entry" in p for p in problems)
    assert not any("prebuilt" in p for p in problems)


# --- references: section ------------------------------------------------------

NUGET_REF = {
    "Name": "Foo",
    "Location": "nuget/Foo/1.0.0/Foo.dll",
    "Source": {"NuGet": "Foo@1.0.0", "Path": "lib/net48/Foo.dll"},
    "Sha256": "a" * 64,
    "Deploy": "Merge",
}
COM_REF = {
    "Name": "Interop.Bar",
    "Location": "com/Interop.Bar.dll",
    "Source": {"Committed": {"Upstream": f"owner/alpha@{SA}:lib/Interop.Bar.dll"}},
    "Sha256": "b" * 64,
    "Deploy": "EmbedInterop",
}
NUGET_UP = {
    "location": "nuget/Foo/1.0.0/Foo.dll",
    "nuget": "Foo@1.0.0",
    "license": "MIT",
    "author": "Foo Author",
}
COM_UP = {
    "location": "com/Interop.Bar.dll",
    "committed": {"upstream": f"owner/alpha@{SA}:lib/Interop.Bar.dll"},
    "license": "MIT",
    "author": "Alpha Author",
}


def _ref_repo(tmp_path, refs, module_refs, *, com_bytes=None):
    up = _csharp_upstream()
    if refs is not None:
        up["references"] = refs
    repo = _write_csharp_repo(tmp_path, up)
    pack = repo / "pack"
    (pack / "plugin.yaml").write_text("name: demo\n")
    (pack / "modules").mkdir()
    (pack / "modules/m.yaml").write_text(
        yaml.safe_dump({"csharp": {"ReferenceAssemblies": module_refs}})
    )
    if com_bytes is not None:
        dll = pack / "module_source/references/com/Interop.Bar.dll"
        dll.parent.mkdir(parents=True)
        dll.write_bytes(com_bytes)
    _finish_csharp(repo)
    return repo


def test_references_section_matches_modules(tmp_path):
    repo = _ref_repo(tmp_path, [NUGET_UP, COM_UP], [NUGET_REF, COM_REF])
    assert provenance.check(repo) == []


def test_reference_missing_from_upstream(tmp_path):
    repo = _ref_repo(tmp_path, [NUGET_UP], [NUGET_REF, COM_REF])
    problems = provenance.check(repo)
    assert any("no references entry" in p and "com/Interop.Bar.dll" in p for p in problems)


def test_upstream_reference_without_module_entry(tmp_path):
    repo = _ref_repo(tmp_path, [NUGET_UP, COM_UP], [NUGET_REF])
    problems = provenance.check(repo)
    assert any("not pinned by any module" in p and "com/Interop.Bar.dll" in p for p in problems)


def test_reference_unknown_key_rejected(tmp_path):
    repo = _ref_repo(tmp_path, [{**NUGET_UP, "licence": "MIT"}], [NUGET_REF])
    assert any("unknown key 'licence'" in p for p in provenance.check(repo))


def test_sources_table_renders_reference_rows(tmp_path):
    repo = _ref_repo(tmp_path, [NUGET_UP, COM_UP], [NUGET_REF, COM_REF])
    table = provenance.sources_table(repo)
    assert "### Reference assemblies" in table
    assert "| Assembly | Source | License | Author |" in table
    assert "| `nuget/Foo/1.0.0/Foo.dll` | NuGet `Foo@1.0.0` | MIT | Foo Author |" in table
    assert "| `com/Interop.Bar.dll` | upstream `" in table


def test_sources_table_without_references_unchanged(tmp_path):
    repo = _ref_repo(tmp_path, None, [])
    assert "Reference assemblies" not in provenance.sources_table(repo)


def test_committed_upstream_bytes_checked(tmp_path):
    repo = _ref_repo(tmp_path, [COM_UP], [COM_REF], com_bytes=b"dll-bytes")
    url = f"https://raw.githubusercontent.com/owner/alpha/{SA}/lib/Interop.Bar.dll"
    assert provenance.upstream_reference_problems(repo, lambda u: b"dll-bytes") == []
    problems = provenance.upstream_reference_problems(
        repo, lambda u: b"other" if u == url else b""
    )
    assert len(problems) == 1 and "differs from upstream" in problems[0]


def test_malformed_committed_does_not_crash_table(tmp_path):
    bad = {**COM_UP, "committed": {"upstream": "o/r@c:p", "tlbimp": "x.tlb"}}
    repo = _ref_repo(tmp_path, [bad], [COM_REF])
    assert "tlbimp `x.tlb`, upstream `o/r@c:p`" in provenance.sources_table(repo)
    assert any("exactly one of upstream or tlbimp" in p for p in provenance.check(repo))
