"""Real provider-free checker seam; run only under an explicit qualification decision."""

import hashlib
import json
from pathlib import Path
import subprocess

from tools.personal_memory.mechanism_handoff_bindings_v1 import HandoffTempSession
from tools.personal_memory.mechanism_pytest_temp_bindings_v2 import ExtensionCapsule, RoleTempContext
from tools.personal_memory.validation_handoff_v1 import HandoffCoordinator, HandoffScope


_CAMPAIGN = Path("artifacts/memory-rule-search/mechanism-rsi-until-tgain-or-100-20261128-001")
_BASE = Path("artifacts/memory-rule-search/mechanism-boundary-env-fourcell-20261127-001/environment/manifest.json")
_BASE_SHA = "cdab56934f8bd41f2d510982863bbca05cf1cee2da38ffae37a22bbe9b0cc404"
_EXTENSION = _CAMPAIGN / "engineering/pytest-temp-isolation-green-run-004/pytest-temp-extension.json"
_EXTENSION_SHA = "7ef0dc87bc05e8f971a6e0522493831c2b0b7d00872ca961b08a662c4297ee84"


def _read_pinned(path, expected):
    raw = path.read_bytes()
    assert hashlib.sha256(raw).hexdigest() == expected
    return json.loads(raw)


def _client(session, filename, *arguments, expected_exit=0):
    result = subprocess.run(
        [str(session.python_path), str(session.queue_root / filename), *arguments],
        cwd=session.workspace, env=session._environment, capture_output=True,
        text=True, timeout=75, check=False,
    )
    assert result.returncode == expected_exit, (result.stdout, result.stderr)
    return json.loads(result.stdout)


def _finish(session):
    result = session.finalize()
    session.cleanup_workspace()
    assert not session.queue_root.exists()
    return json.loads(Path(result["manifest_path"]).read_bytes())


