"""port-from-core (R9): a core commit touching moved script paths becomes one
branch per owning pack, plus a manifest patch for a shared file.

Everything runs on throwaway git repos.
"""

import hashlib
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import port_core  # noqa: E402

MODS = "server/src/simaptic/server/modules"
SRC = "server/src/simaptic/server/data/module_source"
YAML_REL = "powershell/credentials/mimikatz/logonpasswords.yaml"
PS1_REL = "credentials/Invoke-Mimikatz.ps1"
BOF_YAML = "bof/credentials/foo/foo.yaml"
SHARED = ("powershell-credentials", "powershell-management", "powershell-persistence")

PACKS_YAML = {
    "packs": [
        {"name": "powershell-credentials", "roots": ["powershell/credentials"]},
        {"name": "powershell-management", "roots": ["powershell/management"]},
        {"name": "powershell-persistence", "roots": ["powershell/persistence"]},
        {
            "name": "powershell-situational-awareness",
            "roots": ["powershell/situational_awareness"],
        },
        {"name": "bof-credentials", "roots": ["bof/credentials"]},
    ]
}


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@example.com",
            "-c",
            "commit.gpgsign=false",
            *args,
        ],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


def write(root: Path, rel: str, text: str):
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def commit(repo: Path, msg: str) -> str:
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", msg)
    return git(repo, "rev-parse", "HEAD")


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


@pytest.fixture
def world(tmp_path):
    core = tmp_path / "core"
    core.mkdir()
    git(core, "init", "-q")
    write(core, f"{MODS}/{YAML_REL}", "name: logonpasswords\n")
    write(core, f"{SRC}/{PS1_REL}", "mimikatz v1\n")
    write(core, f"{MODS}/{BOF_YAML}", "name: foo\n")
    write(core, "README.md", "core\n")
    base = commit(core, "base")

    packs = tmp_path / "packs"
    for name in SHARED:
        repo = packs / port_core.repo_name(name)
        write(repo, "pack/plugin.yaml", f"name: {name}\n")
        write(repo, f"pack/module_source/{PS1_REL}", "mimikatz v1\n")
        if name == "powershell-credentials":
            write(repo, f"pack/modules/{YAML_REL}", "name: logonpasswords\n")
        git(repo, "init", "-q")
        commit(repo, "pack")
    ci = tmp_path / "ci"
    ci.mkdir()
    git(ci, "init", "-q")
    write(
        ci,
        "shared-sources.yaml",
        yaml.safe_dump(
            {PS1_REL: {"packs": sorted(SHARED), "sha256": sha256("mimikatz v1\n")}}
        ),
    )
    commit(ci, "manifest")
    packs_yaml = tmp_path / "packs.yaml"
    packs_yaml.write_text(yaml.safe_dump(PACKS_YAML))
    return core, base, packs, ci, packs_yaml


def port(world, rng, **kw):
    core, _, packs, ci, packs_yaml = world
    return port_core.main(
        [
            str(core),
            rng,
            "--packs-dir",
            str(packs),
            "--packs-yaml",
            str(packs_yaml),
            "--ci-repo",
            str(ci),
        ]
        + [x for k, v in kw.items() for x in (f"--{k}", v)]
    )


def branches(repo: Path) -> list[str]:
    return git(repo, "branch", "--list", "port/*", "--format=%(refname:short)").split()


def test_port_from_core_maps_paths(world, capsys):
    core, base, packs, ci, _ = world
    write(core, f"{MODS}/{YAML_REL}", "name: logonpasswords\nfixed: true\n")
    write(core, f"{SRC}/{PS1_REL}", "mimikatz v2\n")
    fix = commit(core, "fix: mimikatz output\n\nbody text")
    assert port(world, f"{base}..{fix}") == 0, capsys.readouterr().err
    branch = f"port/{fix}"

    def changed(name):
        repo = packs / port_core.repo_name(name)
        return branches(repo), sorted(
            git(repo, "diff", "--name-only", f"HEAD..{branch}").split()
        )

    got, files = changed("powershell-credentials")
    assert got == [branch]
    assert files == [f"pack/module_source/{PS1_REL}", f"pack/modules/{YAML_REL}"]
    for name in ("powershell-management", "powershell-persistence"):
        got, files = changed(name)
        assert got == [branch] and files == [f"pack/module_source/{PS1_REL}"]
    repo = packs / port_core.repo_name("powershell-credentials")
    assert git(repo, "show", f"{branch}:pack/module_source/{PS1_REL}") == "mimikatz v2"
    message = git(repo, "log", "-1", "--format=%B", branch)
    assert (
        message.startswith("fix: mimikatz output")
        and f"Ported-from-core: {fix}" in message
    )
    # The pack's checked-out branch and tree are untouched.
    assert (repo / f"pack/module_source/{PS1_REL}").read_text() == "mimikatz v1\n"
    # Manifest patch: same branch in the ci repo, new sha256 for the shared file.
    assert branches(ci) == [branch]
    manifest = yaml.safe_load(git(ci, "show", f"{branch}:shared-sources.yaml"))
    assert manifest[PS1_REL]["sha256"] == sha256("mimikatz v2\n")
    assert manifest[PS1_REL]["packs"] == sorted(SHARED)


