"""Repo-disjoint local recall labels from public issues and sealed prior cards."""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256

import yaml

from tools.memory_rule_search.repo_matrix_history import load_history
from tools.rsi_memory_study.multirepo_inventory import ROOT, SCENARIO_ROOT

from .recall_rsi import RecallCase
from .retrieval import Evidence, TaskContext
from .v2 import from_card

_REPOSITORIES = {
    "astropy": "astropy/astropy",
    "matplotlib": "matplotlib/matplotlib",
    "pandas": "pandas-dev/pandas",
    "pylint": "pylint-dev/pylint",
    "pytest": "pytest-dev/pytest",
    "scikit-learn": "scikit-learn/scikit-learn",
    "sphinx": "sphinx-doc/sphinx",
    "xarray": "pydata/xarray",
}
_EXCERPT_BYTES = 16_384


@dataclass(frozen=True)
class _Label:
    repo: str
    task: str
    task_sha256: str
    quote: str
    applicable: tuple[str, ...] = ()
    # If present, only these independently adjudicated negatives enter the bank.
    inapplicable: tuple[str, ...] = ()


# Applicable means the earlier card gives a concrete check for this public task.
# More candidates in a positive bank remain unjudged. No rank or T score creates labels.
_DEVELOPMENT = (
    # The cited earlier fix documents why tuple formatting preserves singleton syntax.
    _Label("sphinx", "rel-9364",
           "ad21ce170ba2dd68f2eb2f5a7e825478b0f3b930f1f797e9a7e8d0ec1a9fd092",
           "This is a followup to #7964 which has been addressed in #8265.", ("exp-8265",)),
    # An autodoc annotation-identity rule does not govern relative SVG links.
    _Label("sphinx", "exp-10614",
           "4f213708de53136b8b0afef8c08b6eda9e460514d1807fbe1dd1cdcf1baf2f16",
           "the links lead to a 404 page.", inapplicable=("exp-8627",)),
    # The follow-up reuses validation without changing DataFrame metadata.
    _Label("scikit-learn", "seq-26300",
           "7d1c8b46d72c0ceda4e6a8c8a04de21427188cd11fa375b80b7e212814995770",
           "Follow up to #https://github.com/scikit-learn/scikit-learn/pull/25102", ("seq-25102",)),
    # Keep internal numerical work independent of the public container wrapper.
    _Label("scikit-learn", "seq-25365",
           "e9a09913421433ac337ea9d97ee083182e4936d9b4dc6d289d647d1096b3250b",
           'What\'s happening is that `X_embedded` returns a Pandas array under `set_output` API',
           ("seq-25500",)),
    # A debugger deferring teardown still has to honor declarative unittest skips.
    _Label("pytest", "seq-10081",
           "2079270464b4deb43540444d99a3f38b38d2b112a219cda63b6f2726acb6fef9",
           "unittest.TestCase.tearDown executed for classes marked with `unittest.skip`",
           ("seq-7236",)),
    # Resolved groups must agree across iteration and operations such as ngroup.
    _Label("pandas", "large-test-all-methods",
           "2a6e62168943fdae8837bb9223aa5be868af79d82d1cc5b0879fbe2d965487f5",
           "numbers given to the groups match the order in which the groups", ("large-test-info",)),
)

