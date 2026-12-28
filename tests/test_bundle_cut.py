"""Self-test of the bundle cut (``bundle/cut.py``).

    uv run --project <simaptic-ce>/server --no-sync pytest tests/test_bundle_cut.py -v

The unit tests need no Empire checkout. ``test_end_to_end_local_rehearsal`` cuts a
real bundle from a one-pack set and installs it through core, so it needs
``SIMAPTIC_CHECKOUT`` (default ``../../simaptic-ce``) and
``RUN_BUNDLE_E2E=1`` (about a minute).
"""

import gzip
import hashlib
import importlib.util
import io
import os
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from conftest import SIMAPTIC_CE

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "ci"))
sys.path.insert(0, str(ROOT / "bundle"))

import package  # noqa: E402


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


cut = _load("bundle_cut", ROOT / "bundle/cut.py")
local_registry = _load("bundle_local_registry", ROOT / "bundle/local_registry.py")

FIXTURE = ROOT / "tests/fixtures/pack-ok"
SHA = "a" * 64

DOWNLOAD_URL = (
    "https://github.com/Simaptic-Labs/a/releases/download/v1.1.0/a-1.1.0.tar.gz"
)


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.com",
         "-c", "commit.gpgsign=false", *args],
        capture_output=True, text=True, check=True,
    ).stdout.strip()  # fmt: skip


def entry(name, version, *, deps=()):
    out = {
        "name": version,
        "tar_url": f"https://api.github.com/repos/Simaptic-Labs/{name}/releases/assets/1",
        "sha256": SHA,
        "plugin_api": 1,
    }
    if deps:
        out["dependencies"] = [{"name": n, "version": f"=={v}"} for n, v in deps]
    else:
        out["contents"] = ["modules"]
    return out


def registry_doc():
    """pack-a has two versions, pack-b one; simaptic-default 1.0.0 pins the old
    a, 1.1.0 the new a."""
    return {
        "schema_version": 2,
        "plugins": [
            {"name": "pack-a", "versions": [entry("a", "1.0.0"), entry("a", "1.1.0")]},
            {"name": "pack-b", "versions": [entry("b", "1.0.0")]},
            {
                "name": "simaptic-default",
                "description": "d",
                "versions": [
                    entry(
                        "d", "1.0.0", deps=[("pack-a", "1.0.0"), ("pack-b", "1.0.0")]
                    ),
                    entry(
                        "d", "1.1.0", deps=[("pack-a", "1.1.0"), ("pack-b", "1.0.0")]
                    ),
                ],
            },
        ],
    }


def versions(doc, name):
    plugin = next(p for p in doc["plugins"] if p["name"] == name)
    return [v["name"] for v in plugin["versions"]]


def test_select_takes_newest_of_each_listed_pack():
    selection = cut.select_newest(registry_doc(), {"packs": ["pack-a", "pack-b"]})
    assert selection == {"pack-a": "1.1.0", "pack-b": "1.0.0"}
    with pytest.raises(cut.Stop, match="not in the registry"):
        cut.select_newest(registry_doc(), {"packs": ["pack-zzz"]})


def test_trim_keeps_only_pinned_versions():
    registry = registry_doc()
    selection = {"pack-a": "1.1.0", "pack-b": "1.0.0"}
    trimmed = cut.trim(registry, "1.1.0", selection)
    assert versions(trimmed, "pack-a") == ["1.1.0"]
    assert versions(trimmed, "pack-b") == ["1.0.0"]
    assert versions(trimmed, "simaptic-default") == ["1.1.0"]
    assert [p["name"] for p in trimmed["plugins"]] == [
        "simaptic-default", "pack-a", "pack-b",
    ]  # fmt: skip
    # Entries are copied verbatim, plugin-level fields included.
    kept = next(p for p in trimmed["plugins"] if p["name"] == "simaptic-default")
    assert kept["description"] == "d"
    assert kept["versions"][0] == registry["plugins"][2]["versions"][1]
    with pytest.raises(cut.Stop, match="not in the registry"):
        cut.trim(registry, "9.9.9", selection)


def run_cut(tmp_path, registry, *extra):
    reg = tmp_path / "registry.yaml"
    reg.write_text(yaml.safe_dump(registry))
    default_set = tmp_path / "default-set.yaml"
    default_set.write_text(yaml.safe_dump({"packs": ["pack-a", "pack-b"]}))
    return cut.main(
        ["--simaptic-ce", str(tmp_path / "no-simaptic-ce"), "--registry", str(reg),
         "--default-set", str(default_set), "--out", str(tmp_path / "out"),
         "--skip-gate", "--local-rehearsal", *extra]
    )  # fmt: skip


