"""Verify step 7a: install the produced bundle through core's own
``sync_module_bundle`` and default install (what ``./simaptic setup`` runs for
the bundle, minus the web UI and compiler syncs) in scratch ``XDG`` trees:

1. the release-asset source, against a mock HTTPS releases API with a test CA
   (``REQUESTS_CA_BUNDLE``, ``api_host`` = the mock's host);
2. a relocated ``directory:``;
3. a ``file://`` mirror ``url``;
4. a mirror whose ``registry.yaml`` is one byte off the pin: refused.

The mock listens on a local port; ``_sitecustomize`` maps the config's portless
``api_host`` to it. Nothing leaves the machine. Needs ``cryptography`` (the
Simaptic environment has it).
"""

import datetime
import http.server
import io
import json
import os
import shutil
import ssl
import subprocess
import sys
import tarfile
import threading
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
MOCK_HOST = "mock.simaptic.test"
RELEASE_REPO = "Simaptic-Labs/simaptic-module-bundle"
TOKEN = "test-token-not-a-secret"  # noqa: S105 - the mock's own token


def make_certs(directory: Path) -> tuple[Path, Path, Path]:
    """A test CA and a leaf for ``MOCK_HOST``; ``(ca.pem, leaf.pem, leaf.key)``."""
    from cryptography import x509  # noqa: PLC0415
    from cryptography.hazmat.primitives import hashes, serialization  # noqa: PLC0415
    from cryptography.hazmat.primitives.asymmetric import ec  # noqa: PLC0415
    from cryptography.x509.oid import NameOID  # noqa: PLC0415

    directory.mkdir(parents=True, exist_ok=True)
    now = datetime.datetime.now(datetime.UTC)

    def key_usage(**kwargs):
        flags = dict.fromkeys(
            ("digital_signature", "content_commitment", "key_encipherment",
             "data_encipherment", "key_agreement", "key_cert_sign", "crl_sign",
             "encipher_only", "decipher_only"), False,
        )  # fmt: skip
        return x509.KeyUsage(**{**flags, **kwargs})

    def name(cn):
        return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])

    def build(subject, issuer, key, signer, extensions):
        builder = (
            x509.CertificateBuilder()
            .subject_name(subject)
            .issuer_name(issuer)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(days=1))
            .not_valid_after(now + datetime.timedelta(days=2))
        )
        for ext, critical in extensions:
            builder = builder.add_extension(ext, critical)
        return builder.sign(signer, hashes.SHA256())

    ca_key, leaf_key = (
        ec.generate_private_key(ec.SECP256R1()),
        ec.generate_private_key(ec.SECP256R1()),
    )
    ca = build(
        name("simaptic bundle verify CA"), name("simaptic bundle verify CA"), ca_key,
        ca_key, [
            (x509.BasicConstraints(ca=True, path_length=None), True),
            (key_usage(key_cert_sign=True), True),
            (x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()), False),
        ],
    )  # fmt: skip
    leaf = build(
        name(MOCK_HOST), ca.subject, leaf_key, ca_key,
        [
            (x509.SubjectAlternativeName([x509.DNSName(MOCK_HOST)]), False),
            (key_usage(digital_signature=True), True),
            (x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), False),
        ],
    )  # fmt: skip
    pem = serialization.Encoding.PEM
    paths = (directory / "ca.pem", directory / "leaf.pem", directory / "leaf.key")
    paths[0].write_bytes(ca.public_bytes(pem))
    paths[1].write_bytes(leaf.public_bytes(pem))
    paths[2].write_bytes(
        leaf_key.private_bytes(
            pem,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return paths


class MockReleaseAPI:
    """``GET /repos/<repo>/releases/tags/bundle-<ref>`` and the asset it names,
    both only for ``Authorization: Bearer <TOKEN>`` (else 404, like a private
    repo). ``requests`` lists ``(path, authorization)`` for every request."""

    def __init__(
        self, tarball: Path, ref: str, directory: Path, name: str | None = None
    ):
        self.requests: list[tuple[str, str | None]] = []
        self.ca, leaf, key = make_certs(directory)
        asset_path = self.asset_path = f"/repos/{RELEASE_REPO}/releases/assets/1"
        tag_path = self.tag_path = f"/repos/{RELEASE_REPO}/releases/tags/bundle-{ref}"
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                auth = self.headers.get("Authorization")
                outer.requests.append((self.path, auth))
                body = None
                if auth == f"Bearer {TOKEN}":
                    if self.path == tag_path:
                        body = json.dumps(
                            {
                                "tag_name": f"bundle-{ref}",
                                "assets": [
                                    {
                                        "name": name or tarball.name,
                                        "url": f"https://{MOCK_HOST}{asset_path}",
                                    }
                                ],
                            }
                        ).encode()
                    elif self.path == asset_path:
                        body = tarball.read_bytes()
                self.send_response(200 if body is not None else 404)
                self.send_header("Content-Length", str(len(body or b"")))
                self.end_headers()
                self.wfile.write(body or b"")

            def log_message(self, *args):
                pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(leaf, key)
        self.server.socket = context.wrap_socket(self.server.socket, server_side=True)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()


def pruned_checkout(simaptic_ce: Path, dest: Path, pack_tarballs: list[Path]) -> Path:
    """A copy of the checkout's ``server/src/simaptic`` package, its
    ``server/pyproject.toml`` and nothing else (laid out src-layout at ``dest``, run
    via PYTHONPATH), with core's ``data/module_source/`` and every module file a pack
    in ``pack_tarballs`` ships removed: the tree a release without the moved trees
    has (the RC after PR 5a), so the packs' modules are the only ones with those
    ids. The checkout itself is not touched."""
    shutil.copytree(
        simaptic_ce / "server" / "src" / "simaptic",
        dest / "src" / "simaptic",
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    shutil.copy2(simaptic_ce / "server" / "pyproject.toml", dest / "pyproject.toml")
    shutil.rmtree(dest / "src/simaptic/server/data/module_source", ignore_errors=True)
    core_modules = dest / "src/simaptic/server/modules"
    for archive in pack_tarballs:
        with tarfile.open(archive) as tar:
            manifest = tar.extractfile("plugin.yaml")
            root = yaml.safe_load(manifest.read()).get("modules_dir")
            if not root:
                continue
            for member in tar.getmembers():
                path = Path(member.name)
                if member.isfile() and path.is_relative_to(root):
                    (core_modules / path.relative_to(root)).unlink(missing_ok=True)
    return dest


def run_driver(
    simaptic_ce: Path, tmp: Path, name: str, bundle: dict, *, token: bool = False,
    mock: MockReleaseAPI | None = None, sync_only: bool = False,
) -> dict:  # fmt: skip
    """The driver under a fresh scratch XDG tree with ``module_bundle`` set to
    ``bundle``; returns its JSON plus the process output as ``output``."""
    root = tmp / "verify" / name
    config = root / "config" / "simaptic"
    config.mkdir(parents=True)
    (config / "config.user.yaml").write_text(
        yaml.safe_dump(
            {
                "module_bundle": {**bundle, "successor": None},
                "plugin_marketplace": {
                    "enabled": True,
                    "github": {"api_host": MOCK_HOST},
                },
                "web": {"enabled": False},
            }
        )
    )
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("SIMAPTIC_", "GITHUB_", "GH_", "REQUESTS_", "SSL_"))
    }
    env.update(
        XDG_CONFIG_HOME=str(root / "config"),
        XDG_DATA_HOME=str(root / "data"),
        XDG_CACHE_HOME=str(root / "cache"),
        DATABASE_USE="sqlite",
        PYTHONPATH=os.pathsep.join([str(simaptic_ce / "src"), str(HERE / "_sitecustomize")]),
    )
    if mock is not None:
        env["REQUESTS_CA_BUNDLE"] = str(mock.ca)
        env["SIMAPTIC_VERIFY_MAP"] = f"{MOCK_HOST}=127.0.0.1:{mock.port}"
    if token:
        env["SIMAPTIC_PLUGIN_MARKETPLACE__GITHUB__TOKEN"] = TOKEN
    result_file = root / "result.json"
    command = [sys.executable, str(HERE / "_driver.py"), str(result_file)]
    if sync_only:
        command.append("--sync-only")
    run = subprocess.run(
        command, cwd=simaptic_ce, env=env, capture_output=True, text=True, check=False
    )
    output = run.stdout + run.stderr
    if run.returncode or not result_file.is_file():
        return {"error": f"driver exited {run.returncode}", "output": output}
    return {**json.loads(result_file.read_text()), "output": output}


def _check_install(label: str, result: dict, expected_ids: set[str]) -> list[str]:
    if "error" in result:
        return [f"{label}: {result['error']}\n{result['output'][-2000:]}"]
    problems = []
    if not result["sync"]:
        problems.append(f"{label}: sync_module_bundle failed: {result['attempts']}")
    if not result["default"]:
        problems.append(
            f"{label}: the default install of simaptic-default failed\n"
            f"{result['output'][-1500:]}"
        )
    ids = set(result["module_ids"])
    if ids != expected_ids:
        problems.append(
            f"{label}: module ids differ from the selected packs' ids "
            f"(missing {len(expected_ids - ids)}, extra {len(ids - expected_ids)})"
        )
    return problems


def tamper(tarball: Path, dest: Path) -> Path:
    """A copy of the bundle whose ``registry.yaml`` has one extra comment byte."""
    out = dest / "tampered" / tarball.name
    out.parent.mkdir(parents=True)
    with tarfile.open(tarball) as src, tarfile.open(out, "w:gz") as dst:
        for member in src.getmembers():
            data = src.extractfile(member).read() if member.isfile() else None
            if member.name == "registry.yaml":
                data += b"#"
                member.size = len(data)
            dst.addfile(member, None if data is None else io.BytesIO(data))
    return out


def verify_sources(
    *, simaptic_ce: Path, tarball: Path, ref: str, sha256: str,
    expected_ids: set[str], tmp: Path, pack_tarballs: list[Path],
) -> list[str]:  # fmt: skip
    """Problems from the four installs; empty when all pass. ``simaptic_ce`` is the
    release candidate checkout; the installs run on a copy of it without the
    packs' module files."""
    problems: list[str] = []
    simaptic_ce = pruned_checkout(simaptic_ce, tmp / "pruned-simaptic", pack_tarballs)
    pin = {"ref": ref, "sha256": sha256}

    with MockReleaseAPI(tarball, ref, tmp / "mock-certs") as mock:
        result = run_driver(
            simaptic_ce, tmp, "release-asset",
            {**pin, "release_repo": RELEASE_REPO}, token=True, mock=mock,
        )  # fmt: skip
        problems += _check_install(
            "release asset (mock HTTPS API)", result, expected_ids
        )
        authed = {p for p, a in mock.requests if a == f"Bearer {TOKEN}"}
        if not {mock.tag_path, mock.asset_path} <= authed:
            problems.append(
                f"release asset: the release lookup and the asset download were "
                f"not both made with the token: {mock.requests}"
            )

    relocated = tmp / "relocated" / "module-bundle"
    relocated.mkdir(parents=True)
    with tarfile.open(tarball) as tar:
        tar.extractall(relocated, filter="data")
    # Moved after the digest was taken: nothing in the bundle names its location.
    result = run_driver(simaptic_ce, tmp, "directory", {**pin, "directory": str(relocated)})
    problems += _check_install("relocated directory", result, expected_ids)

    result = run_driver(simaptic_ce, tmp, "mirror", {**pin, "url": tarball.as_uri()})
    problems += _check_install("file:// mirror", result, expected_ids)

    bad = tamper(tarball, tmp)
    # A one-byte edit to registry.yaml must be refused from every source, by
    # core's own result: sync_module_bundle False, nothing installed, and the
    # reason core records.
    result = run_driver(
        simaptic_ce, tmp, "tampered-mirror", {**pin, "url": bad.as_uri()}, sync_only=True
    )
    problems += _check_refused("tampered mirror", result, "digest mismatch")

    edited = tmp / "tampered-directory" / "module-bundle"
    edited.mkdir(parents=True)
    with tarfile.open(tarball) as tar:
        tar.extractall(edited, filter="data")
    with (edited / "registry.yaml").open("ab") as f:
        f.write(b"#")
    result = run_driver(
        simaptic_ce, tmp, "tampered-directory", {**pin, "directory": str(edited)},
        sync_only=True,
    )  # fmt: skip
    problems += _check_refused(
        "tampered directory", result, "does not match module_bundle.sha256",
        installed_dir=True,
    )  # fmt: skip

    with MockReleaseAPI(
        bad, ref, tmp / "mock-certs-tampered", name=tarball.name
    ) as mock:
        result = run_driver(
            simaptic_ce, tmp, "tampered-release-asset",
            {**pin, "release_repo": RELEASE_REPO}, token=True, mock=mock,
            sync_only=True,
        )  # fmt: skip
        problems += _check_refused("tampered release asset", result, "digest mismatch")
        if mock.asset_path not in {p for p, _a in mock.requests}:
            problems.append("tampered release asset: the asset was never downloaded")
    return problems


def _check_refused(
    label: str, result: dict, reason: str, *, installed_dir: bool = False
) -> list[str]:
    """``result`` shows core refused the bundle: sync False, no default install,
    no module rows, ``reason`` among the recorded attempts, and (unless the
    operator's own ``directory`` is the source) nothing in ``bundle_dir()``."""
    if "error" in result:
        return [f"{label}: {result['error']}\n{result['output'][-2000:]}"]
    problems = []
    if result["sync"]:
        problems.append(f"{label}: a registry.yaml off the pin was accepted")
    if result["default"] or result["module_ids"]:
        problems.append(f"{label}: modules were installed from a refused bundle")
    if result["bundle_dir_exists"] and not installed_dir:
        problems.append(f"{label}: a refused bundle landed in bundle_dir()")
    if not any(reason in attempt[2] for attempt in result["attempts"]):
        problems.append(f"{label}: expected {reason!r}, core said {result['attempts']}")
    return problems
