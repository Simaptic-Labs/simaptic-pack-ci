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
REDIRECTS = (301, 302, 303, 307, 308)
MAX_REDIRECTS = 5
_NEXT_LINK = re.compile(r'<([^>]+)>\s*;\s*rel="next"')


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Surfaces 3xx as HTTPError so the caller decides whether to send credentials."""

    def redirect_request(self, *args, **kwargs):
        return None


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
        self._opener = opener or urllib.request.build_opener(_NoRedirect)

    def _url(self, path: str, params: dict | None = None) -> str:
        url = path if path.startswith("http") else self._base + path
        if params:
            url += ("&" if "?" in url else "?") + urllib.parse.urlencode(params)
        return url

    def _send(
        self, method, url, path, *, data=None, headers=None, auth=True, redirect=False
    ):
        """Returns (body bytes, response headers); raises GhApiError on failure.

        ``auth=False`` sends no GitHub credentials or API headers. With
        ``redirect=True`` a 3xx returns ``(None, headers)`` instead of raising.
        """
        request = urllib.request.Request(url, data=data, method=method)
        if auth:
            request.add_header("Authorization", f"Bearer {self._token}")
            request.add_header("X-GitHub-Api-Version", API_VERSION)
            request.add_header("Accept", "application/vnd.github+json")
        for key, value in (headers or {}).items():
            request.add_header(key, value)
        try:
            with self._opener.open(request, timeout=TIMEOUT) as response:
                return response.read(), response.headers
        except urllib.error.HTTPError as exc:
            if redirect and exc.code in REDIRECTS:
                return None, exc.headers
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

    def get_all(
        self, path: str, params: dict | None = None, key: str | None = None
    ) -> list:
        """Follows ``Link: rel="next"`` to the end; returns the concatenated list.

        Without ``key`` every page must be a JSON list. With ``key`` every page
        must be an object whose ``key`` holds a list (e.g. ``workflow_runs``).
        Any other shape raises GhApiError rather than yielding wrong data.
        """
        url = self._url(path, {"per_page": 100, **(params or {})})
        items: list = []
        while url:
            raw, headers = self._send("GET", url, path)
            page = json.loads(raw) if raw else None
            if key is not None:
                page = page.get(key) if isinstance(page, dict) else None
            if not isinstance(page, list):
                want = f"an object with a list at {key!r}" if key else "a list"
                raise GhApiError(0, path, f"unexpected page shape, expected {want}")
            items.extend(page)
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
        """Fetches a release asset.

        GitHub answers 302 with a pre-signed storage URL that rejects a request
        carrying ``Authorization``, so redirects are followed by hand: the token
        goes only to the API host, never to the redirect target.
        """
        api_host = urllib.parse.urlparse(self._base).hostname
        target = self._url(url)
        for _ in range(MAX_REDIRECTS + 1):
            trusted = urllib.parse.urlparse(target).hostname == api_host
            raw, headers = self._send(
                "GET",
                target,
                url,
                headers={"Accept": "application/octet-stream"} if trusted else None,
                auth=trusted,
                redirect=True,
            )
            if raw is not None:
                return raw
            location = headers.get("Location")
            if not location:
                raise GhApiError(0, url, "redirect without Location")
            target = urllib.parse.urljoin(target, location)
        raise GhApiError(0, url, "too many redirects")
