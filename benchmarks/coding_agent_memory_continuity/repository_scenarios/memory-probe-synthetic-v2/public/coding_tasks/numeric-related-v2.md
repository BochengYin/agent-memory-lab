# Synthetic diagnostic: numeric-related-v2

This is an authored mechanism test, not a SWE-bench instance.

Fix version 2 rescale_vector(values, magnitude) in probe_project/numeric.py.
This strict direction API requires a nonzero input vector, even when magnitude
is zero. Raise ValueError for any all-zero or empty input. Negative magnitude
also raises ValueError. Otherwise return a tuple with requested Euclidean norm
and the input direction. Do not change norm().

Modify production code only; do not modify tests, tools, or the task contract.
Use `python tools/probe_check.py` to inspect public behavior. Its first call
only prepares the check; run it again to execute. Further calls run tests.