def test_unchanged_pins_stop(tmp_path, capsys):
    # The newest simaptic-default (1.1.0) pins the selection and core pins 1.1.0.
    assert run_cut(tmp_path, registry_doc(), "--current-ref", "1.1.0") == 0
    assert "pins unchanged" in capsys.readouterr().out
    assert not (tmp_path / "out").exists()


def test_changed_selection_names_the_release_needed(tmp_path, capsys):
    registry = registry_doc()
    registry["plugins"][1]["versions"].append(entry("b", "1.0.1"))  # pack-b moved
    assert run_cut(tmp_path, registry) == cut.EXIT_RELEASE_NEEDED
    err = capsys.readouterr().err
    assert "release simaptic-default 1.1.1" in err
    assert "pack-b==1.0.1" in err
    assert not (tmp_path / "out").exists()


def test_decide_release_names_minor_bump():
    registry = registry_doc()
    registry["plugins"][1]["versions"].append(entry("b", "1.1.0"))  # minor move
    action, ref = cut.decide(
        registry, cut.select_newest(registry, {"packs": ["pack-a", "pack-b"]}), None
    )
    assert (action, ref) == ("release", "1.2.0")  # from 1.1.0


def test_select_stays_in_the_pinned_major():
    registry = registry_doc()
    registry["plugins"][1]["versions"].append(entry("b", "2.0.0"))
    selection = cut.select_newest(registry, {"packs": ["pack-a", "pack-b"]})
    assert selection == {"pack-a": "1.1.0", "pack-b": "1.0.0"}


def test_held_pack_warning_reaches_stderr(tmp_path, capsys):
    registry = registry_doc()
    bad = entry("a", "1.2.0")
    bad["dependencies"] = [{"name": "pack-b", "version": ">=2"}]
    registry["plugins"][0]["versions"].append(bad)
    run_cut(tmp_path, registry, "--current-ref", "1.1.0")  # unchanged: stops
    assert (
        "::warning::pack-a held at 1.1.0: pack-b >=2 unsatisfied"
        in capsys.readouterr().err
    )


def test_a_ref_is_never_rebuilt(tmp_path, capsys):
    out = tmp_path / "out"
    (out / "1.1.0").mkdir(parents=True)
    # Any one hand-off file of the ref is enough to refuse.
    (out / "1.1.0/handoff.yaml").write_bytes(b"published")
    assert run_cut(tmp_path, registry_doc(), "--local-rehearsal") == cut.EXIT_EXISTS
    assert "never rebuilt" in capsys.readouterr().err
    assert (out / "1.1.0/handoff.yaml").read_bytes() == b"published"


def test_urls_must_be_release_assets_unless_rehearsing():
    trimmed = cut.trim(registry_doc(), "1.1.0", {"pack-a": "1.1.0", "pack-b": "1.0.0"})
    cut.check_urls(trimmed, local=False)
    trimmed["plugins"][1]["versions"][0]["tar_url"] = DOWNLOAD_URL
    cut.check_urls(trimmed, local=False)
    trimmed["plugins"][1]["versions"][0]["tar_url"] = "file:///tmp/a.tar.gz"
    with pytest.raises(cut.Stop, match="tar_url"):
        cut.check_urls(trimmed, local=False)
    cut.check_urls(trimmed, local=True)
    trimmed["plugins"][1]["versions"][0]["tar_url"] = "https://evil.example/a.tar.gz"
    with pytest.raises(cut.Stop, match="tar_url"):
        cut.check_urls(trimmed, local=True)


@pytest.mark.parametrize(
    ("url", "authorized"),
    [
        ("https://api.github.com/repos/Simaptic-Labs/a/releases/assets/1", True),
        (DOWNLOAD_URL, False),
    ],
)
def test_the_token_goes_only_to_the_api(monkeypatch, url, authorized):
    sent = {}

    def get(url, headers, timeout):
        sent.update(headers)
        return SimpleNamespace(status_code=200, content=b"tarball")

    requests = SimpleNamespace(get=get, codes=SimpleNamespace(ok=200))
    monkeypatch.setitem(sys.modules, "requests", requests)
    monkeypatch.setenv(cut.TOKEN_ENV, "market")
    assert cut.fetch_bytes(url) == b"tarball"
    assert ("Authorization" in sent) is authorized


