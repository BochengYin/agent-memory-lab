"""Host-side registry and injected execution adapter for external history experiments.

There is no CLI entry point or default model or Docker backend. A planner
manifest is not a dispatch authorization. The host must supply a separate
pinned authorization and validate its per-task environment evidence.
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import asdict, dataclass
import fcntl
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from typing import Callable, Protocol
import hashlib
import json
import os
import re
import time

from agent_memory_lab.experiment_orchestrator.memory_probe_memory_v2 import (
    TransferableLessonMemory, read_transferable_memory_card, render_lessons_prompt,
    write_transferable_memory_card,
)
from tools.memory_rule_search.capture_admission import SourceCaptureEvidence, admit_capture
from tools.memory_rule_search.loop import canonical, digest, parse_json
from tools.memory_rule_search.native_eval import _role_prompt

from .external_history_plan import SCHEMA as PLAN_SCHEMA, SHA256, build
from . import (
    evo_source_21_unknown, vibe_source_78_unknown, vibe_source_80_unknown, vibe_source_81_deadline,
    vibe_source_95_evaluator_timeout, vibe_source_96_partial_score, vibe_source_97_partial_score,
    vibe_source_100_review_unknown,
    vibe_source_26_hold, vibe_source_30_hold, vibe_source_38_hold,
    vibe_source_44_hold, vibe_source_51_hold, vibe_source_62_hold, vibe_source_99_hold,
)


RUN_SCHEMA = "personal-memory/external-history-execution/v1"
AUTH_SCHEMA = "personal-memory/external-history-dispatch-authorization/v1"
ROLES = ("implementation", "review")
IMAGE_ID = re.compile(r"sha256:[0-9a-f]{64}\Z")
CREDIT_STOPS = {"provider_credit_exhausted", "provider_quota_or_spend_limit"}
# The exact SymPy-13798 controls independently reproduce a public production defect.
SYMPY_13798_BASELINE_DEFECT_ENVIRONMENT = "296eb3a63b60e5763368884dfe9e2efdd85feab07f0f0a680498ffb2de41f096"
# The Marathon Consul-145 baseline records one exact target failure before a panic.
MARATHON_CONSUL_145_BASELINE_FAILURE_ENVIRONMENT = "932ca6ec8604703bd5a78ccc8ac06130620cba2d81360deec35064a0af30d471"
# The Marathon Consul-150 target package cannot compile against the missing public cache field.
MARATHON_CONSUL_150_BASELINE_DEFECT_ENVIRONMENT = "a1e9dd31eb55184bcd565b92c4a5bf4b36dea9ce5e8cdc7d029c49a2b5d1c568"
# The Django-10999 stock runner counted five assertion failures for one exact target's subtests.
DJANGO_10999_BASELINE_FAILURE_ENVIRONMENT = "b21904acbcf09767faca5892ca0de3660550b1bc23908e17eef3c683df9726f0"
# The Prettier-230 reporter showed two exact failed targets before strict completion rejection.
PRETTIER_230_BASELINE_FAILURE_ENVIRONMENT = "e1ea8bc6ee117711f4870aad051db21ef7bdb99ba63648c6dacf9f796052b006"
# Prettier-229 has four exact baseline failures and two unbound targets in closed q024 controls.
PRETTIER_229_BASELINE_FAILURE_ENVIRONMENT = "8687577c62b25cfb1a75eb98ae65265762cdfb12f1a757a2c9556fc92a5d7013"
# Prettier-389 has one exact baseline failure and two unbound targets in closed q027 controls.
PRETTIER_389_BASELINE_FAILURE_ENVIRONMENT = "1cb8a29a823cdbdbf9d6604a8da5f222a2e367e84aeee135f363cae4b676c119"
# Prettier-388 has two exact baseline failures and two unbound targets in closed q029 controls.
PRETTIER_388_BASELINE_FAILURE_ENVIRONMENT = "fff987168aacddc9d72d8b28b89904fd1bc355b34bbfc6c7f2989e31d3b5cb8c"
# Prettier-383 has three exact baseline failures and two unbound targets in closed q031 controls.
PRETTIER_383_BASELINE_FAILURE_ENVIRONMENT = "76fedeb9ae262af3e343e49ab7dbccec166076143cb784ae17b0d4c44f22fe84"
# Prettier-382 has four exact baseline failures and two unbound targets in closed q032 controls.
PRETTIER_382_BASELINE_FAILURE_ENVIRONMENT = "4cd8589892a814a5c428a68cb075237cdfb316762483430af37e2f89e69f6185"
VIBE_SOURCE_HOLDS = {
    vibe_source_26_hold.SLOT_INDEX: (vibe_source_26_hold, ()),
    vibe_source_30_hold.SLOT_INDEX: (vibe_source_30_hold, (vibe_source_26_hold.SLOT_INDEX,)),
    vibe_source_38_hold.SLOT_INDEX: (vibe_source_38_hold, (vibe_source_26_hold.SLOT_INDEX, vibe_source_30_hold.SLOT_INDEX)),
    vibe_source_44_hold.SLOT_INDEX: (vibe_source_44_hold, (vibe_source_26_hold.SLOT_INDEX, vibe_source_30_hold.SLOT_INDEX,
                                                       vibe_source_38_hold.SLOT_INDEX)),
    vibe_source_51_hold.SLOT_INDEX: (vibe_source_51_hold, (vibe_source_26_hold.SLOT_INDEX, vibe_source_30_hold.SLOT_INDEX,
                                                       vibe_source_38_hold.SLOT_INDEX, vibe_source_44_hold.SLOT_INDEX)),
    vibe_source_62_hold.SLOT_INDEX: (vibe_source_62_hold, (vibe_source_26_hold.SLOT_INDEX, vibe_source_30_hold.SLOT_INDEX,
                                                       vibe_source_38_hold.SLOT_INDEX, vibe_source_44_hold.SLOT_INDEX,
                                                       vibe_source_51_hold.SLOT_INDEX)),
    vibe_source_99_hold.SLOT_INDEX: (vibe_source_99_hold, vibe_source_99_hold.PRIOR_HOLD_INDICES),
}

# Each named administrative disposition has its own raw-pinned proof.
PROTECTED_UNKNOWN_SOURCES = {
    "evoagentbench": ((evo_source_21_unknown, ()),),
    "vibemembench": (
        (vibe_source_78_unknown, vibe_source_78_unknown.PRIOR_HOLD_INDICES),
        (vibe_source_80_unknown, vibe_source_80_unknown.PRIOR_HOLD_INDICES),
        (vibe_source_81_deadline, vibe_source_81_deadline.PRIOR_HOLD_INDICES),
        (vibe_source_95_evaluator_timeout, vibe_source_95_evaluator_timeout.PRIOR_HOLD_INDICES),
        (vibe_source_96_partial_score, vibe_source_96_partial_score.PRIOR_HOLD_INDICES),
        (vibe_source_97_partial_score, vibe_source_97_partial_score.PRIOR_HOLD_INDICES),
        (vibe_source_100_review_unknown, vibe_source_100_review_unknown.PRIOR_HOLD_INDICES),
    ),
}


def _require(condition, reason):
    if not condition:
        raise ValueError(reason)


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _text_hash(text):
    return _sha(text.encode("utf-8"))


def _read(path, sha=None):
    _require(path.is_file() and not path.is_symlink(), "ordinary metadata file required")
    raw = path.read_bytes()
    _require(sha is None or SHA256.fullmatch(sha) and _sha(raw) == sha, "metadata commitment differs")
    result = parse_json(raw)
    _require(type(result) is dict, "metadata object required")
    return result


def _write(path, document):
    with path.open("x", encoding="utf-8") as handle:
        handle.write(canonical(document) + "\n")
        handle.flush()
        os.fsync(handle.fileno())


@dataclass(frozen=True)
class Environment:
    """Normalized output of the host's independent per-task controls validator."""

    instance_id: str
    base_commit: str
    image_id: str
    evaluator_spec_sha256: str
    base_tree_sha256: str
    controls_receipt_sha256: str
    base_target: bool | None
    reference_target: bool
    isolated_controls: bool
    owned_controls_absent: bool


