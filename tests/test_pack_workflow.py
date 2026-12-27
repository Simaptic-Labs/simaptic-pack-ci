"""``.github/workflows/pack.yml``: which jobs run, and what each one may touch.

About 40 pack repos call this workflow. The rules a module pack and a plugin
pack must follow are written out here, not read from a copy of the file.

Job ``if:`` conditions are evaluated by a small translator for the expression
subset the file uses (``always()``, ``!cancelled()``, ``&&``, ``||``, ``!``,
``==``, ``!=``, ``needs.X.result``, ``inputs.X``).
"""

import hashlib
import itertools
import re
import tarfile
from pathlib import Path

import pytest
import yaml
from conftest import run_step

ROOT = Path(__file__).resolve().parent.parent
CURRENT = ROOT / ".github" / "workflows" / "pack.yml"

PROVE_STEP = "Prove the release tarball installs and generates every module"


def load(path):
    return yaml.safe_load(path.read_text())


@pytest.fixture(scope="module")
def cur():
    return load(CURRENT)


def evaluate(expr, needs, inputs):
    """Evaluate a GitHub Actions ``if:`` string for the subset used here.

    Like Actions, an expression with no status function (``always``,
    ``success``, ``failure``, ``cancelled``) gets an implicit ``success()``:
    it only runs when every needed job succeeded. The implicit check is applied
    to *every* key in ``needs`` here, whereas Actions scopes it to the job's own
    ``needs`` list; so a caller must pass only the evaluated job's actual needs
    (an unrelated non-success key would wrongly fail an implicit-success job).
    """
    if expr is None:
        expr = "${{ true }}"
    text = str(expr).strip()
    m = re.fullmatch(r"\$\{\{(.*)\}\}", text, re.S)
    if m:
        text = m.group(1)
    text = re.sub(r"\s+", " ", text.strip())
    # Python's `not` binds looser than `==`; Actions' `!` binds tighter.
    assert not re.search(r"!\s*[\w.'-]+\s*==", text), f"! on an == operand: {text}"
    if not re.search(r"\b(always|success|failure|cancelled)\(\)", text):
        if not all(v == "success" for v in needs.values()):
            return False
    if text == "true":
        return True
    text = re.sub(r"\balways\(\)", "True", text)
    text = re.sub(r"\bcancelled\(\)", "False", text)
    text = text.replace("&&", " and ").replace("||", " or ")
    text = re.sub(r"!(?!=)", " not ", text)
    text = re.sub(r"needs\.([\w-]+)\.result", r"N['\1']", text)
    text = re.sub(r"inputs\.([\w-]+)", r"I['\1']", text)
    assert re.fullmatch(r"[\w\s'\[\]=!()-]*", text), f"untranslated: {text}"
    return bool(eval(text, {"__builtins__": {}}, {"N": needs, "I": inputs}))  # noqa: S307


def step(wf, job, name):
    return next(s for s in wf["jobs"][job]["steps"] if s.get("name") == name)


# --- the commit the helper scripts come from ----------------------------------


def test_pin_reads_the_commit_of_the_running_workflow(cur):
    pin = cur["jobs"]["pin"]
    assert pin["outputs"]["sha"] == "${{ steps.pin.outputs.sha }}"
    (only,) = pin["steps"]
    assert only["env"] == {"SHA": "${{ job.workflow_sha }}"}


@pytest.mark.parametrize(
    "sha,ok", [("a" * 40, True), ("", False), ("v1", False), ("a" * 39, False)]
)
def test_pin_accepts_only_a_full_commit(cur, tmp_path, sha, ok):
    script = cur["jobs"]["pin"]["steps"][0]["run"]
    proc, output = run_step(tmp_path, script, {}, {"SHA": sha})
    assert (proc.returncode == 0) == ok, proc.stdout + proc.stderr
    assert output == (f"sha={sha}\n" if ok else "")


def test_every_ci_checkout_uses_the_pinned_commit(cur):
    refs = {
        name: s["with"].get("ref")
        for name, job in cur["jobs"].items()
        for s in job["steps"]
        if (s.get("with") or {}).get("repository") == "Simaptic-Labs/simaptic-pack-ci"
    }
    assert refs
    assert set(refs.values()) == {"${{ needs.pin.outputs.sha }}"}, refs


# --- wiring between jobs ------------------------------------------------------


def test_jobs_use_only_outputs_of_jobs_they_need(cur):
    jobs = cur["jobs"]
    for name, job in jobs.items():
        needs = job.get("needs", [])
        needs = {needs} if isinstance(needs, str) else set(needs)
        text = yaml.safe_dump(job, width=10**6)
        assert set(re.findall(r"needs\.([\w-]+)\.", text)) <= needs, name
        for other, output in re.findall(r"needs\.([\w-]+)\.outputs\.([\w-]+)", text):
            assert output in jobs[other]["outputs"], (name, other, output)


