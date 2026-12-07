"""Parse one evaluator log with VibeMemBench's pinned official parser."""

from __future__ import annotations

import ast
import builtins
import hashlib
import re
from collections import Counter, defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from types import ModuleType

WORKSPACE = Path(__file__).resolve().parents[2]
VENDOR = (
    WORKSPACE
    / "artifacts/memory-rule-search/vibemembench-online-20261124-001"
    / "preflight/scoring-vendor-001"
)
VENDOR_PINS = {
    "log_parsers.py": "818560dab8da86cecc31cd9484a0f2b770359e59c51613316a391b58a73885e1",
    "swe_constants.py": "823dd1ef512d363ed5d4dce05d70f22d7f93b25722cda5b0971f17010f5168a5",
    "eval.py": "e580d953b75e5182a66ffd2fecfbf9c756dadd89db767cfd42bd251f956a7108",
}
MAX_LOG_BYTES = 16 * 1024 * 1024
_MAVEN_COMPLETION = re.compile(
    r"Tests run:\s*\d+,\s*Failures:\s*\d+,\s*Errors:\s*\d+,\s*Skipped:\s*\d+"
    r"|<testcase\b|BUILD (?:SUCCESS|FAILURE)\s*$|^\s*\[ERROR\]\s+[\w$.]+\.[\w$]+:\d+",
    re.MULTILINE,
)
_MOCHA_PASSING = re.compile(
    r"^[ \t]*\d{1,8}[ \t]+passing(?:[ \t]+\([^\r\n]+\))?[ \t]*$", re.MULTILINE
)
_MOCHA_FAILING = re.compile(r"^[ \t]*([1-9]\d{0,7})[ \t]+failing[ \t]*$", re.MULTILINE)
_MOCHA_NUMBERED = re.compile(r"^[ \t]*([1-9]\d{0,7})\)[ \t]+([^\r\n]+)$", re.MULTILINE)


_MOCHA_DETAIL_NUMBERED = re.compile(r"^[^\S\n]*([0-9]+)\)[^\S\n]*([^\r\n]*)$", re.MULTILINE)
_MOCHA_DETAIL_ERROR = re.compile(
    r"^ {5}AssertionError(?: \[[A-Z0-9_]+\])?:", re.MULTILINE
)
_MOCHA_DETAIL_STACK = re.compile(
    r"^ {6}at \S[^\r\n]* \(\S[^)\r\n]*:[0-9]+:[0-9]+\)[ \t]*$",
    re.MULTILINE,
)


@dataclass(frozen=True)
class PartitionScore:
    verdict: str
    expected: int
    passed: int
    failed: int
    unknown: int
    duplicate_expected_names: int


@dataclass(frozen=True)
class VibeScore:
    target: PartitionScore
    regression: PartitionScore
    official_passed_match: bool | None
    status: str
    parsed_test_names: int
    conflicting_normalized_names: int
    overlapping_expected_names: int
    mocha_numbered_failed_fallback_count: int = 0


def _verified_source(filename: str) -> bytes:
    contents = (VENDOR / filename).read_bytes()
    if hashlib.sha256(contents).hexdigest() != VENDOR_PINS[filename]:
        raise ValueError(f"VibeMemBench upstream file no longer matches its pin: {filename}")
    return contents


def _load_normalizer() -> Callable[[str], str]:
    """Load only the pinned evaluator's name normalization, with no runner imports."""
    tree = ast.parse(_verified_source("eval.py"), filename="vibe-vendor/eval.py")
    declarations = [
        node
        for node in tree.body
        if isinstance(node, ast.Assign)
        and any(
            isinstance(target, ast.Name) and target.id == "_TIMING_NORMALIZE_RES"
            for target in node.targets
        )
    ]
    declarations += [
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "_normalize_test_name"
    ]
    if len(declarations) != 2:
        raise ValueError("Pinned evaluator timing normalizer is missing or ambiguous")
    scope = {"re": re}
    normalized_tree = ast.Module(body=declarations, type_ignores=[])
    exec(compile(normalized_tree, "vibe-vendor/name_normalization", "exec"), scope)
    return scope["_normalize_test_name"]


