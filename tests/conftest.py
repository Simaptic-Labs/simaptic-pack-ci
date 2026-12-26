"""Shared test helpers."""

import copy
import importlib.util
import os
import subprocess
from pathlib import Path

import pytest

# The simaptic-ce checkout some tests run against: SIMAPTIC_CHECKOUT, or the
# directory beside this repository's parent.
SIMAPTIC_CE = Path(
    os.environ.get(
        "SIMAPTIC_CHECKOUT", Path(__file__).resolve().parents[3] / "simaptic-ce"
    )
).resolve()


def core_missing(*, checkout=True):
    """Why tests that need core cannot run here, or ``None`` when they can."""
    if checkout and not (SIMAPTIC_CE / "simaptic").is_file():
        return "needs a simaptic-ce checkout"
    # A dependency of core, not a core module: if core moves a module that these
    # tests need, they must fail, not skip.
    if importlib.util.find_spec("fastapi") is None:
        return "needs core's environment"
    return None


def require_core(*, checkout=True):
    if reason := core_missing(checkout=checkout):
        pytest.skip(reason)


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


def run_step(tmp_path, script, stubs, env):
    """Run a step's shell script the way Actions does, with stub commands first
    on PATH. Returns the process and what it wrote to ``$GITHUB_OUTPUT``."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    for name, body in stubs.items():
        (bin_dir / name).write_text("#!/bin/bash\n" + body)
        (bin_dir / name).chmod(0o755)
    output = tmp_path / "github_output"
    output.write_text("")
    proc = subprocess.run(
        ["bash", "-eo", "pipefail", "-c", script],
        cwd=tmp_path,
        env={
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
            "GITHUB_OUTPUT": str(output),
            **env,
        },
        capture_output=True,
        text=True,
        check=False,
    )
    return proc, output.read_text()
