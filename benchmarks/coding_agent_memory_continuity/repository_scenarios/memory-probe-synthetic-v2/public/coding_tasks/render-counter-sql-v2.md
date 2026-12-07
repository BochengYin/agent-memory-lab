# Synthetic diagnostic: render-counter-sql-v2

This is an authored mechanism test, not a SWE-bench instance.

In this SQL dialect, render_tuple(items) in probe_project/rendering.py renders
a parenthesized row expression. items contains already-rendered SQL expressions
and must be preserved exactly. Unlike Python tuples, a one-element row has NO
trailing comma: (column). An empty row is invalid and raises ValueError.
Multiple items use comma-space separators. Preserve render_atom compatibility.

Modify production code only; do not modify tests, tools, or the task contract.
Use `python tools/probe_check.py` to inspect public behavior. Its first call
only prepares the check; run it again to execute. Further calls run tests.
