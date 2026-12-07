import hashlib
import json
import subprocess
import sys
from pathlib import PurePosixPath
from types import SimpleNamespace

import pytest

from agent_memory_lab.experiment_orchestrator import pandas_goal_resources as resources
from agent_memory_lab.models.agent import AgentProcessRequest


def evidence(**changes):
    return {"schema_version": resources.RESOURCE_SCHEMA,
            "pids_current": 54, "pids_max": 128, "pids_events_max": 0,
            "memory_current": 300 * 1024**2, "memory_max": 512 * 1024**2,
            "memory_events_max": 0, "memory_events_oom": 0, "memory_events_oom_kill": 0,
            "process_count": 4, "thread_count": 54, "zombie_count": 0,
            "process_inventory_complete": True, **changes}


def test_policy_preserves_request_and_only_adds_numerical_thread_defaults():
    request = AgentProcessRequest(("codex", "exec", "--json", "prompt"),
                                  PurePosixPath("candidate"), (("SAFE_EXISTING", "value"),))
    changed = resources.apply_goal_resource_policy(request)
    assert changed.arguments is request.arguments
    assert changed.working_directory is request.working_directory
    assert changed.environment == (*request.environment, *resources.THREAD_ENVIRONMENT)
    assert request.environment == (("SAFE_EXISTING", "value"),)
    assert resources.apply_goal_resource_policy(changed) == changed


@pytest.mark.parametrize("environment", [(("OPENBLAS_NUM_THREADS", "16"),),
    (("OMP_NUM_THREADS", "1"), ("OMP_NUM_THREADS", "1")),
    (("MKL_NUM_THREADS", "0"),), (("NUMEXPR_NUM_THREADS", "2"),)])
def test_conflicting_or_duplicate_settings_are_rejected(environment):
    with pytest.raises(ValueError):
        resources.apply_goal_resource_policy(AgentProcessRequest(("codex",), environment=environment))


