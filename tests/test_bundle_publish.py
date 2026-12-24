"""Self-test of the idempotent bundle publish (``bundle/publish.py``).

uv run --project <simaptic-ce>/server --no-sync pytest tests/test_bundle_publish.py -v
"""

import hashlib
import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "ci"))
sys.path.insert(0, str(ROOT / "bundle"))

from gh_api import GhApiError  # noqa: E402

from conftest import FakeGhApi  # noqa: E402


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


publish = _load("bundle_publish", ROOT / "bundle/publish.py")

REPO = "Simaptic-Labs/simaptic-module-bundle"
REF = "1.4.0"
TAG_PATH = f"/repos/{REPO}/releases/tags/bundle-{REF}"
UPLOAD_URL = "https://uploads.github.com/repos/x/releases/1/assets{?name,label}"
NAMES = [
    "simaptic-module-bundle-1.4.0.tar.gz",
    "registry.yaml.sha256",
    "SHA256SUMS",
]


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def write_out(out: Path, content=None) -> dict[str, bytes]:
    files = {n: (content or {}).get(n, n.encode()) for n in NAMES}
    files["handoff.yaml"] = b"ref: 1.4.0\n"
    dest = out / REF
    dest.mkdir(parents=True)
    for name, data in files.items():
        (dest / name).write_bytes(data)
    return files


def digests(files):
    return {n: sha(files[n]) for n in NAMES}


def test_published_files_match_hand_made_release():
    assert publish.PUBLISHED_FILES(REF) == NAMES


def test_plan_no_release_creates_and_uploads_all():
    plan = publish.plan_publish(None, digests({n: n.encode() for n in NAMES}))
    assert plan.create_release is True
    assert sorted(plan.upload) == sorted(NAMES)
    assert plan.conflicts == []


def test_plan_identical_is_noop():
    cut = {"a": "1", "b": "2"}
    plan = publish.plan_publish(dict(cut), cut)
    assert (plan.create_release, plan.upload, plan.conflicts) == (False, [], [])


def test_plan_subset_uploads_missing_only():
    plan = publish.plan_publish({"a": "1"}, {"a": "1", "b": "2"})
    assert (plan.create_release, plan.upload, plan.conflicts) == (False, ["b"], [])


def test_plan_differing_digest_conflicts():
    plan = publish.plan_publish({"a": "1", "b": "9"}, {"a": "1", "b": "2", "c": "3"})
    assert plan.conflicts == ["b"]
    assert plan.upload == ["c"]


def test_existing_assets_404_is_none():
    api = FakeGhApi({("GET", TAG_PATH): GhApiError(404, TAG_PATH, "Not Found")})
    assert publish.existing_assets(api, REPO, REF) is None


def test_existing_assets_other_error_propagates():
    api = FakeGhApi({("GET", TAG_PATH): GhApiError(403, TAG_PATH, "rate limit")})
    with pytest.raises(GhApiError):
        publish.existing_assets(api, REPO, REF)


def test_existing_assets_uses_digest_field():
    api = FakeGhApi(
        {
            ("GET", TAG_PATH): {
                "assets": [{"name": "SHA256SUMS", "digest": "sha256:" + "ab" * 32}]
            }
        }
    )
    assert publish.existing_assets(api, REPO, REF) == {"SHA256SUMS": "ab" * 32}
    assert not [c for c in api.calls if c[0] == "DOWNLOAD"]


def test_existing_assets_hashes_when_digest_absent():
    url = "https://api.github.com/repos/x/releases/assets/7"
    api = FakeGhApi(
        {
            ("GET", TAG_PATH): {"assets": [{"name": "SHA256SUMS", "url": url}]},
            ("DOWNLOAD", url): b"payload",
        }
    )
    assert publish.existing_assets(api, REPO, REF) == {"SHA256SUMS": sha(b"payload")}


def test_publish_creates_release_and_uploads_three(tmp_path):
    files = write_out(tmp_path)
    api = FakeGhApi(
        {
            ("GET", TAG_PATH): GhApiError(404, TAG_PATH, "Not Found"),
            ("GET_ALL", f"/repos/{REPO}/releases"): [],
            ("POST", f"/repos/{REPO}/releases"): {"upload_url": UPLOAD_URL},
            **{("UPLOAD", UPLOAD_URL): {}},
        }
    )
    assert publish.publish(api, REPO, REF, tmp_path) == 0
    post = [c for c in api.calls if c[0] == "POST"][0]
    assert post[2] == {
        "tag_name": "bundle-1.4.0",
        "name": "simaptic-module-bundle 1.4.0",
        "target_commitish": "main",
        "draft": False,
        "prerelease": False,
    }
    uploads = {c[2][0]: c[2][1] for c in api.calls if c[0] == "UPLOAD"}
    assert uploads == {n: files[n] for n in NAMES}


