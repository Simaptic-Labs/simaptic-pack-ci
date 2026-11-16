"""Self-test of ``ci/package_bofs.py``: determinism, member layout, failure
cases. No Empire checkout needed; the fixture is a synthetic pack tree.

    poetry -C <empire> run pytest tests/test_ci_bof.py -v
"""

import hashlib
import io
import sys
import tarfile
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "ci"))

import package_bofs  # noqa: E402


@pytest.fixture
def pack(tmp_path):
    """A minimal BOF pack tree: plugin.yaml + two .o files in two modules."""
    root = tmp_path / "pack-repo"
    bof = root / "pack/module_source/bof"
    (bof / "alpha").mkdir(parents=True)
    (bof / "beta").mkdir(parents=True)
    (bof / "alpha/mod.x86.o").write_bytes(b"\x00alpha-x86-contents")
    (bof / "alpha/mod.x64.o").write_bytes(b"\x00alpha-x64-contents")
    (bof / "beta/mod.x64.o").write_bytes(b"\x00beta-contents")
    (root / "pack/plugin.yaml").write_text(
        yaml.safe_dump({"name": "Pack Fixture", "version": "1.2.3"})
    )
    return root


def _members(archive: bytes) -> dict[str, tuple[str, int, int]]:
    """Member name → (sha256, mode, size); regular files only."""
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tar:
        found = {}
        for member in tar.getmembers():
            if not member.isfile():
                continue
            data = tar.extractfile(member).read()
            found[member.name] = (hashlib.sha256(data).hexdigest(), member.mode, member.mtime)
        return found


def test_package_writes_archive_and_sha256(pack, tmp_path, capsys):
    out = tmp_path / "dist"
    rc = package_bofs.main([str(pack), "--tag", "v1.2.3", "--out", str(out)])
    assert rc == 0
    archive = out / "pack_fixture-1.2.3-bofs.tar.gz"
    sidecar = out / "pack_fixture-1.2.3-bofs.tar.gz.sha256"
    assert archive.is_file()
    assert sidecar.is_file()
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    assert sidecar.read_text() == f"{digest}  {archive.name}\n"
    assert f"sha256 {digest}" in capsys.readouterr().out


def test_member_layout(pack, tmp_path):
    out = tmp_path / "dist"
    package_bofs.main([str(pack), "--tag", "v1.2.3", "--out", str(out)])
    archive = (out / "pack_fixture-1.2.3-bofs.tar.gz").read_bytes()
    members = _members(archive)
    assert set(members) == {
        "module_source/bof/alpha/mod.x64.o",
        "module_source/bof/alpha/mod.x86.o",
        "module_source/bof/beta/mod.x64.o",
    }
    for _, mode, mtime in members.values():
        assert mode == 0o644
        assert mtime == 0


def test_deterministic_bytes(pack, tmp_path):
    out_a, out_b = tmp_path / "a", tmp_path / "b"
    package_bofs.main([str(pack), "--tag", "v1.2.3", "--out", str(out_a)])
    package_bofs.main([str(pack), "--tag", "v1.2.3", "--out", str(out_b)])
    archive = "pack_fixture-1.2.3-bofs.tar.gz"
    assert (out_a / archive).read_bytes() == (out_b / archive).read_bytes()


def test_tag_version_mismatch(pack, tmp_path, capsys):
    out = tmp_path / "dist"
    rc = package_bofs.main([str(pack), "--tag", "v9.9.9", "--out", str(out)])
    assert rc == 1
    assert "does not equal v1.2.3" in capsys.readouterr().err


def test_empty_build_is_rejected(tmp_path, capsys):
    root = tmp_path / "pack-repo"
    (root / "pack/module_source/bof").mkdir(parents=True)
    (root / "pack/plugin.yaml").write_text(
        yaml.safe_dump({"name": "Pack Fixture", "version": "1.0.0"})
    )
    rc = package_bofs.main([str(root), "--tag", "v1.0.0", "--out", str(tmp_path / "dist")])
    assert rc == 1
    assert "no .o files found" in capsys.readouterr().err


def test_missing_bof_subdir(tmp_path, capsys):
    root = tmp_path / "pack-repo"
    (root / "pack").mkdir(parents=True)
    (root / "pack/plugin.yaml").write_text(
        yaml.safe_dump({"name": "Pack Fixture", "version": "1.0.0"})
    )
    rc = package_bofs.main([str(root), "--tag", "v1.0.0", "--out", str(tmp_path / "dist")])
    assert rc == 1
    assert "not found" in capsys.readouterr().err
