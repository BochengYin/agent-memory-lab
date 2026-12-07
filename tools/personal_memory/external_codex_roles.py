"""Pinned Codex role adapter for one host-staged external benchmark arm."""

from __future__ import annotations

from dataclasses import dataclass, replace
import hashlib
import os
from pathlib import Path
import re
import stat
from tempfile import TemporaryDirectory

from agent_memory_lab.experiment_orchestrator.memory_probe_memory import MemoryCardError
from agent_memory_lab.experiment_orchestrator.memory_probe_memory_v2 import render_lessons_prompt
from tools.memory_rule_search import repo_pair
from tools.memory_rule_search.repo_eval import ROOT, _codec
from tools.memory_rule_search.repo_matrix_solvers import MODEL_SETTINGS

from . import sequence_roles
from .external_history_plan import COMMIT, INSTANCE, REPOSITORY
from .external_history_run import BankCard, ROLES, Selection
from .nine_repo_sequence import CANDIDATE_LIMIT, PACKET_POLICY, POLICY
from .ranking import recall_ranked
from .retrieval import Evidence, TaskContext, _terms, retrieve
from .v2 import from_card


_CODE_EXTENSIONS = set(".py .pyi .go .js .jsx .ts .tsx .mjs .cjs .java .kt .kts .php .rs .swift "
                       ".rb .c .cc .cpp .h .cs .scala .sh .html .vue .toml .gradle".split())
_PUBLIC_PATH = re.compile(r"(?<![\w./-])(?:[A-Za-z0-9_-][A-Za-z0-9_.-]*/)*[A-Za-z0-9_-][A-Za-z0-9_.-]*\.[a-z][a-z0-9]+\b")
_EXCLUDED_DIRS = {"node_modules", "vendor", "__pycache__", "build", "dist", "target"}
_MAX_FILE_BYTES = 128 * 1024
_MAX_DIRS = 160
_MAX_PATHS = 800
_MAX_FILES_TO_READ = 12
_MAX_CODE_EXCERPTS = 4
_MAX_ISSUE_CHUNKS = 9
_MAX_EXCERPT_BYTES = 3000


def _require(condition, reason):
    if not condition:
        raise ValueError(reason)


@dataclass(frozen=True)
class PublicContext:
    repository: str
    instance_id: str
    base_commit: str


def _prefix(text, size):
    return text.encode("utf-8")[:size].decode("utf-8", errors="ignore")


def _issue_evidence(question, instance_id):
    remaining = question.encode("utf-8")
    chunks = []
    while remaining and len(chunks) < _MAX_ISSUE_CHUNKS:
        chunk = remaining[:16_384].decode("utf-8", errors="ignore")
        chunks.append(chunk)
        remaining = remaining[len(chunk.encode("utf-8")):]
    extras = tuple(Evidence(f"public-issue-{i}", "documentation", instance_id, chunk)
                   for i, chunk in enumerate(chunks[1:], 2) if chunk.strip())
    return chunks[0], extras


def _code_path(value):
    path = Path(value)
    if (path.is_absolute() or not path.parts or path.suffix not in _CODE_EXTENSIONS
            or any(piece.startswith(".") or piece in _EXCLUDED_DIRS for piece in path.parts)):
        return None
    return path


