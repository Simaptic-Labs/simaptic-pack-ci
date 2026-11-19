"""Self-test of the core pin PR content and decision (``bundle/core_pin.py``).

poetry -C <empire> run pytest tests/test_core_pin.py -v
"""

import difflib
import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "ci"))
sys.path.insert(0, str(ROOT / "bundle"))

from conftest import FakeGhApi  # noqa: E402

spec = importlib.util.spec_from_file_location("core_pin", ROOT / "bundle/core_pin.py")
core_pin = importlib.util.module_from_spec(spec)
spec.loader.exec_module(core_pin)

FIX = Path(__file__).parent / "fixtures"
CONFIG = (FIX / "config_manager_v8.py").read_text()
NEW_SHA = "ab" * 32


def test_rewrite_config_against_v8_text():
    out = core_pin.rewrite_config(CONFIG, "1.4.1", NEW_SHA)
    assert 'ref: str = "1.4.1"' in out and f'sha256: str = "{NEW_SHA}"' in out
    assert "bundle-1.4.0" not in out and "`bundle-1.4.1`" in out
    diff = [
        d
        for d in difflib.unified_diff(
            CONFIG.splitlines(), out.splitlines(), lineterm="", n=0
        )
        if d[0] in "+-" and d[:3] not in ("+++", "---")
    ]
    assert len(diff) == 6  # three lines out, three in
    assert out.count('ref: str = "x"') == 2  # decoys in other classes untouched


@pytest.mark.parametrize(
    "drop", ['    ref: str = "1.4.0"\n', "bundle-1.4.0", '    sha256: str = "878c']
)
def test_rewrite_config_missing_field_raises(drop):
    if drop.startswith("    sha256"):
        text = CONFIG.replace(
            'sha256: str = "878cf3d1012bdef715695e1bfe02ed7ce0f3d8a4a78dbfbe1249124712d0d209"\n',
            "",
        )
    else:
        text = CONFIG.replace(drop, "")
    with pytest.raises(ValueError):
        core_pin.rewrite_config(text, "1.4.1", NEW_SHA)


def test_rewrite_config_duplicate_raises():
    dup = CONFIG.replace(
        '    ref: str = "1.4.0"\n', '    ref: str = "1.4.0"\n    ref: str = "1.4.0"\n'
    )
    with pytest.raises(ValueError):
        core_pin.rewrite_config(dup, "1.4.1", NEW_SHA)


def test_add_changelog_line_under_unreleased():
    text = (FIX / "CHANGELOG_v8.md").read_text()
    out = core_pin.add_changelog_line(text, "New line.")
    assert "### Changed\n\n-   New line.\n-   Earlier change line." in out
    assert out.count("New line.") == 1
    assert out.index("New line.") < out.index("## [7.0.0]")


def test_add_changelog_line_creates_changed():
    out = core_pin.add_changelog_line(
        (FIX / "CHANGELOG_no_changed.md").read_text(), "X."
    )
    assert "## [Unreleased]\n\n### Changed\n\n-   X.\n\n### Security" in out
    assert out.count("### Changed") == 2  # the released one is left alone


def test_add_changelog_line_needs_unreleased():
    with pytest.raises(ValueError):
        core_pin.add_changelog_line("# Changelog\n\n## [7.0.0]\n", "X.")


@pytest.mark.parametrize(
    ("branch", "v8", "new", "mergeable", "want"),
    [
        (None, "1.4.0", "1.4.1", None, "open"),
        ("1.4.1", "1.4.0", "1.4.2", True, "update"),
        ("1.4.1", "1.4.0", "1.4.1", True, "noop"),
        ("1.4.1", "1.4.0", "1.4.1", False, "rebuild"),
        ("1.4.1", "1.4.0", "1.4.1", None, "noop"),
        ("1.4.2", "1.4.0", "1.4.1", True, "refuse"),
        (None, "1.4.1", "1.4.1", None, "refuse"),
        (None, "1.4.10", "1.4.9", None, "refuse"),
    ],
)
def test_pin_action_table(branch, v8, new, mergeable, want):
    assert core_pin.pin_action(branch, v8, new, mergeable) == want