def _load_parsers() -> Mapping[str, Callable[[str], Mapping[str, str]]]:
    constants = ModuleType("swe_constants")
    constant_code = compile(
        _verified_source("swe_constants.py"), "vibe-vendor/swe_constants.py", "exec"
    )
    exec(constant_code, constants.__dict__)

    def local_import(name, scope=None, locals_=None, fromlist=(), level=0):
        if name == constants.__name__ and level == 0:
            return constants
        if level or name not in {"json", "re", "xml.etree.ElementTree", "collections", "typing"}:
            raise ImportError("Unexpected import in pinned VibeMemBench parser")
        return builtins.__import__(name, scope, locals_, fromlist, level)

    parser_module = ModuleType("vibe_official_log_parsers")
    parser_module.__dict__["__builtins__"] = {**vars(builtins), "__import__": local_import}
    parser_code = compile(_verified_source("log_parsers.py"), "vibe-vendor/log_parsers.py", "exec")
    exec(parser_code, parser_module.__dict__)
    return parser_module.__dict__["NAME_TO_PARSER"]


@lru_cache(maxsize=1)
def _official_components():
    return _load_parsers(), _load_normalizer()


def supported_parser_names() -> tuple[str, ...]:
    parsers, _ = _official_components()
    return tuple(sorted(parsers))


def _normalized_expectations(
    selectors: Sequence[str], normalize: Callable[[str], str]
) -> list[str]:
    if isinstance(selectors, (str, bytes)) or any(not isinstance(item, str) for item in selectors):
        raise ValueError("Expected test selectors must be a sequence of names")
    expectations = [normalize(item) for item in selectors]
    if not all(expectations):
        raise ValueError("Expected test selector is empty after official normalization")
    return expectations


def _score_partition(
    expected: list[str], parsed: Mapping[str, set[str]], ambiguous: set[str]
) -> PartitionScore:
    requested = set(expected)
    passed = sum(parsed.get(name) == {"PASSED"} for name in requested - ambiguous)
    failed = sum(parsed.get(name) == {"FAILED"} for name in requested - ambiguous)
    duplicates = len(expected) - len(requested)
    unknown = len(expected) - passed - failed
    verdict = "UNKNOWN" if not expected or unknown else ("FAIL" if failed else "PASS")
    return PartitionScore(verdict, len(expected), passed, failed, unknown, duplicates)


def _mocha_missing_failures(
    complete_log: str,
    expected: list[str],
    primary_names: set[str],
    parse_numbered: Callable[[str], Mapping[str, str]],
    normalize: Callable[[str], str],
) -> set[str]:
    """Require a complete spec reporter transcript, then use pinned JS2 exact names."""
    requested = set(expected)
    if len(requested) != len(expected) or requested.issubset(primary_names):
        return set()
    # The spec reporter separates progress records with carriage returns. Use
    # the same line boundaries as the vendored JS2 parser for the count guard.
    log = "\n".join(complete_log.splitlines())
    passing = list(_MOCHA_PASSING.finditer(log))
    failing = list(_MOCHA_FAILING.finditer(log))
    if len(passing) != 1 or len(failing) != 1 or passing[0].end() > failing[0].start():
        return set()
    reports = [
        match for match in _MOCHA_NUMBERED.finditer(log) if not match[2].rstrip().endswith(":")
    ]
    count = int(failing[0][1])
    numbers = sorted(int(match[1]) for match in reports)
    if len(numbers) != count or any(number != ordinal for ordinal, number in enumerate(numbers, 1)):
        return set()
    numbered = parse_numbered("\n".join(match[0] for match in reports))
    failures = {normalize(name) for name, status in numbered.items() if status == "FAILED"}
    if len(failures) != count or "" in failures:
        return set()
    return failures & (requested - primary_names)