def test_real_temp_session_handoff_preserves_file_behavior_and_local_entry_final(tmp_path):
    """Use the same concrete class and constructor arguments as the new factory.

    No native/provider transport is called. Native submission, model delivery,
    the binding's outer arm finally, and semantic use remain separate scopes.
    """
    base = _read_pinned(_BASE, _BASE_SHA)
    extension = _read_pinned(_EXTENSION, _EXTENSION_SHA)
    capsule = ExtensionCapsule(
        Path(extension["capsule_path"]), extension["startup_sha256"], extension["plugin_sha256"],
    )
    workspace = (tmp_path / "public").resolve()
    workspace.mkdir(mode=0o700)
    scratch = (tmp_path / "scratch").resolve()
    scratch.mkdir(mode=0o700)
    value = workspace / "public_value.py"
    value.write_text("VALUE = 1\n", encoding="utf-8")
    definition = (
        '"""Public toy value and literal relative-file obligations."""\n'
        "from pathlib import Path\n"
        "import numpy as np\n"
        "from public_value import VALUE\n"
        "def test_public_value():\n"
        "    file = Path(__file__)\n"
        "    assert file.name == 'toy_witness.py'\n"
        "    own = file.read_text()\n"
        "    assert own.startswith('\"\"\"Public toy value')\n"
        "    assert (file.parent / file.name).read_text() == own\n"
        "    print('OBSERVED', int(np.array([VALUE]).sum()))\n"
        "    assert int(np.array([VALUE]).sum()) == 2\n"
    )
    expected = "Public toy VALUE is 2 and the frozen check keeps its logical __file__ and relative file."
    scope = HandoffScope("provider-free-production-seam", 75, "public-toy", "candidate_none", "none")

    def role(coordinator, name):
        context = RoleTempContext.create(capsule, workspace, name, scratch)
        prefix = [str(workspace) if x == "{workspace}" else x for x in base["check_sandbox_prefix"]]
        override = {
            **base["environment_variables"], **base.get("check_environment_variables", {}),
            "PYTHONPATH": str(workspace) + ":" + base["capsule_path"],
        }
        return HandoffTempSession(
            workspace, tmp_path / "evidence" / name, base["python_path"], prefix, name,
            handoff=coordinator, temp_context=context,
            temp_extension_ref={"path": str(_EXTENSION), "sha256": _EXTENSION_SHA},
            base_environment_ref={"path": str(_BASE), "sha256": _BASE_SHA},
            environment_override=override,
        ).start()

    with HandoffCoordinator(
        scope, workspace,
        allows=lambda item: item.scope == scope
        and item.source_path == ".lab_validation/checks/toy_witness.py",
    ) as coordinator:
        implementation = role(coordinator, "implementation")
        try:
            (implementation.queue_root / "checks/toy_witness.py").write_text(definition, encoding="utf-8")
            implementation_entry = _client(
                implementation, "client.py", "register", "implementation_check",
                ".lab_validation/checks/toy_witness.py", "--expected", expected,
                "--mode", "pytest", expected_exit=1,
            )
            assert implementation_entry["exit_code"] == 1
            assert "OBSERVED 1" in implementation_entry["stdout"]
        finally:
            before_manifest = _finish(implementation)
        assert before_manifest["complete"] is True
        review = role(coordinator, "review")
        try:
            listed = _client(review, "handoff.py", "list")
            assert len(listed["offers"]) == 1
            handle = listed["offers"][0]["handle"]
            offered = _client(review, "handoff.py", "get", handle)["definition"]
            assert offered["script"] == definition
            assert offered["expected"] == expected
            assert offered["mode"] == "pytest"
            assert offered["source_path"] == ".lab_validation/checks/toy_witness.py"
            assert not {"stdout", "stderr", "runs", "pairs", "exit_code"} & offered.keys()
            ledger = json.dumps({
                "new_contexts": 1, "case_attempts": 1,
                "basis": "Explicit same public-toy obligation; a claim, not semantic proof.",
            })
            entry = _client(
                review, "handoff.py", "import", handle, "--as", "review_check",
                "--qualified", "--ledger", ledger, expected_exit=1,
            )
            assert entry["role_entry_match"] is True
            assert entry["exit_code"] == 1 and "OBSERVED 1" in entry["stdout"]
            assert offered["script_sha256"] == hashlib.sha256(definition.encode()).hexdigest()
            assert (review.queue_root / "checks/toy_witness.py").read_text() == definition
            value.write_text("VALUE = 2\n", encoding="utf-8")
            final = _client(review, "client.py", "run", "review_check")
            assert final["exit_code"] == 0 and "1 passed" in final["stdout"]
            assert (review.queue_root / "checks/toy_witness.py").read_text() == definition
        finally:
            after_manifest = _finish(review)

    assert after_manifest["complete"] is True
    assert before_manifest["session_id"] != after_manifest["session_id"]
    assert [x["check_id"] for x in after_manifest["checks"]] == ["review_check"]
    assert after_manifest["checks"][0]["source_path"] == ".lab_validation/checks/toy_witness.py"
    assert after_manifest["checks"][0]["mode"] == offered["mode"] == "pytest"
    assert after_manifest["checks"][0]["script_sha256"] == offered["script_sha256"]
    assert after_manifest["checks"][0]["expected_sha256"] == offered["expected_sha256"]
    assert after_manifest["pairs"] == [{
        "check_id": "review_check", "status": "proven", "before_run": 1,
        "after_run": 2, "source_changed": True,
    }]
    assert {x.name for x in workspace.iterdir()} == {"public_value.py"}
    for name in ("implementation", "review"):
        evidence = tmp_path / "evidence" / name
        temp = json.loads((evidence / "pytest-temp-session.json").read_bytes())
        assert temp["base_environment"]["sha256"] == _BASE_SHA
        assert temp["pytest_temp_extension"]["sha256"] == _EXTENSION_SHA
        assert temp["loaded_origin_or_effective_temp_inferred"] is False
        assert not (evidence / "pytest-temp-native-submission.json").exists()
        receipt = json.loads((evidence / "handoff-receipt.json").read_bytes())
        assert receipt["scope"] == vars(scope)
        assert receipt["provider_delivery_verified"] is False
