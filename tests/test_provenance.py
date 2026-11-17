"""Self-test of ``ci/provenance.py``: UPSTREAM.yaml schema, licenses/notices,
and the generated "Sources and licenses" README table.

    poetry -C <empire> run pytest tests/test_provenance.py -v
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
