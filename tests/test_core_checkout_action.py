"""``.github/actions/simaptic-ce``: which core version ``latest-tag`` picks."""

import os
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
URL = "https://github.com/Simaptic-Labs/simaptic-ce.git"
TEST_FILE = "server/src/simaptic/test/test_pack_generation.py"


def clone_script():
    action = yaml.safe_load(
        (ROOT / ".github/actions/simaptic-ce/action.yml").read_text()
    )
    return next(s["run"] for s in action["runs"]["steps"] if s.get("id") == "clone")


@pytest.mark.parametrize(
    "tags,picked",
    [
        (["v8.9.0", "v1.0.0", "v1.10.0", "v1.9.0", "v1.11.0-rc1"], "v1.10.0"),
        # Core tags a beta as v1.0.0b1, which git sorts above v1.0.0.
        (["v1.0.0b1", "v1.0.0", "v1.1.0b1"], "v1.0.0"),
        (["v1.0.0b1"], "v1.0.0b1"),
        (["v8.9.0"], None),
        ([], None),
    ],
)
def test_latest_tag_is_the_newest_stable_1x(tmp_path, tags, picked):
    core = tmp_path / "core"
    (core / TEST_FILE).parent.mkdir(parents=True)
    identity = {
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.com",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.com",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "PATH": os.environ["PATH"],
    }

    def git(*args):
        subprocess.run(["git", "-C", str(core), *args], check=True, env=identity)

    git("init", "-q")
    for tag in tags or ["none"]:
        (core / TEST_FILE).write_text(tag)
        git("add", "-A")
        git("commit", "-qm", tag)
        if tag != "none":
            git("tag", tag)
    output = tmp_path / "output"
    output.write_text("")
    work = tmp_path / "work"
    work.mkdir()
    subprocess.run(
        ["bash", "-eo", "pipefail", "-c", clone_script()],
        cwd=work,
        check=True,
        capture_output=True,
        env={
            **identity,
            "REF": "latest-tag",
            "TOKEN": "t",
            "GITHUB_OUTPUT": str(output),
            # Serve the action's github.com URL from the local repository.
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": f"url.file://{core}.insteadOf",
            "GIT_CONFIG_VALUE_0": URL,
        },
    )
    cloned = work / "simaptic-ce" / TEST_FILE
    assert output.read_text() == f"skip={'false' if picked else 'true'}\n"
    assert (cloned.read_text() if cloned.exists() else None) == picked
