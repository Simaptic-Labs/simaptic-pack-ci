"""``ci/list_modules.py`` prints the module ids of one pack archive as JSON.

    SIMAPTIC_CHECKOUT=<v8 checkout> uv run --project <simaptic-ce>/server --no-sync pytest tests/test_list_modules.py -v

Skipped without core's environment.
"""

import io
import json
import os
import sys
import tarfile
from pathlib import Path

import pytest
from conftest import require_core

ROOT = Path(__file__).resolve().parent.parent
CHECKOUT = os.environ.get("SIMAPTIC_CHECKOUT")
if CHECKOUT:
    sys.path.insert(
        0, str(Path(CHECKOUT) / "server/src")
    )  # server/ layout: the package is server/src/simaptic
sys.path.insert(0, str(ROOT / "ci"))

import list_modules  # noqa: E402


@pytest.fixture(autouse=True)
def _core():
    require_core(checkout=False)


def _tar(path: Path, files: dict[str, str]) -> Path:
    with tarfile.open(path, "w:gz") as tar:
        for name, text in files.items():
            data = text.encode()
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return path


def test_prints_sorted_module_ids_and_skips_templates(tmp_path, capsys):
    archive = _tar(
        tmp_path / "pack.tar.gz",
        {
            "plugin.yaml": "name: P\nversion: 1.0.0\nmodules_dir: modules\n",
            "modules/csharp/b_mod.yaml": "name: b\n",
            "modules/csharp/a_mod.yaml": "name: a\n",
            "modules/csharp/csharp_template.yaml": "name: t\n",
            "other/x.yaml": "name: x\n",
        },
    )
    assert list_modules.main([str(archive)]) == 0
    out = capsys.readouterr().out
    assert out.count("\n") == 1
    ids = json.loads(out)
    assert ids == sorted(ids) and len(ids) == 2
    assert not any("template" in i or i.startswith("x") for i in ids)


def test_pack_without_modules_dir_prints_empty_list(tmp_path, capsys):
    archive = _tar(
        tmp_path / "meta.tar.gz", {"plugin.yaml": "name: M\nversion: 1.0.0\n"}
    )
    assert list_modules.main([str(archive)]) == 0
    assert capsys.readouterr().out.strip() == "[]"