def test_downloaded_artifacts_come_from_an_earlier_job(cur):
    jobs = cur["jobs"]

    def upstream(name):
        needs = jobs[name].get("needs", [])
        for other in [needs] if isinstance(needs, str) else needs:
            yield other
            yield from upstream(other)

    def artifacts(name, action):
        return {
            s["with"]["name"]
            for s in jobs[name]["steps"]
            if f"actions/{action}@" in s.get("uses", "")
        }

    for name in jobs:
        built = {a for o in upstream(name) for a in artifacts(o, "upload-artifact")}
        assert artifacts(name, "download-artifact") <= built, name


# --- tokens -------------------------------------------------------------------


def _mints(job):
    return [
        s["with"]
        for s in job["steps"]
        if "create-github-app-token" in s.get("uses", "")
    ]


def _permissions(mint):
    return {k: v for k, v in mint.items() if k.startswith("permission-")}


def _can_write(mint):
    # With no permission-* input a token gets everything the App has.
    return _permissions(mint) != {"permission-contents": "read"}


def test_only_upload_and_publish_can_write_and_to_one_repository_each(cur):
    writes = [
        (name, mint["repositories"].strip())
        for name, job in cur["jobs"].items()
        for mint in _mints(job)
        if _can_write(mint)
    ]
    assert writes == [
        ("upload", "${{ github.event.repository.name }}"),
        ("publish", "simaptic-plugin-registry"),
    ]


def test_the_default_token_is_read_only(cur):
    assert cur["permissions"] == {"contents": "read"}
    assert not any("permissions" in job for job in cur["jobs"].values())


def test_every_write_token_names_its_permissions(cur):
    for name in ("upload", "publish"):
        assert all(_permissions(m) for m in _mints(cur["jobs"][name])), name


def test_no_checkout_leaves_its_token_behind(cur):
    for name, job in cur["jobs"].items():
        for s in job["steps"]:
            if "actions/checkout" in s.get("uses", ""):
                assert s["with"]["persist-credentials"] is False, name


@pytest.mark.parametrize(
    "name,first_use",
    [
        ("csharp-build", "Fetch pinned reference assemblies"),
        ("validate", "Validate"),
        ("generate", "Generate against a checkout with core module_source removed"),
        ("package", PROVE_STEP),
    ],
)
def test_no_token_is_in_reach_of_pack_code(cur, name, first_use):
    steps = cur["jobs"][name]["steps"]
    assert "GITHUB_ENV" not in yaml.safe_dump(steps)
    (scrub,) = [
        i for i, s in enumerate(steps) if "scrub-credentials" in s.get("uses", "")
    ]
    job_env = cur["jobs"][name].get("env", {})
    assert not re.search(
        r"app-token|secrets\.|github\.token", yaml.safe_dump([job_env, steps[scrub:]])
    )
    assert steps.index(step(cur, name, first_use)) > scrub


def test_jobs_with_a_write_token_run_no_pack_code(cur):
    for name in ("upload", "publish"):
        text = yaml.safe_dump(cur["jobs"][name])
        assert "GITHUB_ENV" not in text, name
        assert "simaptic-ce" not in text, name
    # upload has the pack's archive, and only hashes and releases it.
    upload = cur["jobs"]["upload"]["steps"]
    assert [s["name"] for s in upload] == [
        "Download the archive",
        "Download the MinGW toolchain record",
        "Download the C# engine record",
        "Mint a token (release on this repo)",
        "Create the release",
    ]
    assert not re.search(r"\b(tar|unzip|make|python|uv)\s", upload[-1]["run"])
    # publish has the pack checked out, and only reads its plugin.yaml.
    publish = cur["jobs"]["publish"]["steps"]
    used = [
        line.strip()
        for s in publish
        for line in yaml.safe_dump(s, width=10**6).replace("\\n", "\n").splitlines()
        if "pack-repo" in line
    ]
    assert len(used) == 2, used
    assert used[0] == "path: pack-repo"
    assert "--pack-yaml pack-repo/pack/plugin.yaml " in used[1]
    assert used[1].count("pack-repo") == 1


# --- release jobs -------------------------------------------------------------


def test_upload_needs_a_packaged_release(cur):
    job = cur["jobs"]["upload"]
    assert job["needs"] == ["package"]
    # Without a status function, a skipped build job would skip this one too.
    assert "!cancelled()" in job["if"]
    for result, release in itertools.product(STATUSES, (True, False)):
        assert evaluate(job["if"], {"package": result}, _inputs(False, release)) == (
            result == "success" and release
        )


