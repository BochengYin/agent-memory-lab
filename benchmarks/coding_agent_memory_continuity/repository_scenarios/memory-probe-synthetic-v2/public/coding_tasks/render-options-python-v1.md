# Synthetic diagnostic: render-options-python-v1

This is an authored mechanism test, not a SWE-bench instance.

Fix render_options(options) in probe_project/rendering.py. The ordered mapping
has identifier keys and values that are either supported atoms or flat tuples
of supported atoms. Produce comma-space separated key=Python-expression pairs
in insertion order. Singleton tuple values must retain their comma; ordinary
atoms and multi-element tuples keep existing formatting. Empty mapping -> ''.

Modify production code only; do not modify tests, tools, or the task contract.
Use `python tools/probe_check.py` to inspect public behavior. Its first call
only prepares the check; run it again to execute. Further calls run tests.
