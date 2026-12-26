"""Plugin-pack mode of ``.github/workflows/pack.yml``.

About 40 pack repos pin this workflow, so with ``plugin-pack: false`` it must
behave exactly as before. ``tests/fixtures/pack_yml_baseline.yml`` is the
pre-plugin-pack baseline (``pack.yml`` at 116db60, with today's names). When
module-pack behavior intentionally changes, make the same edit there by hand:
copying ``pack.yml`` over it would compare the file with itself. It is a
committed snapshot, not
``git show origin/main``, because git refs are missing or shifting in CI
checkouts.

Job ``if:`` conditions are evaluated by a small translator for the expression
subset the file uses (``always()``, ``!cancelled()``, ``&&``, ``||``, ``!``,
``==``, ``!=``, ``needs.X.result``, ``inputs.X``).
"""

import copy
import itertools
import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
CURRENT = ROOT / ".github" / "workflows" / "pack.yml"
BASELINE = ROOT / "tests" / "fixtures" / "pack_yml_baseline.yml"

PROVE_STEP = "Prove the release tarball installs and generates every module"


def load(path):
    return yaml.safe_load(path.read_text())


@pytest.fixture(scope="module")
def cur():
    return load(CURRENT)


@pytest.fixture(scope="module")
def base():
    return load(BASELINE)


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


def test_unchanged_jobs_identical(cur, base):
    assert cur["jobs"].keys() == base["jobs"].keys()
    for name in cur["jobs"]:
        if name in {"validate", "drift", "generate", "package"}:
            continue
        assert cur["jobs"][name] == base["jobs"][name], name


def test_changed_jobs_differ_only_where_allowed(cur, base):
    for name in ("validate", "drift", "generate", "package"):
        c, b = copy.deepcopy(cur["jobs"][name]), copy.deepcopy(base["jobs"][name])
        assert c["needs"] == b["needs"], name
        c.pop("if", None)
        b.pop("if", None)
        c["steps"] = [
            s for s in c["steps"] if s.get("name") not in {"Validate", PROVE_STEP}
        ]
        b["steps"] = [
            s for s in b["steps"] if s.get("name") not in {"Validate", PROVE_STEP}
        ]
        assert c == b, name


def test_module_steps_unchanged_text(cur, base):
    def step(wf, job, name):
        return next(s for s in wf["jobs"][job]["steps"] if s.get("name") == name)

    # Validate: with plugin-pack false the expression appends the empty string.
    run = re.sub(r"\s+", " ", step(cur, "validate", "Validate")["run"])
    assert run == (
        step(base, "validate", "Validate")["run"]
        + "${{ inputs.plugin-pack && ' --plugin' || '' }}"
    )
    # Prove: the exact text. The else branch is today's command line.
    prove = step(cur, "package", PROVE_STEP)
    assert prove["env"] == {"PLUGIN_PACK": "${{ inputs.plugin-pack }}"}
    base_run = step(base, "package", PROVE_STEP)["run"].splitlines()
    assert base_run[:2] == [
        "mkdir -p artifact",
        'tar -xzf "dist/${{ steps.build.outputs.archive }}" -C artifact',
    ]
    assert prove["run"] == (
        "\n".join(base_run[:2])
        + """
if [ "$PLUGIN_PACK" = true ]; then
  uv run --project simaptic-ce/server --no-sync python ci/ci/prove_plugin.py artifact --simaptic-ce simaptic-ce
else
  """
        + base_run[2]
        + "\nfi\n"
    )


def test_validate_and_drift_if_exact(cur, base):
    assert cur["jobs"]["validate"]["if"] == base["jobs"]["validate"]["if"]
    assert cur["jobs"]["drift"]["if"] == "${{ !inputs.plugin-pack }}"


STATUSES = ["success", "failure", "skipped"]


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
def test_build_gates_identical_when_not_plugin(cur, base, job):
    for bof, cs in itertools.product(STATUSES, repeat=2):
        needs = _needs(**{"bof_build": bof, "csharp_build": cs})
        assert evaluate(cur["jobs"][job]["if"], needs, _inputs(False)) == evaluate(
            base["jobs"][job]["if"], needs, _inputs(False)
        ), (job, bof, cs)


def test_drift_runs_when_not_plugin(cur):
    assert evaluate(cur["jobs"]["drift"].get("if"), _needs(), _inputs(False)) is True
    assert evaluate(cur["jobs"]["drift"].get("if"), _needs(), _inputs(True)) is False


def test_package_identical_when_not_plugin(cur, base):
    """Exhaustive over every result a needed job can report.

    pin is held at success (drift needs pin without always(), so a failed
    pin never leaves drift 'success'); the failed-pin case is below.
    """
    names = ["validate", "drift", "generate", "metadata", "bof-build", "csharp-build"]
    for release in (True, False):
        for combo in itertools.product(STATUSES, repeat=len(names)):
            needs = _needs()
            needs.update(dict(zip(names, combo)))
            inputs = _inputs(False, release)
            assert evaluate(cur["jobs"]["package"]["if"], needs, inputs) == evaluate(
                base["jobs"]["package"]["if"], needs, inputs
            ), (release, combo)


def test_package_scenarios_not_plugin(cur, base):
    # pin failed: drift is skipped (needs pin, no always()), generate and
    # validate (always()) run and fail, metadata is skipped.
    scenarios = {
        "all succeeded": _needs(),
        "drift failed": _needs(drift="failure"),
        "drift skipped": _needs(drift="skipped"),
        "pin failed": _needs(
            pin="failure",
            drift="skipped",
            generate="failure",
            validate="failure",
            metadata="skipped",
        ),
    }
    for label, needs in scenarios.items():
        assert evaluate(
            cur["jobs"]["package"]["if"], needs, _inputs(False)
        ) == evaluate(base["jobs"]["package"]["if"], needs, _inputs(False)), label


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
