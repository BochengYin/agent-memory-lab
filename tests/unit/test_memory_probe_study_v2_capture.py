"""Source v2 persistence and resume exercise Study's real card dispatch."""
from dataclasses import replace
import json

from agent_memory_lab.experiment_orchestrator.memory_probe_application import ProbeExecution
from agent_memory_lab.experiment_orchestrator import memory_probe_study_run as runner
from agent_memory_lab.experiment_orchestrator.memory_probe_memory_v2 import MEMORY_SCHEMA_V2
from tests.unit.test_memory_probe_memory_v2 import card
from tests.unit.test_memory_probe_study_run import study


def test_v2_source_persists_and_resumes_without_another_execution(study):
    study.capture_format = "transferable-lesson-v2"
    calls = []
    def execute(**kwargs):
        calls.append(kwargs)
        lesson = replace(card(), memory_id=kwargs["run_id"] + "-memory",
                         source_task_id=kwargs["task"].coding_task_id)
        return ProbeExecution("completed", True, True, card=lesson,
                              diagnostics={"cleanup_proven": True})
    study.backend.execute = execute
    row = {"cell_id": "source-v2", "scenario_id": runner.SYNTHETIC_ID,
           "task_id": "numeric-source-v1", "dataset": "development", "family": "numeric",
           "role": "source", "arm": "source", "repetition": 1}
    stage = "stage1-v2-capture"
    directory = study.freeze_stage(stage, [row])
    sealed = json.loads((directory / "plan.json").read_text())
    assert sealed["config"]["capture_format"] == "transferable-lesson-v2"
    result, lesson = study.execute(stage, row, source=True)
    document = json.loads((study.output / result["memory_file"]).read_text())
    assert document["schema"] == document["card"]["schema"] == MEMORY_SCHEMA_V2
    assert document["content_sha256"] == lesson.content_sha256
    assert study.source_bank("development")[(runner.SYNTHETIC_ID, "numeric-source-v1")] == lesson
    resumed, same_lesson = study.execute(stage, row, source=True)
    assert resumed is result and same_lesson == lesson and len(calls) == 1


def test_default_study_stage_keeps_legacy_config_without_new_capture_field(study):
    row = {"cell_id": "legacy", "scenario_id": runner.SYNTHETIC_ID,
           "task_id": "numeric-source-v1", "dataset": "development", "family": "numeric",
           "role": "source", "arm": "source", "repetition": 1}
    directory = study.freeze_stage("stage1-legacy-capture", [row])
    assert "capture_format" not in json.loads((directory / "plan.json").read_text())["config"]
