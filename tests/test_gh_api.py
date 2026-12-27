"""Self-test of the GitHub API client (``ci/gh_api.py``). No network.

uv run --project <simaptic-ce>/server --no-sync pytest tests/test_gh_api.py -v
"""

import io
import json
import sys
import urllib.error
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "ci"))

import gh_api  # noqa: E402


class FakeResponse:
    def __init__(self, body=b"{}", status=200, headers=None):
        self._body = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.status = status
        self.headers = headers or {}

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeOpener:
    """Returns queued responses (or raises queued exceptions) in order."""

    def __init__(self, *queue):
        self.queue = list(queue)
        self.requests = []

    def open(self, request, timeout=None):
        self.requests.append(request)
        item = self.queue.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def http_error(status, url="https://api.github.com/repos/x"):
    return urllib.error.HTTPError(url, status, "err", {}, io.BytesIO(b"nope"))


def test_get_all_follows_link_next():
    opener = FakeOpener(
        FakeResponse(
            [{"n": 1}],
            headers={
                "Link": '<https://api.github.com/repos/x/releases?page=2>; rel="next"'
            },
        ),
        FakeResponse([{"n": 2}]),
    )
    api = gh_api.GhApi("t", opener=opener)
    assert api.get_all("/repos/x/releases") == [{"n": 1}, {"n": 2}]
    assert "per_page=100" in opener.requests[0].full_url
    assert (
        opener.requests[1].full_url == "https://api.github.com/repos/x/releases?page=2"
    )


def test_non_2xx_raises_with_status_and_path():
    api = gh_api.GhApi("t", opener=FakeOpener(http_error(403)))
    with pytest.raises(gh_api.GhApiError) as exc:
        api.get("/repos/x")
    assert exc.value.status == 403
    assert exc.value.path == "/repos/x"
    assert "/repos/x" in str(exc.value)


def test_5xx_raises():
    api = gh_api.GhApi("t", opener=FakeOpener(http_error(502)))
    with pytest.raises(gh_api.GhApiError) as exc:
        api.get("/repos/x")
    assert exc.value.status == 502


def test_error_on_later_page_fails_closed():
    opener = FakeOpener(
        FakeResponse([1], headers={"Link": '<https://api.github.com/p2>; rel="next"'}),
        http_error(429),
    )
    with pytest.raises(gh_api.GhApiError) as exc:
        gh_api.GhApi("t", opener=opener).get_all("/repos/x/pulls")
    assert exc.value.status == 429


def test_network_error_raises():
    api = gh_api.GhApi("t", opener=FakeOpener(urllib.error.URLError("down")))
    with pytest.raises(gh_api.GhApiError) as exc:
        api.get("/repos/x")
    assert exc.value.status == 0


def test_auth_header_sent():
    opener = FakeOpener(FakeResponse({"ok": True}))
    assert gh_api.GhApi("t", opener=opener).get("/repos/x", {"a": "b"}) == {"ok": True}
    req = opener.requests[0]
    assert req.get_header("Authorization") == "Bearer t"
    assert req.get_header("X-github-api-version") == "2022-11-28"
    assert req.full_url == "https://api.github.com/repos/x?a=b"


@pytest.mark.parametrize("method", ["post", "put", "patch"])
def test_write_methods_send_json_body(method):
    opener = FakeOpener(FakeResponse({"id": 1}))
    api = gh_api.GhApi("t", opener=opener)
    assert getattr(api, method)("/repos/x", {"k": "v"}) == {"id": 1}
    req = opener.requests[0]
    assert req.get_method() == method.upper()
    assert json.loads(req.data) == {"k": "v"}
    assert req.get_header("Content-type") == "application/json"


def test_empty_body_returns_none():
    api = gh_api.GhApi("t", opener=FakeOpener(FakeResponse(b"", status=204)))
    assert api.put("/repos/x", {}) is None


def test_upload_strips_url_template():
    opener = FakeOpener(FakeResponse({"id": 9}))
    url = "https://uploads.github.com/repos/x/releases/1/assets{?name,label}"
    assert gh_api.GhApi("t", opener=opener).upload(url, "a b.tar.gz", b"data") == {
        "id": 9
    }
    req = opener.requests[0]
    assert (
        req.full_url
        == "https://uploads.github.com/repos/x/releases/1/assets?name=a+b.tar.gz"
    )
    assert req.get_method() == "POST"
    assert req.data == b"data"
    assert req.get_header("Content-type") == "application/octet-stream"