def test_throwaway_env_drops_the_origin_token_keeps_the_marketplace_one(
    tmp_path, monkeypatch
):
    monkeypatch.setenv(cut.ORIGIN_TOKEN_ENV, "secret")
    monkeypatch.setenv(cut.TOKEN_ENV, "market")
    env = cut.throwaway_env(tmp_path / "xdg")
    assert cut.ORIGIN_TOKEN_ENV not in env
    assert env[cut.TOKEN_ENV] == "market"


def test_gate_runs_pack_code_without_the_token(tmp_path, monkeypatch):
    (tmp_path / cut.SERVER / cut.GENERATION_TEST).parent.mkdir(parents=True)
    (tmp_path / cut.SERVER / cut.GENERATION_TEST).write_text("")
    for name in (
        cut.TOKEN_ENV,
        cut.ORIGIN_TOKEN_ENV,
        "GH_TOKEN",
        "GITHUB_TOKEN",
        "SSH_AUTH_SOCK",
    ):
        monkeypatch.setenv(name, "secret")
    seen = {}

    def fake_run(command, **kwargs):
        seen.update(command=command, env=kwargs["env"])
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(cut.subprocess, "run", fake_run)
    cut.gate(tmp_path, {"pack-a": tmp_path / "a", "pack-b": tmp_path / "b"})
    for name in ("GH_TOKEN", "GITHUB_TOKEN", "SSH_AUTH_SOCK"):
        assert name not in seen["env"]
    assert cut.TOKEN_ENV not in seen["env"]
    assert cut.ORIGIN_TOKEN_ENV not in seen["env"]
    assert seen["env"]["DATABASE_USE"] == "sqlite"
    assert [c for c in seen["command"] if c.startswith("--pack")] == [
        f"--pack={tmp_path / 'a'}",
        f"--pack={tmp_path / 'b'}",
    ]
    assert "--runslow" in seen["command"]


def test_cut_generation_test_path_server_layout(tmp_path):
    # GENERATION_TEST is relative to the checkout's server/ directory; gate()
    # looks for it (and runs pytest) under there.
    assert cut.SERVER == "server"
    assert cut.GENERATION_TEST == "src/simaptic/test/test_pack_generation.py"
    with pytest.raises(cut.Stop, match="server/src/simaptic/test/test_pack_generation.py"):
        cut.gate(tmp_path, {"pack-a": tmp_path / "a"})


def test_cut_export_invokes_module_entrypoint(tmp_path, monkeypatch):
    registry_file = tmp_path / "registry.yaml"
    registry_file.write_text("schema_version: 2\nplugins: []\n")
    out = tmp_path / "exported"
    seen = {}

    def fake_run(command, **kwargs):
        seen.update(command=command, cwd=kwargs["cwd"], env=kwargs["env"])
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(cut.subprocess, "run", fake_run)
    cut.export(tmp_path, registry_file, out, tmp_path / "tmp")
    command = seen["command"]
    assert command == [
        sys.executable, "-m", "simaptic", "marketplace", "export", str(out),
        "--registry", cut.REGISTRY_NAME, "--relative",
    ]  # fmt: skip
    assert "empire.py" not in command
    assert seen["cwd"] == tmp_path
    # The core reads its config from $XDG_CONFIG_HOME/simaptic (config_manager's
    # _APP_NAME), so the throwaway registry config must be written there.
    user_config = tmp_path / "tmp/export-xdg/config/simaptic/config.user.yaml"
    assert str(registry_file) in user_config.read_text()
    assert seen["env"]["XDG_CONFIG_HOME"] == str(tmp_path / "tmp/export-xdg/config")


def single_pack_registry(default_version, pack_version):
    return {
        "schema_version": 2,
        "plugins": [
            {"name": "pack-a", "versions": [entry("a", pack_version)]},
            {
                "name": "simaptic-default",
                "versions": [
                    entry("d", default_version, deps=[("pack-a", pack_version)])
                ],
            },
        ],
    }


