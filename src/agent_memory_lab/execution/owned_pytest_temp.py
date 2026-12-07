"""Route the final parsed pytest basetemp to a fresh per-invocation directory.

PYTEST_DONT_REWRITE
"""

import json
import os
from pathlib import Path
import stat
from tempfile import mkdtemp

_CALL = None
_OBSERVATION_SCHEMA = "personal-memory/owned-pytest-temp-observation/v1"


def _exact_directory(path):
    if not path.is_absolute() or path.resolve(strict=True) != path:
        raise ValueError("an exact absolute directory is required")
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode):
        raise ValueError("an ordinary directory is required")
    return info


def _checked_scratch(environ, workspace):
    scratch = Path(environ["AML_OWNED_PYTEST_SCRATCH"])
    info = _exact_directory(scratch)
    if (scratch.is_relative_to(workspace) or workspace.is_relative_to(scratch)
            or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700
            or f"{info.st_dev}:{info.st_ino}" != environ["AML_OWNED_PYTEST_SCRATCH_DEVINO"]):
        raise ValueError("the role scratch identity or boundary differs")
    return scratch


def _allocate_call(environ):
    role = environ["AML_OWNED_PYTEST_ROLE"]
    if role not in {"implementation", "review"}:
        raise ValueError("the role scratch lacks an authorized role")
    workspace = Path(environ["AML_OWNED_PYTEST_WORKSPACE"])
    _exact_directory(workspace)
    if not Path.cwd().resolve(strict=True).is_relative_to(workspace):
        raise ValueError("pytest cwd is outside the bound workspace")
    scratch = _checked_scratch(environ, workspace)
    invocation = Path(mkdtemp(prefix="pytest-call-", dir=scratch))
    _checked_scratch(environ, workspace)
    info = _exact_directory(invocation)
    if (invocation.parent != scratch or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) != 0o700):
        raise ValueError("the invocation parent is not private and role owned")
    return invocation


def _plugin_origin(environ, spec, loaded_digest):
    expected_origin = Path(environ["AML_OWNED_PYTEST_CAPSULE"]) / "aml_owned_pytest_temp.py"
    if (spec is None or spec.origin != str(expected_origin)
            or loaded_digest is None or loaded_digest != environ["AML_OWNED_PYTEST_PLUGIN_SHA256"]):
        raise ValueError("pytest did not import its reserved plugin from the pinned startup binding")
    return str(expected_origin), loaded_digest


def pytest_cmdline_main(config):
    import pytest

    global _CALL
    if _CALL is None:
        _CALL = pytest.StashKey()
    requested = config.option.basetemp
    try:
        origin, digest = _plugin_origin(os.environ, __spec__, globals().get("__owned_source_sha256__"))
        invocation = _allocate_call(os.environ)
    except (KeyError, OSError, ValueError):
        raise pytest.UsageError("Owned pytest temp isolation could not bind its role and source.") from None
    assigned = str(invocation / "basetemp")
    config.option.basetemp = assigned
    config.stash[_CALL] = {
        "schema": _OBSERVATION_SCHEMA,
        "pid": os.getpid(),
        "pgid": os.getpgrp(),
        "role": os.environ["AML_OWNED_PYTEST_ROLE"],
        "plugin_origin": origin,
        "plugin_sha256": digest,
        "requested_basetemp": None if requested is None else str(requested),
        "assigned_basetemp": assigned,
    }


def pytest_configure(config):
    import pytest

    call = config.stash.get(_CALL, None)
    factory = getattr(config, "_tmp_path_factory", None)
    if (call is None or factory is None or config.option.basetemp != call["assigned_basetemp"]
            or str(getattr(factory, "_given_basetemp", None)) != call["assigned_basetemp"]):
        raise pytest.UsageError("The pytest temp factory did not take the final assigned basetemp.")


def pytest_sessionfinish(session, exitstatus):
    import pytest

    call = session.config.stash[_CALL]
    factory = session.config._tmp_path_factory
    actual = factory._basetemp  # None means no temp fixture made the factory allocate a base.
    path = Path(call["assigned_basetemp"]).parent / "receipt.json"
    record = {**call, "actual_basetemp": None if actual is None else str(actual), "exit_status": int(exitstatus)}
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        json.dump(record, stream, sort_keys=True)
        stream.write("\n")
    if actual is not None and str(actual) != call["assigned_basetemp"]:
        raise pytest.UsageError("Pytest reported a temp directory outside its exact assignment.")


# Equivalent to the pytest hook priority markers, without importing pytest at Python startup.
pytest_cmdline_main.pytest_impl = {"tryfirst": True}
pytest_configure.pytest_impl = {"trylast": True}
pytest_sessionfinish.pytest_impl = {"trylast": True}
