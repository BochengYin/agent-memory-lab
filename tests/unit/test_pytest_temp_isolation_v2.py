"""Unit checks for the new public pytest equipment, separate from its live qualification."""

from hashlib import sha256
import importlib.util
import os
from pathlib import Path
import sys
import tomllib

import pytest

from agent_memory_lab.execution import owned_pytest_startup, owned_pytest_temp
from tools.personal_memory.mechanism_pytest_temp_bindings_v2 import (
    ExtensionCapsule,
    RoleTempContext,
    TempIsolationSession,
)
from tools.personal_memory.validation_evidence_v2 import ValidationSession


_STARTUP = b"# Unit capsule startup placeholder.\n"
_PLUGIN = b"ORIGIN_MARKER = 'committed capsule'\n"
_PREFIX = ["sandbox", "-c", 'permissions.rsi-public-repo.filesystem={":minimal"="read", '
           '":workspace_roots"="write", "/protected"="deny"}',
           "-c", "permissions.rsi-public-repo.network.enabled=false", "--"]


@pytest.fixture
def assets(tmp_path):
    root = tmp_path.resolve()
    capsule = root / "capsule"
    workspace = root / "workspace"
    scratch_parent = root / "scratch"
    for path in (capsule, workspace, scratch_parent):
        path.mkdir(mode=0o700)
    for name, content in (("sitecustomize.py", _STARTUP), ("aml_owned_pytest_temp.py", _PLUGIN)):
        path = capsule / name
        path.write_bytes(content)
        path.chmod(0o444)
    capsule.chmod(0o555)
    yield ExtensionCapsule(capsule, sha256(_STARTUP).hexdigest(), sha256(_PLUGIN).hexdigest()), workspace, scratch_parent
    capsule.chmod(0o700)


def _role(assets, role="implementation"):
    capsule, workspace, parent = assets
    return RoleTempContext.create(capsule, workspace, role, parent)


def _base(workspace):
    return {"HOME": "/owned-original-home", "CODEX_HOME": "/owned-original-codex", "TMPDIR": "/owned-original-tmp",
            "PYTHONPATH": str(workspace), "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
            "PYTHONDONTWRITEBYTECODE": "1", "PYTHONNOUSERSITE": "1"}


def test_real_original_environment_rejects_extension_before_mediated_adapter(assets):
    context = _role(assets)
    args = (context.workspace, context.workspace.parent / "journal", Path(sys.executable), _PREFIX, context.role)
    base = _base(context.workspace)
    old_session = ValidationSession(*args, environment_override=base)
    with pytest.raises(ValueError, match="explicit noncredential"):
        ValidationSession(*args, environment_override={**base, "PYTEST_PLUGINS": "anything"})
    with pytest.raises(ValueError, match="explicit noncredential"):
        TempIsolationSession(*args, environment_override={**base, "EXTRA_KEY": "anything"}, temp_context=context)
    with pytest.raises(ValueError, match="protections cannot be weakened"):
        TempIsolationSession(*args, environment_override={**base, "PYTHONPATH": str(context.scratch)}, temp_context=context)
    mediated = TempIsolationSession(*args, environment_override=base, temp_context=context)
    assert mediated._environment == context.child_environment(old_session._environment)
    assert all(mediated._environment[key] == val for key, val in base.items() if key != "PYTHONPATH")
    assert "PYTHONSAFEPATH" not in mediated._environment
    assert list(mediated.sandbox_prefix) == context.permission_options(list(old_session.sandbox_prefix))


def test_role_context_is_exclusive_disjoint_and_passes_owned_identity(assets):
    implementation = _role(assets)
    review = _role(assets, "review")
    assert implementation.scratch.parent == review.scratch.parent
    assert implementation.scratch != review.scratch
    assert implementation.scratch_identity != review.scratch_identity
    with pytest.raises(FileExistsError):
        _role(assets)
    with pytest.raises(ValueError, match="disjoint"):
        RoleTempContext.create(implementation.capsule, implementation.workspace, "review", implementation.workspace)
    original, replacement = implementation.scratch, implementation.scratch.with_suffix(".old")
    original.rename(replacement)
    original.mkdir(mode=0o700)
    with pytest.raises(ValueError, match="identity|binding"):
        implementation.environment_delta(_base(implementation.workspace))


@pytest.mark.parametrize(("role", "peer"), [("implementation", "review"), ("review", "implementation")])
def test_permission_options_add_grants_and_exact_peer_deny(assets, role, peer):
    context = _role(assets, role)
    peer_scratch = context.scratch.parent / peer
    assert not os.path.lexists(peer_scratch)
    updated = context.permission_options(_PREFIX)
    assert updated[:2] == _PREFIX[:2]
    assert updated[3:] == _PREFIX[3:]
    assert updated[2].startswith(_PREFIX[2][:-1] + ", ")
    old = tomllib.loads("filesystem=" + _PREFIX[2].split("=", 1)[1])["filesystem"]
    actual = tomllib.loads("filesystem=" + updated[2].split("=", 1)[1])["filesystem"]
    assert actual == {
        **old,
        str(context.capsule.root): "read",
        str(context.scratch): "write",
        str(peer_scratch): "deny",
    }
    assert not os.path.lexists(peer_scratch)
    with pytest.raises(ValueError, match="conflicts"):
        context.permission_options(updated)
    deny = _PREFIX.copy()
    deny[2] = deny[2].replace('"/protected"', f'"{context.scratch.parent}"')
    with pytest.raises(ValueError, match="conflicts"):
        context.permission_options(deny)
    peer_already_set = _PREFIX.copy()
    peer_already_set[2] = peer_already_set[2][:-1] + f', "{peer_scratch}"="write"' + "}"
    with pytest.raises(ValueError, match="conflicts"):
        context.permission_options(peer_already_set)