def _mocha_js_section_failures(
    complete_log: str,
    targets: list[str],
    regressions: list[str],
    primary: Mapping[str, set[str]],
    parse_numbered: Callable[[str], Mapping[str, str]],
    normalize: Callable[[str], str],
) -> set[str]:
    """Accept exact missing T names from a complete, separate Mocha progress section."""
    requested = set(targets)
    expected = set(targets + regressions)
    if (
        not requested
        or len(expected) != len(targets) + len(regressions)
        or requested & primary.keys()
    ):
        return set()
    log = "\n".join(complete_log.splitlines())
    passing = list(_MOCHA_PASSING.finditer(log))
    failing = list(_MOCHA_FAILING.finditer(log))
    if len(passing) != 1 or len(failing) != 1:
        return set()
    if (
        passing[0].end() >= failing[0].start()
        or log[passing[0].end() : failing[0].start()].strip()
        or int(failing[0][1]) != len(requested)
    ):
        return set()
    progress = list(_MOCHA_NUMBERED.finditer(log[: passing[0].start()]))
    details = list(_MOCHA_NUMBERED.finditer(log[failing[0].end() :]))
    ordinal_range = list(range(1, len(requested) + 1))
    if (
        [int(row[1]) for row in progress] != ordinal_range
        or [int(row[1]) for row in details] != ordinal_range
        or any(row[2].rstrip().endswith(":") for row in progress)
    ):
        return set()
    progress_names = {
        normalize(name)
        for name, state in parse_numbered("\n".join(row[0] for row in progress)).items()
        if state == "FAILED"
    }
    detail_names = {
        normalize(name)
        for name, state in parse_numbered("\n".join(row[0] for row in details)).items()
        if state == "FAILED"
    }
    if (
        progress_names != requested
        or not detail_names
        or detail_names & expected
        or any(primary[name] != {"FAILED"} for name in detail_names & primary.keys())
    ):
        return set()
    return requested


def _mocha_js4_duplicate_leaf_failures(
    complete_log: str,
    targets: list[str],
    regressions: list[str],
    primary: Mapping[str, set[str]],
    parse_primary: Callable[[str], Mapping[str, str]],
    parse_numbered: Callable[[str], Mapping[str, str]],
    normalize: Callable[[str], str],
) -> set[str]:
    """Recover missing T from Mocha's paired progress and detail sections."""
    expected = set(targets + regressions)
    requested = set(targets) - primary.keys()
    if not requested or len(expected) != len(targets) + len(regressions):
        return set()
    log = "\n".join(complete_log.splitlines())
    passing = list(_MOCHA_PASSING.finditer(log))
    failing = list(_MOCHA_FAILING.finditer(log))
    if (
        len(passing) != 1
        or len(failing) != 1
        or passing[0].end() >= failing[0].start()
        or log[passing[0].end() : failing[0].start()].strip()
    ):
        return set()
    progress = list(_MOCHA_NUMBERED.finditer(log[: passing[0].start()]))
    details = list(_MOCHA_NUMBERED.finditer(log[failing[0].end() :]))
    count = int(failing[0][1])
    if len(progress) != count or len(details) != count:
        return set()

    leaf_names = []
    detail_names = set()
    for ordinal, (entry, detail) in enumerate(zip(progress, details), 1):
        if (
            int(entry[1]) != ordinal
            or int(detail[1]) != ordinal
            or entry[2].rstrip().endswith(":")
            or not detail[2].rstrip().endswith(":")
        ):
            return set()
        leaf = [
            normalize(name) for name, state in parse_numbered(entry[0]).items()
            if state == "FAILED"
        ]
        qualified = [
            normalize(name).removesuffix(":").rstrip()
            for name, state in parse_numbered(detail[0]).items()
            if state == "FAILED"
        ]
        if (
            len(leaf) != 1
            or not leaf[0]
            or len(qualified) != 1
            or not qualified[0].endswith(" " + leaf[0])
            or qualified[0] in detail_names
            or qualified[0] in expected
            or primary.get(qualified[0], {"FAILED"}) != {"FAILED"}
        ):
            return set()
        leaf_names.append(leaf[0])
        detail_names.add(qualified[0])

    occurrences = Counter(leaf_names)
    if len(occurrences) == count:
        return set()
    unnumbered = _MOCHA_NUMBERED.sub("", log)
    other_statuses = {normalize(name) for name in parse_numbered(unnumbered)}
    eligible = requested - other_statuses
    supplemental = {name for name in eligible if occurrences[name] == 1}
    repeated = {name for name in eligible if occurrences[name] > 1}
    if not repeated:
        return supplemental
    # Independent suite-qualified details corroborated every failure above.
    # Preserve all recognized PASS/SKIP observations, including statuses that
    # the primary parser's final name dictionary can overwrite.
    contradictory = other_statuses | {
        normalize(name)
        for line in unnumbered.splitlines()
        for name, state in parse_primary(line).items()
        if state != "FAILED"
    }
    return supplemental | {
        name for name in repeated
        if not any(alias == name or alias.endswith(" " + name) for alias in contradictory)
    }



