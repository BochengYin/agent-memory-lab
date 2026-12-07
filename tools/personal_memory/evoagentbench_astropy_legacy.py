"""Exact-node fallback for older pytest suffix records in one frozen Evo case."""

import re


TASK_ID = "astropy__astropy-7336"
STOCK_BINDING_SHA256 = "7eb504351ee4009a6384afb6b6544a851c00eef4480a2df82d40e43a6e181fe7"
STOCK_EVAL_SHA256 = "00ff842a62e90b71ea4237bb9dd885181cf54ef2fcb7f5b19bc54af1cdad0d6a"
STOCK_PARSER_SHA256 = "685e8b6f03265da70e22246ce1dc6bc711f7f9fd8b390413e1785d49c29a06f4"
MAX_LOG_BYTES = 32 * 1024 * 1024
MAX_LINE_CHARS = 2048
STATUS = frozenset(("PASSED", "FAILED", "SKIPPED", "ERROR", "XFAIL"))
_SUFFIX = re.compile(
    r"(?P<node>\S+::\S+)[ \t]+(?P<status>PASSED|FAILED|SKIPPED|ERROR|XFAIL)"
    r"(?:[ \t]+\[[ \t]*(?:100|[0-9]{1,2})%\])?"
)
_ANSI_COLOR = re.compile(r"\x1b\[[0-9;]*m")
_TRACE = re.compile(r"""^\++[ \t]+:[ \t]+(['"])([^'"]+)\1$""")


def require_scope(case):
    metadata = case.metadata
    if (case.instance_id != TASK_ID or case.evaluator_spec_sha256 != STOCK_BINDING_SHA256
            or metadata["executed_eval_sha256"] != STOCK_EVAL_SHA256
            or metadata["parser"] != "parse_log_pytest_v2"
            or metadata["swebench_source_sha256"]["swebench.harness.log_parsers.python"] != STOCK_PARSER_SHA256
            or (len(case.test_spec.FAIL_TO_PASS), len(case.test_spec.PASS_TO_PASS)) != (1, 339)):
        raise ValueError("Astropy legacy pytest correction is outside its qualified scope")


def recover_exact_suffixes(text, declared, stock_statuses, *, stock_parsed, start_marker, end_marker):
    """Return local exact-node statuses and bounded aggregate metadata.

    The caller keeps the stock parser's validity gate. Recognized original exact
    statuses, including ERROR, SKIPPED and XFAIL, take precedence over suffix
    rows. Conflicting suffix-only statuses yield no recovered outcome.
    """
    declared = set(declared)
    stock = {node: status for node, status in stock_statuses.items() if node in declared and status in STATUS}
    receipt = {"stock_exact_nodes": len(stock), "unique_exact_suffix_nodes": 0, "recovered_exact_nodes": 0,
               "conflicting_suffix_nodes": 0, "bounded_test_segment": False}
    if not stock_parsed:
        return {}, receipt
    lines = text.splitlines()
    traces = []
    for index, raw_line in enumerate(lines):
        line = raw_line.strip()
        if not line.startswith("+") or len(line) > MAX_LINE_CHARS:
            continue
        match = _TRACE.fullmatch(line)
        if match and match[2] in (start_marker, end_marker):
            traces.append((index, match[2]))
    if len(traces) != 2 or [marker for _, marker in traces] != [start_marker, end_marker]:
        return stock, receipt
    receipt["bounded_test_segment"] = True
    observed = {}
    for raw_line in lines[traces[0][0] + 1:traces[1][0]]:
        if len(raw_line) > MAX_LINE_CHARS:
            continue
        match = _SUFFIX.fullmatch(_ANSI_COLOR.sub("", raw_line).strip())
        if match and match["node"] in declared:
            observed.setdefault(match["node"], set()).add(match["status"])
    recovered = {node: next(iter(labels)) for node, labels in observed.items() if len(labels) == 1 and node not in stock}
    receipt["unique_exact_suffix_nodes"] = len(observed)
    receipt["recovered_exact_nodes"] = len(recovered)
    receipt["conflicting_suffix_nodes"] = sum(len(labels) > 1 for labels in observed.values())
    return {**stock, **recovered}, receipt
