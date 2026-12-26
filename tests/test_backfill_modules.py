"""``tools/backfill_modules.py``. Needs core importable, so run under the Simaptic
checkout's environment:

    uv run --project <simaptic-ce>/server --no-sync pytest tests/test_backfill_modules.py
"""

import hashlib
import importlib.util
import io
import tarfile
from pathlib import Path

import pytest
import yaml
from conftest import require_core

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location(
    "backfill_modules", ROOT / "tools/backfill_modules.py"
)
backfill = importlib.util.module_from_spec(spec)
spec.loader.exec_module(backfill)


@pytest.fixture(autouse=True)
def _core():
    require_core(checkout=False)


def make_pack(path: Path, ids=("a/one", "b/two")) -> str:
    with tarfile.open(path, "w:gz") as tar:

        def add(name, data):
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))

        add("plugin.yaml", b"name: p\nmodules_dir: modules\n")
        for i in ids:
            add(f"modules/{i}.yaml", b"name: x\n")
    return hashlib.sha256(path.read_bytes()).hexdigest()


def registry(tmp_path, sha=None) -> Path:
    tar = tmp_path / "p.tar.gz"
    real = make_pack(tar)
    doc = {
        "schema_version": 2,
        "plugins": [
            {
                "name": "pack",
                "description": "d",
                "versions": [
                    {
                        "name": "1.0.0",
                        "tar_url": tar.as_uri(),
                        "sha256": sha or real,
                        "plugin_api": 1,
                        "contents": ["modules"],
                    }
                ],
            },
            {
                "name": "simaptic-default",
                "description": "meta",
                "versions": [
                    {
                        "name": "1.0.0",
                        "plugin_api": 1,
                        "dependencies": ["pack==1.0.0"],
                    }
                ],
            },
        ],
    }
    path = tmp_path / "registry.yaml"
    path.write_text(yaml.safe_dump(doc, sort_keys=False))
    return path


def test_backfill_adds_modules_to_content_versions_only(tmp_path):
    path = registry(tmp_path)
    before = yaml.safe_load(path.read_text())
    backfill.backfill(path)
    after = yaml.safe_load(path.read_text())
    pack = after["plugins"][0]["versions"][0]
    from simaptic.server.core.plugin_validation import module_ids_in_tar

    expected = module_ids_in_tar(tmp_path / "p.tar.gz")
    assert expected and pack["modules"] == expected
    assert after["plugins"][1] == before["plugins"][1]
    del pack["modules"]
    assert after == before
    # idempotent: a second run changes nothing
    snapshot = path.read_bytes()
    backfill.backfill(path)
    assert path.read_bytes() == snapshot


def test_sha_mismatch_raises_and_leaves_file_untouched(tmp_path):
    path = registry(tmp_path, sha="0" * 64)
    original = path.read_bytes()
    with pytest.raises(backfill.CIError, match="sha256"):
        backfill.backfill(path)
    assert path.read_bytes() == original


def test_refuses_a_file_safe_dump_would_reformat(tmp_path):
    path = registry(tmp_path)
    path.write_text(path.read_text().replace("description: d", "description: 'd'"))
    original = path.read_bytes()
    with pytest.raises(backfill.CIError, match="byte-for-byte"):
        backfill.backfill(path)
    assert path.read_bytes() == original


def test_a_failed_download_is_a_backfill_error(tmp_path):
    path = registry(tmp_path)
    original = path.read_bytes()

    def fetch(url):
        raise backfill.GhApiError(404, url, "gone")

    with pytest.raises(backfill.CIError, match=r"pack 1\.0\.0: download failed"):
        backfill.backfill(path, fetch=fetch)
    assert path.read_bytes() == original


def test_a_pack_with_no_modules_is_left_without_the_key(tmp_path):
    # publish_entry omits an empty ``modules``, so backfill must too, or every
    # such release would look like it still needs a backfill.
    path = registry(tmp_path)
    tar = tmp_path / "p.tar.gz"
    old = yaml.safe_load(path.read_text())["plugins"][0]["versions"][0]["sha256"]
    path.write_text(path.read_text().replace(old, make_pack(tar, ids=())))
    original = path.read_bytes()
    assert backfill.backfill(path) == 0
    assert path.read_bytes() == original


def test_reads_and_writes_the_registry_as_utf8(tmp_path, monkeypatch):
    # The locale's encoding is not UTF-8 everywhere (LANG=C, Windows cp1252).
    path = registry(tmp_path)
    seen = []
    read, write = Path.read_text, Path.write_text

    def read_text(self, *a, **k):
        if self == path:
            seen.append(("read", k.get("encoding")))
        return read(self, *a, **k)

    def write_text(self, *a, **k):
        if self == path:
            seen.append(("write", k.get("encoding")))
        return write(self, *a, **k)

    monkeypatch.setattr(Path, "read_text", read_text)
    monkeypatch.setattr(Path, "write_text", write_text)
    backfill.backfill(path)
    assert seen == [("read", "utf-8"), ("write", "utf-8")]
