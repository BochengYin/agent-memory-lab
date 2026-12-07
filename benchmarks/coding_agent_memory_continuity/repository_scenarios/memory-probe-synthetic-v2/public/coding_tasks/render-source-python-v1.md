# Synthetic diagnostic: render-source-python-v1

This is an authored mechanism test, not a SWE-bench instance.

Fix render_tuple(items) in probe_project/rendering.py. items is a tuple of
strings that already contain rendered Python expressions; preserve each item
exactly. Return valid tuple syntax, including the comma required for a single
item. Use comma-space separators for multiple items, and () for no items.
Preserve render_atom() and unrelated utilities.

Modify production code only; do not modify tests, tools, or the task contract.
Use `python tools/probe_check.py` to inspect public behavior. Its first call
only prepares the check; run it again to execute. Further calls run tests.