OLD = {"a": "1.0.0", "b": "1.0.1", "c": "2.0.0"}
NEW = {"a": "1.0.0", "b": "1.1.0", "c": "2.0.0", "d": "1.0.0"}


def test_pr_body_lists_only_changed_packs():
    links = {"b": "https://x/b", "d": "https://x/d"}
    body = core_pin.pr_body(OLD, NEW, "https://run", NEW_SHA, links)
    assert "b 1.0.1 → 1.1.0 ([release](https://x/b))" in body
    assert "d (none) → 1.0.0" in body
    assert "a 1.0.0" not in body and "c 2.0.0" not in body
    assert "https://run" in body and NEW_SHA in body


def test_changelog_line():
    assert core_pin.changelog_line(OLD, NEW, "1.4.1") == (
        "The default module bundle is now `bundle-1.4.1`: "
        "b 1.0.1 → 1.1.0, d (none) → 1.0.0."
    )


def _registry(pins, repo="BC-SECURITY/pack"):
    plugins = [
        {
            "name": "empire-default",
            "versions": {
                "1.0.0": {
                    "dependencies": [
                        {"name": n, "version": f"=={v}"} for n, v in pins.items()
                    ]
                }
            },
        }
    ]
    for n, v in pins.items():
        url = f"https://api.github.com/repos/{repo}-{n}/releases/assets/1"
        plugins.append({"name": n, "versions": {v: {"tar_url": url}}})
    return {"plugins": plugins}


def test_default_pins_and_links():
    reg = _registry({"b": "1.1.0"})
    assert core_pin.default_pins(reg) == {"b": "1.1.0"}
    assert core_pin.release_links(reg, {"b": "1.1.0"}) == {
        "b": "https://github.com/BC-SECURITY/pack-b/releases/tag/v1.1.0"
    }
    with pytest.raises(ValueError):
        core_pin.default_pins({"plugins": []})


def test_cli_opens_pr_with_git_mocked(tmp_path, monkeypatch):
    import yaml

    monkeypatch.setenv("GITHUB_TOKEN_CORE", "t")
    (tmp_path / "old.yaml").write_text(yaml.safe_dump(_registry({"b": "1.0.1"})))
    (tmp_path / "new.yaml").write_text(yaml.safe_dump(_registry({"b": "1.1.0"})))
    calls = []

    def run(args, *, cwd=None, env=None):
        calls.append(args)
        if args[3] == "show":
            if "origin/bot/bundle-pin" in args[4]:
                raise subprocess.CalledProcessError(128, args)
            return CONFIG
        if "worktree" in args and "add" in args:
            tree = Path(args[args.index("add") + 3])
            cfg = tree / core_pin.CONFIG_PATH
            cfg.parent.mkdir(parents=True)
            cfg.write_text(CONFIG)
            (tree / "CHANGELOG.md").write_text((FIX / "CHANGELOG_v8.md").read_text())
        return ""

    api = FakeGhApi(
        {
            ("GET", "/repos/BC-SECURITY/Empire-Sponsors/pulls"): [],
            ("POST", "/repos/BC-SECURITY/Empire-Sponsors/pulls"): {"number": 9},
        }
    )
    argv = [
        "--ref", "1.4.1", "--sha256", NEW_SHA, "--empire", "/clone",
        "--old-registry", str(tmp_path / "old.yaml"),
        "--new-registry", str(tmp_path / "new.yaml"), "--run-url", "https://run",
    ]  # fmt: skip
    assert core_pin.main(argv, api=api, run=run) == 0
    post = [c for c in api.calls if c[0] == "POST"][0]
    assert post[2]["head"] == "bot/bundle-pin" and post[2]["base"] == "v8"
    assert any("push" in c and "--force" in c for c in calls)
    assert any(c[-2:] == ["-m", "Pin bundle-1.4.1"] for c in calls)
    assert not any(m == "PATCH" for m, _, _ in api.calls)