def _read_code(base, relative):
    file = base / relative
    try:
        resolved = file.resolve(strict=True)
        if resolved != file or not resolved.is_relative_to(base):
            return None
        fd = os.open(file, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as handle:
            facts = os.fstat(handle.fileno())
            if not stat.S_ISREG(facts.st_mode) or not 0 < facts.st_size <= _MAX_FILE_BYTES:
                return None
            raw = handle.read(_MAX_FILE_BYTES + 1)
    except (OSError, RuntimeError):
        return None
    if len(raw) > _MAX_FILE_BYTES or b"\x00" in raw:
        return None
    try:
        return raw.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")
    except UnicodeError:
        return None


def _public_code(base, question, offered):
    query = _terms(_prefix(question, 32_768))
    for card in offered:
        query.update(_terms(" ".join(card.lesson.concepts)))
    paths = {path for match in _PUBLIC_PATH.finditer(_prefix(question, 32_768))
             if (path := _code_path(match[0])) is not None}
    candidates = set(paths)
    for index, (folder, subfolders, filenames) in enumerate(os.walk(base, followlinks=False)):
        if index >= _MAX_DIRS or len(candidates) >= _MAX_PATHS:
            break
        subfolders[:] = sorted(name for name in subfolders if not name.startswith(".") and name not in _EXCLUDED_DIRS)
        parent = Path(folder).relative_to(base)
        for name in sorted(filenames):
            path = _code_path((parent / name).as_posix())
            if path is not None:
                candidates.add(path)
            if len(candidates) >= _MAX_PATHS:
                break
    ordered = sorted(candidates, key=lambda path: (path not in paths, -len(_terms(path.as_posix()) & query), path.as_posix()))
    evidence = []
    for path in ordered[:_MAX_FILES_TO_READ]:
        text = _read_code(base, path)
        if text is None:
            continue
        lines = text.splitlines(keepends=True)
        if not lines:
            continue
        matches = [len(_terms(line) & query) for line in lines]
        center = max(range(len(lines)), key=matches.__getitem__)
        if not matches[center] and path not in paths:
            continue
        excerpt = _prefix("".join(lines[max(0, center - 4):center + 10]), _MAX_EXCERPT_BYTES)
        if excerpt.strip():
            evidence.append(Evidence(f"public-code-{len(evidence) + 1}", "code", path.as_posix(), excerpt))
        if len(evidence) == _MAX_CODE_EXCERPTS:
            break
    return tuple(evidence)


class CodexRoles:
    """Compose these role methods with a provider-free checkout/evaluation adapter."""

    def __init__(self):
        _require(PACKET_POLICY["max_cards"] == 1 and PACKET_POLICY["role_delivery"] == "both",
                 "external history study requires the frozen one-card two-role policy")
        self.encode = _codec()
        self.context = None
        self.workspace = None
        self.question_sha = None
        self.selected_body = ""
        self.solved = []
        self.assessed = False

    def set_public_context(self, repository, instance_id, base_commit):
        _require(REPOSITORY.fullmatch(repository) and INSTANCE.fullmatch(instance_id) and COMMIT.fullmatch(base_commit)
                 and instance_id.rsplit("-", 1)[0].casefold() == repository.replace("/", "__").casefold(),
                 "external role lacks the bound public task identity")
        self.context = PublicContext(repository.casefold(), instance_id, base_commit)
        self.workspace, self.question_sha, self.selected_body, self.solved, self.assessed = None, None, "", [], False

    def _bind(self, workspace, question, model):
        _require(self.context is not None and model == MODEL_SETTINGS["codex"] and type(question) is str and question.strip(),
                 "external role requires a bound public task and frozen Codex settings")
        path = workspace.resolve(strict=True)
        _require(workspace.is_dir() and not workspace.is_symlink() and not path.is_relative_to(ROOT)
                 and path.name == "repository" and path.parent.name.startswith("external-history-candidate-")
                 and not (path / ".git").exists(), "external role requires the current base-only staging workspace")
        digest = hashlib.sha256(question.encode("utf-8")).hexdigest()
        if self.workspace is None:
            self.workspace, self.question_sha = path, digest
        _require((self.workspace, self.question_sha) == (path, digest), "external role workspace or task changed during the arm")
        return path

    def select(self, workspace, question, offered, model):
        base = self._bind(workspace, question, model)
        _require(not self.solved and not self.assessed and type(offered) is tuple,
                 "applicability may only inspect the current public base once")
        self.assessed = True
        records, cards, sources = {}, {}, set()
        for card in offered:
            _require(type(card) is BankCard and REPOSITORY.fullmatch(card.repository) and INSTANCE.fullmatch(card.instance_id)
                     and card.instance_id not in sources and card.instance_id != self.context.instance_id
                     and card.lesson.source_task_id == card.instance_id and COMMIT.fullmatch(card.lesson.source_revision)
                     and card.instance_id.rsplit("-", 1)[0].casefold() == card.repository.replace("/", "__").casefold(),
                     "offered card lacks an exact distinct task and repository origin")
            same = card.repository.casefold() == self.context.repository
            record = from_card(card.lesson, card.repository.casefold(), "repository" if same else "transferable")
            # Preserve the established seq-N explicit issue-reference matching for ranking.
            issue = card.instance_id.rsplit("-", 1)[1]
            record = replace(record, source=replace(record.source, task_id=f"seq-{issue}"))
            _require(record.memory_id not in cards, "duplicate projected lesson identity")
            records[record.memory_id], cards[record.memory_id] = record, card
            sources.add(card.instance_id)
        if not records:
            return Selection(None)
        objective, evidence = _issue_evidence(question, self.context.instance_id)
        if any(record.scope == "transferable" for record in records.values()):
            evidence += _public_code(base, question, offered)
        issue = self.context.instance_id.rsplit("-", 1)[1]
        context = TaskContext(self.context.repository, f"seq-{issue}", self.context.base_commit, objective, evidence)
        request = recall_ranked(records.values(), context, policy=POLICY, limit=CANDIDATE_LIMIT)
        if not request.candidates:
            return Selection(None)
        with TemporaryDirectory(prefix="external-history-assessment-") as directory:
            batch, terminal = sequence_roles.judge(request, Path(directory))
        if terminal["completed"] is not True or terminal["stop_cause"] is not None:
            return Selection(None, terminal)
        try:
            ranked = retrieve(request, batch, limit=PACKET_POLICY["max_cards"])
            if not ranked["selected"]:
                return Selection(None, terminal)
            selected_id = ranked["selected"][0]["memory_id"]
            card = cards[selected_id]
            body = render_lessons_prompt((card.lesson,), question)
            if len(self.encode(body)) > PACKET_POLICY["proxy_token_budget"]:
                return Selection(None, terminal)
        except (ValueError, MemoryCardError):
            return Selection(None, terminal)
        if card.repository.casefold() != self.context.repository:
            by_id = {item.evidence_id: item for item in evidence if item.kind == "code"}
            outcome = next(item for item in ranked["audit"] if item["memory_id"] == selected_id)
            hit = next((item for item in outcome["assessment"]["evidence"] if item["evidence_id"] in by_id), None)
            if hit is None:
                return Selection(None, terminal)
            citation = by_id[hit["evidence_id"]]
            self.selected_body = body
            return Selection(card.lesson.memory_id, terminal, citation.reference, hit["quote"])
        self.selected_body = body
        return Selection(card.lesson.memory_id, terminal)

    def solve(self, workspace, question, role, memory, model, seconds):
        base = self._bind(workspace, question, model)
        _require(len(self.solved) < len(ROLES) and role == ROLES[len(self.solved)] and memory == self.selected_body,
                 "native role order or memory packet changed from the authorized public input")
        observer = repo_pair._helper("credit_role_v3.py")
        terminal = observer.run_role("codex", base, question, role, memory, seconds)
        if terminal["completed"] is True and terminal["owned_process_group_absent"] is True:
            self.solved.append(role)
        return terminal

    def capture(self, workspace, question, model):
        base = self._bind(workspace, question, model)
        _require(tuple(self.solved) == ROLES, "capture requires two previously closed source roles")
        return sequence_roles.capture(question, base)
