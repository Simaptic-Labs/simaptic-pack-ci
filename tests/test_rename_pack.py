"""Tests for the throwaway role-scoped pack rename script (``tools/rename_pack.py``)."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))

import rename_pack  # noqa: E402

HANDLER = "from empire.server.common import helpers\nimport empire.server.core.config\n"
CI_POINTER = "uses: empire-pack-ci/.github/workflows/pack.yml@main\n"
PS_LOCAL = '$EmpireOutput = "result"\n'
PLUGIN_YAML = "name: example\ndescription: Empire module pack for demo tooling\n"
URL_LINE = "Tools: https://github.com/PowerShellEmpire/PowerTools\n"
BOF_LINE = "marker: [EMPIRE-BOF-FILE v1]\n"
ATTRIBUTION = "Portions derived from BC-SECURITY/Empire, originally by harmj0y.\n"


def _build_pack(root: Path) -> Path:
    files = {
        "handlers/example.py": HANDLER,
        ".github/workflows/pack.yml": CI_POINTER,
        "modules/run.ps1": PS_LOCAL,
        "pack/plugin.yaml": PLUGIN_YAML,
        "README.md": URL_LINE,
        "notes/payload.txt": BOF_LINE,
        "NOTICE.md": ATTRIBUTION,
    }
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root


def _read(root: Path, rel: str) -> str:
    return (root / rel).read_text(encoding="utf-8")


def _rewrite_one(tmp_path: Path, rel: str, text: str) -> str:
    """Write one file, run the rename with apply=True, return the resulting text."""
    pack = tmp_path / "pack"
    path = pack / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    rename_pack.rename_pack(pack, apply=True)
    return path.read_text(encoding="utf-8")


def test_positives_are_rewritten(tmp_path):
    pack = _build_pack(tmp_path / "pack")

    rename_pack.rename_pack(pack, apply=True)

    assert _read(pack, "handlers/example.py") == (
        "from simaptic.server.common import helpers\n"
        "import simaptic.server.core.config\n"
    )
    assert "simaptic-pack-ci/.github/workflows/pack.yml" in _read(
        pack, ".github/workflows/pack.yml"
    )
    assert _read(pack, "modules/run.ps1") == '$SimapticOutput = "result"\n'
    assert _read(pack, "pack/plugin.yaml") == (
        "name: example\ndescription: Simaptic module pack for demo tooling\n"
    )


@pytest.mark.parametrize(
    ("rel", "text"),
    [
        # URL span shields a would-be dotted import match.
        ("lib/url.py", 'u = "https://h.io/empire.server.x"\n'),
        # URL span shields a $Empire local inside the URL.
        ("modules/url.ps1", '$u = "https://h.io/$EmpireOutput"\n'),
        # URL span shields the bare word Empire on a description line.
        ("pack/url.yaml", "description: see https://h.io/Empire/docs\n"),
        # Standalone attribution line is untouched.
        ("NOTICE.md", ATTRIBUTION),
        # Attribution span shields BC-SECURITY/Empire on a description line.
        ("pack/attr.yaml", "description: Portions derived from BC-SECURITY/Empire\n"),
        # Repo slug from the README stays.
        ("README.md", URL_LINE),
        # BOF marker is uppercase and not matched by any rule.
        ("notes/payload.txt", BOF_LINE),
    ],
)
def test_protected_text_is_left_untouched(tmp_path, rel, text):
    assert _rewrite_one(tmp_path, rel, text) == text


@pytest.mark.parametrize(
    ("rel", "text", "expected"),
    [
        # Attribution is a protected span, not a line skip: the import still rewrites.
        (
            "lib/attr.py",
            "from empire.server.a import b  # BC-SECURITY\n",
            "from simaptic.server.a import b  # BC-SECURITY\n",
        ),
        # A code line that merely mentions Copyright still rewrites.
        (
            "lib/copy.py",
            "from empire.server.a import b  # Copyright BC-SECURITY\n",
            "from simaptic.server.a import b  # Copyright BC-SECURITY\n",
        ),
        (
            "modules/copy.ps1",
            '$EmpireOutput = "x"  # Copyright BC-SECURITY\n',
            '$SimapticOutput = "x"  # Copyright BC-SECURITY\n',
        ),
        # Description rewrites Empire but not the attribution /Empire.
        (
            "pack/attr2.yaml",
            "description: Empire pack, derived from BC-SECURITY/Empire\n",
            "description: Simaptic pack, derived from BC-SECURITY/Empire\n",
        ),
        # Denylisted marker stays; the import on the same line still rewrites.
        (
            "lib/bof.py",
            "from empire.server.z import q  # [EMPIRE-BOF-FILE v1]\n",
            "from simaptic.server.z import q  # [EMPIRE-BOF-FILE v1]\n",
        ),
    ],
)
def test_protected_spans_do_not_block_rest_of_line(tmp_path, rel, text, expected):
    assert _rewrite_one(tmp_path, rel, text) == expected


def test_denylist_span_shields_a_literal_that_matches_a_rule(tmp_path, monkeypatch):
    monkeypatch.setattr(rename_pack, "DENYLIST", ("empire.server.keep",))

    result = _rewrite_one(
        tmp_path,
        "lib/deny.py",
        "x = 'empire.server.keep' + empire.server.a\n",
    )

    assert result == "x = 'empire.server.keep' + simaptic.server.a\n"


def test_changes_carry_role_and_location(tmp_path):
    pack = _build_pack(tmp_path / "pack")

    changes = rename_pack.rename_pack(pack, apply=False)

    by_role = {}
    for change in changes:
        by_role.setdefault(change.role, []).append(change)

    assert {c.role for c in changes} == {"import", "pointer", "brand"}
    assert len(by_role["import"]) == 2
    assert [c.line for c in by_role["import"]] == [1, 2]
    assert by_role["import"][0].file == "handlers/example.py"
    assert by_role["import"][0].before == "from empire.server.common import helpers"
    assert by_role["import"][0].after == "from simaptic.server.common import helpers"
    assert len(by_role["pointer"]) == 1
    assert by_role["pointer"][0].file == ".github/workflows/pack.yml"
    assert len(by_role["brand"]) == 2
    files_with_brand = {c.file for c in by_role["brand"]}
    assert files_with_brand == {"modules/run.ps1", "pack/plugin.yaml"}


def test_multi_rule_line_reports_original_before_and_final_after(tmp_path):
    pack = tmp_path / "pack"
    original = "description: Empire uses empire-pack-ci\n"
    (pack / "pack").mkdir(parents=True)
    (pack / "pack" / "plugin.yaml").write_text(original, encoding="utf-8")

    changes = rename_pack.rename_pack(pack, apply=False)

    final = "description: Simaptic uses simaptic-pack-ci\n"
    assert {c.role for c in changes} == {"pointer", "brand"}
    for change in changes:
        assert change.before == original.rstrip("\n")
        assert change.after == final.rstrip("\n")
    assert (pack / "pack" / "plugin.yaml").read_text(encoding="utf-8") == original


def test_dry_run_computes_changes_without_writing(tmp_path):
    pack = _build_pack(tmp_path / "pack")
    before = {
        rel: _read(pack, rel) for rel in ("handlers/example.py", "modules/run.ps1")
    }

    changes = rename_pack.rename_pack(pack, apply=False)

    assert changes
    assert {rel: _read(pack, rel) for rel in before} == before


def test_second_pass_is_a_noop(tmp_path):
    pack = _build_pack(tmp_path / "pack")

    first = rename_pack.rename_pack(pack, apply=True)
    second = rename_pack.rename_pack(pack, apply=True)

    assert first
    assert second == []


def test_main_runs_with_docstring_stripped(monkeypatch, tmp_path):
    # ``python -OO`` strips docstrings, so ``__doc__`` is None at call time.
    monkeypatch.setattr(rename_pack, "__doc__", None)
    assert rename_pack.main([str(tmp_path / "missing-pack-dir")]) == 2
