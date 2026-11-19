"""Minimal GitHub REST client (stdlib only).

Any non-2xx response, and any transport failure, raises ``GhApiError`` naming
the endpoint. Nothing is retried, so a rate limit (403/429) or a 5xx can never
be read as "no PR" or "no release": callers fail closed.
"""

import json
import re
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

API_VERSION = "2022-11-28"
TIMEOUT = 60
_NEXT_LINK = re.compile(r'<([^>]+)>\s*;\s*rel="next"')


class GhApiError(Exception):
    def __init__(self, status: int, path: str, detail: str = ""):
        self.status = status
        self.path = path
        super().__init__(f"GitHub API {status} for {path}: {detail[:300]}".rstrip(": "))


class GhApi:
    def __init__(
        self, token: str, *, base: str = "https://api.github.com", opener=None
    ):
        self._token = token
        self._base = base.rstrip("/")
        self._opener = opener or urllib.request.build_opener()

    def _url(self, path: str, params: dict | None = None) -> str:
        url = path if path.startswith("http") else self._base + path
        if params:
            url += ("&" if "?" in url else "?") + urllib.parse.urlencode(params)
        return url

    def _send(self, method, url, path, *, data=None, headers=None):
        """Returns (body bytes, response headers); raises GhApiError on failure."""
        request = urllib.request.Request(url, data=data, method=method)
        request.add_header("Authorization", f"Bearer {self._token}")
        request.add_header("X-GitHub-Api-Version", API_VERSION)
        request.add_header("Accept", "application/vnd.github+json")
        for key, value in (headers or {}).items():
            request.add_header(key, value)
        try:
            with self._opener.open(request, timeout=TIMEOUT) as response:
                return response.read(), response.headers
        except urllib.error.HTTPError as exc:
            raise GhApiError(
                exc.code, path, exc.read().decode("utf-8", "replace")
            ) from exc
        except (urllib.error.URLError, OSError) as exc:
            raise GhApiError(0, path, str(exc)) from exc

    def _json(self, method, path, *, params=None, body=None) -> Any:
        data = None if body is None else json.dumps(body).encode()
        headers = {"Content-Type": "application/json"} if data is not None else None
        raw, _ = self._send(
            method, self._url(path, params), path, data=data, headers=headers
        )
        return json.loads(raw) if raw else None

    def get(self, path: str, params: dict | None = None) -> Any:
        return self._json("GET", path, params=params)

    def get_all(self, path: str, params: dict | None = None) -> list:
        """Follows ``Link: rel="next"`` to the end; returns the concatenated list."""
        url = self._url(path, {"per_page": 100, **(params or {})})
        items: list = []
        while url:
            raw, headers = self._send("GET", url, path)
            items.extend(json.loads(raw) if raw else [])
            match = _NEXT_LINK.search(headers.get("Link") or "")
            url = match.group(1) if match else None
        return items

    def post(self, path: str, body: dict) -> Any:
        return self._json("POST", path, body=body)

    def put(self, path: str, body: dict) -> Any:
        return self._json("PUT", path, body=body)

    def patch(self, path: str, body: dict) -> Any:
        return self._json("PATCH", path, body=body)

    def upload(
        self,
        upload_url: str,
        name: str,
        data: bytes,
        content_type: str = "application/octet-stream",
    ) -> Any:
        """Uploads a release asset; ``upload_url`` may keep its URL template."""
        base = upload_url.split("{", 1)[0]
        raw, _ = self._send(
            "POST",
            self._url(base, {"name": name}),
            base,
            data=data,
            headers={"Content-Type": content_type},
        )
        return json.loads(raw) if raw else None

    def download(self, url: str) -> bytes:
        raw, _ = self._send(
            "GET", self._url(url), url, headers={"Accept": "application/octet-stream"}
        )
        return raw