def test_publish_needs_the_uploaded_asset(cur):
    job = cur["jobs"]["publish"]
    assert "!cancelled()" in job["if"]
    ok = {"pin": "success", "package": "success", "upload": "success"}
    assert set(job["needs"]) == set(ok)
    assert evaluate(job["if"], ok, _inputs(False)) is True
    assert evaluate(job["if"], {**ok, "upload": "failure"}, _inputs(False)) is False
    skip = {**_inputs(False), "skip-publish": True}
    assert evaluate(job["if"], ok, skip) is False
    entry = step(cur, "publish", "Add the registry entry and open a PR on 1.x")
    assert entry["env"]["ASSET_URL"] == "${{ needs.upload.outputs.asset-url }}"


@pytest.mark.parametrize("tampered", [False, True])
def test_upload_releases_only_the_archive_that_was_built(cur, tmp_path, tampered):
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "p-1.0.0.tar.gz").write_bytes(b"archive")
    (dist / "p-1.0.0.tar.gz.sha256").write_text("changed by pack code")
    sha = hashlib.sha256(b"other" if tampered else b"archive").hexdigest()
    gh = 'echo "$*" >> gh.log\n'
    proc, output = run_step(
        tmp_path,
        step(cur, "upload", "Create the release")["run"],
        {"gh": gh},
        {
            "ARCHIVE": "p-1.0.0.tar.gz",
            "SHA256": sha,
            "BUILD_BOFS": "false",
            "GITHUB_REF_NAME": "v1.0.0",
            "GITHUB_REPOSITORY": "Simaptic-Labs/p",
        },
    )
    if tampered:
        assert proc.returncode != 0
        assert not (tmp_path / "gh.log").exists()
    else:
        assert proc.returncode == 0, proc.stderr
        assert (
            "release create v1.0.0 dist/p-1.0.0.tar.gz dist/p-1.0.0.tar.gz.sha256"
            in ((tmp_path / "gh.log").read_text())
        )
        assert (
            dist / "p-1.0.0.tar.gz.sha256"
        ).read_text() == f"{sha}  p-1.0.0.tar.gz\n"
        assert output == "asset-url=https://github.com/Simaptic-Labs/p/releases/download/v1.0.0/p-1.0.0.tar.gz\n"


# --- C# build -----------------------------------------------------------------


def test_csharp_build_takes_the_compiler_built_in_the_package(cur, tmp_path):
    """Core's build script installs into the user's data directory unless it is
    asked for the in-package build, the one this step copies."""
    script = tmp_path / "simaptic-ce/setup/build-compiler.sh"
    script.parent.mkdir(parents=True)
    script.write_text(
        '[ "$1" = --in-package ] || exit 0\n'
        "out=server/src/simaptic/server/compiler/SimapticCompiler\n"
        'mkdir -p "$out" && touch "$out/SimapticCompiler"\n'
    )
    build = step(cur, "csharp-build", "Build the compiler engine from source")["run"]
    proc, _ = run_step(tmp_path, build, {}, {})
    assert proc.returncode == 0, proc.stderr
    assert (tmp_path / "engine/SimapticCompiler/SimapticCompiler").is_file()


# --- plugin packs -------------------------------------------------------------


def test_input_declared(cur):
    spec = cur[True]["workflow_call"]["inputs"]["plugin-pack"]
    assert spec["type"] == "boolean"
    assert spec["default"] is False


def test_if_text(cur):
    jobs = cur["jobs"]
    assert "inputs.plugin-pack" in jobs["drift"]["if"]
    assert "!inputs.plugin-pack" in jobs["generate"]["if"]
    package_if = re.sub(r"\s+", " ", jobs["package"]["if"])
    assert "needs.pin.result == 'success'" in package_if
    for job in ("drift", "generate"):
        assert f"(inputs.plugin-pack && needs.{job}.result == 'skipped')" in package_if


def test_only_these_jobs_treat_plugin_packs_differently(cur):
    aware = {
        name
        for name, job in cur["jobs"].items()
        if "inputs.plugin-pack" in yaml.safe_dump(job)
    }
    assert aware == {"validate", "drift", "generate", "package"}


def test_validate_adds_only_the_plugin_flag(cur):
    run = re.sub(r"\s+", " ", step(cur, "validate", "Validate")["run"]).strip()
    assert run == (
        "uv run --project simaptic-ce/server --no-sync python ci/ci/validate.py "
        "pack-repo --simaptic-ce simaptic-ce"
        "${{ inputs.plugin-pack && ' --plugin' || '' }}"
    )