def test_port_maps_server_layout_module_path(world, capsys):
    """A core commit touching the server/src module tree (the current core
    checkout) maps into the owning pack, not into nothing."""
    core, base, packs, ci, _ = world
    rel = "server/src/simaptic/server/modules/powershell/credentials/foo/foo.yaml"
    write(core, rel, "name: foo\n")
    fix = commit(core, "add server-layout module")
    assert port(world, f"{base}..{fix}") == 0, capsys.readouterr().err
    repo = cred_pack(packs)
    assert branches(repo) == [f"port/{fix}"]
    assert (
        git(repo, "diff", "--name-only", f"HEAD..port/{fix}")
        == "pack/modules/powershell/credentials/foo/foo.yaml"
    )


def test_port_bof_only_commit_yields_nothing(world, capsys):
    core, base, packs, ci, _ = world
    write(core, f"{MODS}/{BOF_YAML}", "name: foo\nfixed: 1\n")
    fix = commit(core, "bof fix")
    assert port(world, f"{base}..{fix}") == 0
    out = capsys.readouterr().out
    assert "skipped" in out and "bof is still authoritative in core" in out
    assert "nothing to port" in out
    assert all(not branches(p) for p in packs.iterdir()) and not branches(ci)


def test_port_unmapped_paths_are_reported(world, capsys):
    core, base, packs, ci, _ = world
    write(core, f"{MODS}/powershell/newcat/x/x.yaml", "name: x\n")
    write(core, f"{SRC}/brandnew/Thing.ps1", "t\n")
    write(core, f"{MODS}/{YAML_REL}", "name: logonpasswords\nfixed: true\n")
    fix = commit(core, "mixed")
    assert port(world, f"{base}..{fix}") == 1
    err = capsys.readouterr().err
    assert "powershell/newcat/x/x.yaml: no pack in packs.yaml has this root" in err
    assert "brandnew/Thing.ps1: no pack holds this source file" in err
    # The mapped path is still ported.
    assert branches(packs / port_core.repo_name("powershell-credentials")) == [
        f"port/{fix}"
    ]


def test_port_single_commit_and_patch_dir(world, tmp_path):
    core, base, packs, ci, _ = world
    write(core, f"{MODS}/{YAML_REL}", "name: logonpasswords\nv: 2\n")
    c1 = commit(core, "one")
    write(core, f"{MODS}/{YAML_REL}", "name: logonpasswords\nv: 3\n")
    c2 = commit(core, "two")
    assert port(world, f"{c1}^..{c2}", **{"patch-dir": str(tmp_path / "patches")}) == 0
    repo = packs / port_core.repo_name("powershell-credentials")
    assert git(repo, "rev-list", "--count", f"HEAD..port/{c1}") == "2"
    assert (tmp_path / "patches/powershell-credentials" / f"{c1}.patch").is_file()
    assert not branches(ci)


def test_port_single_rev_means_that_commit(world):
    core, base, packs, ci, _ = world
    write(core, f"{MODS}/{YAML_REL}", "name: logonpasswords\nv: 2\n")
    c1 = commit(core, "one")
    write(core, f"{MODS}/{YAML_REL}", "name: logonpasswords\nv: 3\n")
    commit(core, "two")
    assert port(world, c1) == 0
    repo = packs / port_core.repo_name("powershell-credentials")
    assert git(repo, "rev-list", "--count", f"HEAD..port/{c1}") == "1"


def commit_bytes(repo: Path, rel: str, data: bytes):
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def cred_pack(packs: Path) -> Path:
    return packs / port_core.repo_name("powershell-credentials")


