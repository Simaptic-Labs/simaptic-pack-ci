"""Self-test of the path assembly in ``bundle/verify_install.py``.

    pytest tests/test_verify_install.py -v

Needs no Simaptic checkout and no sibling-core install: the fake checkout is
built in ``tmp_path``.
"""

import io
import subprocess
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
    _write(fake / "server/src/simaptic/__init__.py")
    _write(fake / "server/src/simaptic/server/modules/x/y.yaml", "id: x/y\n")
    _write(fake / "server/src/simaptic/server/data/module_source/z.ps1")
    # A core module the pack ships (must be pruned) and an unrelated one (kept).
    _write(
        fake / "server/src/simaptic/server/modules/powershell/foo/bar.yaml", "id: foo/bar\n"
    )
    _write(fake / "server/src/simaptic/server/modules/powershell/keep/keep.yaml", "id: keep\n")
    _write(fake / "server/pyproject.toml", "[project]\nname = 'simaptic-ce'\n")
    pack = _pack_tarball(
        tmp_path / "pack.tar.gz",
        {"pack/modules/powershell/foo/bar.yaml": "id: foo/bar\n"},
    )
    dest = tmp_path / "pruned"

    result = verify_install.pruned_checkout(fake, dest, [pack])

    assert result == dest
    assert (dest / "server/src/simaptic/__init__.py").is_file()
    assert (dest / "server/src/simaptic/server/modules/x/y.yaml").is_file()
    assert not (dest / "server/src/simaptic/server/data/module_source").exists()
    assert not (dest / "empire").exists()
    # The pack owns powershell/foo/bar: removed from the server/src/simaptic modules tree.
    assert not (dest / "server/src/simaptic/server/modules/powershell/foo/bar.yaml").exists()
    # An unrelated core module survives: the unlink targeted the right tree.
    assert (dest / "server/src/simaptic/server/modules/powershell/keep/keep.yaml").is_file()


def test_run_driver_forwards_simaptic_token_and_strips_host_prefix(
    tmp_path, monkeypatch
):
    """The core reads SIMAPTIC_-prefixed env; the forwarded token uses that
    name, and the host's SIMAPTIC_* vars never leak into the driver env."""
    seen = {}

    def fake_run(command, **kwargs):
        seen["env"] = kwargs["env"]
        return subprocess.CompletedProcess(command, 1, "", "")

    monkeypatch.setenv("SIMAPTIC_LEAK", "host")
    monkeypatch.setattr(verify_install.subprocess, "run", fake_run)
    verify_install.run_driver(tmp_path, tmp_path, "t", {}, token=True)
    env = seen["env"]
    assert env["SIMAPTIC_PLUGIN_MARKETPLACE__GITHUB__TOKEN"] == verify_install.TOKEN
    assert "SIMAPTIC_LEAK" not in env
