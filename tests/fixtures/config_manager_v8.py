"""Fixture: ModuleBundleConfig copied from simaptic-ce origin/v8 (config_manager.py)."""

from pathlib import Path


class SimapticCompilerConfig(EmpireBaseModel):
    repo: str = ""
    ref: str = ""
    confuser_proj: str = ""
    # This is only used if you are using a self-compiled
    # version that is not already tarred and published.
    directory: str | None = None


class DecoyConfig(EmpireBaseModel):
    ref: str = "x"
    sha256: str = "y"


class ModuleBundleConfig(EmpireBaseModel):
    """The module bundle each release pins (see the module-packs design, D4).

    Defaults live in code, like `SimapticCompilerConfig`, so an operator config
    without the key still gets the release pin. As of the C# cutover (PR 5c)
    the defaults pin the published `bundle-1.4.0` of simaptic-module-bundle,
    which adds `csharp-core`, `csharp-ghostpack` and `csharp-sharpsploit` to
    the default install set and ships csharp-core 1.1.1 with the RunCOFF
    loader; core ships no modules of its own.
    """

    ref: str = "1.4.0"
    # `<owner>/<repo>` whose release `bundle-<ref>` carries the asset
    # `simaptic-module-bundle-<ref>.tar.gz`, fetched with the
    # plugin_marketplace.github token. The default network source.
    release_repo: str = "Simaptic-Labs/simaptic-module-bundle"
    # An optional anonymous https or file:// mirror, tried after the release.
    url: str = ""
    # Digest of the bundle's registry.yaml, the integrity root.
    sha256: str = "878cf3d1012bdef715695e1bfe02ed7ce0f3d8a4a78dbfbe1249124712d0d209"
    directory: Path | None = None
    # Whether setup/update may install simaptic-default from the bundle; `false`
    # is the only opt-out (plugin_marketplace.auto_install is not consulted).
    # Read by module_bundle.default_install_pending.
    install_default: bool = True
    # The one registry default packs update from; None means none.
    successor: str | None = "simaptic"


class AfterConfig(EmpireBaseModel):
    ref: str = "x"
    sha256: str = "y"