def test_capsule_wrong_content_or_symlink_refuses(assets):
    capsule, _, _ = assets
    plugin = capsule.root / "aml_owned_pytest_temp.py"
    capsule.root.chmod(0o700)
    plugin.chmod(0o600)
    plugin.write_bytes(b"ORIGIN_MARKER = 'different bytes'\n")
    plugin.chmod(0o444)
    capsule.root.chmod(0o555)
    with pytest.raises(ValueError, match="source or ownership"):
        capsule.verify()
    capsule.root.chmod(0o700)
    plugin.unlink()
    plugin.symlink_to(capsule.root / "sitecustomize.py")
    capsule.root.chmod(0o555)
    with pytest.raises(ValueError, match="source or ownership"):
        capsule.verify()


def test_startup_binds_reserved_module_bytes_without_changing_unrelated_resolution(assets, monkeypatch):
    context = _role(assets)
    environment = context.child_environment(_base(context.workspace))
    shadow = context.workspace / "aml_owned_pytest_temp.py"
    shadow.write_text("ORIGIN_MARKER = 'workspace shadow'", encoding="utf-8")
    monkeypatch.setattr(owned_pytest_startup, "__file__", str(context.capsule.root / "sitecustomize.py"))
    path_order = [str(context.workspace), str(context.capsule.root), *sys.path[1:]]
    monkeypatch.setattr(sys, "path", path_order[:2])
    prior_finders = tuple(sys.meta_path)
    try:
        owned_pytest_startup.install(environment)
        assert sys.path == path_order[:2]
        assert tuple(sys.meta_path) == prior_finders
        module = sys.modules["aml_owned_pytest_temp"]
        assert module.__spec__.origin == str(context.capsule.root / shadow.name)
        assert module.ORIGIN_MARKER == "committed capsule"
        assert module.__owned_source_sha256__ == context.capsule.plugin_sha256
    finally:
        sys.modules.pop("aml_owned_pytest_temp", None)


def test_startup_refuses_to_displace_existing_startup_hook(assets, monkeypatch):
    context = _role(assets)
    environment = context.child_environment(_base(context.workspace))
    (context.workspace / "sitecustomize.py").write_text("EXISTING = True\n", encoding="utf-8")
    monkeypatch.setattr(owned_pytest_startup, "__file__", str(context.capsule.root / "sitecustomize.py"))
    monkeypatch.setattr(sys, "path", [str(context.capsule.root), str(context.workspace)])
    with pytest.raises(ValueError, match="existing startup hook"):
        owned_pytest_startup.install(environment)


def test_plugin_allocates_fresh_parents_for_same_process_and_checks_role_identity(assets, monkeypatch):
    context = _role(assets)
    environment = context.child_environment(_base(context.workspace))
    monkeypatch.chdir(context.workspace)
    first = owned_pytest_temp._allocate_call(environment)
    assert not (first / "basetemp").exists()
    sentinel = first / "keep"
    sentinel.write_bytes(b"unchanged")
    second = owned_pytest_temp._allocate_call(environment)
    assert first.parent == second.parent == context.scratch
    assert first != second and not (second / "basetemp").exists()
    assert sentinel.read_bytes() == b"unchanged"
    wrong = {**environment, "AML_OWNED_PYTEST_SCRATCH_DEVINO": "0:0"}
    with pytest.raises(ValueError, match="identity or boundary"):
        owned_pytest_temp._allocate_call(wrong)
    assert set(context.scratch.iterdir()) == {first, second}


def test_plugin_origin_checks_loader_origin_and_loaded_digest(assets):
    context = _role(assets)
    environment = context.child_environment(_base(context.workspace))
    module_name = "aml_owned_pytest_temp"
    origin = context.capsule.root / f"{module_name}.py"
    shadow = context.workspace / origin.name
    trusted = importlib.util.spec_from_file_location(module_name, origin)
    untrusted = importlib.util.spec_from_file_location(module_name, shadow)
    assert owned_pytest_temp._plugin_origin(environment, trusted, context.capsule.plugin_sha256) == (
        str(origin), context.capsule.plugin_sha256)
    with pytest.raises(ValueError, match="pinned startup binding"):
        owned_pytest_temp._plugin_origin(environment, untrusted, context.capsule.plugin_sha256)
    with pytest.raises(ValueError, match="pinned startup binding"):
        owned_pytest_temp._plugin_origin(environment, trusted, None)
