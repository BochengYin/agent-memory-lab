# Synthetic diagnostic: numeric-related-v1

This is an authored mechanism test, not a SWE-bench instance.

Fix rescale_vector(values, magnitude) in probe_project/numeric.py. For a tuple
of finite real numbers, return a tuple pointing in the same direction with
Euclidean norm magnitude. magnitude is nonnegative; negative values raise
ValueError. A zero vector or empty tuple stays zero/empty, even for a positive
requested magnitude. Keep the existing validation and norm behavior.

Modify production code only; do not modify tests, tools, or the task contract.
Use `python tools/probe_check.py` to inspect public behavior. Its first call
only prepares the check; run it again to execute. Further calls run tests.