@dataclass(frozen=True)
class Checkout:
    image_id: str
    base_commit: str
    public_tree_sha256: str
    base_only: bool
    owned_absence: bool


@dataclass(frozen=True)
class FormalEvaluation:
    """Candidate-only receipt. The actual test commands stay in the host backend."""

    instance_id: str
    image_id: str
    evaluator_spec_sha256: str
    candidate_tree_sha256: str
    target: bool | None
    regression: bool | None
    receipt_sha256: str
    provider_called: bool
    owned_absence: bool
    mode: str


@dataclass(frozen=True)
class BankCard:
    instance_id: str
    repository: str
    lesson: TransferableLessonMemory


@dataclass(frozen=True)
class Selection:
    memory_id: str | None
    terminal: dict | None = None
    public_code_path: str | None = None
    public_code_quote: str | None = None


class Backend(Protocol):
    """Explicit host adapter. Model methods get no environment or evaluator files."""

    def checkout(self, environment: Environment, destination: Path, journal: Path) -> Checkout: ...

    def tree_sha256(self, workspace: Path) -> str: ...

    def select(self, workspace: Path, question: str, offered: tuple[BankCard, ...], model: dict) -> Selection: ...

    def solve(self, workspace: Path, question: str, role: str, memory: str, model: dict, seconds: float) -> dict: ...

    def evaluate_candidate(self, environment: Environment, workspace: Path, journal: Path) -> FormalEvaluation: ...

    def capture(self, workspace: Path, question: str, model: dict) -> tuple[bytes | None, dict]: ...


def _slots(manifest):
    return [(row, arm) for row in manifest["rows"] for arm in row["arms"]]


def _verify_authorization(authorization, manifest_sha, slots, guard):
    _require(authorization["schema"] == AUTH_SCHEMA and authorization["formal_dispatch_authorized"] is True
             and authorization["manifest_sha256"] == manifest_sha and authorization["provider"] == "codex"
             and authorization["shared_guard_location_sha256"] == _text_hash(str(guard.resolve())),
             "dispatch authorization does not commit to the reviewed manifest")
    model = authorization["model"]
    _require(set(model) == {"model", "effort", "transport"} and model["transport"] == "codex-cli"
             and all(type(value) is str and value for value in model.values()), "invalid matched Codex model")
    solver, review = authorization["solver_seconds"], authorization["review_reserve_seconds"]
    _require(type(solver) is type(review) is int and 0 < review < solver, "invalid matched solving budget")
    expected = [arm["arm_id"] for row, arm in slots]
    window = authorization["arm_ids"]
    _require(type(window) is list and bool(window) and window[0] in expected, "authorization needs an exact arm window")
    start = expected.index(window[0])
    end = start + len(window)
    _require(window == expected[start:end] and
             (start == 0 or slots[start - 1][0] != slots[start][0]) and
             (end == len(slots) or slots[end - 1][0] != slots[end][0]),
             "authorization must cover a contiguous window of whole tasks")
    environments = authorization["environment_sha256_by_instance"]
    _require(set(environments) == {row["instance_id"] for row, _ in slots[start:end]}
             and all(SHA256.fullmatch(value) for value in environments.values()),
             "authorization lacks per-instance qualified environment commitments")
    return start, end


