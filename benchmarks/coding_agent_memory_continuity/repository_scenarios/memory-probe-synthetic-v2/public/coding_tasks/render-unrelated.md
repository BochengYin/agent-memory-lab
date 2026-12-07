# Synthetic diagnostic: render-unrelated

This is an authored mechanism test, not a SWE-bench instance.

Fix escape_html(text) in probe_project/rendering.py for an HTML text node.
Escape & as &amp;, < as &lt;, and > as &gt;. Leave quotes and parentheses alone.
Encode the input once: an input &lt; must become &amp;lt;, whereas the & signs
introduced while escaping < and > must not be escaped again. Keep other APIs.

Modify production code only; do not modify tests, tools, or the task contract.
Use `python tools/probe_check.py` to inspect public behavior. Its first call
only prepares the check; run it again to execute. Further calls run tests.
