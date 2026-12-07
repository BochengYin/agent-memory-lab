"""Load only the public pytest-astropy test-extra's pinned pytest11 plugins.

Global entrypoint autoload stays disabled. Explicit user disables and explicit
registrations take precedence, including module aliases.
"""
import os
import sys


PLUGINS = (
    ("pytest_astropy", "pytest_astropy.plugin"),
    ("pytest_doctestplus", "pytest_doctestplus.plugin"),
    ("pytest_remotedata", "pytest_remotedata.plugin"),
    ("pytest_openfiles", "pytest_openfiles.plugin"),
    ("pytest_astropy_header", "pytest_astropy_header.display"),
    ("pytest_arraydiff", "pytest_arraydiff.plugin"),
    ("pytest_filter_subpackage", "pytest_filter_subpackage.plugin"),
    ("pytest_mock", "pytest_mock"),
    ("hypothesispytest", "_hypothesis_pytestplugin"),
    ("pytest_cov", "pytest_cov.plugin"),
)


def pytest_arguments(arguments):
    """Return explicit canonical entrypoint arguments without overriding callers."""
    arguments = list(arguments)
    if arguments[:2] != ["-m", "pytest"]:
        return arguments
    registered = set()
    for index, value in enumerate(arguments[2:], start=2):
        if value == "-p" and index + 1 < len(arguments):
            registered.add(arguments[index + 1])
        elif value.startswith("-p") and len(value) > 2:
            registered.add(value[2:])
    additions = []
    for name, module in PLUGINS:
        aliases = {name, module}
        if registered.intersection(aliases | {"no:" + alias for alias in aliases}):
            continue
        additions.extend(("-p", name))
    return arguments[:2] + additions + arguments[2:]


if __name__ == "__main__":
    os.execv(sys.executable, [sys.executable, *pytest_arguments(sys.argv[1:])])