def test_handoff_not_uploaded(tmp_path):
    write_out(tmp_path)
    api = FakeGhApi(
        {
            ("GET", TAG_PATH): GhApiError(404, TAG_PATH, "Not Found"),
            ("GET_ALL", f"/repos/{REPO}/releases"): [],
            ("POST", f"/repos/{REPO}/releases"): {"upload_url": UPLOAD_URL},
            ("UPLOAD", UPLOAD_URL): {},
        }
    )
    publish.publish(api, REPO, REF, tmp_path)
    assert "handoff.yaml" not in [c[2][0] for c in api.calls if c[0] == "UPLOAD"]


def test_publish_identical_is_noop(tmp_path):
    files = write_out(tmp_path)
    api = FakeGhApi(
        {
            ("GET", TAG_PATH): {
                "upload_url": UPLOAD_URL,
                "assets": [
                    {"name": n, "digest": "sha256:" + sha(files[n])} for n in NAMES
                ],
            }
        }
    )
    assert publish.publish(api, REPO, REF, tmp_path) == 0
    assert [c[0] for c in api.calls] == ["GET"]


def test_publish_uploads_missing_to_existing_release(tmp_path):
    files = write_out(tmp_path)
    api = FakeGhApi(
        {
            ("GET", TAG_PATH): {
                "upload_url": UPLOAD_URL,
                "assets": [
                    {"name": n, "digest": "sha256:" + sha(files[n])} for n in NAMES[:2]
                ],
            },
            ("UPLOAD", UPLOAD_URL): {},
        }
    )
    assert publish.publish(api, REPO, REF, tmp_path) == 0
    assert [c[2][0] for c in api.calls if c[0] == "UPLOAD"] == [NAMES[2]]


def test_publish_conflict_uploads_nothing(tmp_path, capsys):
    files = write_out(tmp_path)
    assets = [{"name": n, "digest": "sha256:" + sha(files[n])} for n in NAMES[1:]]
    assets.append({"name": NAMES[0], "digest": "sha256:" + "0" * 64})
    api = FakeGhApi({("GET", TAG_PATH): {"upload_url": UPLOAD_URL, "assets": assets}})
    assert publish.publish(api, REPO, REF, tmp_path) == 1
    assert NAMES[0] in capsys.readouterr().out
    assert not [c for c in api.calls if c[0] in ("UPLOAD", "POST")]


def test_existing_draft_refuses_without_create(tmp_path, capsys):
    write_out(tmp_path)
    api = FakeGhApi(
        {
            ("GET", TAG_PATH): GhApiError(404, TAG_PATH, "Not Found"),
            ("GET_ALL", f"/repos/{REPO}/releases"): [
                {"tag_name": "bundle-1.3.0", "draft": False},
                {"tag_name": "bundle-1.4.0", "draft": True},
            ],
        }
    )
    assert publish.publish(api, REPO, REF, tmp_path) == 1
    assert "draft" in capsys.readouterr().out
    assert not [c for c in api.calls if c[0] in ("UPLOAD", "POST")]


def test_duplicate_asset_name_is_conflict(tmp_path):
    files = write_out(tmp_path)
    good = {"name": NAMES[0], "digest": "sha256:" + sha(files[NAMES[0]])}
    bad = {"name": NAMES[0], "digest": "sha256:" + "0" * 64}
    rest = [{"name": n, "digest": "sha256:" + sha(files[n])} for n in NAMES[1:]]
    api = FakeGhApi(
        {("GET", TAG_PATH): {"upload_url": UPLOAD_URL, "assets": [bad, good, *rest]}}
    )
    assert publish.publish(api, REPO, REF, tmp_path) == 1
    assert not [c for c in api.calls if c[0] in ("UPLOAD", "POST")]


def test_broken_upload_asset_refuses(tmp_path, capsys):
    files = write_out(tmp_path)
    assets = [{"name": n, "digest": "sha256:" + sha(files[n])} for n in NAMES[1:]]
    assets.append({"name": NAMES[0], "state": "starter", "url": "u"})
    api = FakeGhApi({("GET", TAG_PATH): {"upload_url": UPLOAD_URL, "assets": assets}})
    with pytest.raises(GhApiError, match="state 'starter'"):
        publish.publish(api, REPO, REF, tmp_path)
    assert not [c for c in api.calls if c[0] in ("POST", "UPLOAD")]