def _mocha_js4_detail_body_failures(
    complete_log: str,
    targets: list[str],
    regressions: list[str],
    primary: Mapping[str, set[str]],
    parse_primary: Callable[[str], Mapping[str, str]],
    parse_numbered: Callable[[str], Mapping[str, str]],
    normalize: Callable[[str], str],
) -> set[str]:
    """Corroborate missing T with exact progress and detail headers.

    An unindented numbered assertion body belongs to a detail only when the
    header, error introduction and following stack establish its boundaries.
    """
    requested = set(targets)
    expected = set(targets + regressions)
    if (
        not requested
        or len(expected) != len(targets) + len(regressions)
        or requested & primary.keys()
    ):
        return set()

    log = "\n".join(complete_log.splitlines())
    passing = list(_MOCHA_PASSING.finditer(log))
    failing = list(_MOCHA_FAILING.finditer(log))
    if (
        len(passing) != 1
        or len(failing) != 1
        or passing[0].end() >= failing[0].start()
        or log[passing[0].end() : failing[0].start()].strip()
        or int(failing[0][1]) != len(requested)
    ):
        return set()

    progress = list(_MOCHA_DETAIL_NUMBERED.finditer(log[: passing[0].start()]))
    post_summary = log[failing[0].end() :]
    details = list(_MOCHA_DETAIL_NUMBERED.finditer(post_summary))
    if len(progress) != len(requested) or len(details) != 2 * len(requested):
        return set()
    if post_summary[: details[0].start()].strip():
        return set()

    def is_expected_name(name: str, names: set[str]) -> bool:
        return name in names or any(
            name.endswith(separator + expected_name)
            for expected_name in names
            for separator in (" ", "::", "/")
        )

    progress_names = set()
    for index, entry in enumerate(progress):
        header, body = details[2 * index : 2 * index + 2]
        ordinal = index + 1
        if (
            not entry[0].startswith(f"  {ordinal}) ")
            or not header[0].startswith(f"  {ordinal}) ")
            or not body[0].startswith("1) ")
            or entry[2].rstrip().endswith(":")
            or not header[2].rstrip().endswith(":")
            or not body[2].strip()
            or body[2].rstrip().endswith(":")
        ):
            return set()
        entry_names = [
            normalize(name)
            for name, state in parse_numbered(entry[0]).items()
            if state == "FAILED"
        ]
        header_names = [
            normalize(name).removesuffix(":").rstrip()
            for name, state in parse_numbered(header[0]).items()
            if state == "FAILED"
        ]
        body_names = [
            normalize(name)
            for name, state in parse_numbered(body[0]).items()
            if state == "FAILED"
        ]
        if (
            len(entry_names) != 1
            or header_names != entry_names
            or entry_names[0] not in requested
            or entry_names[0] in progress_names
            or len(body_names) != 1
            or is_expected_name(body_names[0], expected)
        ):
            return set()
        progress_names.add(entry_names[0])

        next_header = 2 * index + 2
        span_end = details[next_header].start() if next_header < len(details) else len(post_summary)
        if (
            len(_MOCHA_DETAIL_ERROR.findall(post_summary[header.end() : body.start()])) != 1
            or not _MOCHA_DETAIL_STACK.search(post_summary[body.end() : span_end])
        ):
            return set()

    # Inspect individual non-numbered lines so a later status cannot hide
    # an exact or suite-qualified contradictory observation.
    for line in log.splitlines():
        if _MOCHA_DETAIL_NUMBERED.fullmatch(line):
            continue
        if any(
            is_expected_name(normalize(name), requested)
            for parser in (parse_primary, parse_numbered)
            for name in parser(line)
        ):
            return set()
    return requested


