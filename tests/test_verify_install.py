"""Self-test of the path assembly in ``bundle/verify_install.py``.

    pytest tests/test_verify_install.py -v

Needs no Simaptic checkout and no sibling-core install: the fake checkout is
built in ``tmp_path``.
"""

import io
import sys
import tarfile
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "bundle"))

import verify_install  # noqa: E402


def _write(path: Path, text: str = "") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def _pack_tarball(path: Path, members: dict[str, str]) -> Path:
    """A pack archive shaped like the real ones: ``plugin.yaml`` names the
    ``modules_dir`` root, and the module files sit under that root."""
    plugin = yaml.safe_dump({"modules_dir": "pack/modules"}).encode()
    with tarfile.open(path, "w:gz") as tar:
        info = tarfile.TarInfo("plugin.yaml")
        info.size = len(plugin)
        tar.addfile(info, io.BytesIO(plugin))
        for name, text in members.items():
            data = text.encode()
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return path


def test_pruned_checkout_uses_src_layout(tmp_path):
    fake = tmp_path / "checkout"
    _write(fake / "src/simaptic/__init__.py")
    _write(fake / "src/simaptic/server/modules/x/y.yaml", "id: x/y\n")
    _write(fake / "src/simaptic/server/data/module_source/z.ps1")
    # A core module the pack ships (must be pruned) and an unrelated one (kept).
    _write(
        fake / "src/simaptic/server/modules/powershell/foo/bar.yaml", "id: foo/bar\n"
    )
    _write(fake / "src/simaptic/server/modules/powershell/keep/keep.yaml", "id: keep\n")
    _write(fake / "pyproject.toml", "[project]\nname = 'simaptic-ce'\n")
    pack = _pack_tarball(
        tmp_path / "pack.tar.gz",
        {"pack/modules/powershell/foo/bar.yaml": "id: foo/bar\n"},
    )
    dest = tmp_path / "pruned"

    result = verify_install.pruned_checkout(fake, dest, [pack])

    assert result == dest
    assert (dest / "src/simaptic/__init__.py").is_file()
    assert (dest / "src/simaptic/server/modules/x/y.yaml").is_file()
    assert not (dest / "src/simaptic/server/data/module_source").exists()
    assert not (dest / "empire").exists()
    # The pack owns powershell/foo/bar: removed from the src/simaptic modules tree.
    assert not (dest / "src/simaptic/server/modules/powershell/foo/bar.yaml").exists()
    # An unrelated core module survives: the unlink targeted the right tree.
    assert (dest / "src/simaptic/server/modules/powershell/keep/keep.yaml").is_file()
