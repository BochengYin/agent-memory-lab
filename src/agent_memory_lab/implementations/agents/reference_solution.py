"""Diagnostic agent that applies a private, known-correct file overlay."""

from __future__ import annotations

import json
from pathlib import Path, PurePosixPath

from agent_memory_lab.interfaces.coding_agent import (
    CodingAgent,
    CodingAgentError,
    CodingTaskSession,
)
from agent_memory_lab.interfaces.transport import AgentProcessTransport
from agent_memory_lab.models.agent import (
    AgentPhaseErrorKind,
    AgentPhaseRequest,
    AgentPhaseResult,
    AgentPhaseTerminationReason,
    AgentProcessRequest,
    CodingTaskSessionSummary,
    FinalizeCodingTaskSessionRequest,
    StartCodingTaskSessionRequest,
)


class ReferenceSolutionError(CodingAgentError):
    pass


class ReferenceSolutionAgent(CodingAgent):
    _ENVIRONMENT_KEY = "AGENT_MEMORY_LAB_REFERENCE_SOLUTION"
    _APPLY_SCRIPT = (
        "import json,os; from pathlib import Path, PurePosixPath; "
        "items=json.loads(os.environ['AGENT_MEMORY_LAB_REFERENCE_SOLUTION']); "
        "[(lambda p,c: (p.parent.mkdir(parents=True,exist_ok=True), "
        "p.write_text(c,encoding='utf-8')))(Path(r),c) for r,c in items "
        "if not PurePosixPath(r).is_absolute() and '..' not in PurePosixPath(r).parts]"
    )

    def __init__(self, reference_solution_root: Path) -> None:
        self.reference_solution_root = reference_solution_root.resolve()

    def start_coding_task_session(
        self, request: StartCodingTaskSessionRequest
    ) -> CodingTaskSession:
        solution = self._load_solution(request.coding_task_id)
        return _ReferenceSolutionSession(request, solution)

    def _load_solution(self, coding_task_id: str) -> tuple[tuple[PurePosixPath, str], ...]:
        task_root = (self.reference_solution_root / coding_task_id).resolve()
        if not task_root.is_relative_to(self.reference_solution_root) or not task_root.is_dir():
            raise ReferenceSolutionError(
                f"missing private reference solution for CodingTask: {coding_task_id}"
            )
        files = []
        for path in sorted(task_root.rglob("*")):
            if path.is_symlink():
                raise ReferenceSolutionError("reference solution cannot contain symlinks")
            if path.is_file():
                files.append(
                    (
                        PurePosixPath(path.relative_to(task_root).as_posix()),
                        path.read_text(encoding="utf-8"),
                    )
                )
        if not files:
            raise ReferenceSolutionError("reference solution must contain at least one file")
        return tuple(files)

    @classmethod
    def decode_solution_environment(
        cls, environment: dict[str, str]
    ) -> tuple[tuple[PurePosixPath, str], ...]:
        raw = json.loads(environment[cls._ENVIRONMENT_KEY])
        decoded = []
        for relative, content in raw:
            path = PurePosixPath(relative)
            if path.is_absolute() or ".." in path.parts or not isinstance(content, str):
                raise ReferenceSolutionError("invalid reference solution environment")
            decoded.append((path, content))
        return tuple(decoded)


class _ReferenceSolutionSession(CodingTaskSession):
    def __init__(
        self,
        request: StartCodingTaskSessionRequest,
        solution: tuple[tuple[PurePosixPath, str], ...],
    ) -> None:
        self._request = request
        self._solution = solution
        self._applied = False
        self._summary: CodingTaskSessionSummary | None = None
        self.finalize_count = 0
        self._agent_session_id = (
            f"reference-solution:{request.benchmark_run_id}:{request.coding_task_id}"
        )

    @property
    def agent_session_id(self) -> str:
        return self._agent_session_id

    def run_agent_phase(
        self, request: AgentPhaseRequest, transport: AgentProcessTransport
    ) -> AgentPhaseResult:
        if self._summary is not None:
            raise ReferenceSolutionError("cannot run an Agent phase after finalization")
        performed_tool_action = False
        if not self._applied:
            encoded = json.dumps(
                [(str(path), content) for path, content in self._solution],
                separators=(",", ":"),
            )
            performed_tool_action = True
            process = transport.execute_agent_process(
                AgentProcessRequest(
                    arguments=("python", "-c", ReferenceSolutionAgent._APPLY_SCRIPT),
                    environment=((ReferenceSolutionAgent._ENVIRONMENT_KEY, encoded),),
                )
            )
            self._applied = process.exit_code == 0
            termination = (
                AgentPhaseTerminationReason.COMPLETED
                if self._applied
                else AgentPhaseTerminationReason.ERROR
            )
        else:
            termination = AgentPhaseTerminationReason.COMPLETED
        return AgentPhaseResult(
            agent_session_id=self.agent_session_id,
            attempt_id=request.attempt_id,
            termination_reason=termination,
            model_turn_count=0,
            tool_action_count=1 if performed_tool_action else 0,
            model_turn_count_observed=True,
            tool_action_count_observed=True,
            error_kind=(
                AgentPhaseErrorKind.TRANSPORT
                if termination is AgentPhaseTerminationReason.ERROR
                else None
            ),
        )

    def finalize(
        self, request: FinalizeCodingTaskSessionRequest, transport: AgentProcessTransport
    ) -> CodingTaskSessionSummary:
        del transport
        if request.coding_task_id != self._request.coding_task_id:
            raise ReferenceSolutionError("finalization CodingTask id does not match session")
        if self._summary is None:
            self.finalize_count += 1
            self._summary = CodingTaskSessionSummary(
                agent_session_id=self.agent_session_id,
                coding_task_id=request.coding_task_id,
                finalized=True,
                model_usage=0,
            )
        return self._summary