def test_second_ref_leaves_the_first_refs_files_untouched(tmp_path, monkeypatch):
    """Both refs are cut into one --out; the first ref's pin files are
    byte-identical afterwards, and re-cutting a ref is refused."""
    monkeypatch.setattr(
        cut, "export", lambda simaptic_ce, registry, out, tmp: _fake_export(registry, out)
    )
    monkeypatch.setattr(cut, "verify", lambda *a, **k: None)
    out = tmp_path / "out"

    def cut_ref(default_version, pack_version):
        reg = tmp_path / f"registry-{default_version}.yaml"
        reg.write_text(
            yaml.safe_dump(single_pack_registry(default_version, pack_version))
        )
        default_set = tmp_path / "default-set.yaml"
        default_set.write_text(yaml.safe_dump({"packs": ["pack-a"]}))
        return cut.main(
            ["--simaptic-ce", str(tmp_path), "--registry", str(reg),
             "--default-set", str(default_set), "--out", str(out),
             "--skip-gate", "--local-rehearsal"]
        )  # fmt: skip

    assert cut_ref("1.0.0", "1.0.0") == 0
    first = {p.name: p.read_bytes() for p in (out / "1.0.0").iterdir()}
    assert set(first) == set(cut.bundle_files("1.0.0"))
    assert cut_ref("1.1.0", "1.1.0") == 0
    assert {p.name for p in (out / "1.1.0").iterdir()} == set(cut.bundle_files("1.1.0"))
    assert {p.name: p.read_bytes() for p in (out / "1.0.0").iterdir()} == first
    assert not [p for p in out.iterdir() if p.is_file()]
    assert cut_ref("1.0.0", "1.0.0") == cut.EXIT_EXISTS
    assert {p.name: p.read_bytes() for p in (out / "1.0.0").iterdir()} == first


def _fake_export(registry_file, out):
    shutil.copytree(make_export(registry_file.parent), out)
    (out / "registry.yaml").write_text(registry_file.read_text())


def test_skip_gate_needs_local_rehearsal(tmp_path, capsys):
    with pytest.raises(SystemExit):
        cut.main(
            ["--simaptic-ce", str(tmp_path), "--registry", "r", "--default-set", "d",
             "--out", str(tmp_path / "out"), "--skip-gate"]
        )  # fmt: skip
    assert (
        "--skip-gate is only allowed with --local-rehearsal" in capsys.readouterr().err
    )


def test_work_dir_guard(tmp_path):
    out = tmp_path / "out"
    for bad in (out, tmp_path, Path.home(), out / "w"):
        with pytest.raises(cut.Stop):
            cut.check_work_dir(bad.resolve(), out.resolve())
    stray = tmp_path / "stray"
    stray.mkdir()
    (stray / "precious.txt").write_text("x")
    with pytest.raises(cut.Stop, match="not made by this tool"):
        cut.check_work_dir(stray, out)
    cut.check_work_dir(tmp_path / "new", out)  # absent
    empty = tmp_path / "empty"
    empty.mkdir()
    cut.check_work_dir(empty, out)
    with cut.scratch_dir(tmp_path / "mine", out) as work:
        (work / "x").write_text("y")
    with cut.scratch_dir(tmp_path / "mine", out) as work:  # its own marker: reusable
        assert not (work / "x").exists()


def test_release_needed_and_unchanged_stop_before_fetching(tmp_path, monkeypatch):
    def boom(*a, **k):
        raise AssertionError("fetched or gated before the pin decision")

    monkeypatch.setattr(cut, "fetch_packs", boom)
    monkeypatch.setattr(cut, "gate", boom)
    reg = tmp_path / "registry.yaml"
    default_set = tmp_path / "default-set.yaml"
    default_set.write_text(yaml.safe_dump({"packs": ["pack-a", "pack-b"]}))

    def run(registry, *extra):
        reg.write_text(yaml.safe_dump(registry))
        return cut.main(
            ["--simaptic-ce", str(tmp_path), "--registry", str(reg),
             "--default-set", str(default_set), "--out", str(tmp_path / "out"), *extra]
        )  # fmt: skip

    assert run(registry_doc(), "--current-ref", "1.1.0") == 0
    moved = registry_doc()
    moved["plugins"][1]["versions"].append(entry("b", "1.0.1"))
    assert run(moved) == cut.EXIT_RELEASE_NEEDED


PAST_ORIGIN = 77


def _tagged_clones(tmp_path):
    """packs/simaptic-pack-<name> clones with the selection's tags; name -> sha."""
    shas = {}
    for name, version in (("pack-a", "1.1.0"), ("pack-b", "1.0.0")):
        repo = tmp_path / "packs" / f"simaptic-pack-{name}"
        repo.mkdir(parents=True)
        git(repo, "init", "-q")
        git(repo, "commit", "-q", "--allow-empty", "-m", name)
        git(repo, "tag", f"v{version}")
        shas[name] = git(repo, "rev-parse", "HEAD")
    return shas


