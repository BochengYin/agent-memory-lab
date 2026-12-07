"""Exercise the real shell router with inert absolute interpreter boundaries.

Only external paths are substituted in the fixture copy. The router's conditions,
checksum command, argument forwarding and failure behavior execute unchanged.
No Docker, provider, credential store or model is used.
"""
from pathlib import Path
import ast
import hashlib
import json
import os
import re
import shlex
import subprocess
import sys

import pytest

from agent_memory_lab.execution.provider_process_control import PROVIDER_PROCESS_CONTROL_SCRIPT
from agent_memory_lab.implementations.execution import official_oauth


WRAPPER = Path(__file__).resolve().parents[2] / "tools/five_repo_solver_images/python"
CONTROLS = {
    name: getattr(official_oauth, name)
    for name in ("_PREPARE_STORE_SCRIPT", "_REUSABLE_CREDENTIAL_MATERIALIZER_SCRIPT",
                 "_REUSABLE_CREDENTIAL_EXPORT_SCRIPT", "_CREDENTIAL_SCANNER_SCRIPT")
}
CONTROLS["PROVIDER_PROCESS_CONTROL_SCRIPT"] = PROVIDER_PROCESS_CONTROL_SCRIPT


def production_keepalive_arguments():
    source = WRAPPER.parents[2] / "src/agent_memory_lab/implementations/execution/docker.py"
    definitions = [node for node in ast.walk(ast.parse(source.read_text()))
                   if isinstance(node, ast.FunctionDef)
                   and node.name == "_container_keepalive_arguments"]
    assert len(definitions) == 1
    return ast.literal_eval(definitions[0].body[0].value)[1:]


@pytest.fixture
def router(tmp_path, request):
    workspace = tmp_path / "workspace"
    layout = getattr(request, "param", "pytest38")
    if layout == "pytest38":
        (workspace / "src/_pytest").mkdir(parents=True)
    elif layout == "science39":
        (workspace / "sklearn").mkdir(parents=True)
    else:
        workspace.mkdir()
    selector = tmp_path / "select-task-python.py"
    paths = {name: tmp_path / name for name in ("control311", "task39", "task38")}
    program = (
        "import json,os,sys\n"
        "role=sys.argv[1]; arguments=sys.argv[2:]\n"
        f"if role=='control311' and arguments==['-I',{str(selector)!r}]:\n"
        " if os.environ.get('RSI_FORBID_ROUTER_HELPERS'): sys.exit(97)\n"
        f" print({str(paths['task38'])!r})\n"
        "else:\n"
        " print(json.dumps({'role':role,'argv':arguments,'stdin':sys.stdin.buffer.read().hex(),"
        "'uid':os.getuid(),'gid':os.getgid(),'marker':os.environ.get('RSI_PUBLIC_MARKER')}))\n"
    )
    for role, path in paths.items():
        path.write_text("#!/bin/sh\nexec " + shlex.quote(sys.executable)
            + " -I -c " + shlex.quote(program) + " " + role + ' "$@"\n')
        path.chmod(0o755)
    body = WRAPPER.read_text()
    for original, replacement in (
        ("/usr/bin/python3", str(paths["control311"])),
        ("/usr/local/bin/python3.9", str(paths["task39"])),
        ("/usr/local/bin/python3.8", str(paths["task38"])),
        ("/opt/new-five-runtime/select_task_python.py", str(selector)),
        ("/workspace", str(workspace)),
    ):
        body = body.replace(original, replacement)
    wrapper = tmp_path / "python-router"
    wrapper.write_text(body)
    wrapper.chmod(0o755)
    # macOS does not ship GNU sha256sum; substitute that external executable
    # with a real byte-for-byte SHA implementation, never a canned digest.
    checksum_bin = tmp_path / "checksum-bin"
    checksum_bin.mkdir()
    checksum = checksum_bin / "sha256sum"
    checksum.write_text("#!/bin/sh\n[ -z \"${RSI_FORBID_ROUTER_HELPERS-}\" ] || exit 98\nexec " + shlex.quote(sys.executable) + " -I -c "
        + shlex.quote("import hashlib,sys; print(hashlib.sha256(sys.stdin.buffer.read()).hexdigest()+'  -')") + "\n")
    checksum.chmod(0o755)

    def run(arguments, *, path=None, forbid_helpers=False, trace=False):
        command = ("/bin/sh", "-x", str(wrapper)) if trace else (str(wrapper),)
        return subprocess.run((*command, *arguments), input=b"PUBLIC-NO-CREDENTIALS\n",
            capture_output=True, timeout=10,
            env={"PATH": path or str(checksum_bin) + os.pathsep + os.defpath,
                 **({"RSI_FORBID_ROUTER_HELPERS": "1"} if forbid_helpers else {}),
                 "RSI_PUBLIC_MARKER": "public-environment-unchanged"})
    return run