def test_download_sends_octet_stream_accept():
    opener = FakeOpener(FakeResponse(b"\x00\x01"))
    url = "https://api.github.com/repos/x/releases/assets/5"
    assert gh_api.GhApi("t", opener=opener).download(url) == b"\x00\x01"
    assert opener.requests[0].get_header("Accept") == "application/octet-stream"
    assert opener.requests[0].get_header("Authorization") == "Bearer t"


def redirect(status, location):
    return urllib.error.HTTPError(
        "https://api.github.com/x", status, "redir", {"Location": location}, None
    )


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
def test_download_redirect_drops_auth(status):
    s3 = "https://objects.githubusercontent.com/signed?X-Amz-Signature=abc"
    opener = FakeOpener(redirect(status, s3), FakeResponse(b"payload"))
    api = gh_api.GhApi("t", opener=opener)
    assert (
        api.download("https://api.github.com/repos/x/releases/assets/5") == b"payload"
    )
    first, second = opener.requests
    assert first.get_header("Authorization") == "Bearer t"
    assert second.full_url == s3
    assert second.get_header("Authorization") is None
    assert second.get_header("X-github-api-version") is None
    assert second.get_header("Accept") is None


def test_download_same_host_redirect_keeps_auth():
    opener = FakeOpener(
        redirect(302, "/repos/x/releases/assets/6"), FakeResponse(b"payload")
    )
    api = gh_api.GhApi("t", opener=opener)
    assert (
        api.download("https://api.github.com/repos/x/releases/assets/5") == b"payload"
    )
    second = opener.requests[1]
    assert second.full_url == "https://api.github.com/repos/x/releases/assets/6"
    assert second.get_header("Authorization") == "Bearer t"
    assert second.get_header("Accept") == "application/octet-stream"


def test_download_direct_url_sends_no_auth_no_octet_stream():
    cdn = "https://objects.githubusercontent.com/signed?sig=abc"
    redir = urllib.error.HTTPError(
        "https://github.com/x", 302, "redir", {"Location": cdn}, None
    )
    opener = FakeOpener(redir, FakeResponse(b"tarball"))
    api = gh_api.GhApi("t", opener=opener)
    url = "https://github.com/Simaptic-Labs/simaptic-pack-foo/releases/download/v1.0.0/foo-1.0.0.tar.gz"
    assert api.download(url) == b"tarball"
    first, second = opener.requests
    assert first.get_header("Authorization") is None
    assert first.get_header("Accept") is None
    assert second.get_header("Authorization") is None


def test_download_redirect_loop_fails_closed():
    loop = [redirect(302, "https://s3.example/a")] * (gh_api.MAX_REDIRECTS + 1)
    with pytest.raises(gh_api.GhApiError):
        gh_api.GhApi("t", opener=FakeOpener(*loop)).download("/repos/x/assets/5")


def test_default_opener_does_not_follow_redirects():
    api = gh_api.GhApi("t")
    assert any(isinstance(h, gh_api._NoRedirect) for h in api._opener.handlers)


def test_get_all_object_page_with_key():
    opener = FakeOpener(
        FakeResponse(
            {"total_count": 3, "workflow_runs": [{"n": 1}, {"n": 2}]},
            headers={"Link": '<https://api.github.com/p2>; rel="next"'},
        ),
        FakeResponse({"total_count": 3, "workflow_runs": [{"n": 3}]}),
    )
    api = gh_api.GhApi("t", opener=opener)
    runs = api.get_all("/repos/x/actions/runs", key="workflow_runs")
    assert runs == [{"n": 1}, {"n": 2}, {"n": 3}]


def test_get_all_object_page_without_key_raises():
    api = gh_api.GhApi("t", opener=FakeOpener(FakeResponse({"workflow_runs": []})))
    with pytest.raises(gh_api.GhApiError) as exc:
        api.get_all("/repos/x/actions/runs")
    assert exc.value.path == "/repos/x/actions/runs"


@pytest.mark.parametrize("page", [[1], {"other": []}, {"workflow_runs": "x"}])
def test_get_all_bad_shape_with_key_raises(page):
    api = gh_api.GhApi("t", opener=FakeOpener(FakeResponse(page)))
    with pytest.raises(gh_api.GhApiError):
        api.get_all("/repos/x/actions/runs", key="workflow_runs")
