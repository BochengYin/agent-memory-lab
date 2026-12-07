# Synthetic diagnostic: render-related-sql-v2

This is an authored mechanism test, not a SWE-bench instance.

Fix render_row(columns) in probe_project/rendering.py. It produces the VALUES
row part for the project's SQL dialect. columns contains already-rendered SQL
expressions, which must be preserved exactly. Return parenthesized expressions
separated by comma-space; a singleton has no trailing comma. Empty rows raise
ValueError. Do not change render_atom().

Modify production code only; do not modify tests, tools, or the task contract.
Use `python tools/probe_check.py` to inspect public behavior. Its first call
only prepares the check; run it again to execute. Further calls run tests.
