"""Tests for the throwaway role-scoped pack rename script (``tools/rename_pack.py``)."""

import sys
from pathlib import Path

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


def test_negatives_are_left_untouched(tmp_path):
    pack = _build_pack(tmp_path / "pack")

    rename_pack.rename_pack(pack, apply=True)

    assert _read(pack, "README.md") == URL_LINE
    assert _read(pack, "notes/payload.txt") == BOF_LINE
    assert _read(pack, "NOTICE.md") == ATTRIBUTION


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