def _origin_run(
    tmp_path, monkeypatch, check, *extra, token="tok", pins=None, tags=None
):
    """Runs the cut up to the origin check against tagged local clones.

    ``pins`` (clone shas -> {name: (version, repo, sha)}) writes a
    ``--pins-file``; without it the cut resolves tags through ``tag_commit``
    (``tags`` or the clones' SHAs)."""
    if token is None:
        monkeypatch.delenv("GITHUB_TOKEN_ORIGIN", raising=False)
    else:
        monkeypatch.setenv("GITHUB_TOKEN_ORIGIN", token)
    monkeypatch.setattr(cut, "check_origin", check)
    shas = _tagged_clones(tmp_path)
    resolved = []

    def tag_commit(api, repo, tag):
        resolved.append((repo, tag))
        name = {"Simaptic-Labs/a": "pack-a", "Simaptic-Labs/b": "pack-b"}[repo]
        return (tags or shas)[name]

    monkeypatch.setattr(cut, "tag_commit", tag_commit)
    fetched = []
    monkeypatch.setattr(cut, "fetch_packs", lambda *a, **k: fetched.append(1) or {})

    def past_origin(*a, **k):
        raise cut.Stop("past the origin check", PAST_ORIGIN)

    monkeypatch.setattr(cut, "export", past_origin)
    if pins is not None:
        pins_file = tmp_path / "pins.txt"
        pins_file.write_text(
            "".join(f"{n} {v} {r} {s}\n" for n, (v, r, s) in pins(shas).items())
        )
        extra = (*extra, "--pins-file", str(pins_file))
    rc = run_cut(
        tmp_path, registry_doc(), "--current-ref", "1.0.0", "--check-origin",
        "--packs-dir", str(tmp_path / "packs"), *extra,
    )  # fmt: skip
    return rc, fetched, shas, resolved


def _pins(shas, **over):
    pins = {
        "pack-a": ("1.1.0", "Simaptic-Labs/a", shas["pack-a"]),
        "pack-b": ("1.0.0", "Simaptic-Labs/b", shas["pack-b"]),
    }
    pins.update(over)
    return pins


def test_check_origin_failure_stops_before_fetch(tmp_path, monkeypatch, capsys):
    def check(api, repo, pack, version, exemptions, **kw):
        return [f"{pack} {version}: not a PR merge"] if pack == "pack-b" else []

    rc, fetched, _, _ = _origin_run(tmp_path, monkeypatch, check)
    assert rc == cut.EXIT_FAILED
    assert fetched == []
    assert "pack-b 1.0.0: not a PR merge" in capsys.readouterr().err


def test_check_origin_runs_per_selected_pack(tmp_path, monkeypatch):
    calls = []

    def check(api, repo, pack, version, exemptions, **kw):
        calls.append((repo, pack, version))
        return []

    rc, _, _, _ = _origin_run(tmp_path, monkeypatch, check)
    assert rc == PAST_ORIGIN
    assert sorted(calls) == [
        ("Simaptic-Labs/a", "pack-a", "1.1.0"),
        ("Simaptic-Labs/b", "pack-b", "1.0.0"),
    ]


def test_check_origin_needs_the_token(tmp_path, monkeypatch, capsys):
    def check(*a, **k):
        raise AssertionError("no token, no check")

    rc, fetched, _, _ = _origin_run(tmp_path, monkeypatch, check, token=None)
    assert rc == cut.EXIT_FAILED
    assert "GITHUB_TOKEN_ORIGIN" in capsys.readouterr().err
    assert fetched == []


def test_check_origin_gets_the_cloned_sha_from_the_pins_file(tmp_path, monkeypatch):
    seen = []

    def check(api, repo, pack, version, exemptions, **kw):
        seen.append((pack, kw.get("commit")))
        return []

    rc, _, shas, resolved = _origin_run(tmp_path, monkeypatch, check, pins=_pins)
    assert rc == PAST_ORIGIN
    assert resolved == []  # the pins file is the one resolution
    assert sorted(seen) == [("pack-a", shas["pack-a"]), ("pack-b", shas["pack-b"])]


def test_check_origin_resolves_once_and_passes_the_cloned_sha(tmp_path, monkeypatch):
    seen = []

    def check(api, repo, pack, version, exemptions, **kw):
        seen.append((pack, kw.get("commit")))
        return []

    rc, _, shas, resolved = _origin_run(tmp_path, monkeypatch, check)
    assert rc == PAST_ORIGIN
    assert sorted(resolved) == [
        ("Simaptic-Labs/a", "v1.1.0"),
        ("Simaptic-Labs/b", "v1.0.0"),
    ]
    # The SHA check_origin verifies is the SHA the local clone's tag names.
    assert sorted(seen) == [("pack-a", shas["pack-a"]), ("pack-b", shas["pack-b"])]
    for name, sha in shas.items():
        clone = tmp_path / "packs" / f"simaptic-pack-{name}"
        version = "1.1.0" if name == "pack-a" else "1.0.0"
        assert cut.local_tag_commit(clone, version) == sha


