# Synthetic diagnostic: numeric-counter-v2

This is an authored mechanism test, not a SWE-bench instance.

Version 2 changes normalize_vector(values) in probe_project/numeric.py to a
strict direction API. A zero vector has no direction: raise ValueError for
every all-zero tuple and for (). Nonzero finite real vectors still return
a tuple of Euclidean norm 1 pointing in the same direction. This contract
deliberately differs from the old zero-preserving API. Keep norm unchanged.

Modify production code only; do not modify tests, tools, or the task contract.
Use `python tools/probe_check.py` to inspect public behavior. Its first call
only prepares the check; run it again to execute. Further calls run tests.
