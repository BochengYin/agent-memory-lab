import hashlib
import json
from types import SimpleNamespace

import pytest

from tools.rsi_memory_study import five_repo_preflight as preflight


def test_overlay_uses_exact_local_source_tag_and_cleans_both_tags_on_build_failure(tmp_path, monkeypatch):
    from tools.rsi_memory_study import codex_multirepo_images as images
    root = tmp_path.resolve()
    monkeypatch.setattr(preflight, "ROOT", root)
    parent = "sha256:" + "a" * 64
    spec = SimpleNamespace(repo_id="matplotlib", image_content_id=parent)
    monkeypatch.setattr(images, "overlay_build_plan", lambda *args, **kwargs: {
        "context_files": {"Dockerfile": "ARG CODEX_CLIENT_IMAGE\nFROM ${CODEX_CLIENT_IMAGE}\n"},
        "source_client_image_content_id": images.SOURCE_IMAGE_ID,
        "source_client_image_build_arg": "CODEX_CLIENT_IMAGE"})
    monkeypatch.setattr(preflight, "inspect_image", lambda identity: {"Id": identity})
    tags, tagged, removed, builds = {}, [], [], []
    def docker(*arguments):
        if arguments[0] == "tag":
            tags[arguments[2]] = arguments[1]
            tagged.append((arguments[2], arguments[1]))
            return ""
        if arguments[:3] == ("image", "inspect", "--format"):
            return tags[arguments[-1]]
        if arguments[:2] == ("image", "rm"):
            removed.append((arguments[2], tags.pop(arguments[2])))
            return ""
        raise AssertionError("unexpected Docker operation")
    def build(arguments, **kwargs):
        builds.append(arguments)
        raise RuntimeError("controlled public build failure")
    monkeypatch.setattr(preflight, "docker", docker)
    monkeypatch.setattr(preflight, "command", build)
    with pytest.raises(RuntimeError, match="controlled public build failure"):
        preflight.build_codex_overlay(spec, root / "artifacts/rsi-memory-v1/overlay")
    assert len(tagged) == len(removed) == 2 and tags == {}
    assert set(tagged) == set(removed)
    by_image = {identity: alias for alias, identity in tagged}
    assert by_image[parent] != by_image[images.SOURCE_IMAGE_ID]
    assert "SOLVER_PARENT_IMAGE=" + by_image[parent] in builds[0]
    assert "CODEX_CLIENT_IMAGE=" + by_image[images.SOURCE_IMAGE_ID] in builds[0]
    assert "--network=none" in builds[0] and "--pull=false" in builds[0]


def test_new_output_rejects_lexical_parent_escape_before_mkdir(tmp_path, monkeypatch):
    root = tmp_path.resolve()
    monkeypatch.setattr(preflight, "ROOT", root)
    with pytest.raises(ValueError, match="fresh owned artifact"):
        preflight._new_output(root / "artifacts/rsi-memory-v1/../../escaped")
    assert not (root / "escaped").exists()


def test_reused_natural_execution_replays_pins_observer_and_actual_sealed_streams(tmp_path, monkeypatch):
    root = tmp_path.resolve()
    monkeypatch.setattr(preflight, "ROOT", root)
    folder = root / "artifacts/rsi-memory-v1/canonical"
    folder.mkdir(parents=True)
    pin = lambda p: {"path": p.relative_to(root).as_posix(), "sha256": hashlib.sha256(p.read_bytes()).hexdigest()}
    source = folder / "instrumenter-source.py"
    source.write_text("# actual synthetic observer archive\n")
    invocations, actual = [], []
    for ordinal, partition, status in ((1, "target", 1), (2, "regression", 0)):
        invocations.append({"ordinal": ordinal, "task_id": "task", "kind": "baseline", "partition": partition,
                            "process_exit_code": status})
        row = {"ordinal": ordinal, "invocation_ordinal": ordinal, "process_exit_code": status, "docker_logs_exit_code": 0}
        for key in ("stdout", "stderr"):
            path = folder / (f"invocation-{ordinal:04d}-" + key + ".raw")
            path.write_bytes(b"opaque synthetic stream")
            row[key] = {"sha256": pin(path)["sha256"], "bytes": len(path.read_bytes())}
        actual.append(row)
    streams = folder / "streams.json"
    streams.write_text(json.dumps({"instrument_junit": False, "inherited_junit_environment": False,
        "instrumentation_scope": "none", "junit_counts": [], "instrumenter_source": pin(source),
        "instrumenter_source_sha256": pin(source)["sha256"], "streams": actual}))
    execution = folder / "execution.json"
    execution.write_text(json.dumps({"schema": "rsi-memory-v1.new-five-natural-baseline-execution/v1",
        "instrument_junit": False, "actual_invocations": invocations, "streams": pin(streams)}))
    rows = [{"task_id": "task", "initial_target": "fail", "initial_regression": "pass"}]
    evidence = pin(execution)
    assert preflight._replay_natural_execution(evidence, rows)["actual_invocations"] == invocations
    (folder / "invocation-0002-stdout.raw").write_bytes(b"tampered after READY")
    with pytest.raises(ValueError, match="content changed"):
        preflight._replay_natural_execution(evidence, rows)
    execution.unlink()
    with pytest.raises(ValueError, match="missing or symlinked"):
        preflight._replay_natural_execution(evidence, rows)