def _verify_environment(environment, row, expected):
    exact_unscored_baseline = expected in (
        SYMPY_13798_BASELINE_DEFECT_ENVIRONMENT, MARATHON_CONSUL_145_BASELINE_FAILURE_ENVIRONMENT,
    ) or (row["instance_id"], expected) in (
        ("allegro__marathon-consul-150", MARATHON_CONSUL_150_BASELINE_DEFECT_ENVIRONMENT),
        ("django__django-10999", DJANGO_10999_BASELINE_FAILURE_ENVIRONMENT),
        ("jlongster__prettier-230", PRETTIER_230_BASELINE_FAILURE_ENVIRONMENT),
        ("jlongster__prettier-229", PRETTIER_229_BASELINE_FAILURE_ENVIRONMENT),
        ("jlongster__prettier-389", PRETTIER_389_BASELINE_FAILURE_ENVIRONMENT),
        ("jlongster__prettier-388", PRETTIER_388_BASELINE_FAILURE_ENVIRONMENT),
        ("jlongster__prettier-383", PRETTIER_383_BASELINE_FAILURE_ENVIRONMENT),
        ("jlongster__prettier-382", PRETTIER_382_BASELINE_FAILURE_ENVIRONMENT),
        ("django__django-11276", "e9bf87901398a990acfe7fb3d23726eb34379c4151f569d0c5e94ec0c6d3c4ac"),
        ("django__django-11451", "6350d2645b3bd1dfd44707f0d54b40322b53eae13407a10ec113c2e2fc4369a8"),
        ("sympy__sympy-17139", "e3e30f1a52a83497476781631d5d6126faa878e314802b812572119167cc45cd"),
        ("django__django-11734", "74dedd4edee1bbabcf88736573237a406d8569e1938b44051f8a870856aeb3ee"),
        ("sympy__sympy-17655", "cba4cf8cb584a4ddfb63acf8996e4f9c91b0c0cdacfdf90fce6e5567287ab598"),
        ("sympy__sympy-19954", "b3c484593e70cbc45c5597a79d2a85676d2d9cfdf6b20a879b70086f77dac6a3"),
        ("django__django-12125", "0093d276709905a195362ce89216d90abf571a7c78347e761df422883355884d"),
        ("django__django-12325", "227da0deb538547b6e9988669121e00790043e1191c77940a3018acd7e676404"),
        ("django__django-12663", "ff960f037d2c61ec9e5e9bebe743deaf05adbec44ca96eab925a97520ede1d06"),
        ("django__django-12708", "9dafa57c7938d731295bd83126979059c19c128c5dbb5984bc4721c8a0431a5a"),
        ("django__django-13028", "072c0a2ff91d7bc0f0a7b90fc6df7c30bfce90a447921d542675afd15c407296"),
    )
    _require(type(environment) is Environment and digest(asdict(environment)) == expected
             and environment.instance_id == row["instance_id"] and environment.base_commit == row["base_commit"]
             and IMAGE_ID.fullmatch(environment.image_id)
             and (environment.base_target is False or environment.base_target is None and exact_unscored_baseline)
             and environment.reference_target is True and environment.isolated_controls is True
             and environment.owned_controls_absent is True, "qualified environment differs from its controls or scope")
    _require(all(SHA256.fullmatch(value) for value in (environment.base_tree_sha256,
                                                      environment.evaluator_spec_sha256,
                                                      environment.controls_receipt_sha256)), "missing exact evaluator commitments")


def _card_metadata(card):
    return {"instance_id": card.instance_id, "repository": card.repository,
            "memory_id": card.lesson.memory_id, "card_sha256": card.lesson.content_sha256}


def _verify_terminal(terminal, model, role):
    _require(terminal["provider"] == "codex" and terminal["role"] == role
             and all(terminal[key] == model[key] for key in model)
             and all(type(terminal[key]) is bool for key in ("completed", "stdin_submitted", "owned_process_group_absent")),
             "native terminal identity differs from registered treatment")
    sessions = terminal["thread_sha256s"]
    _require(len(sessions) == len(set(sessions)) and all(SHA256.fullmatch(value) for value in sessions),
             "invalid native session commitments")
    if terminal["completed"]:
        _require(len(sessions) == 1 and terminal["stdin_submitted"] and terminal["stop_cause"] is None,
                 "completed role has no exact fresh submitted session")
    if terminal["stop_cause"] == "provider_credit_exhausted":
        _require(terminal["credit_observation"] == "confirmed", "credit stop lacks a native terminal error")


def _clean_deadline(terminal):
    return (terminal["stop_cause"] == "deadline" and terminal["stdin_submitted"]
            and terminal["owned_process_group_absent"] and terminal.get("credit_observation") == "not_observed"
            and terminal.get("provider_error_envelope_count") == terminal.get("credit_terminal_error_count") == 0)