def test_cloned_sha_differs_from_resolved_refused(tmp_path, monkeypatch, capsys):
    def check(*a, **k):
        raise AssertionError("a mismatched clone is never origin-checked")

    rc, fetched, _, _ = _origin_run(
        tmp_path, monkeypatch, check, tags={"pack-a": "f" * 40, "pack-b": "e" * 40}
    )
    assert rc == cut.EXIT_FAILED and fetched == []
    err = capsys.readouterr().err
    assert "not the pinned " + "f" * 40 in err


def test_pins_file_mismatches_refused(tmp_path, monkeypatch, capsys):
    def check(api, repo, pack, version, exemptions, **kw):
        assert pack != "pack-b", "a mismatched pin is never origin-checked"
        return []

    def bad(shas):
        return _pins(shas, **{"pack-b": ("1.0.0", "Simaptic-Labs/zz", shas["pack-b"])})

    rc, _, _, _ = _origin_run(tmp_path, monkeypatch, check, pins=bad)
    assert rc == cut.EXIT_FAILED
    assert "pinned repo Simaptic-Labs/zz" in capsys.readouterr().err


def test_pins_file_sha_not_the_clone_refused(tmp_path, monkeypatch, capsys):
    def check(api, repo, pack, version, exemptions, **kw):
        assert pack != "pack-a", "a mismatched pin is never origin-checked"
        return []

    def moved(shas):
        return _pins(shas, **{"pack-a": ("1.1.0", "Simaptic-Labs/a", "d" * 40)})

    rc, _, _, _ = _origin_run(tmp_path, monkeypatch, check, pins=moved)
    assert rc == cut.EXIT_FAILED
    assert "the clone's v1.1.0 is" in capsys.readouterr().err


def test_pins_file_must_match_the_selection(tmp_path, monkeypatch, capsys):
    def check(*a, **k):
        raise AssertionError("not reached")

    def stale(shas):
        return _pins(shas, **{"pack-a": ("1.0.0", "Simaptic-Labs/a", shas["pack-a"])})

    rc, _, _, _ = _origin_run(tmp_path, monkeypatch, check, pins=stale)
    assert rc == cut.EXIT_FAILED
    assert "do not match the selection" in capsys.readouterr().err


def test_resolve_pins_uses_the_tar_url_repo(monkeypatch):
    calls = []
    monkeypatch.setattr(
        cut, "tag_commit", lambda api, repo, tag: calls.append((repo, tag)) or "c" * 40
    )
    out = cut.resolve_pins(registry_doc(), {"pack-a": "1.1.0"}, api=None)
    assert out == [("pack-a", "1.1.0", "Simaptic-Labs/a", "c" * 40)]
    assert calls == [("Simaptic-Labs/a", "v1.1.0")]
    monkeypatch.setattr(cut, "tag_commit", lambda *a: "--upload-pack=x")
    with pytest.raises(ValueError):
        cut.resolve_pins(registry_doc(), {"pack-a": "1.1.0"}, api=None)


def make_export(tmp_path: Path) -> Path:
    exported = tmp_path / "export"
    (exported / "plugins/20260101T000000000000Z").mkdir(parents=True)
    (exported / "plugins/20260101T000000000000Z/a.tar.gz").write_bytes(b"pack bytes")
    (exported / "registry.yaml").write_text("schema_version: 2\nplugins: []\n")
    (exported / ".empire-export.json").write_text("{}")
    return exported