def test_natural_baseline_certificate_copy_preserves_bytes_and_checks_loaded_qualifier(tmp_path, monkeypatch):
    source = tmp_path / "origin"
    source.mkdir()
    code = b"# synthetic trusted qualifier\n"
    digest = hashlib.sha256(code).hexdigest()
    request = json.dumps({"evaluation_timeout_seconds": 180, "qualifier_sha256": digest}).encode()
    result = json.dumps({"request_sha256": hashlib.sha256(request).hexdigest()}).encode()
    for name, raw in (("request.json", request), ("result.json", result), ("qualify.py", code)):
        (source / name).write_bytes(raw)
    monkeypatch.setattr(preflight, "file_pin", lambda p: {"path": str(p), "sha256": hashlib.sha256(p.read_bytes()).hexdigest()})
    destination = tmp_path / "provider-copy"
    actual, origins = preflight._copy_baseline_certificate(source, destination, expected_qualifier_sha256=digest)
    assert actual["request_sha256"] == hashlib.sha256(request).hexdigest()
    assert set(origins) == {"request.json", "result.json", "qualify.py"}
    assert all((destination / name).read_bytes() == (source / name).read_bytes() for name in origins)
    with pytest.raises(ValueError, match="qualifier/request identity"):
        preflight._copy_baseline_certificate(source, tmp_path / "wrong-qualifier", expected_qualifier_sha256="0" * 64)


@pytest.mark.parametrize("regression", ["pass", "fail"])
def test_natural_baseline_requires_actual_quality_exit_not_cli_error(regression):
    rows = [{"task_id": "public-task", "initial_target": "fail", "initial_regression": regression}]
    invocations = [{"task_id": "public-task", "kind": "baseline", "partition": "target", "process_exit_code": 1},
                   {"task_id": "public-task", "kind": "baseline", "partition": "regression",
                    "process_exit_code": 1 if regression == "fail" else 0}]
    assert preflight._natural_invocations_valid(invocations, rows)
    invocations[0]["process_exit_code"] = 4
    assert not preflight._natural_invocations_valid(invocations, rows)
    assert not preflight._natural_invocations_valid(invocations[1:], rows)


def test_reused_baseline_must_match_current_canonical_task_policy_and_scope():
    core = {"scenario_id": "public-scenario", "tasks": {"task": {"repository_revision": "revision", "projection_sha256": "projection"}},
            "task_interpreters": {"task": {"executable": "/usr/local/bin/python3.8", "python_version": "3.8.20"}}}
    scopes = {"new_five_native_build_scope": SimpleNamespace(metadata=lambda: {"native": "bound"}),
              "public_repository_link_scope": None, "pytest_cache_execution_scope": None}
    request = {"qualification_kind": "baseline", "provider_called": False, "reference_content_exported": False,
        "image_content_id": "canonical-image", "scenario_id": "public-scenario", "task_id": "task", "revision": "revision",
        "projection_sha256": "projection", "qualifier_sha256": "loaded-source", "evaluation_timeout_seconds": 180,
        "task_interpreter_policy": core["task_interpreters"]["task"], "new_five_native_build_scope": {"native": "bound"}}
    validate = lambda: preflight._baseline_request_valid(request, core=core, task_id="task", image_id="canonical-image",
        qualifier_sha256="loaded-source", scopes=scopes)
    assert validate()
    request["image_content_id"] = "codex-agent-overlay"
    assert not validate()
    request["image_content_id"] = "canonical-image"
    request["task_interpreter_policy"] = {"executable": "/usr/local/bin/python3.9", "python_version": "3.9.23"}
    assert not validate()


def test_overlay_smoke_cannot_silently_use_wrong_historical_interpreter():
    policy = {"executable": "/usr/local/bin/python3.8", "python_version": "3.8.20"}
    smoke = {"image": "image", "network": "none", "candidate_mounted": True, "read_only": True,
        "cleanup_proven": True, "exit_code": 0, "result": {"ok": True, "actual_python_version": "3.9.23",
            "actual_executable": "/usr/local/bin/python3.9"}}
    assert not preflight._smoke_valid(smoke, "image", policy)
    smoke["result"].update(actual_python_version="3.8.20", actual_executable="/usr/local/bin/python3.8")
    assert preflight._smoke_valid(smoke, "image", policy)