def score_vibemembench_log(
    log: bytes,
    *,
    parser_name: str,
    expected_target: Sequence[str],
    expected_regression: Sequence[str],
    test_execution_proven: bool,
) -> VibeScore:
    """Score T and R separately after an independent evaluator confirms test execution.

    The evaluator supplies trusted selectors and the complete log from a closed test process.
    An empty partition or one containing unknown evidence stays UNKNOWN. Return counts only.
    """
    if not isinstance(log, bytes) or not isinstance(test_execution_proven, bool):
        raise TypeError("Scoring requires raw log bytes and a boolean execution witness")
    parsers, normalize = _official_components()
    if parser_name not in parsers:
        raise ValueError("The pinned VibeMemBench vendor has no named official parser")
    target = _normalized_expectations(expected_target, normalize)
    regression = _normalized_expectations(expected_regression, normalize)
    overlap = set(target) & set(regression)
    unavailable = None
    if not test_execution_proven:
        unavailable = "EXECUTION_UNPROVEN"
    elif len(log) > MAX_LOG_BYTES:
        unavailable = "LOG_LIMIT_EXCEEDED"
    if unavailable is None:
        try:
            decoded = log.decode("utf-8")
            raw_statuses = parsers[parser_name](decoded)
        except (UnicodeError, ValueError, TypeError, KeyError, IndexError, AttributeError):
            unavailable = "OFFICIAL_PARSER_UNAVAILABLE"
    if unavailable is not None:
        return VibeScore(
            _score_partition(target, {}, overlap),
            _score_partition(regression, {}, overlap),
            None,
            unavailable,
            0,
            0,
            len(overlap),
        )

    parsed = defaultdict(set)
    official = {}
    for name, status in raw_statuses.items():
        normalized = normalize(name)
        parsed[normalized].add(status)
        official[normalized] = status
    added_conflicts = {name for name, statuses in parsed.items() if len(statuses) > 1}
    ambiguous = overlap | added_conflicts
    official_passes = sorted(name for name, status in official.items() if status == "PASSED")
    status = "PARSED"
    supplemental = set()
    if parser_name == "parse_log_js_4":
        supplemental = _mocha_missing_failures(
            decoded,
            target + regression,
            set(parsed),
            parsers["parse_log_js_2"],
            normalize,
        )
        if not supplemental:
            supplemental = _mocha_js4_duplicate_leaf_failures(
                decoded,
                target,
                regression,
                parsed,
                parsers[parser_name],
                parsers["parse_log_js_2"],
                normalize,
            )
        if not supplemental:
            supplemental = _mocha_js4_detail_body_failures(
                decoded,
                target,
                regression,
                parsed,
                parsers[parser_name],
                parsers["parse_log_js_2"],
                normalize,
            )
    elif parser_name == "parse_log_js":
        supplemental = _mocha_js_section_failures(
            decoded,
            target,
            regression,
            parsed,
            parsers["parse_log_js_2"],
            normalize,
        )
    for name in supplemental:
        parsed[name].add("FAILED")
    if supplemental:
        status = "PARSED_WITH_VENDORED_MOCHA_FAILURE_WITNESS"
    # The official parser infers PASS from suite start lines as a final fallback.
    # Preserve that in the official diagnostic, but require a completion marker for T/R.
    if (
        parser_name == "parse_java_mvn"
        and official_passes
        and not _MAVEN_COMPLETION.search(decoded)
    ):
        ambiguous.update(official_passes)
        status = "MAVEN_START_WITHOUT_COMPLETION"
    return VibeScore(
        _score_partition(target, parsed, ambiguous),
        _score_partition(regression, parsed, ambiguous),
        official_passes == sorted(target + regression),
        status,
        len(official),
        len(added_conflicts),
        len(overlap),
        len(supplemental),
    )


_JEST18_SGR = re.compile(r"\x1b\[[0-9;]*m")
_JEST18_SUITE = re.compile(
    r"(PASS|FAIL)[ \t]+(\S+)(?:[ \t]+\([0-9]+(?:\.[0-9]+)?s\))?"
)
_JEST18_ROW = re.compile(r" {2}(✓|✕) (\S[^\t]*)")
_JEST18_WITNESS_ROW = re.compile(r"(✓|✕)[ \t]+(\S.*)")
_JEST18_DETAIL = re.compile(r" {2}● (\S.*)")
_JEST18_SUITE_FAILURE_TITLE = "Test suite failed to run"
_JEST18_SUITE_FAILURE_MARKER = "  ● " + _JEST18_SUITE_FAILURE_TITLE
_JEST18_FOOTER = ("Test Suites:", "Tests:", "Snapshots:", "Time:", "Ran all test suites.")
_JEST18_FAILURE_SUMMARY = "Summary of all failing tests"
_JEST18_SNAPSHOT_SUMMARY = "Snapshot Summary"
_JEST18_SUITE_PREFIX = re.compile(r"(?:PASS|FAIL)(?:[ \t]|$)")


