"""Test the one-time URL migration script."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "ci"))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "registry-ci"))

from conftest import FakeGhApi  # noqa: E402

import migrate_direct_urls as mig  # noqa: E402

REPO = "Simaptic-Labs/simaptic-pack-foo"
ASSET_ID = "12345"
API_URL = f"https://api.github.com/repos/{REPO}/releases/assets/{ASSET_ID}"
DIRECT_URL = f"https://github.com/{REPO}/releases/download/v1.0.0/foo-1.0.0.tar.gz"


def test_migrate_entry_converts_api_url():
    api = FakeGhApi({
        ("GET", f"/repos/{REPO}/releases/assets/{ASSET_ID}"): {
            "name": "foo-1.0.0.tar.gz",
            "browser_download_url": DIRECT_URL,
        },
    })
    entry = {"tar_url": API_URL}
    result = mig.migrate_entry(api, entry)
    assert result == DIRECT_URL


def test_migrate_entry_skips_direct_url():
    api = FakeGhApi()
    entry = {"tar_url": DIRECT_URL}
    result = mig.migrate_entry(api, entry)
    assert result is None
    assert api.calls == []


def test_migrate_rewrites_registry_in_place():
    api = FakeGhApi({
        ("GET", f"/repos/{REPO}/releases/assets/{ASSET_ID}"): {
            "name": "foo-1.0.0.tar.gz",
            "browser_download_url": DIRECT_URL,
        },
    })
    registry = {
        "plugins": [{
            "name": "foo",
            "versions": [{"name": "1.0.0", "tar_url": API_URL}],
        }],
    }
    changed = mig.migrate(api, registry)
    assert changed == 1
    assert registry["plugins"][0]["versions"][0]["tar_url"] == DIRECT_URL


def test_migrate_skips_already_direct():
    api = FakeGhApi()
    registry = {
        "plugins": [{
            "name": "foo",
            "versions": [{"name": "1.0.0", "tar_url": DIRECT_URL}],
        }],
    }
    changed = mig.migrate(api, registry)
    assert changed == 0