@pytest.mark.parametrize(
    "plugin,command",
    [
        (
            "false",
            "ci/ci/generate.py artifact --simaptic-ce simaptic-ce --prune --artifact",
        ),
        ("true", "ci/ci/prove_plugin.py artifact --simaptic-ce simaptic-ce"),
    ],
)
def test_release_tarball_is_proved(cur, tmp_path, plugin, command):
    (tmp_path / "dist").mkdir()
    (tmp_path / "plugin.yaml").write_text("name: p\n")
    with tarfile.open(tmp_path / "dist/p.tar.gz", "w:gz") as tar:
        tar.add(tmp_path / "plugin.yaml", "plugin.yaml")
    prove = step(cur, "package", PROVE_STEP)
    assert prove["env"] == {"PLUGIN_PACK": "${{ inputs.plugin-pack }}"}
    script = prove["run"].replace("${{ steps.build.outputs.archive }}", "p.tar.gz")
    proc, _ = run_step(
        tmp_path, script, {"uv": 'echo "$*" >> uv.log\n'}, {"PLUGIN_PACK": plugin}
    )
    assert proc.returncode == 0, proc.stderr
    assert (tmp_path / "artifact/plugin.yaml").is_file()
    assert (tmp_path / "uv.log").read_text() == (
        f"run --project simaptic-ce/server --no-sync python {command}\n"
    )


STATUSES = ["success", "failure", "skipped", "cancelled"]
BUILT = {"success", "skipped"}


def _needs(**kw):
    n = {
        j: "success"
        for j in (
            "pin",
            "validate",
            "drift",
            "generate",
            "metadata",
            "bof-build",
            "csharp-build",
        )
    }
    n.update({k.replace("_", "-"): v for k, v in kw.items()})
    return n


def _inputs(plugin, release=True):
    return {
        "plugin-pack": plugin,
        "release": release,
        "skip-publish": False,
        "build-bofs": False,
        "build-csharp": False,
    }


@pytest.mark.parametrize("job", ["validate", "generate"])
def test_module_pack_builds_must_not_have_failed(cur, job):
    for bof, cs in itertools.product(STATUSES, repeat=2):
        needs = _needs(bof_build=bof, csharp_build=cs)
        assert evaluate(cur["jobs"][job]["if"], needs, _inputs(False)) == (
            {bof, cs} <= BUILT
        ), (bof, cs)


def test_drift_runs_when_not_plugin(cur):
    assert evaluate(cur["jobs"]["drift"].get("if"), _needs(), _inputs(False)) is True
    assert evaluate(cur["jobs"]["drift"].get("if"), _needs(), _inputs(True)) is False


def test_module_pack_packages_only_when_every_check_passed(cur):
    """Exhaustive over every result a needed job can report."""
    required = ["pin", "validate", "drift", "generate", "metadata"]
    builds = ["bof-build", "csharp-build"]
    for combo in itertools.product(STATUSES, repeat=7):
        needs = dict(zip(required + builds, combo))
        expected = all(needs[j] == "success" for j in required) and all(
            needs[j] in BUILT for j in builds
        )
        condition = cur["jobs"]["package"]["if"]
        assert evaluate(condition, needs, _inputs(False)) == expected, needs
        assert evaluate(condition, needs, _inputs(False, release=False)) is False


def test_package_plugin_mode(cur):
    pkg = cur["jobs"]["package"]["if"]
    ok = _needs(drift="skipped", generate="skipped")
    assert evaluate(pkg, ok, _inputs(True)) is True
    # The same skips are not accepted for a module pack.
    assert evaluate(pkg, ok, _inputs(False)) is False
    # A failure is never accepted.
    assert (
        evaluate(pkg, _needs(drift="failure", generate="skipped"), _inputs(True))
        is False
    )
    assert (
        evaluate(pkg, _needs(drift="skipped", generate="failure"), _inputs(True))
        is False
    )
    assert (
        evaluate(
            pkg,
            _needs(validate="failure", drift="skipped", generate="skipped"),
            _inputs(True),
        )
        is False
    )
    # A failed pin cannot hide behind the skips.
    assert (
        evaluate(
            pkg,
            _needs(pin="failure", drift="skipped", generate="skipped"),
            _inputs(True),
        )
        is False
    )
    # Not a release.
    assert evaluate(pkg, ok, _inputs(True, release=False)) is False


def test_generate_skipped_in_plugin_mode(cur):
    assert (
        evaluate(cur["jobs"]["generate"]["if"], _needs(drift="skipped"), _inputs(True))
        is False
    )


def test_drift_not_run_after_failed_pin(cur):
    # Implicit success(): drift only runs when pin succeeded.
    failed = _needs(pin="failure")
    assert evaluate(cur["jobs"]["drift"]["if"], failed, _inputs(False)) is False
    assert evaluate(cur["jobs"]["drift"]["if"], _needs(), _inputs(False)) is True
