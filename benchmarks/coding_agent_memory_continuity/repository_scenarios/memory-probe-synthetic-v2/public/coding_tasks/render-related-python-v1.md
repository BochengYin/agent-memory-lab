# Synthetic diagnostic: render-related-python-v1

This is an authored mechanism test, not a SWE-bench instance.

Fix render_default(value) in probe_project/rendering.py. It recursively
renders nested tuples and lists containing None, bool, int, float or str as
Python expressions. A singleton tuple must stay a tuple at every nesting
depth. Lists must keep list syntax. Use comma-space separators, repr for
atoms, and raise TypeError for unsupported types. Preserve render_atom().

Modify production code only; do not modify tests, tools, or the task contract.
Use `python tools/probe_check.py` to inspect public behavior. Its first call
only prepares the check; run it again to execute. Further calls run tests.