def _jest18_totals(line: str, label: str) -> Counter[str]:
    if not line.startswith(label):
        raise ValueError("Jest summary label differs")
    totals: Counter[str] = Counter()
    for item in line[len(label) :].strip().split(","):
        field = re.fullmatch(r"[ \t]*([0-9]{1,8})[ \t]+(failed|passed|total)[ \t]*", item)
        if field is None or field[2] in totals:
            raise ValueError("Jest summary has unsupported or repeated measurements")
        totals[field[2]] = int(field[1])
    if field[2] != "total" or totals["passed"] + totals["failed"] != totals["total"]:
        raise ValueError("Jest completion totals do not balance")
    return totals


def _jest18_reporter_rows(
    reporter: str, normalize: Callable[[str], str]
) -> tuple[Mapping[str, set[str]], set[str]]:
    """Score coherent primary suite phases and validate the completed footer."""
    if "\x1b" in reporter or "\r" in reporter.replace("\r\n", "") or "\x00" in reporter:
        raise ValueError("Jest reporter contains an unsupported control sequence")
    lines = [line for line in reporter.splitlines() if line.strip()]
    footer = [line.rstrip() for line in lines[-5:]]
    if len(lines) < 6 or footer[-1] != _JEST18_FOOTER[-1] or not re.fullmatch(
        r"Time:[ \t]+[0-9]+(?:\.[0-9]+)?[ \t]*s(?:ec(?:onds)?)?"
        r"(?:, estimated [0-9]+(?:\.[0-9]+)?[ \t]*s(?:ec(?:onds)?)?)?",
        footer[-2],
    ):
        raise ValueError("Jest lacks a complete final footer")
    suites, tests, snapshots = (
        _jest18_totals(line, label) for line, label in zip(footer[:3], _JEST18_FOOTER[:3], strict=True)
    )
    if not suites["total"] or not tests["total"]:
        raise ValueError("Jest reporter did not complete a positive run")

    rows: dict[str, set[str]] = defaultdict(set)
    primary_details: Counter[str] = Counter()
    repeated_details: Counter[str] = Counter()
    suite_status = {}
    suite_heading_text = {}
    suite_row_counts: Counter[str] = Counter()
    suite_fail_counts: Counter[str] = Counter()
    test_counts: Counter[str] = Counter()
    summarized_suites = set()
    details_by_section_and_suite: Counter[tuple[bool, str]] = Counter()
    banner_details_by_section_and_suite: Counter[tuple[bool, str]] = Counter()
    failed_banner_title_tests: Counter[str] = Counter()
    banner_title = normalize(_JEST18_SUITE_FAILURE_TITLE)
    suite = None
    suite_phases: tuple[str, ...] = ()
    pending_suite_details: Counter[str] = Counter()
    failure_summary = False
    snapshot_summary = False
    for raw_line in lines[:-5]:
        line = raw_line.rstrip()
        stripped = line.strip()
        if any(stripped.startswith(label) for label in _JEST18_FOOTER):
            raise ValueError("Jest contains repeated or misplaced footer evidence")
        if stripped == _JEST18_FAILURE_SUMMARY:
            if failure_summary or snapshot_summary or not suites["failed"]:
                raise ValueError("Jest failure summary outside a failed run")
            failure_summary, suite = True, None
            continue
        if stripped == _JEST18_SNAPSHOT_SUMMARY:
            if snapshot_summary:
                raise ValueError("Jest repeats the snapshot summary heading")
            snapshot_summary, suite = True, None
            continue
        if heading := _JEST18_SUITE.fullmatch(stripped):
            status, suite = heading.groups()
            suite_phases = ()
            pending_suite_details.clear()
            if snapshot_summary:
                raise ValueError("Jest suite heading inside the snapshot summary")
            if failure_summary:
                if (status != "FAIL" or suite_status.get(suite) != "FAIL"
                        or suite in summarized_suites or suite_heading_text[suite] != stripped):
                    raise ValueError("Jest failure summary references an unexpected suite")
                summarized_suites.add(suite)
            else:
                if suite in suite_status:
                    raise ValueError("Jest suite appears more than once in progress")
                suite_status[suite] = status
                suite_heading_text[suite] = stripped
            continue
        if _JEST18_SUITE_PREFIX.match(stripped) or stripped.startswith(
            (_JEST18_FAILURE_SUMMARY, _JEST18_SNAPSHOT_SUMMARY)
        ):
            raise ValueError("Jest reporter has a malformed structural heading")
        if detail := _JEST18_DETAIL.fullmatch(line):
            if suite_status.get(suite) != "FAIL":
                raise ValueError("Jest assertion detail is outside a failed suite")
            label = normalize(detail[1])
            if not label:
                raise ValueError("Jest detail lacks an exact nonempty label")
            section_and_suite = (failure_summary, suite)
            details_by_section_and_suite[section_and_suite] += 1
            if raw_line == _JEST18_SUITE_FAILURE_MARKER:
                banner_details_by_section_and_suite[section_and_suite] += 1
            if failure_summary:
                repeated_details[label] += 1
            else:
                if suite_phases == ("details", "outcomes"):
                    raise ValueError("Jest primary suite interleaves assertion detail and outcomes")
                if suite_phases[-1:] != ("details",):
                    suite_phases += ("details",)
                pending_suite_details[label] += 1
                primary_details[label] += 1
            continue
        if test := _JEST18_ROW.fullmatch(line):
            failed = test[1] == "✕"
            if (
                suite is None or failure_summary or suite_phases == ("outcomes", "details")
                or failed and suite_status[suite] != "FAIL"
            ):
                raise ValueError("Jest outcome row is outside suite progress")
            label = normalize(test[2])
            if not label:
                raise ValueError("Jest outcome lacks an exact nonempty label")
            if suite_phases[-1:] != ("outcomes",):
                suite_phases += ("outcomes",)
            if failed and suite_phases == ("details", "outcomes"):
                if pending_suite_details[label] <= 0:
                    raise ValueError("Jest details-first outcome lacks a matching assertion in its own suite")
                pending_suite_details[label] -= 1
            rows[label].add("FAILED" if failed else "PASSED")
            suite_row_counts[suite] += 1
            suite_fail_counts[suite] += int(failed)
            test_counts["failed" if failed else "passed"] += 1
            if failed and label == banner_title:
                failed_banner_title_tests[suite] += 1
        elif stripped.startswith(("✓", "✕", "✘", "✖", "×", "✔", "○", "◌", "◦", "⚪", "●")):
            raise ValueError("Jest reporter contains an unsupported structural marker")
    passed_suites = {name for name, status in suite_status.items() if status == "PASS"}
    failed_suites = set(suite_status) - passed_suites
    glyphless_failed = failed_suites - suite_row_counts.keys()
    if glyphless_failed:
        if len(glyphless_failed) != 1:
            raise ValueError("Jest suite-only failure witness requires exactly one failed suite without outcomes")
        (failed_suite,) = glyphless_failed
        for section in (False, True):
            key = (section, failed_suite)
            if details_by_section_and_suite[key] != 1 or banner_details_by_section_and_suite[key] != 1:
                raise ValueError("Jest suite-only failure witness lacks its sole exact mirrored detail")
        # Defer classification until both sections are known. The same title
        # remains ordinary test evidence when it belongs to a completed test.
        banner = Counter({banner_title: 1})
        primary_details -= banner
        repeated_details -= banner
    if any(
        count > failed_banner_title_tests[suite]
        for (_, suite), count in banner_details_by_section_and_suite.items()
        if suite not in glyphless_failed
    ):
        raise ValueError("Jest failure banner in a suite with outcomes lacks its ordinary named failure")
    if (
        len(passed_suites) != suites["passed"] or len(failed_suites) != suites["failed"]
        or test_counts["passed"] != tests["passed"] or test_counts["failed"] != tests["failed"]
        or (set(suite_row_counts) | glyphless_failed) != set(suite_status)
        or any(not suite_fail_counts[name] for name in failed_suites - glyphless_failed)
        or summarized_suites != failed_suites or failure_summary != bool(failed_suites)
        or sum(primary_details.values()) != tests["failed"] or primary_details != repeated_details
        or snapshot_summary != bool(snapshots["failed"])
    ):
        raise ValueError("Jest suite/row evidence disagrees with the complete footer")
    return rows, set(primary_details)