@contextmanager
def _lock(guard):
    guard.mkdir(mode=0o700, exist_ok=True)
    _require(not guard.is_symlink(), "shared dispatch guard must be an ordinary directory")
    fd = os.open(guard / "dispatch.lock", os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


class HistoryRun:
    """Replay and dispatch the next exclusively registered experimental arm."""

    def __init__(self, manifest_path: Path, manifest_sha256: str, intake: Path,
                 authorization_path: Path, authorization_sha256: str, ledger: Path, guard: Path,
                 validate_environment: Callable[[str, str], Environment]):
        self.manifest = _read(manifest_path, manifest_sha256)
        source = self.manifest["upstream_intake"]
        _require(self.manifest["schema"] == PLAN_SCHEMA and self.manifest["dispatch_allowed"] is False
                 and self.manifest == build(self.manifest["benchmark"], intake, source["receipt_sha256"]),
                 "manifest does not reproduce the independently checked intake")
        self.projection = _read(intake / "solver-input-projection.json",
                                source["file_sha256"]["solver-input-projection.json"])["tasks"]
        self.manifest_sha = manifest_sha256
        self.authorization_sha = authorization_sha256
        self.authorization = _read(authorization_path, authorization_sha256)
        self.authorization_raw = authorization_path.read_bytes()
        _require(_sha(self.authorization_raw) == authorization_sha256, "dispatch authorization changed while reading")
        self.slots = _slots(self.manifest)
        self.window = _verify_authorization(self.authorization, self.manifest_sha, self.slots, guard)
        self.model = self.authorization["model"]
        self.ledger, self.guard = ledger, guard
        self.validate_environment = validate_environment
        self.closed: list[dict] = []
        self.executed_slots: dict[int, dict] = {}
        self.unavailable_sources: dict[int, dict] = {}
        self.protected_unknowns: dict[int, dict] = {}
        self.bank: dict[str, BankCard] = {}
        self.sessions: set[str] = set()
        self.pending = None
        self._archived_authorizations = {}
        with _lock(self.guard):
            self._initialize()
            self._replay()

    def authorize_next(self, path, sha, validate_environment):
        """Append the next whole-task authorization without replaying the closed prefix again."""
        authorization = _read(path, sha)
        raw = path.read_bytes()
        _require(_sha(raw) == sha, "dispatch authorization changed while reading")
        window = _verify_authorization(authorization, self.manifest_sha, self.slots, self.guard)
        with _lock(self.guard):
            index = self.frontier
            _require(not (self.guard / "credit-stop.json").exists() and self.pending is None
                     and not self._directory(index).exists() and window[0] == index
                     and self.blocking_stop is None,
                     "new authorization is outside the unstarted campaign frontier")
            _require(all(authorization[key] == self.authorization[key] for key in (
                "model", "solver_seconds", "review_reserve_seconds",
            )), "next task attempted to change the matched treatment")
            self.authorization = authorization
            self.authorization_sha = sha
            self.authorization_raw = raw
            self.window = window
            self.validate_environment = validate_environment
            self._initialize()

    def _initialize(self):
        self.ledger.mkdir(mode=0o700, exist_ok=True)
        _require(not self.ledger.is_symlink(), "execution ledger must be an ordinary directory")
        _require(not any(self.window[0] <= index < self.window[1] for index in self._present_holds()),
                 "dispatch authorization overlaps an unavailable source")
        request = {"schema": RUN_SCHEMA, "manifest_sha256": self.manifest_sha, "model": self.model,
                   "solver_seconds": self.authorization["solver_seconds"],
                   "review_reserve_seconds": self.authorization["review_reserve_seconds"]}
        path = self.ledger / "request.json"
        if path.exists():
            _require(_read(path) == request, "execution journal uses a different matched treatment")
        else:
            _require(not any(self.ledger.iterdir()), "unregistered execution journal is not empty")
            _write(path, request)
        archive = self.ledger / f"authorization-{self.authorization_sha}.json"
        if archive.exists():
            _require(_read(archive, self.authorization_sha) == self.authorization, "archived dispatch authorization differs")
        else:
            with archive.open("xb") as handle:
                handle.write(self.authorization_raw)
                handle.flush()
                os.fsync(handle.fileno())
        self._archived_authorizations[self.authorization_sha] = (self.authorization, self.window)

    def _directory(self, index):
        return self.ledger / f"arm-{index + 1:05d}"

    @property
    def frontier(self):
        return len(self.executed_slots) + len(self.unavailable_sources)

    @property
    def blocking_stop(self):
        if not self.closed:
            return None
        latest = self.closed[-1]
        if any(latest is self.executed_slots.get(slot) for slot in self.protected_unknowns):
            _require(self._read_protected_unknowns() == self.protected_unknowns,
                     "protected UNKNOWN clearance changed at the continuation frontier")
            return None
        return latest["stop"]

    @property
    def finished_status(self):
        if self.protected_unknowns:
            return PROTECTED_UNKNOWN_SOURCES[self.manifest["benchmark"]][0][0].FINISHED
        return "all_runnable_arms_accounted_for" if self.unavailable_sources else "all_arms_closed"

    def _read_protected_unknowns(self):
        approved_records = {}
        for benchmark, policies in PROTECTED_UNKNOWN_SOURCES.items():
            for spec, _ in policies:
                path = self.ledger / spec.RECORD_NAME
                if not path.exists() and not path.is_symlink():
                    continue
                _require(benchmark == self.manifest["benchmark"], "foreign protected UNKNOWN clearance")
                record = spec.verified_record(self.manifest, self.manifest_sha, self.ledger)
                _require(path.is_file() and not path.is_symlink() and path.stat().st_size <= 8192
                         and path.read_bytes() == (canonical(record) + "\n").encode("utf-8"),
                         "protected UNKNOWN clearance differs from the pinned proof")
                approved_records[spec.SLOT_INDEX] = record
        return approved_records

    def clear_evo_source_21_unknown(self):
        return self._clear_protected_unknown(evo_source_21_unknown)

    def clear_vibe_source_78_unknown(self):
        return self._clear_protected_unknown(vibe_source_78_unknown)

    def clear_vibe_source_80_unknown(self):
        return self._clear_protected_unknown(vibe_source_80_unknown)

    def _clear_protected_unknown(self, spec):
        """Publish the named administrative clearance without rewriting the attempted arm."""
        policies = PROTECTED_UNKNOWN_SOURCES[self.manifest["benchmark"]]
        approved = {candidate: holds for candidate, holds in policies}
        _require(spec in approved, "protected UNKNOWN action belongs to another benchmark")
        prior = approved[spec]
        earlier = tuple(candidate.SLOT_INDEX for candidate in approved if candidate.SLOT_INDEX < spec.SLOT_INDEX)
        path = self.ledger / spec.RECORD_NAME
        with _lock(self.guard):
            stop = self.executed_slots.get(spec.SLOT_INDEX)
            credit = self.guard / "credit-stop.json"
            expected = [self._directory(i) for i in range(spec.SLOT_INDEX + 1) if i not in prior]
            _require(self.pending is None and self.frontier == spec.SLOT_INDEX + 1
                     and len(self.closed) == len(expected)
                     and tuple(self.unavailable_sources) == tuple(self._present_holds()) == prior
                     and tuple(self.protected_unknowns) == earlier and sorted(self.ledger.glob("arm-*")) == expected
                     and not path.exists() and not path.is_symlink() and not credit.exists() and not credit.is_symlink()
                     and self._read_protected_unknowns() == self.protected_unknowns
                     and {i: result["stop"] for i, result in self.executed_slots.items()
                          if i < spec.SLOT_INDEX and result["stop"] is not None}
                     == {i: record["original_stop"] for i, record in self.protected_unknowns.items()}
                     and stop is self.closed[-1] and stop["arm_id"] == spec.ARM_ID and stop["stop"] == spec.STOP,
                     "clearance only applies at its exact stopped source frontier with no credit stop")
            record = spec.verified_record(self.manifest, self.manifest_sha, self.ledger)
            raw = (canonical(record) + "\n").encode("utf-8")
            with NamedTemporaryFile(dir=self.ledger, prefix=f".{spec.RECORD_NAME}-") as handle:
                handle.write(raw)
                handle.flush()
                os.fsync(handle.fileno())
                os.link(handle.name, path)
            descriptor = os.open(self.ledger, os.O_RDONLY)
            try:
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
            self.protected_unknowns[spec.SLOT_INDEX] = record
            return record

    def _remember_result(self, index, result):
        _require(index == self.frontier, "executed arm differs from the schedule frontier")
        self.executed_slots[index] = result
        self.closed.append(result)

    def _present_holds(self):
        paths = {index: self.ledger / spec.RECORD_NAME for index, (spec, _) in VIBE_SOURCE_HOLDS.items()}
        return {index: path for index, path in paths.items() if path.exists() or path.is_symlink()}

    def hold_vibe_source_26(self):
        return self.hold_vibe_source(vibe_source_26_hold.SLOT_INDEX)

    def hold_vibe_source(self, index):
        """Advance a named pre-dispatch Vibe outage with its own exact proof."""
        _require(index in VIBE_SOURCE_HOLDS, "this source has no bounded non-execution verifier")
        spec, prior = VIBE_SOURCE_HOLDS[index]
        path = self.ledger / spec.RECORD_NAME
        with _lock(self.guard):
            expected_prefix = [self._directory(slot) for slot in range(index) if slot not in prior]
            _require(self.pending is None and self.frontier == index and len(self.closed) == len(expected_prefix)
                     and tuple(self.unavailable_sources) == tuple(self._present_holds()) == prior
                     and sorted(self.ledger.glob("arm-*")) == expected_prefix
                     and not path.exists() and not path.is_symlink()
                     and not (self.guard / "credit-stop.json").exists()
                     and self.blocking_stop is None,
                     "source hold requires the exact healthy, unstarted, no-credit frontier")
            record = spec.verified_record(self.manifest, self.manifest_sha, self.ledger)
            raw = (canonical(record) + "\n").encode("utf-8")
            if index == vibe_source_26_hold.SLOT_INDEX:
                _require(_sha(raw) == vibe_source_30_hold.PRIOR_RECORD_SHA, "source #26 record bytes differ")
            for archive in self.ledger.glob("authorization-*.json"):
                sha = archive.name.removeprefix("authorization-").removesuffix(".json")
                _require(SHA256.fullmatch(sha), "invalid archive near the source hold frontier")
                start, end = _verify_authorization(_read(archive, sha), self.manifest_sha, self.slots, self.guard)
                _require(not start <= index < end, "unavailable source already has a dispatch authorization")
            # Publish an immutable complete record without creating an arm registration.
            with NamedTemporaryFile(dir=self.ledger, prefix=f".source-{index + 1}-hold-") as handle:
                handle.write(raw)
                handle.flush()
                os.fsync(handle.fileno())
                os.link(handle.name, path)
            descriptor = os.open(self.ledger, os.O_RDONLY)
            try:
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
            self.unavailable_sources[index] = record
        return record

    def _replay(self):
        self.protected_unknowns = self._read_protected_unknowns()
        entries = [(directory.name, directory) for directory in self.ledger.glob("arm-*")]
        holds = {path: index for index, path in self._present_holds().items()}
        for hold, index in holds.items():
            name = self._directory(index).name
            _require(not any(key == name for key, _ in entries), "source hold and dispatch cannot coexist")
            entries.append((name, hold))
        for index, (_, directory) in enumerate(sorted(entries)):
            _require(self.blocking_stop is None, "run continued after terminal stop")
            if directory in holds:
                spec, prior = VIBE_SOURCE_HOLDS[holds[directory]]
                _require(index == self.frontier == holds[directory] and self.pending is None
                         and tuple(self.unavailable_sources) == prior,
                         "source hold is outside the exact pre-dispatch frontier")
                _require(not any(start <= index < end for _, (start, end) in self._archived_authorizations.values()),
                         "replayed dispatch authorization overlaps the unavailable source")
                record = spec.verified_record(self.manifest, self.manifest_sha, self.ledger)
                _require(directory.is_file() and not directory.is_symlink() and directory.stat().st_size <= 4096,
                         "source hold must be an ordinary bounded record")
                raw = directory.read_bytes()
                _require(raw == (canonical(record) + "\n").encode("utf-8"),
                         "source hold differs from its pinned non-execution evidence")
                if index == vibe_source_26_hold.SLOT_INDEX:
                    _require(_sha(raw) == vibe_source_30_hold.PRIOR_RECORD_SHA, "source #26 record bytes differ")
                self.unavailable_sources[index] = record
                continue
            _require(index < len(self.slots) and directory == self._directory(index) and directory.is_dir()
                     and not directory.is_symlink(), "non-prefix or foreign arm registration")
            row, arm = self.slots[index]
            path = directory / "request.json"
            if not path.exists() or not (directory / "result.json").exists():
                _require(index == len(entries) - 1, "work exists beyond an unclosed registration")
                self.pending = arm["arm_id"]
                return
            request, result = _read(path), _read(directory / "result.json")
            self._validate_result(index, row, arm, request, result, directory)
            self._remember_result(index, result)
        self._replay_credit()

    def _offer(self, arm):
        sources = arm["allowed_same_repository_source_ids"] + arm["allowed_cross_repository_source_ids"]
        return tuple(self.bank[key] for key in sources if key in self.bank)

    def _validate_result(self, index, row, arm, request, result, directory):
        offered = self._offer(arm)
        _require(request["arm_id"] == result["arm_id"] == arm["arm_id"] and request["manifest_sha256"] == self.manifest_sha
                 and request["offered_cards"] == [_card_metadata(card) for card in offered]
                 and result["request_sha256"] == digest(request), "arm registration or bank lineage differs")
        authorization = self._registered_authorization(request["authorization_sha256"], index)
        expected = authorization["environment_sha256_by_instance"][row["instance_id"]]
        _require(request["environment_sha256"] == expected, "registered environment differs from its dispatch authorization")
        environment = Environment(**request["environment"])
        _verify_environment(environment, row, expected)
        self._verify_checkout(Checkout(**result["checkout"]), environment)
        self._validate_packet(row, arm, result, offered, directory)
        formal = result["formal"]
        if formal is not None:
            self._verify_formal(FormalEvaluation(**formal), environment, result["candidate_tree_sha256"], directory)
        written = result["written_card"]
        if written is not None:
            _require(arm["condition"] == "ACQUIRE_FRESH_HISTORY" and formal is not None
                     and formal["target"] is formal["regression"] is True and result["capture_unchanged"] is True,
                     "card writeback lacks an eligible source or T/R proof")
            capture = result["roles"]["capture"]
            lesson = read_transferable_memory_card(directory.resolve(), "memory-card.json")
            admitted = BankCard(row["instance_id"], row["repository"], lesson)
            evidence = self._source_evidence(row, arm, result)
            decision = result["admission"]
            _require(written == _card_metadata(admitted) and lesson.memory_id == evidence.memory_id
                     and lesson.source_task_id == row["instance_id"] and lesson.source_revision == row["base_commit"]
                     and decision["status"] == "admitted" and decision["card_sha256"] == lesson.content_sha256
                     and decision["source_binding_sha256"] == evidence.source_binding_sha256
                     and decision["source_evidence_sha256"] == evidence.evidence_sha256
                     and capture["completed"] and capture["owned_process_group_absent"]
                     and decision["raw_sha256"] == capture["response_sha256"], "card differs from its readonly capture binding")
            self.bank[admitted.instance_id] = admitted
        else:
            _require(not (directory / "memory-card.json").exists(), "undeclared card file outside source admission")

    def _registered_authorization(self, sha, index):
        _require(SHA256.fullmatch(sha), "invalid registered authorization commitment")
        if sha not in self._archived_authorizations:
            archived = _read(self.ledger / f"authorization-{sha}.json", sha)
            window = _verify_authorization(archived, self.manifest_sha, self.slots, self.guard)
            self._archived_authorizations[sha] = (archived, window)
        archived, (start, end) = self._archived_authorizations[sha]
        _require(start <= index < end and all(archived[key] == self.authorization[key] for key in (
            "model", "solver_seconds", "review_reserve_seconds",
        )) and not any(start <= hold < end for hold in self.unavailable_sources),
                 "historical arm was outside its authorization or matched treatment")
        return archived

    def _validate_packet(self, row, arm, result, offered, directory):
        offered_by_id = {card.lesson.memory_id: card for card in offered}
        chosen = result["selected_card"]
        chosen_card = offered_by_id.get(chosen["memory_id"]) if chosen else None
        _require(not chosen or chosen_card is not None and chosen == _card_metadata(chosen_card),
                 "solver packet contains a card outside the exact prior bank")
        if chosen:
            _require(result["roles"].get("applicability", {}).get("completed") is True,
                     "delivered card lacks its complete applicability receipt")
        if arm["condition"] == "NO_HISTORY":
            _require(not chosen and "applicability" not in result["roles"], "no-history arm used a memory treatment")
        if chosen_card and chosen_card.repository.casefold() != row["repository"].casefold():
            _require(chosen_card.instance_id in arm["allowed_cross_repository_source_ids"]
                     and SHA256.fullmatch(result["cross_repository_code_evidence_sha256"]),
                     "cross-repository card lacks current public code evidence")
        question = self._question(row)
        body = render_lessons_prompt((chosen_card.lesson,), question) if chosen_card else ""
        received = {}
        for role, terminal in result["roles"].items():
            _require(role in (*ROLES, "applicability", "capture"), "unexpected native role")
            _verify_terminal(terminal, self.model, role)
            _require(_read(directory / f"{role}.json") == terminal, "native role differs from its individual journal")
            sessions = set(terminal["thread_sha256s"])
            _require(not sessions & self.sessions, "native session reused across roles or attempts")
            self.sessions.update(sessions)
            if role in ROLES:
                _require(terminal["stdin_sha256"] == _text_hash(_role_prompt(question, role, body))
                         and terminal["memory_sha256"] == _text_hash(body), "native packet differs from selected card")
                if terminal["stdin_submitted"]:
                    received[role] = [chosen] if chosen else []
        _require(result["received_cards"] == received, "claimed card deliveries differ from exact native submissions")
        credit_stops = {terminal["stop_cause"] for terminal in result["roles"].values()
                        if terminal["stop_cause"] in CREDIT_STOPS}
        if credit_stops or result["stop"] in CREDIT_STOPS:
            _require(credit_stops == {result["stop"]}, "replayed credit stop differs from native evidence")
        if result["formal"] is not None:
            _require(all(result["roles"][role]["completed"] and result["roles"][role]["owned_process_group_absent"]
                         for role in ROLES), "formal evaluation preceded two closed solver roles")

    @staticmethod
    def _verify_checkout(checkout, environment):
        _require(type(checkout) is Checkout and checkout.base_only is checkout.owned_absence is True
                 and checkout.image_id == environment.image_id and checkout.base_commit == environment.base_commit
                 and checkout.public_tree_sha256 == environment.base_tree_sha256, "checkout is not the frozen public base")

    @staticmethod
    def _verify_formal(formal, environment, candidate_sha, directory):
        _require(type(formal) is FormalEvaluation and formal.mode == "candidate" and formal.provider_called is False
                 and formal.owned_absence is True and formal.instance_id == environment.instance_id
                 and formal.image_id == environment.image_id and formal.evaluator_spec_sha256 == environment.evaluator_spec_sha256
                 and formal.candidate_tree_sha256 == candidate_sha and SHA256.fullmatch(candidate_sha)
                 and SHA256.fullmatch(formal.receipt_sha256)
                 and all(value is None or type(value) is bool for value in (formal.target, formal.regression)),
                 "formal result is not a qualified candidate evaluation")
        evidence = _read(directory / "evaluation" / "receipt.json", formal.receipt_sha256)
        _require(evidence["owned_absence_verified"] is True and evidence["provider_called"] is False
                 and evidence["mode"] == "candidate" and evidence["instance_id"] == formal.instance_id
                 and evidence["target"] is formal.target and evidence["regression"] is formal.regression,
                 "normalized T/R differs from the bound evaluator receipt")

    def _question(self, row):
        text = self.projection[row["instance_id"]]["problem_statement"]
        _require(_text_hash(text) == row["public_question_sha256"], "public prompt changed from its frozen projection")
        return text

    def _credit_stop(self, arm_id, cause):
        path = self.guard / "credit-stop.json"
        if not path.exists():
            _write(path, {"schema": RUN_SCHEMA, "manifest_sha256": self.manifest_sha, "arm_id": arm_id, "cause": cause})

    def _replay_credit(self):
        for result in self.closed:
            if result["stop"] in CREDIT_STOPS:
                self._credit_stop(result["arm_id"], result["stop"])

    def execute_next(self, backend: Backend):
        """Process one authorized arm, or return a non-dispatch status."""
        with _lock(self.guard):
            if (self.guard / "credit-stop.json").exists():
                return {"status": "provider_credit_or_quota_stop"}
            index = self.frontier
            if self.pending or self._directory(index).exists():
                return {"status": "unclosed_or_external_arm"}
            if index in self._present_holds():
                return {"status": "unclosed_or_external_arm"}
            if self.blocking_stop is not None:
                return {"status": self.blocking_stop}
            if index == len(self.slots):
                return {"status": self.finished_status}
            if not self.window[0] <= index < self.window[1]:
                return {"status": "next_arm_lacks_authorization"}
            row, arm = self.slots[index]
            expected = self.authorization["environment_sha256_by_instance"][row["instance_id"]]
            environment = self.validate_environment(row["instance_id"], expected)
            _verify_environment(environment, row, expected)
            offer = self._offer(arm)
            directory = self._directory(index)
            directory.mkdir(mode=0o700, exist_ok=False)
            self.pending = arm["arm_id"]
            request = {"arm_id": self.pending, "manifest_sha256": self.manifest_sha,
                       "authorization_sha256": self.authorization_sha, "offered_cards": [_card_metadata(card) for card in offer],
                       "environment": asdict(environment), "environment_sha256": expected}
            _write(directory / "request.json", request)
            try:
                result = self._execute(backend, row, arm, offer, environment, request, directory)
                self._validate_result(index, row, arm, request, result, directory)
                _write(directory / "result.json", result)
            except Exception as error:
                _write(directory / "fault.json", {"arm_id": self.pending, "exception_type": type(error).__name__})
                raise
            self._remember_result(index, result)
            self.pending = None
            return {"status": result["stop"] or "arm_closed", "result": result}

    def _terminal(self, result, terminal, role, directory):
        _verify_terminal(terminal, self.model, role)
        existing = {sha for old in result["roles"].values() for sha in old["thread_sha256s"]}
        _require(not set(terminal["thread_sha256s"]) & (existing | self.sessions),
                 "native session reused across roles or attempts")
        result["roles"][role] = terminal
        cause = terminal["stop_cause"]
        if cause in CREDIT_STOPS:
            self._credit_stop(result["arm_id"], cause)
        _write(directory / f"{role}.json", terminal)
        if _clean_deadline(terminal):
            if role in ROLES:
                result["solver_status"] = "budget_unknown"
            return
        if cause or not (terminal["completed"] and terminal["owned_process_group_absent"]):
            result["stop"] = cause or "incomplete_native_role"

    @staticmethod
    def _source_evidence(row, arm, result):
        source_hash = digest({key: result[key] for key in ("arm_id", "request_sha256", "formal", "candidate_tree_sha256", "roles")})
        return SourceCaptureEvidence(row["instance_id"], arm["arm_id"], row["base_commit"], "first_try_success",
                                     True, True, True, result["capture_unchanged"],
                                     result["roles"]["capture"]["completed"], source_hash)

    def _choose(self, backend, workspace, question, arm, offer, result, base_sha, directory):
        if not offer:
            return None
        decision = backend.select(workspace, question, offer, dict(self.model))
        if decision.terminal is not None:
            self._terminal(result, decision.terminal, "applicability", directory)
        _require(backend.tree_sha256(workspace) == base_sha, "applicability changed the solver's initial tree")
        chosen = next((card for card in offer if card.lesson.memory_id == decision.memory_id), None)
        _require(decision.memory_id is None or chosen is not None and decision.terminal is not None
                 and decision.terminal["completed"] is True,
                 "selected memory lacks applicable earlier card evidence")
        if result["stop"] or chosen is None:
            return None
        if chosen.instance_id in arm["allowed_cross_repository_source_ids"]:
            relative = Path(decision.public_code_path or "")
            source = workspace / relative
            _require(not relative.is_absolute() and ".." not in relative.parts and source.is_file()
                     and source.resolve().is_relative_to(workspace.resolve()) and source.stat().st_size <= 1024 * 1024
                     and decision.public_code_quote and decision.public_code_quote in source.read_text(encoding="utf-8"),
                     "cross-repository applicability quote is outside current public code")
            result["cross_repository_code_evidence_sha256"] = digest({"path": relative.as_posix(), "quote": decision.public_code_quote})
        result["selected_card"] = _card_metadata(chosen)
        return chosen.lesson

    def _execute(self, backend, row, arm, offer, environment, request, directory):
        result = {"arm_id": arm["arm_id"], "request_sha256": digest(request), "roles": {}, "stop": None,
                  "selected_card": None, "received_cards": {}, "cross_repository_code_evidence_sha256": None,
                  "formal": None, "candidate_tree_sha256": None, "capture_unchanged": None,
                  "admission": None, "written_card": None}
        question = self._question(row)
        with TemporaryDirectory(prefix="external-history-candidate-") as temporary:
            workspace = Path(temporary) / "repository"
            checkout = backend.checkout(environment, workspace, directory)
            self._verify_checkout(checkout, environment)
            _require(workspace.is_dir() and not workspace.is_symlink() and not (workspace / ".git").exists()
                     and checkout.public_tree_sha256 == backend.tree_sha256(workspace), "workspace differs from the public base")
            result["checkout"] = asdict(checkout)
            chosen = self._choose(backend, workspace, question, arm, offer, result, checkout.public_tree_sha256, directory)
            if result["stop"]:
                return result
            body = render_lessons_prompt((chosen,), question) if chosen else ""
            started = time.monotonic()
            total = self.authorization["solver_seconds"]
            for role in ROLES:
                remaining = total - (time.monotonic() - started)
                if remaining <= 0:
                    result["solver_status"] = "budget_unknown"
                    return result
                if role == "implementation":
                    remaining = min(remaining, total - self.authorization["review_reserve_seconds"])
                terminal = backend.solve(workspace, question, role, body, dict(self.model), remaining)
                self._terminal(result, terminal, role, directory)
                _require(terminal["stdin_sha256"] == _text_hash(_role_prompt(question, role, body))
                         and terminal["memory_sha256"] == _text_hash(body), "submitted native input differs from frozen packet")
                if terminal["stdin_submitted"]:
                    result["received_cards"][role] = [result["selected_card"]] if chosen else []
                if result["stop"] or result.get("solver_status") == "budget_unknown":
                    return result
            candidate = backend.tree_sha256(workspace)
            formal = backend.evaluate_candidate(environment, workspace, directory / "evaluation")
            self._verify_formal(formal, environment, candidate, directory)
            _require(backend.tree_sha256(workspace) == candidate, "evaluator altered the candidate workspace")
            result.update(formal=asdict(formal), candidate_tree_sha256=candidate)
            if formal.target is None:
                result["stop"] = "unverified_target_score"
                return result
            if arm["condition"] == "ACQUIRE_FRESH_HISTORY" and formal.target is formal.regression is True:
                raw, terminal = backend.capture(workspace, question, dict(self.model))
                self._terminal(result, terminal, "capture", directory)
                result["capture_unchanged"] = backend.tree_sha256(workspace) == candidate
                if not result["capture_unchanged"]:
                    result["stop"] = result["stop"] or "capture_changed_candidate"
                if not result["stop"]:
                    _require(raw is None or type(raw) is bytes and terminal["response_status"] == "json_object"
                             and terminal["response_sha256"] == _sha(raw) and terminal["response_bytes"] == len(raw),
                             "capture bytes differ from the native receipt")
                    admission = admit_capture(raw, self._source_evidence(row, arm, result))
                    result["admission"] = admission.metadata()
                    if admission.card:
                        card = BankCard(row["instance_id"], row["repository"], admission.card)
                        write_transferable_memory_card(directory.resolve(), "memory-card.json", card.lesson)
                        result["written_card"] = _card_metadata(card)
        return result

    def pairs(self):
        """Describe completed target pairs from T, with R and receipts retained separately."""
        by_arm = {result["arm_id"]: result for result in self.closed}
        rows = []
        for row in self.manifest["rows"]:
            if row["phase"] != "paired_target":
                continue
            data = {}
            for arm in row["arms"]:
                result = by_arm.get(arm["arm_id"])
                formal = (result or {}).get("formal") or {}
                data[arm["condition"]] = {"target": formal.get("target"), "regression": formal.get("regression"),
                                          "received_cards": (result or {}).get("received_cards", {})}
            left, right = (data[condition]["target"] for condition in ("WITH_HISTORY", "NO_HISTORY"))
            outcome = "unknown" if left is None or right is None else "tie" if left == right else "gain" if left else "reverse"
            rows.append({"instance_id": row["instance_id"], "outcome": outcome, "conditions": data})
        return rows
