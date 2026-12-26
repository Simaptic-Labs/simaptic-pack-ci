"""Self-test of the core pin PR content and decision (``bundle/core_pin.py``).

uv run --project <simaptic-ce>/server --no-sync pytest tests/test_core_pin.py -v
"""

import difflib
import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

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
            'sha256: str = "878cf3d1012bdef715695e1bfe02ed7ce0f3d8a4'
            'a78dbfbe1249124712d0d209"\n',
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
    ("branch", "main", "new", "mergeable", "want"),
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
def test_pin_action_table(branch, main, new, mergeable, want):
    assert core_pin.pin_action(branch, main, new, mergeable) == want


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


def _export_registry(pins, default="1.0.0"):
    """A bundle registry.yaml in ``marketplace export --relative`` shape.

    Mirrors core's ``plugin_export._export_version``/``export_registry``
    (origin/main): ``schema_version: 2``, each plugin keeps its catalog keys and
    ``versions`` is a *list* of ``{name, tar_url, sha256, plugin_api?, contents?,
    dependencies?}`` whose ``tar_url`` is relative (``plugins/<stamp>/<file>``).
    """
    stamp = "plugins/20261119T000000000000Z"
    plugins = [
        {
            "name": "simaptic-default",
            "description": "The default module set",
            "versions": [
                {
                    "name": "0.9.0",
                    "tar_url": f"{stamp}/simaptic-default-0.9.0.tar.gz",
                    "sha256": "11" * 32,
                    "plugin_api": 1,
                    "dependencies": [{"name": "b", "version": "==0.0.1"}],
                },
                {
                    "name": default,
                    "tar_url": f"{stamp}/simaptic-default-{default}.tar.gz",
                    "sha256": "22" * 32,
                    "plugin_api": 1,
                    "dependencies": [
                        {"name": n, "version": f"=={v}"} for n, v in pins.items()
                    ],
                },
            ],
        }
    ]
    for n, v in pins.items():
        plugins.append(
            {
                "name": n,
                "versions": [
                    {
                        "name": v,
                        "tar_url": f"{stamp}/{n}-{v}.tar.gz",
                        "sha256": "33" * 32,
                        "plugin_api": 1,
                        "contents": ["modules"],
                    }
                ],
            }
        )
    return {"schema_version": 2, "plugins": plugins}


def _published_registry(pins, repo="Simaptic-Labs/pack"):
    """The 1.x registry: the same list shape with release-asset API tar_urls."""
    return {
        "schema_version": 2,
        "plugins": [
            {
                "name": n,
                "versions": [
                    {
                        "name": v,
                        "tar_url": f"https://api.github.com/repos/{repo}-{n}"
                        "/releases/assets/1",
                        "sha256": "33" * 32,
                    }
                ],
            }
            for n, v in pins.items()
        ],
    }


def test_default_pins_reads_newest_entry_of_export_list():
    reg = _export_registry({"b": "1.1.0", "c": "2.0.0"})
    assert core_pin.default_pins(reg) == {"b": "1.1.0", "c": "2.0.0"}
    with pytest.raises(ValueError, match="no simaptic-default"):
        core_pin.default_pins({"plugins": []})


def test_default_pins_non_exact_pin_is_a_clear_error():
    reg = _export_registry({"b": "1.1.0"})
    reg["plugins"][0]["versions"][1]["dependencies"][0]["version"] = ">=1.1.0"
    with pytest.raises(ValueError, match="not an exact"):
        core_pin.default_pins(reg)


def test_release_links_come_from_published_registry():
    pins = {"b": "1.1.0", "gone": "9.9.9"}
    assert core_pin.release_links(_published_registry({"b": "1.1.0"}), pins) == {
        "b": "https://github.com/Simaptic-Labs/pack-b/releases/tag/v1.1.0"
    }
    # The bundle's relative tar_urls name no repository: never a link.
    assert core_pin.release_links(_export_registry({"b": "1.1.0"}), pins) == {}


def test_changelog_line_without_changes_has_no_dangling_colon():
    assert core_pin.changelog_line(OLD, OLD, "1.4.1") == (
        "The default module bundle is now `bundle-1.4.1`."
    )


PULLS = "/repos/Simaptic-Labs/simaptic-ce/pulls"


def _config_with(ref):
    return CONFIG.replace('ref: str = "1.4.0"', f'ref: str = "{ref}"')