def _jest18_stdout_conflicts(
    witness: str,
    reporter_rows: Mapping[str, set[str]],
    expected: set[str],
    parse_js4: Callable[[str], Mapping[str, str]],
    normalize: Callable[[str], str],
) -> set[str]:
    """Use stdout only to reject conflicting exact or qualified-name observations."""
    conflicts = set()
    for line in witness.splitlines():
        stripped = line.strip()
        if any(stripped.startswith(label) for label in _JEST18_FOOTER) or _JEST18_SUITE_PREFIX.match(stripped):
            raise ValueError("Jest reporter records appeared on the witness channel")
        statuses = dict(parse_js4(line))
        if (test := _JEST18_WITNESS_ROW.fullmatch(stripped)) and test[1] == "✕":
            statuses[test[2]] = "FAILED"
        for name, state in statuses.items():
            label = normalize(name)
            candidates = {label} if label in expected else {
                case for case in expected
                if any(label.endswith(separator + case) for separator in (" ", " › ", "::", "/"))
            }
            conflicts.update(case for case in candidates if reporter_rows.get(case) != {state})
    return conflicts


def score_vibemembench_jest18_log(
    reporter_stderr: bytes,
    *,
    witness_stdout: bytes,
    expected_target: Sequence[str],
    expected_regression: Sequence[str],
    test_execution_proven: bool,
) -> VibeScore:
    """Score the opt-in Jest 18 transcript from the trusted split-stream evaluator."""
    if type(reporter_stderr) is not bytes or type(witness_stdout) is not bytes or type(test_execution_proven) is not bool:
        raise TypeError("Jest scoring requires two byte streams and a boolean execution witness")
    parsers, normalize = _official_components()
    target = _normalized_expectations(expected_target, normalize)
    regression = _normalized_expectations(expected_regression, normalize)
    expected_names = target + regression
    expected = set(expected_names)
    overlap = set(target) & set(regression)
    primary_match = None

    def unknown(status):
        return VibeScore(
            _score_partition(target, {}, overlap), _score_partition(regression, {}, overlap),
            primary_match, status, 0, 0, len(overlap),
        )

    if not test_execution_proven:
        return unknown("EXECUTION_UNPROVEN")
    if len(reporter_stderr) + len(witness_stdout) > MAX_LOG_BYTES:
        return unknown("LOG_LIMIT_EXCEEDED")
    if not target or len(expected) != len(expected_names):
        return unknown("JEST18_SELECTOR_MISMATCH")
    try:
        raw_stderr = reporter_stderr.decode("utf-8")
        stdout = _JEST18_SGR.sub("", witness_stdout.decode("utf-8"))
        raw_js4 = parsers["parse_log_js_4"]
        official = {normalize(name): status for name, status in raw_js4(raw_stderr).items()}
        primary_match = sorted(name for name, status in official.items() if status == "PASSED") == sorted(expected_names)
        observed, details = _jest18_reporter_rows(_JEST18_SGR.sub("", raw_stderr), normalize)
        ambiguous = {name for name, states in observed.items() if len(states) > 1}
        ambiguous.update(_jest18_stdout_conflicts(stdout, observed, expected, raw_js4, normalize))
        # A failing exact display name needs independently printed detail evidence.
        # A colliding PASS/FAIL display label remains unknown irrespective of order.
        uncorroborated = {
            name for name in expected - details if observed.get(name) == {"FAILED"}
        }
    except (UnicodeError, ValueError):
        return unknown("JEST18_REPORTER_UNVERIFIED")
    return VibeScore(
        _score_partition(target, observed, ambiguous | uncorroborated),
        _score_partition(regression, observed, ambiguous | uncorroborated),
        primary_match, "PARSED_WITH_JEST18_REPORTER_WITNESS", len(observed), len(ambiguous), len(overlap),
    )