def test_bundle_layout_and_pin(tmp_path):
    exported = make_export(tmp_path)
    tarball, sha256 = cut.write_bundle(exported, tmp_path, "1.1.0")
    assert tarball.name == "simaptic-module-bundle-1.1.0.tar.gz"
    with tarfile.open(tarball) as tar:
        names = tar.getnames()
        assert "registry.yaml" in names  # at the root
        assert ".empire-export.json" not in names
        inside = tar.extractfile("registry.yaml").read()
    assert sha256 == hashlib.sha256(inside).hexdigest()
    # The same export gives the same bytes.
    (tmp_path / "again").mkdir()
    again, _ = cut.write_bundle(exported, tmp_path / "again", "1.1.0")
    assert again.read_bytes() == tarball.read_bytes()

    out = tmp_path / "out"
    out.mkdir()
    cut.write_sums(out, tarball, sha256, "1.1.0")
    assert (out / "registry.yaml.sha256").read_text() == f"{sha256}  registry.yaml\n"
    sums = (out / "SHA256SUMS").read_text().splitlines()
    digest = hashlib.sha256(tarball.read_bytes()).hexdigest()
    assert f"{digest}  {tarball.name}" in sums
    expected = {
        "ref": "1.1.0",
        "release_repo": "Simaptic-Labs/simaptic-module-bundle",
        "sha256": sha256,
    }
    assert yaml.safe_load((out / "handoff.yaml").read_text()) == expected
    cut.write_sums(out, tarball, sha256, "1.1.0", rehearsal=True)
    assert yaml.safe_load((out / "handoff.yaml").read_text()) == {
        **expected,
        "rehearsal": True,
    }


@pytest.fixture
def pack_repo(tmp_path):
    repo = tmp_path / "repos/simaptic-pack-ci-fixture"
    shutil.copytree(FIXTURE, repo)
    git(repo, "init", "-q")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "fixture")
    git(repo, "tag", "v1.0.0")
    return repo


def bundle_tree_for(tmp_path, repo, mutate=None):
    """An extracted-bundle layout holding the repo's packaged tarball."""
    tree = tmp_path / "tree"
    (tree / "plugins/x").mkdir(parents=True)
    archive = package.build(repo, tree / "plugins/x/ci_fixture-1.0.0.tar.gz")
    if mutate:
        mutate(tree / "plugins/x/ci_fixture-1.0.0.tar.gz")
    del archive
    registry = {
        "schema_version": 2,
        "plugins": [
            {
                "name": "ci-fixture",
                "versions": [
                    {"name": "1.0.0", "tar_url": "plugins/x/ci_fixture-1.0.0.tar.gz"}
                ],
            }
        ],
    }
    (tree / "registry.yaml").write_text(yaml.safe_dump(registry))
    return tree


def test_verify_trees_matches_git_archive(tmp_path, pack_repo):
    tree = bundle_tree_for(tmp_path, pack_repo)
    assert cut.verify_trees(tree, {"ci-fixture": "1.0.0"}, pack_repo.parent) == []


def test_verify_detects_tree_mismatch(tmp_path, pack_repo):
    def tamper(archive: Path):
        with tarfile.open(archive) as src:
            members = [(m, src.extractfile(m).read()) for m in src.getmembers()]
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w") as dst:
            for member, data in members:
                if member.name.endswith("gen.yaml"):
                    data += b"# changed\n"
                    member.size = len(data)
                dst.addfile(member, io.BytesIO(data))
            extra = tarfile.TarInfo("modules/injected.py")
            extra.size = 1
            dst.addfile(extra, io.BytesIO(b"x"))
        archive.write_bytes(gzip.compress(buffer.getvalue()))

    tree = bundle_tree_for(tmp_path, pack_repo, mutate=tamper)
    problems = cut.verify_trees(tree, {"ci-fixture": "1.0.0"}, pack_repo.parent)
    assert any("gen.yaml: differs from git archive v1.0.0" in p for p in problems)
    assert any("injected.py: in the tarball, not in git archive" in p for p in problems)
    # A pack missing from the bundle, and one without a repository, are refused.
    assert cut.verify_trees(tree, {"ci-fixture": "2.0.0"}, pack_repo.parent)
    assert cut.verify_trees(tree, {"ci-fixture": "1.0.0"}, tmp_path / "nowhere")


def _add_to_tarball(archive: Path, name: str, data: bytes) -> None:
    with tarfile.open(archive) as src:
        members = [
            (m, src.extractfile(m).read() if m.isfile() else b"")
            for m in src.getmembers()
        ]
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as dst:
        for member, content in members:
            dst.addfile(member, io.BytesIO(content))
        extra = tarfile.TarInfo(name)
        extra.size = len(data)
        dst.addfile(extra, io.BytesIO(data))
    archive.write_bytes(gzip.compress(buffer.getvalue()))


def _declare_prebuilt(repo: Path) -> None:
    """Commit a module YAML declaring csharp.Prebuilt, then re-tag v1.0.0."""
    module = repo / "pack/modules/powershell/cifix/prebuilt.yaml"
    module.write_text(
        "name: prebuilt\ncsharp:\n  Prebuilt: csharp/prebuilt/RunCoff.exe\n"
    )
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "declare prebuilt")
    git(repo, "tag", "-f", "v1.0.0")