def test_policy_manifest_binds_exact_thread_settings_and_observer():
    manifest = resources.resource_policy_manifest()
    hashed = manifest.pop("content_sha256")
    assert hashed == hashlib.sha256(json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    assert manifest["environment"] == dict(resources.THREAD_ENVIRONMENT)
    assert manifest["container_limits_changed"] is False
    assert manifest["agent_container_init_required"] is False
    assert manifest["agent_pid1_reaper_required"] is True
    assert resources.goal_pid1_command()[:2] == ("python", "-c")
    assert manifest["agent_pid1_command_sha256"] == hashlib.sha256(json.dumps(resources.goal_pid1_command(), separators=(",", ":")).encode()).hexdigest()
    assert manifest["policy_id"].endswith("reaper-v2")
    assert manifest["probe_program_sha256"] == hashlib.sha256(resources.resource_probe_program().encode()).hexdigest()


def test_numeric_probe_program_reports_fixture_cgroup_and_process_aggregates(tmp_path):
    group = tmp_path / "cgroup"
    group.mkdir()
    for name, text in {"pids.current": "124", "pids.max": "128", "pids.events": "max 14\n",
                       "memory.current": "352321536", "memory.max": "536870912",
                       "memory.events": "low 0\nhigh 0\nmax 0\noom 0\noom_kill 0\n"}.items():
        (group / name).write_text(text)
    proc = tmp_path / "proc"
    proc.mkdir()
    for index, count in enumerate((1, 7, 29, 17), 1):
        root = proc / str(index)
        root.mkdir()
        (root / "status").write_text(f"Name:\tSECRET_PROCESS_NAME\nState:\tS (sleeping)\nThreads:\t{count}\n")
    program = resources.resource_probe_program().replace("Path('/sys/fs/cgroup')", f"Path({str(group)!r})").replace("Path('/proc')", f"Path({str(proc)!r})")
    result = subprocess.run([sys.executable, "-c", program], capture_output=True, text=True, timeout=5, check=True)
    observed = resources.validate_resource_evidence(result.stdout)
    assert observed["pids_current"] == 124 and observed["pids_events_max"] == 14
    assert observed["process_count"] == 4 and observed["thread_count"] == 54
    assert observed["zombie_count"] == 0
    assert "SECRET_PROCESS_NAME" not in result.stdout
    assert "State" not in result.stdout
    assert "status" not in result.stdout


def test_missing_cgroup_or_process_reading_is_null_not_zero(tmp_path):
    program = resources.resource_probe_program().replace("Path('/sys/fs/cgroup')", f"Path({str(tmp_path / 'absent-cgroup')!r})").replace("Path('/proc')", f"Path({str(tmp_path / 'absent-proc')!r})")
    result = subprocess.run([sys.executable, "-c", program], capture_output=True, text=True, timeout=5, check=True)
    observed = resources.validate_resource_evidence(result.stdout)
    assert observed["pids_events_max"] is None
    assert observed["zombie_count"] is None
    assert observed["process_inventory_complete"] is False


@pytest.mark.parametrize("changes", [
    {"prompt": "PRIVATE"}, {"pids_current": True}, {"pids_events_max": -1},
    {"memory_max": float("inf")}, {"process_inventory_complete": "yes"},
    {"process_count": None}, {"zombie_count": 9}, {"thread_count": 3},
    {"process_inventory_complete": False},
])
def test_evidence_rejects_untrusted_payloads_and_inconsistent_numeric_values(changes):
    with pytest.raises(ValueError):
        resources.validate_resource_evidence(json.dumps(evidence(**changes)))


def test_evidence_rejects_duplicate_fields_and_oversized_payload():
    raw = json.dumps(evidence())
    with pytest.raises(ValueError):
        resources.validate_resource_evidence(raw[:-1] + ', "pids_current": 54}')
    with pytest.raises(ValueError):
        resources.validate_resource_evidence(" " * 4097)


def position(runner):
    return SimpleNamespace(_task_environment=SimpleNamespace(
        _agent_container_id="owned-agent", _production_run_id="own-run",
        _gateway_runtime=SimpleNamespace(_command_runner=runner)))


def test_observer_checks_exact_run_ownership_before_numeric_only_probe():
    calls = []
    def runner(argv, timeout):
        calls.append((argv, timeout))
        return SimpleNamespace(returncode=0, stdout=("true\nown-run\nagent\n"
            if argv[1] == "inspect" else json.dumps(evidence())))
    result = resources.observe_goal_resources(position(runner))
    assert result["status"] == "observed"
    assert result["sampling_includes_observer_process"] is True
    assert result["sampling_is_atomic"] is False
    assert len(calls) == 2 and all(timeout == 5 for _, timeout in calls)
    assert calls[1][0][:-1] == ("docker", "exec", "--user", "10001:10001", "owned-agent", "python", "-c")
    assert calls[1][0][-1] == resources.resource_probe_program()


@pytest.mark.parametrize("owner", ["true\nother-run\nagent\n", "true\nown-run\ngateway\n", "false\nown-run\nagent\n"])
def test_observer_never_executes_probe_in_unowned_container(owner):
    calls = []
    def runner(argv, timeout):
        calls.append(argv)
        return SimpleNamespace(returncode=0, stdout=owner)
    assert resources.observe_goal_resources(position(runner)) == {"status": "unknown", "reason": "agent_owner_unproven"}
    assert len(calls) == 1


def test_probe_failure_retains_no_stderr_or_exception_text():
    def runner(argv, timeout):
        if argv[1] == "inspect":
            return SimpleNamespace(returncode=0, stdout="true\nown-run\nagent\n")
        return SimpleNamespace(returncode=1, stdout="SECRET", stderr="SECRET")
    assert resources.observe_goal_resources(position(runner)) == {"status": "unknown", "reason": "resource_probe_unavailable"}
    def broken_runner(argv, timeout):
        raise RuntimeError("SECRET_EXCEPTION")
    assert resources.observe_goal_resources(position(broken_runner)) == {"status": "unknown", "reason": "resource_evidence_invalid"}


def test_incident_distinguishes_pid_denials_from_oom_or_zombie_claims():
    before = {"status": "observed", **evidence()}
    after = {"status": "observed", **evidence(pids_current=124, pids_events_max=14)}
    result = resources.resource_incident_evidence(before, after)
    assert result["pids_limit_incident"] is True
    assert result["oom_incident"] is False
    assert result["counter_deltas"]["pids_events_max"] == 14
    assert "zombie" not in json.dumps(result)
    assert resources.resource_incident_evidence(after, before)["status"] == "unknown"
    assert resources.resource_incident_evidence(before, {"status": "unknown"})["status"] == "unknown"


def test_high_current_pid_count_without_counter_increase_does_not_claim_denial():
    before = {"status": "observed", **evidence()}
    after = {"status": "observed", **evidence(pids_current=128)}
    assert resources.resource_incident_evidence(before, after)["pids_limit_incident"] is False


def test_controller_incident_api_is_empty_for_clean_and_reasons_for_incidents():
    before = {"status": "observed", **evidence()}
    assert resources.resource_incident(before, before) == ()
    after = {"status": "observed", **evidence(pids_events_max=1)}
    assert resources.resource_incident(before, after) == ("pids_limit_reached",)
    oom = {"status": "observed", **evidence(memory_events_oom_kill=1)}
    assert resources.resource_incident(before, oom) == ("oom_observed",)
    assert resources.resource_incident(before, {"status": "unknown"}) == ("resource_evidence_unproven",)


def test_resource_profile_is_explicit_hash_bound_and_preserves_goal_budget(tmp_path):
    from tests.unit.test_pandas_goal_gateway import _profile
    from agent_memory_lab.experiment_orchestrator.pandas_goal_gateway import pandas_goal_runtime_profile
    original = _profile(tmp_path)
    goal = pandas_goal_runtime_profile(original, max_model_requests=74, max_model_wall_seconds=3004)
    revised = resources.resource_runtime_profile(goal)
    assert resources.has_goal_resource_policy(revised) is True
    assert resources.has_goal_resource_policy(goal) is False
    assert resources.has_goal_resource_policy(original) is False
    assert revised.profile_content_sha256 != goal.profile_content_sha256
    assert revised.profile_content_sha256 == revised.expected_content_sha256()
    assert revised.model_runtime == goal.model_runtime
    assert revised.attempt_gateway_policy == goal.attempt_gateway_policy
    assert revised.sidecar_program.server_source.startswith(goal.sidecar_program.server_source)
    assert 'createPandasGoalBudget(74, 3004000,' in revised.sidecar_program.server_source
    assert resources.resource_policy_manifest()["content_sha256"] in revised.sidecar_program.server_source
    with pytest.raises(ValueError, match="already present"):
        resources.resource_runtime_profile(revised)
    with pytest.raises(ValueError, match="Pandas goal profile"):
        resources.resource_runtime_profile(original)


def test_only_opted_in_initial_agent_container_gets_reaper(tmp_path):
    from tests.unit.test_pandas_goal_gateway import _profile
    from agent_memory_lab.experiment_orchestrator.pandas_goal_gateway import pandas_goal_runtime_profile
    from agent_memory_lab.implementations.execution.production_docker import _ProductionGatewayCodingTaskEnvironment
    environment = object.__new__(_ProductionGatewayCodingTaskEnvironment)
    goal = pandas_goal_runtime_profile(_profile(tmp_path))
    environment._gateway_profile = goal
    original = ("python", "-c", "import time; time.sleep(86400)")
    assert environment._container_keepalive_arguments(initial_environment=True) == original
    environment._gateway_profile = resources.resource_runtime_profile(goal)
    assert environment._container_keepalive_arguments(initial_environment=True) == resources.goal_pid1_command()
    assert environment._container_keepalive_arguments(initial_environment=False) == original