class FakeGit:
    """Stands in for ``core_pin._run``; records every call."""

    def __init__(self, main="1.4.0", branch=None, fetch_error=None):
        self.main, self.branch, self.fetch_error = main, branch, fetch_error
        self.calls = []  # (args, env, check)
        self.tree = None
        self.staged = {}  # path -> text at `git add`, before the tree is removed

    def __call__(self, args, *, cwd=None, env=None, check=True):
        self.calls.append((args, env, check))
        sub = args[3]
        if sub == "fetch":
            if self.fetch_error and self.fetch_error[0] in args[-1]:
                raise subprocess.CalledProcessError(
                    128, args, stderr=self.fetch_error[1]
                )
            if args[-1].endswith("bot/bundle-pin") and self.branch is None:
                raise subprocess.CalledProcessError(
                    128, args, stderr="fatal: couldn't find remote ref bot/bundle-pin"
                )
        elif sub == "show":
            return _config_with(self.branch if "bundle-pin" in args[4] else self.main)
        elif sub == "worktree" and args[4] == "add":
            self.tree = Path(args[args.index("add") + 3])
            cfg = self.tree / core_pin.CONFIG_PATH
            cfg.parent.mkdir(parents=True)
            cfg.write_text(CONFIG)
            (self.tree / "CHANGELOG.md").write_text(
                (FIX / "CHANGELOG_v8.md").read_text()
            )
        elif sub == "add":
            self.staged = {p: (self.tree / p).read_text() for p in args[4:]}
        return ""

    def named(self, *words):
        return [c for c in self.calls if all(w in c[0] for w in words)]


