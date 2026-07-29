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
    _MAX_ENCODED_OPERATION_BYTES = 64 * 1024
    _MAX_CHUNK_CHARACTERS = 32 * 1024
    _APPLY_SCRIPT = (
        "import json, os\n"
        "from pathlib import Path, PurePosixPath\n"
        "item = json.loads(os.environ['AGENT_MEMORY_LAB_REFERENCE_SOLUTION'])\n"
        "relative = item.get('path') if isinstance(item, dict) else None\n"
        "content = item.get('content') if isinstance(item, dict) else None\n"
        "append = item.get('append') if isinstance(item, dict) else None\n"
        "path = PurePosixPath(relative) if isinstance(relative, str) else None\n"
        "if (path is None or str(path) == '.' or path.is_absolute() or '..' in path.parts "
        "or not isinstance(content, str) or not isinstance(append, bool)):\n"
        "    raise ValueError('invalid reference solution operation')\n"
        "target = Path(path)\n"
        "target.parent.mkdir(parents=True, exist_ok=True)\n"
        "with target.open('a' if append else 'w', encoding='utf-8') as handle:\n"
        "    handle.write(content)\n"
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
    def decode_solution_operation(
        cls, environment: dict[str, str]
    ) -> tuple[PurePosixPath, str, bool]:
        raw = json.loads(environment[cls._ENVIRONMENT_KEY])
        if not isinstance(raw, dict) or set(raw) != {"path", "content", "append"}:
            raise ReferenceSolutionError("invalid reference solution environment")
        relative = raw["path"]
        content = raw["content"]
        append = raw["append"]
        if not isinstance(relative, str) or not isinstance(content, str):
            raise ReferenceSolutionError("invalid reference solution environment")
        path = PurePosixPath(relative)
        if (
            str(path) == "."
            or path.is_absolute()
            or ".." in path.parts
            or not isinstance(append, bool)
        ):
            raise ReferenceSolutionError("invalid reference solution environment")
        return path, content, append

    @classmethod
    def encode_solution_operations(
        cls, solution: tuple[tuple[PurePosixPath, str], ...]
    ) -> tuple[str, ...]:
        operations = []
        for path, content in solution:
            if not content:
                operations.append(cls._encode_operation(path, "", append=False))
                continue
            offset = 0
            append = False
            while offset < len(content):
                remaining = min(cls._MAX_CHUNK_CHARACTERS, len(content) - offset)
                low = 1
                high = remaining
                accepted: str | None = None
                accepted_characters = 0
                while low <= high:
                    size = (low + high) // 2
                    encoded = cls._encode_operation(
                        path, content[offset : offset + size], append=append
                    )
                    if len(encoded.encode("utf-8")) <= cls._MAX_ENCODED_OPERATION_BYTES:
                        accepted = encoded
                        accepted_characters = size
                        low = size + 1
                    else:
                        high = size - 1
                if accepted is None:
                    raise ReferenceSolutionError(
                        f"reference solution path cannot fit transport limit: {path}"
                    )
                operations.append(accepted)
                offset += accepted_characters
                append = True
        return tuple(operations)

    @classmethod
    def _encode_operation(
        cls, path: PurePosixPath, content: str, *, append: bool
    ) -> str:
        return json.dumps(
            {"path": str(path), "content": content, "append": append},
            separators=(",", ":"),
        )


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
        tool_action_count = 0
        if not self._applied:
            applied = True
            for encoded in ReferenceSolutionAgent.encode_solution_operations(self._solution):
                tool_action_count += 1
                process = transport.execute_agent_process(
                    AgentProcessRequest(
                        arguments=("python", "-c", ReferenceSolutionAgent._APPLY_SCRIPT),
                        environment=((ReferenceSolutionAgent._ENVIRONMENT_KEY, encoded),),
                    )
                )
                if process.exit_code != 0:
                    applied = False
                    break
            self._applied = applied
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
            tool_action_count=tool_action_count,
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