def observed(router, arguments):
    completed = router(arguments)
    assert completed.returncode == 0, completed.stderr.decode()
    assert not completed.stderr
    value = json.loads(completed.stdout)
    assert value["argv"] == list(arguments)
    assert value["stdin"] == b"PUBLIC-NO-CREDENTIALS\n".hex()
    assert value["uid"] == os.getuid() and value["gid"] == os.getgid()
    assert value["marker"] == "public-environment-unchanged"
    return value


def test_literal_allowlist_is_exactly_the_five_current_production_constants():
    literals = re.findall(r"(?<![0-9a-z])[0-9a-f]{64}(?![0-9a-z])", WRAPPER.read_text())
    expected = {hashlib.sha256(script.encode()).hexdigest() for script in CONTROLS.values()}
    assert len(literals) == len(expected) == 5
    assert set(literals) == expected
    assert official_oauth._STOP_PROVIDER_PROCESSES_SCRIPT == PROVIDER_PROCESS_CONTROL_SCRIPT


@pytest.mark.parametrize("router", ["pytest38", "science39", "empty"], indirect=True)
def test_exact_production_keepalive_uses_control_python(router):
    assert observed(router, production_keepalive_arguments())["role"] == "control311"


def test_keepalive_executes_without_selector_checksum_or_other_shell_commands(router, tmp_path):
    arguments = production_keepalive_arguments()
    completed = router(arguments, path=str(tmp_path / "no-tools"), forbid_helpers=True, trace=True)
    assert completed.returncode == 0
    value = json.loads(completed.stdout)
    assert value["role"] == "control311" and value["argv"] == list(arguments)
    assert value["stdin"] == b"PUBLIC-NO-CREDENTIALS\n".hex()
    assert value["uid"] == os.getuid() and value["gid"] == os.getgid()
    assert value["marker"] == "public-environment-unchanged"
    commands = [shlex.split(line.removeprefix("+ "))[0]
                for line in completed.stderr.decode().splitlines()]
    assert commands == ["set", "[", "[", "[", "exec"]


@pytest.mark.parametrize("arguments", [
    ("-c", "import time; time.sleep(86400)\n"),
    ("-c", "import time; time.sleep(86400) "),
    ("-c", "import time; time.sleep(86401)"),
    ("-c", "import time; time.sleep(86400)", "extra"),
    ("-I", "-c", "import time; time.sleep(86400)"),
    ("-B", "-c", "import time; time.sleep(86400)"),
])
def test_near_keepalive_invocations_keep_task_python(router, arguments):
    assert observed(router, arguments)["role"] == "task38"


@pytest.mark.parametrize("name", CONTROLS)
def test_production_controls_use_isolated_control_interpreter(router, name):
    arguments = ("-I", "-c", CONTROLS[name], "public argument with spaces")
    assert observed(router, arguments)["role"] == "control311"


@pytest.mark.parametrize("name", CONTROLS)
def test_every_control_with_one_extra_byte_remains_a_task_invocation(router, name):
    assert observed(router, ("-I", "-c", CONTROLS[name] + "\n"))["role"] == "task38"


@pytest.mark.parametrize("arguments", [
    ("-I", "-c", "print('PUBLIC_UNKNOWN_INLINE')"),
    ("-m", "pytest", "-q"),
    ("-I", "-m", "pytest"),
    ("-c", CONTROLS["_PREPARE_STORE_SCRIPT"]),
    ("-B", "-I", "-c", CONTROLS["_PREPARE_STORE_SCRIPT"]),
])
def test_unknown_or_differently_positioned_control_flags_keep_task_python(router, arguments):
    assert observed(router, arguments)["role"] == "task38"


@pytest.mark.parametrize("router,role", [("science39", "task39"), ("empty", "control311")], indirect=["router"])
def test_other_workspace_interpreter_routes_are_unchanged(router, role):
    assert observed(router, ("-m", "pytest", "-q"))["role"] == role
    assert observed(router, ("-I", "-c", "print('PUBLIC_UNKNOWN_INLINE')"))["role"] == role


def test_checksum_tool_failure_is_fatal_without_task_fallback(router, tmp_path):
    command = tmp_path / "sha256sum"
    command.write_text("#!/bin/sh\nexit 73\n")
    command.chmod(0o755)
    completed = router(("-I", "-c", CONTROLS["_PREPARE_STORE_SCRIPT"]),
        path=str(tmp_path) + os.pathsep + os.defpath)
    assert completed.returncode == 73
    assert not completed.stdout


def test_missing_checksum_tool_is_fatal_without_task_fallback(router, tmp_path):
    completed = router(("-I", "-c", CONTROLS["_PREPARE_STORE_SCRIPT"]),
        path=str(tmp_path / "no-tools"))
    assert completed.returncode == 127
    assert not completed.stdout
