"""Install the single-module import binding exported as capsule sitecustomize.py."""

import hashlib
import importlib.machinery
import importlib.util
import os
from pathlib import Path
import re
import stat
import sys


PLUGIN = "aml_owned_pytest_temp"
CAPSULE_KEY = "AML_OWNED_PYTEST_CAPSULE"
STARTUP_SHA_KEY = "AML_OWNED_PYTEST_STARTUP_SHA256"
PLUGIN_SHA_KEY = "AML_OWNED_PYTEST_PLUGIN_SHA256"
WORKSPACE_KEY = "AML_OWNED_PYTEST_WORKSPACE"
SCRATCH_KEY = "AML_OWNED_PYTEST_SCRATCH"
SCRATCH_ID_KEY = "AML_OWNED_PYTEST_SCRATCH_DEVINO"
ROLE_KEY = "AML_OWNED_PYTEST_ROLE"


def _source_bytes(path, expected):
    if not re.fullmatch(r"[0-9a-f]{64}", expected):
        raise ValueError("a pinned startup source digest is required")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o444:
            raise ValueError("an ordinary read-only capsule source is required")
        source = stream.read(65537)
    if len(source) > 65536 or hashlib.sha256(source).hexdigest() != expected:
        raise ValueError("capsule source commitment differs")
    return source


class _PinnedPlugin:
    """Bind the one reserved plugin from checked bytes before pytest installs import hooks."""

    def __init__(self, origin, source, digest):
        self.origin = origin
        self.source = source
        self.digest = digest

    def create_module(self, spec):
        return None

    def exec_module(self, module):
        module.__owned_source_sha256__ = self.digest
        exec(compile(self.source, str(self.origin), "exec"), module.__dict__)


def install(environ):
    capsule = Path(environ[CAPSULE_KEY])
    startup = capsule / "sitecustomize.py"
    if (not capsule.is_absolute() or capsule.resolve(strict=True) != capsule
            or Path(__file__) != startup or environ.get("PYTEST_PLUGINS") != PLUGIN):
        raise ValueError("the exact capsule must supply the opted-in startup module")
    _source_bytes(startup, environ[STARTUP_SHA_KEY])
    remaining = [entry for entry in sys.path if Path(entry or ".").resolve() != capsule]
    if importlib.machinery.PathFinder.find_spec("sitecustomize", remaining) is not None:
        raise ValueError("an existing startup hook needs separate review")
    if PLUGIN in sys.modules:
        raise ValueError("the reserved plugin was loaded before its trusted binding")
    origin = capsule / f"{PLUGIN}.py"
    digest = environ[PLUGIN_SHA_KEY]
    loader = _PinnedPlugin(origin, _source_bytes(origin, digest), digest)
    spec = importlib.util.spec_from_file_location(PLUGIN, origin, loader=loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    sys.modules[PLUGIN] = module


if __name__ == "sitecustomize" and CAPSULE_KEY in os.environ:
    try:
        install(os.environ)
    except Exception:
        # CPython normally reports and ignores a sitecustomize import error.
        os.write(2, b"Owned pytest startup could not bind the exact capsule.\n")
        os._exit(78)