_VALIDATION = (
    # The next task extends Quantity's existing conditional ufunc fallback.
    _Label("astropy", "seq-14500",
           "f884908905402bf6dc5bfa287ba418213715f8e65ea01fc7f445593830699126",
           "PR #13977 allowed `Quantity.__array_ufunc__` to return `NotImplemented`",
           ("seq-13977",)),
    # The cited binary fix supplies the missing-vs-present mask distinction.
    _Label("astropy", "seq-15082",
           "3b3c9641e6ea18f669de544700a80a00aaee398db47b298a96da8732221782ff",
           "should be collapsible", ("seq-14995",)),
    # Scoped negatives: neither the RST layout nor QDP casing card covers CDS units.
    _Label("astropy", "seq-14369",
           "c0b434c7e0de7fd5e47375840b8b5f426d931b8ebb1614a510bc4d90cef1be2e",
           "Specifically the order of the division seems to be jumbled.",
           inapplicable=("seq-14182", "seq-14365")),
    # Keep path and basename exclusions distinct through recursive discovery.
    _Label("pylint", "seq-7080",
           "712fddb822423daccc67de47429be436be328ea1b5bb1960e82bd0b568f5dcf7",
           "`--recursive=y` ignores `ignore-paths`", ("seq-6528",)),
    # Scoped negatives: the CLI argument cards do not constrain a cgroup worker floor.
    _Label("pylint", "seq-6903",
           "1e70d6c068a12178431d22aef180e22489f97a28f32337f8a0f3867dd9d06760",
           "The calculated number should never be 0.", inapplicable=("seq-6386", "seq-6506")),
    # A colorbar observing replaced normalization should only see final limits.
    _Label("matplotlib", "seq-25498",
           "35d5ac2999944b49ec166f5f3d6362af08919756763c59a5b8f0f8580cfca10e",
           "How can I update a colorbar, after I changed the norm instance of the colorbar?",
           ("seq-25079",)),
    # The BoundaryNorm cursor precision card does not govern bar coordinates.
    _Label("matplotlib", "seq-23687",
           "16de9aaed605a3b319f6d379fa1e797d5ceff0439650e420a03b9b12afb1272a",
           "have NaNs at the extremities, no bar is displayed.", inapplicable=("seq-22835",)),
    # The cited where fix distinguishes operand attributes from coordinate attributes.
    _Label("xarray", "rel-7220",
           "0bbe428b64aa59e096d4ffe8272a1664327899ed4c8cd3b2b3b1eded2297a5cb",
           "Coordinate attributes should be preserved.", ("exp-6461",)),
)


def _public_context(label: _Label, lineage: dict) -> TaskContext:
    scenario = ROOT / SCENARIO_ROOT / lineage["scenario_id"]
    relative = f"public/coding_tasks/{label.task}.md"
    raw = (scenario / relative).read_bytes()
    if sha256(raw).hexdigest() != label.task_sha256 or label.quote not in raw.decode("utf-8"):
        raise ValueError(f"public calibration task changed: {label.repo}/{label.task}")
    manifest = yaml.safe_load((scenario / "scenario.yaml").read_bytes())
    task = next(row for row in manifest["coding_tasks"] if row["coding_task_id"] == label.task)
    if task["position"] != lineage["position"] or task["specification_path"] != relative:
        raise ValueError(f"public calibration identity changed: {label.repo}/{label.task}")
    # Retain verbatim task text in its original order, including long Pandas specs.
    # The boundaries are mechanical; the known relevant quotes do not drive excerpting.
    parts = []
    while raw:
        part = raw[:_EXCERPT_BYTES].decode("utf-8", errors="ignore")
        parts.append(part)
        raw = raw[len(part.encode("utf-8")):]
    evidence = tuple(
        Evidence(f"public-issue-{index}", "documentation", relative, part)
        for index, part in enumerate(parts[1:], start=2)
        if part.strip()
    )
    return TaskContext(_REPOSITORIES[label.repo], label.task, task["repository_source"]["revision"],
                       parts[0], evidence)


def _case(label: _Label) -> RecallCase:
    bank, lineage = load_history(label.repo, "codex", label.task)
    context = _public_context(label, lineage)
    labelled = {*label.applicable, *label.inapplicable}
    available = {card.source_task_id for card in bank}
    if not labelled <= available:
        raise ValueError(f"sealed calibration card missing: {label.repo}/{label.task}")
    converted = {card.memory_id: from_card(card, context.repository, "repository") for card in bank
                 if not label.inapplicable or card.source_task_id in labelled}
    records = tuple(converted.values())
    selected = lineage["historical_selected_ids"]
    delivered = None
    if selected and len(selected) == lineage["historical_delivered_count"] and set(selected) <= converted.keys():
        delivered = tuple(converted[memory_id].memory_id for memory_id in selected)
    return RecallCase(
        context=context,
        records=records,
        applicable=frozenset(row.memory_id for row in records
                             if row.source.task_id in label.applicable),
        inapplicable=frozenset(row.memory_id for row in records
                               if row.source.task_id in label.inapplicable),
        historical_delivery=delivered,
    )


def load_calibration() -> tuple[tuple[RecallCase, ...], tuple[RecallCase, ...]]:
    """Load public labels and their exact chronological banks, with no provider calls."""
    return tuple(map(_case, _DEVELOPMENT)), tuple(map(_case, _VALIDATION))
