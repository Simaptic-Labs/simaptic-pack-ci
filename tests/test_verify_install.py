"""Self-test of the path assembly in ``bundle/verify_install.py``.

    pytest tests/test_verify_install.py -v

Needs no Simaptic checkout and no sibling-core install: the fake checkout is
built in ``tmp_path``.
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "bundle"))

import verify_install  # noqa: E402


def test_pruned_checkout_uses_src_layout(tmp_path):
    fake = tmp_path / "checkout"
    (fake / "src/simaptic").mkdir(parents=True)
    (fake / "src/simaptic/__init__.py").write_text("")
    (fake / "src/simaptic/server/modules/x").mkdir(parents=True)
    (fake / "src/simaptic/server/modules/x/y.yaml").write_text("id: x/y\n")
    (fake / "src/simaptic/server/data/module_source").mkdir(parents=True)
    (fake / "src/simaptic/server/data/module_source/z.ps1").write_text("")
    (fake / "pyproject.toml").write_text("[project]\nname = 'simaptic-ce'\n")
    dest = tmp_path / "pruned"

    result = verify_install.pruned_checkout(fake, dest, [])

    assert result == dest
    assert (dest / "src/simaptic/__init__.py").is_file()
    assert (dest / "src/simaptic/server/modules/x/y.yaml").is_file()
    assert not (dest / "src/simaptic/server/data/module_source").exists()
    assert not (dest / "empire").exists()