@pytest.fixture
def cli(tmp_path, monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN_CORE", "SECRET-TOKEN")
    (tmp_path / "old.yaml").write_text(yaml.safe_dump(_export_registry({"b": "1.0.1"})))
    (tmp_path / "new.yaml").write_text(yaml.safe_dump(_export_registry({"b": "1.1.0"})))
    (tmp_path / "links.yaml").write_text(
        yaml.safe_dump(_published_registry({"b": "1.1.0"}))
    )

    def argv(ref="1.4.1", sha=NEW_SHA, old=True):
        return [
            "--ref", ref, "--sha256", sha, "--simaptic-ce", "/clone",
            *(("--old-registry", str(tmp_path / "old.yaml")) if old else ()),
            "--new-registry", str(tmp_path / "new.yaml"),
            "--links-registry", str(tmp_path / "links.yaml"),
            "--run-url", "https://run",
        ]  # fmt: skip

    return argv


def _api(prs=(), mergeable=True):
    responses = {("GET", PULLS): list(prs), ("POST", PULLS): {"number": 9}}
    for pr in prs:
        responses[("GET", f"{PULLS}/{pr['number']}")] = {**pr, "mergeable": mergeable}
        responses[("PATCH", f"{PULLS}/{pr['number']}")] = {}
    return FakeGhApi(responses)


def _methods(api):
    return [m for m, _, _ in api.calls if m in ("POST", "PATCH")]


def test_cli_opens_pr(cli):
    git, api = FakeGit(), _api()
    assert core_pin.main(cli(), api=api, run=git) == 0
    post = next(c for c in api.calls if c[0] == "POST")
    assert post[2]["head"] == "bot/bundle-pin"
    assert post[2]["base"] == "main"
    assert (
        "b 1.0.1 → 1.1.0 ([release]"
        "(https://github.com/Simaptic-Labs/pack-b/releases/tag/v1.1.0))"
    ) in post[2]["body"]
    assert git.named("push")
    assert git.named("commit")[0][0][-2:] == ["-m", "Pin bundle-1.4.1"]


def test_cli_first_bundle_without_old_registry(cli):
    """The first bundle has no predecessor release, so bundle.yml passes no
    --old-registry; every pinned pack then reads as new ((none) → version)."""
    git, api = FakeGit(), _api()
    assert core_pin.main(cli(old=False), api=api, run=git) == 0
    post = next(c for c in api.calls if c[0] == "POST")
    assert "b (none) → 1.1.0" in post[2]["body"]
    log = git.staged[core_pin.CHANGELOG_PATH]
    assert "b (none) → 1.1.0" in log
    assert git.named("push")


def test_cli_refuses_lower_ref(cli, capsys):
    git, api = FakeGit(branch="1.4.2"), _api([{"number": 3}])
    assert core_pin.main(cli(), api=api, run=git) == 1
    assert not git.named("push")
    assert not _methods(api)
    assert "refusing" in capsys.readouterr().err


def test_cli_noop_with_open_pr(cli):
    git, api = FakeGit(branch="1.4.1"), _api([{"number": 3}], mergeable=True)
    assert core_pin.main(cli(), api=api, run=git) == 0
    assert not git.named("push")
    assert not _methods(api)


def test_cli_noop_without_pr_opens_one(cli):
    git, api = FakeGit(branch="1.4.1"), _api([])
    assert core_pin.main(cli(), api=api, run=git) == 0
    assert _methods(api) == ["POST"]
    assert git.named("push")


def test_cli_rebuilds_unmergeable(cli):
    git, api = FakeGit(branch="1.4.1"), _api([{"number": 3}], mergeable=False)
    assert core_pin.main(cli(), api=api, run=git) == 0
    assert git.named("push")
    assert _methods(api) == ["PATCH"]
    # Rebuilt from current main, never stacked on the conflicted branch.
    (add,) = git.named("worktree", "add")
    assert add[0][-1] == f"origin/{core_pin.BASE}"
    # Both files are rewritten and staged, and the PR body is refreshed.
    config = git.staged[core_pin.CONFIG_PATH]
    assert 'ref: str = "1.4.1"' in config
    assert f'sha256: str = "{NEW_SHA}"' in config
    log = git.staged[core_pin.CHANGELOG_PATH]
    assert "-   The default module bundle is now `bundle-1.4.1`" in log
    patch = [c for c in api.calls if c[0] == "PATCH"][0][2]
    assert patch["title"] == "Pin bundle-1.4.1"
    assert "b" in patch["body"] and "1.1.0" in patch["body"]


def test_cli_finds_the_pin_pr_by_head_branch(cli):
    git, api = FakeGit(branch="1.4.1"), _api([{"number": 3}])
    core_pin.main(cli("1.4.2"), api=api, run=git)
    lookup = [c for c in api.calls if c[:2] == ("GET", PULLS)]
    assert lookup[0][2] == {"head": "Simaptic-Labs:bot/bundle-pin", "state": "open"}


def test_cli_update_patches_existing_pr(cli):
    git, api = FakeGit(branch="1.4.1"), _api([{"number": 3}])
    assert core_pin.main(cli("1.4.2"), api=api, run=git) == 0
    assert git.named("push")
    assert _methods(api) == ["PATCH"]


def test_cli_fetches_before_reading_refs(cli):
    git = FakeGit()
    core_pin.main(cli(), api=_api(), run=git)
    kinds = [c[0][3] for c in git.calls]
    assert kinds.index("fetch") < kinds.index("show")
    fetched = [c[0][-1] for c in git.named("fetch")]
    assert fetched == [
        "+refs/heads/main:refs/remotes/origin/main",
        "+refs/heads/bot/bundle-pin:refs/remotes/origin/bot/bundle-pin",
    ]


def test_cli_fetch_failure_is_loud(cli):
    git = FakeGit(fetch_error=("bundle-pin", "fatal: unable to access"))
    with pytest.raises(subprocess.CalledProcessError):
        core_pin.main(cli(), api=_api(), run=git)
    assert not git.named("push")
    git = FakeGit(fetch_error=("main", "couldn't find remote ref main"))
    with pytest.raises(subprocess.CalledProcessError):
        core_pin.main(cli(), api=_api(), run=git)


def test_cli_token_not_in_argv(cli):
    import base64

    git = FakeGit()
    core_pin.main(cli(), api=_api(), run=git)
    cred = base64.b64encode(b"x-access-token:SECRET-TOKEN").decode()
    for args, _, _ in git.calls:
        assert not any("SECRET-TOKEN" in a or cred in a for a in args)
    env = git.named("push")[0][1]
    assert env["GIT_CONFIG_VALUE_0"] == ""  # resets a persisted extraheader
    assert cred in env["GIT_CONFIG_VALUE_1"]


def test_cli_force_push_refspec_exact(cli):
    git = FakeGit()
    core_pin.main(cli(), api=_api(), run=git)
    pushes = git.named("push")
    assert len(pushes) == 1
    assert pushes[0][0][-4:] == [
        "push", "--force", "origin", "bot/bundle-pin:bot/bundle-pin",
    ]  # fmt: skip


def test_cli_removes_worktree_when_rewrite_fails(cli, monkeypatch):
    def boom(*a):
        raise ValueError("boom")

    monkeypatch.setattr(core_pin, "rewrite_config", boom)
    git, api = FakeGit(), _api()
    with pytest.raises(ValueError, match="boom"):
        core_pin.main(cli(), api=api, run=git)
    removal = git.named("worktree", "remove")
    assert len(removal) == 1
    assert removal[0][2] is False  # check=False cannot mask the original error
    assert not git.named("push")
    assert not _methods(api)


@pytest.mark.parametrize(
    ("flag", "value"),
    [
        ("--ref", "1.4"),
        ("--ref", "v1.4.1"),
        ("--sha256", "AB" * 32),
        ("--sha256", "ab"),
    ],
)
def test_cli_validates_ref_and_sha(cli, flag, value):
    argv = cli()
    argv[argv.index(flag) + 1] = value
    with pytest.raises(SystemExit):
        core_pin.main(argv, api=_api(), run=FakeGit())


def test_core_pin_config_path_is_server_layout():
    assert (
        core_pin.CONFIG_PATH
        == "server/src/simaptic/server/core/config/config_manager.py"
    )