def test_port_awkward_filenames_land_under_pack(world, capsys):
    core, base, packs, ci, _ = world
    names = [
        "powershell/credentials/été/é.yaml",
        "powershell/credentials/with space/a b.yaml",
    ]
    for rel in names:
        write(core, f"{MODS}/{rel}", "name: x\n")
    fix = commit(core, "add awkward names")
    assert port(world, f"{base}..{fix}") == 0, capsys.readouterr().err
    repo = cred_pack(packs)
    added = git(
        repo, "-c", "core.quotepath=off", "diff", "--name-only", f"HEAD..port/{fix}"
    )
    assert sorted(added.split("\n")) == sorted(f"pack/modules/{n}" for n in names)


def test_port_binary_file_and_deletion(world, capsys):
    core, base, packs, ci, _ = world
    blob = "credentials/blob.bin"
    commit_bytes(core, f"{SRC}/{blob}", b"\x00\xff\x01v1")
    commit_bytes(cred_pack(packs), f"pack/module_source/{blob}", b"\x00\xff\x01v1")
    commit(cred_pack(packs), "blob")
    c0 = commit(core, "add blob")
    commit_bytes(core, f"{SRC}/{blob}", b"\x00\xff\x02v2")
    (core / MODS / YAML_REL).unlink()
    fix = commit(core, "edit blob, delete module")
    assert port(world, f"{c0}..{fix}") == 0, capsys.readouterr().err
    repo = cred_pack(packs)
    branch = f"port/{fix}"
    assert (
        subprocess.run(
            ["git", "-C", str(repo), "show", f"{branch}:pack/module_source/{blob}"],
            capture_output=True,
            check=True,
        ).stdout
        == b"\x00\xff\x02v2"
    )
    status = git(repo, "diff", "--name-status", f"HEAD..{branch}").split("\n")
    assert f"D\tpack/modules/{YAML_REL}" in status
    assert f"M\tpack/module_source/{blob}" in status


def test_port_trailer_is_in_the_commit_message(world):
    core, base, packs, ci, _ = world
    write(core, f"{MODS}/{YAML_REL}", "name: logonpasswords\nv: 9\n")
    fix = commit(core, "fix: thing\n\nlong body\n\nSigned-off-by: A <a@example.com>")
    assert port(world, fix) == 0
    message = git(cred_pack(packs), "log", "-1", "--format=%B", f"port/{fix}")
    assert message.splitlines()[0] == "fix: thing" and "long body" in message
    assert message.rstrip().splitlines()[-1] == f"Ported-from-core: {fix}"


def test_port_guard_rejects_paths_outside_pack(world, monkeypatch, capsys):
    core, base, packs, ci, _ = world
    write(core, f"{MODS}/powershell/credentials/new/new.yaml", "name: new\n")
    fix = commit(core, "add module")
    real = port_core.rewrite_patch
    # A forged mapping that points outside pack/ applies cleanly; the guard refuses.
    monkeypatch.setattr(
        port_core,
        "rewrite_patch",
        lambda patch, mapping: real(patch, {k: "evil/new.yaml" for k in mapping}),
    )
    assert port(world, f"{base}..{fix}") == 1
    err = capsys.readouterr().err
    assert "outside pack/" in err and "evil/new.yaml" in err
    assert all(not branches(p) for p in packs.iterdir())


def test_port_refuses_quoted_header_paths(world, capsys):
    core, base, packs, ci, _ = world
    write(core, f'{MODS}/powershell/credentials/q"uote/x.yaml', "name: x\n")
    fix = commit(core, "quote")
    assert port(world, f"{base}..{fix}") == 1
    assert "quoted path header" in capsys.readouterr().err
    assert not branches(cred_pack(packs))


def test_packs_yaml_defaults_to_committed_snapshot(world):
    """Without --packs-yaml, the repo's own packs.yaml snapshot is used."""
    core, base, packs, ci, _ = world
    snapshot = ROOT / "packs.yaml"
    assert snapshot.is_file()
    assert len(yaml.safe_load(snapshot.read_text())["packs"]) == 27
    seen = {}
    real = port_core.run

    def spy(core_, rng, packs_dir, packs_yaml, *a):
        seen["yaml"] = packs_yaml
        return 0

    port_core.run = spy
    try:
        port_core.main([str(core), "HEAD~1..HEAD", "--packs-dir", str(packs)])
    finally:
        port_core.run = real
    assert seen["yaml"] == snapshot