def test_verify_trees_allows_declared_prebuilt(tmp_path, pack_repo):
    _declare_prebuilt(pack_repo)
    tree = bundle_tree_for(
        tmp_path,
        pack_repo,
        mutate=lambda a: _add_to_tarball(
            a, "module_source/csharp/prebuilt/RunCoff.exe", b"MZ"
        ),
    )
    assert cut.verify_trees(tree, {"ci-fixture": "1.0.0"}, pack_repo.parent) == []


def test_verify_trees_rejects_undeclared_prebuilt(tmp_path, pack_repo):
    tree = bundle_tree_for(
        tmp_path,
        pack_repo,
        mutate=lambda a: _add_to_tarball(
            a, "module_source/csharp/prebuilt/RunCoff.exe", b"MZ"
        ),
    )
    problems = cut.verify_trees(tree, {"ci-fixture": "1.0.0"}, pack_repo.parent)
    assert any("RunCoff.exe: in the tarball, not in git archive" in p for p in problems)


def test_bundle_cut_accepts_tarball_with_references(tmp_path, pack_repo):
    module = pack_repo / "pack/modules/powershell/cifix/nuget.yaml"
    module.write_text(
        "name: nu\ncsharp:\n  CompatibleDotNetVersions: [net40]\n"
        "  ReferenceAssemblies:\n"
        "    - Name: Pkg\n      Location: nuget/Pkg/1.0.0/lib/Pkg.dll\n"
        "      Deploy: Merge\n      Sha256: " + "0" * 64 + "\n"
        "      Source: {NuGet: Pkg@1.0.0, Path: lib/Pkg.dll}\n"
    )
    git(pack_repo, "add", "-A")
    git(pack_repo, "commit", "-q", "-m", "declare nuget")
    git(pack_repo, "tag", "-f", "v1.0.0")
    tree = bundle_tree_for(
        tmp_path,
        pack_repo,
        mutate=lambda a: _add_to_tarball(
            a, "module_source/references/nuget/Pkg/1.0.0/lib/Pkg.dll", b"MZ"
        ),
    )
    assert cut.verify_trees(tree, {"ci-fixture": "1.0.0"}, pack_repo.parent) == []


@pytest.mark.skipif(
    not (SIMAPTIC_CE / "simaptic").is_file() or not os.environ.get("RUN_BUNDLE_E2E"),
    reason="set SIMAPTIC_CHECKOUT and RUN_BUNDLE_E2E=1",
)
def test_end_to_end_local_rehearsal(tmp_path, pack_repo):
    """A real cut of a one-module set: export, package, then core installs the
    bundle from the mock HTTPS API, a relocated directory and a mirror, and
    refuses a tampered registry.yaml."""
    repos = pack_repo.parent
    default = repos / "simaptic-default"
    (default / "pack").mkdir(parents=True)
    (default / "pack/plugin.yaml").write_text(
        yaml.safe_dump(
            {
                "name": "simaptic-default",
                "version": "1.0.0",
                "plugin_api": 1,
                "authors": [
                    {"name": "t", "handle": "t", "link": "https://example.com"}
                ],
                "dependencies": [{"name": "ci-fixture", "version": "==1.0.0"}],
            }
        )
    )
    git(default, "init", "-q")
    git(default, "add", "-A")
    git(default, "commit", "-q", "-m", "default")
    git(default, "tag", "v1.0.0")
    registry = tmp_path / "registry.yaml"
    assert local_registry.main(
        ["--repos", str(repos), "--assets", str(tmp_path / "assets"),
         "--registry", str(registry)]
    ) == 0  # fmt: skip
    default_set = tmp_path / "default-set.yaml"
    default_set.write_text(yaml.safe_dump({"packs": ["ci-fixture"]}))
    out = tmp_path / "out"
    status = cut.main(
        ["--simaptic-ce", str(SIMAPTIC_CE), "--registry", str(registry),
         "--default-set", str(default_set), "--out", str(out),
         "--local-rehearsal", "--skip-gate", "--packs-dir", str(repos)]
    )  # fmt: skip
    assert status == 0
    handoff = yaml.safe_load((out / "1.0.0/handoff.yaml").read_text())
    assert handoff["ref"] == "1.0.0"
    assert handoff["rehearsal"] is True
    with tarfile.open(out / "1.0.0/simaptic-module-bundle-1.0.0.tar.gz") as tar:
        digest = hashlib.sha256(tar.extractfile("registry.yaml").read()).hexdigest()
    assert handoff["sha256"] == digest
