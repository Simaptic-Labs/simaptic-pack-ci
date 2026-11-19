"""Shared test fixtures."""

import copy

import pytest


class FakeGhApi:
    """In-memory stand-in for ``gh_api.GhApi``.

    ``responses`` maps ``(METHOD, path)`` to a canned response or an Exception
    instance (raised when called). ``path`` is matched exactly, without the
    query string: ``params`` are recorded, never matched. ``get_all`` returns
    its canned list as-is (``key`` is accepted and ignored: the canned
    value is already the concatenated list). A call with no canned entry
    raises ``KeyError``, so a test never silently reads an unplanned endpoint.

    Every call is recorded in ``calls`` as ``(method, path, params_or_body)``;
    ``upload`` records ``("UPLOAD", upload_url, (name, data, content_type))``
    and ``download`` records ``("DOWNLOAD", url, None)``.
    """

    def __init__(self, responses=None):
        self.responses = dict(responses or {})
        self.calls = []

    def _call(self, method, path, arg):
        self.calls.append((method, path, arg))
        result = self.responses[(method, path)]
        if isinstance(result, Exception):
            raise result
        return copy.deepcopy(result)

    def get(self, path, params=None):
        return self._call("GET", path, params)

    def get_all(self, path, params=None, key=None):
        return self._call("GET_ALL", path, params)

    def post(self, path, body):
        return self._call("POST", path, body)

    def put(self, path, body):
        return self._call("PUT", path, body)

    def patch(self, path, body):
        return self._call("PATCH", path, body)

    def upload(self, upload_url, name, data, content_type="application/octet-stream"):
        return self._call("UPLOAD", upload_url, (name, data, content_type))

    def download(self, url):
        return self._call("DOWNLOAD", url, None)


@pytest.fixture
def fake_gh():
    return FakeGhApi()
