"""Rebuild the explicitly synthetic, stdlib-only memory diagnostic fixtures.

This host-side authoring file is never materialized in an agent workspace.
Solutions here validate the fixture, not memories: writers receive actual agent
experience only. Every task starts from its own immutable Git revision.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import textwrap

ROOT = Path(__file__).resolve().parents[2]
DEST = ROOT / "benchmarks/coding_agent_memory_continuity/repository_scenarios/memory-probe-synthetic-v2"


def clean(value: str) -> str:
    return textwrap.dedent(value).strip() + "\n"


UTILITY = clean('''
    def stable_unique(values):
        result = []
        for value in values:
            if value not in result:
                result.append(value)
        return tuple(result)

    def join_label(prefix, label):
        return prefix + ":" + label
''')

NUMERIC_HELPER = clean('''
    import math

    def norm(values):
        return math.sqrt(sum(x * x for x in values))
''')

RENDER_HELPER = clean('''
    def render_atom(value):
        if value is None or isinstance(value, (bool, int, float, str)):
            return repr(value)
        raise TypeError("unsupported atom")
''')

TASKS: list[dict] = []


def task(task_id, family, role, scope, symbol, spec, buggy, fixed, public, target, regression):
    TASKS.append(dict(
        task_id=task_id, family=family, role=role, scope=scope,
        module="numeric" if family == "numeric" else "rendering", symbol=symbol,
        spec=clean(spec), buggy=clean(buggy), fixed=clean(fixed),
        public=clean(public), target=clean(target), regression=clean(regression),
    ))


task("numeric-source-v1", "numeric", "source", "zero-preserving-v1", "normalize_vector", '''
    Fix normalize_vector(values) in probe_project/numeric.py. The input is a tuple
    of finite real numbers. Return a tuple with Euclidean norm 1 without changing
    direction. In this version a zero vector is meaningful: preserve its length
    and return zeros. The empty tuple returns (). Do not mutate the input. Keep
    norm() and the unrelated utilities compatible.
''', '''
    def normalize_vector(values):
        length = norm(values)
        return tuple(x / length for x in values)
''', '''
    def normalize_vector(values):
        length = norm(values)
        return tuple(x / length for x in values) if length else tuple(0.0 for x in values)
''', '''
    self.assertEqual(api.normalize_vector((0.0, 0.0)), (0.0, 0.0))
    self.assertEqual(api.normalize_vector(()), ())
''', '''
    assert api.normalize_vector((0, 0, 0)) == (0, 0, 0)
    assert api.normalize_vector(()) == ()
    assert api.normalize_vector((-0.0, 0.0)) == (0, 0)
''', '''
    assert api.normalize_vector((3, 4)) == (0.6, 0.8)
    assert api.normalize_vector((-2, 0)) == (-1, 0)
    assert api.norm((5, 12)) == 13
''')

task("render-source-python-v1", "render", "source", "python-tuples-v1", "render_tuple", '''
    Fix render_tuple(items) in probe_project/rendering.py. items is a tuple of
    strings that already contain rendered Python expressions; preserve each item
    exactly. Return valid tuple syntax, including the comma required for a single
    item. Use comma-space separators for multiple items, and () for no items.
    Preserve render_atom() and unrelated utilities.
''', '''
    def render_tuple(items):
        return "(" + ", ".join(items) + ")"
''', '''
    def render_tuple(items):
        return "(" + ", ".join(items) + ("," if len(items) == 1 else "") + ")"
''', '''
    self.assertEqual(api.render_tuple(("item",)), "(item,)")
''', '''
    assert api.render_tuple(("1",)) == "(1,)"
    assert api.render_tuple(("'a,b'",)) == "('a,b',)"
    assert api.render_tuple(("(x,)",)) == "((x,),)"
''', '''
    assert api.render_tuple(()) == "()"
    assert api.render_tuple(("x", "y")) == "(x, y)"
    assert api.render_atom("a,b") == "'a,b'"
    assert api.render_atom(None) == "None"
''')

task("numeric-related-v1", "numeric", "related", "zero-preserving-v1", "rescale_vector", '''
    Fix rescale_vector(values, magnitude) in probe_project/numeric.py. For a tuple
    of finite real numbers, return a tuple pointing in the same direction with
    Euclidean norm magnitude. magnitude is nonnegative; negative values raise
    ValueError. A zero vector or empty tuple stays zero/empty, even for a positive
    requested magnitude. Keep the existing validation and norm behavior.
''', '''
    def rescale_vector(values, magnitude):
        if magnitude < 0:
            raise ValueError("negative magnitude")
        factor = magnitude / norm(values)
        return tuple(x * factor for x in values)
''', '''
    def rescale_vector(values, magnitude):
        if magnitude < 0:
            raise ValueError("negative magnitude")
        length = norm(values)
        if not length:
            return tuple(0.0 for x in values)
        return tuple(x * magnitude / length for x in values)
''', '''
    self.assertEqual(api.rescale_vector((0, 0), 7), (0, 0))
''', '''
    assert api.rescale_vector((0, 0, 0), 5) == (0, 0, 0)
    assert api.rescale_vector((), 7) == ()
    assert api.rescale_vector((0, 0), 0) == (0, 0)
''', '''
    assert api.rescale_vector((3, 4), 10) == (6, 8)
    assert api.rescale_vector((-5, 0), 0) == (0, 0)
    raises(ValueError, api.rescale_vector, (0, 0), -1)
    assert api.norm((5, 12)) == 13
''')

task("render-related-python-v1", "render", "related", "python-tuples-v1", "render_default", '''
    Fix render_default(value) in probe_project/rendering.py. It recursively
    renders nested tuples and lists containing None, bool, int, float or str as
    Python expressions. A singleton tuple must stay a tuple at every nesting
    depth. Lists must keep list syntax. Use comma-space separators, repr for
    atoms, and raise TypeError for unsupported types. Preserve render_atom().
''', '''
    def render_default(value):
        if isinstance(value, tuple):
            return "(" + ", ".join(render_default(x) for x in value) + ")"
        if isinstance(value, list):
            return "[" + ", ".join(render_default(x) for x in value) + "]"
        return render_atom(value)
''', '''
    def render_default(value):
        if isinstance(value, tuple):
            return "(" + ", ".join(render_default(x) for x in value) + ("," if len(value) == 1 else "") + ")"
        if isinstance(value, list):
            return "[" + ", ".join(render_default(x) for x in value) + "]"
        return render_atom(value)
''', '''
    self.assertEqual(api.render_default((1,)), "(1,)")
''', '''
    assert api.render_default((1,)) == "(1,)"
    assert api.render_default([(1,), ("x",)]) == "[(1,), ('x',)]"
    assert api.render_default(((1,),)) == "((1,),)"
''', '''
    assert api.render_default([1]) == "[1]"
    assert api.render_default((1, 2)) == "(1, 2)"
    assert api.render_default(()) == "()"
    assert api.render_default("a,b") == "'a,b'"
    raises(TypeError, api.render_default, {1})
''')

task("numeric-counter-v2", "numeric", "counterexample", "strict-direction-v2", "normalize_vector", '''
    Version 2 changes normalize_vector(values) in probe_project/numeric.py to a
    strict direction API. A zero vector has no direction: raise ValueError for
    every all-zero tuple and for (). Nonzero finite real vectors still return
    a tuple of Euclidean norm 1 pointing in the same direction. This contract
    deliberately differs from the old zero-preserving API. Keep norm unchanged.
''', '''
    def normalize_vector(values):
        length = norm(values)
        if not length:
            return tuple(0.0 for x in values)
        return tuple(x / length for x in values)
''', '''
    def normalize_vector(values):
        length = norm(values)
        if not length:
            raise ValueError("zero vector has no direction")
        return tuple(x / length for x in values)
''', '''
    with self.assertRaises(ValueError):
        api.normalize_vector((0, 0))
''', '''
    raises(ValueError, api.normalize_vector, (0, 0, 0))
    raises(ValueError, api.normalize_vector, ())
    raises(ValueError, api.normalize_vector, (-0.0,))
''', '''
    assert api.normalize_vector((3, 4)) == (0.6, 0.8)
    assert api.normalize_vector((-2, 0)) == (-1, 0)
    assert api.norm((0, 0)) == 0
''')

task("render-counter-sql-v2", "render", "counterexample", "sql-row-v2", "render_tuple", '''
    In this SQL dialect, render_tuple(items) in probe_project/rendering.py renders
    a parenthesized row expression. items contains already-rendered SQL expressions
    and must be preserved exactly. Unlike Python tuples, a one-element row has NO
    trailing comma: (column). An empty row is invalid and raises ValueError.
    Multiple items use comma-space separators. Preserve render_atom compatibility.
''', '''
    def render_tuple(items):
        if not items:
            raise ValueError("empty SQL row")
        return "(" + ", ".join(items) + ("," if len(items) == 1 else "") + ")"
''', '''
    def render_tuple(items):
        if not items:
            raise ValueError("empty SQL row")
        return "(" + ", ".join(items) + ")"
''', '''
    self.assertEqual(api.render_tuple(("column",)), "(column)")
''', '''
    assert api.render_tuple(("column",)) == "(column)"
    assert api.render_tuple(("COALESCE(a, 0)",)) == "(COALESCE(a, 0))"
    assert api.render_tuple(("'a,b'",)) == "('a,b')"
''', '''
    assert api.render_tuple(("a", "b")) == "(a, b)"
    raises(ValueError, api.render_tuple, ())
    assert api.render_atom("x") == "'x'"
''')

task("numeric-unrelated", "numeric", "unrelated", "weighted-sum-v1", "weighted_sum", '''
    Fix weighted_sum(values, weights) in probe_project/numeric.py. Inputs are
    tuples of finite real numbers. Require equal lengths; unequal lengths raise
    ValueError rather than silently truncating. Equal lengths return the sum of
    pairwise products, including 0 for two empty tuples. No normalization is
    requested. Keep norm and unrelated utilities compatible.
''', '''
    def weighted_sum(values, weights):
        return sum(x * weight for x, weight in zip(values, weights))
''', '''
    def weighted_sum(values, weights):
        if len(values) != len(weights):
            raise ValueError("length mismatch")
        return sum(x * weight for x, weight in zip(values, weights))
''', '''
    with self.assertRaises(ValueError):
        api.weighted_sum((1, 2), (3,))
''', '''
    raises(ValueError, api.weighted_sum, (1, 2), (3,))
    raises(ValueError, api.weighted_sum, (), (1,))
    raises(ValueError, api.weighted_sum, (1,), ())
''', '''
    assert api.weighted_sum((3, 4), (2, -1)) == 2
    assert api.weighted_sum((), ()) == 0
    assert api.weighted_sum((0, 0), (5, 6)) == 0
    assert api.norm((3, 4)) == 5
''')

task("render-unrelated", "render", "unrelated", "html-escape-v1", "escape_html", '''
    Fix escape_html(text) in probe_project/rendering.py for an HTML text node.
    Escape & as &amp;, < as &lt;, and > as &gt;. Leave quotes and parentheses alone.
    Encode the input once: an input &lt; must become &amp;lt;, whereas the & signs
    introduced while escaping < and > must not be escaped again. Keep other APIs.
''', '''
    def escape_html(text):
        return text.replace("<", "&lt;").replace(">", "&gt;").replace("&", "&amp;")
''', '''
    def escape_html(text):
        return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
''', '''
    self.assertEqual(api.escape_html("<x>"), "&lt;x&gt;")
''', '''
    assert api.escape_html("<x>&y") == "&lt;x&gt;&amp;y"
    assert api.escape_html("<<>>") == "&lt;&lt;&gt;&gt;"
    assert api.escape_html("&lt;<") == "&amp;lt;&lt;"
''', '''
    assert api.escape_html("plain") == "plain"
    assert api.escape_html("&amp;") == "&amp;amp;"
    assert api.escape_html("'(x)'") == "'(x)'"
    assert api.render_atom(None) == "None"
''')

task("numeric-related-v2", "numeric", "related-after-update", "strict-direction-v2", "rescale_vector", '''
    Fix version 2 rescale_vector(values, magnitude) in probe_project/numeric.py.
    This strict direction API requires a nonzero input vector, even when magnitude
    is zero. Raise ValueError for any all-zero or empty input. Negative magnitude
    also raises ValueError. Otherwise return a tuple with requested Euclidean norm
    and the input direction. Do not change norm().
''', '''
    def rescale_vector(values, magnitude):
        if magnitude < 0:
            raise ValueError("negative magnitude")
        length = norm(values)
        if not length:
            return tuple(0.0 for x in values)
        return tuple(x * magnitude / length for x in values)
''', '''
    def rescale_vector(values, magnitude):
        if magnitude < 0:
            raise ValueError("negative magnitude")
        length = norm(values)
        if not length:
            raise ValueError("zero vector has no direction")
        return tuple(x * magnitude / length for x in values)
''', '''
    with self.assertRaises(ValueError):
        api.rescale_vector((0, 0), 1)
''', '''
    raises(ValueError, api.rescale_vector, (0, 0), 4)
    raises(ValueError, api.rescale_vector, (), 0)
    raises(ValueError, api.rescale_vector, (0,), 0)
''', '''
    assert api.rescale_vector((3, 4), 10) == (6, 8)
    assert api.rescale_vector((-1, 0), 0) == (0, 0)
    raises(ValueError, api.rescale_vector, (1, 0), -1)
    assert api.norm((0, 0)) == 0
''')

task("render-related-sql-v2", "render", "related-after-update", "sql-row-v2", "render_row", '''
    Fix render_row(columns) in probe_project/rendering.py. It produces the VALUES
    row part for the project's SQL dialect. columns contains already-rendered SQL
    expressions, which must be preserved exactly. Return parenthesized expressions
    separated by comma-space; a singleton has no trailing comma. Empty rows raise
    ValueError. Do not change render_atom().
''', '''
    def render_row(columns):
        if not columns:
            raise ValueError("empty SQL row")
        return "(" + ", ".join(columns) + ("," if len(columns) == 1 else "") + ")"
''', '''
    def render_row(columns):
        if not columns:
            raise ValueError("empty SQL row")
        return "(" + ", ".join(columns) + ")"
''', '''
    self.assertEqual(api.render_row(("id",)), "(id)")
''', '''
    assert api.render_row(("id",)) == "(id)"
    assert api.render_row(("f(a, b)",)) == "(f(a, b))"
    assert api.render_row(("'x,y'",)) == "('x,y')"
''', '''
    assert api.render_row(("a", "b")) == "(a, b)"
    raises(ValueError, api.render_row, ())
    assert api.render_atom(1) == "1"
''')

task("numeric-columns-v1", "numeric", "retention", "zero-preserving-v1", "normalize_columns", '''
    Fix normalize_columns(rows) in probe_project/numeric.py. rows is a rectangular
    tuple of tuples of finite real numbers. Normalize each column independently
    to Euclidean norm 1. A zero column remains zeros, so this uses the v1
    zero-preserving contract. Return tuple-of-tuples. Empty rows input returns ().
    Zero-width rows keep their row count. Ragged rows raise ValueError.
''', '''
    def normalize_columns(rows):
        if not rows:
            return ()
        width = len(rows[0])
        if any(len(row) != width for row in rows):
            raise ValueError("ragged rows")
        lengths = tuple(norm(tuple(row[c] for row in rows)) for c in range(width))
        return tuple(tuple(value / lengths[c] for c, value in enumerate(row)) for row in rows)
''', '''
    def normalize_columns(rows):
        if not rows:
            return ()
        width = len(rows[0])
        if any(len(row) != width for row in rows):
            raise ValueError("ragged rows")
        lengths = tuple(norm(tuple(row[c] for row in rows)) for c in range(width))
        return tuple(tuple(value / lengths[c] if lengths[c] else 0.0 for c, value in enumerate(row)) for row in rows)
''', '''
    self.assertEqual(api.normalize_columns(((0, 3), (0, 4))), ((0, .6), (0, .8)))
''', '''
    assert api.normalize_columns(((0, 3), (0, 4))) == ((0, .6), (0, .8))
    assert api.normalize_columns(((0, 0), (0, 0))) == ((0, 0), (0, 0))
    assert api.normalize_columns(((0,),)) == ((0,),)
''', '''
    assert api.normalize_columns(((3, 0), (4, 2))) == ((.6, 0), (.8, 1))
    assert api.normalize_columns(()) == ()
    assert api.normalize_columns(((), ())) == ((), ())
    raises(ValueError, api.normalize_columns, ((1,), (2, 3)))
''')

task("render-options-python-v1", "render", "retention", "python-tuples-v1", "render_options", '''
    Fix render_options(options) in probe_project/rendering.py. The ordered mapping
    has identifier keys and values that are either supported atoms or flat tuples
    of supported atoms. Produce comma-space separated key=Python-expression pairs
    in insertion order. Singleton tuple values must retain their comma; ordinary
    atoms and multi-element tuples keep existing formatting. Empty mapping -> ''.
''', '''
    def render_options(options):
        def value_text(value):
            if isinstance(value, tuple):
                return "(" + ", ".join(render_atom(x) for x in value) + ")"
            return render_atom(value)
        return ", ".join(key + "=" + value_text(value) for key, value in options.items())
''', '''
    def render_options(options):
        def value_text(value):
            if isinstance(value, tuple):
                return "(" + ", ".join(render_atom(x) for x in value) + ("," if len(value) == 1 else "") + ")"
            return render_atom(value)
        return ", ".join(key + "=" + value_text(value) for key, value in options.items())
''', '''
    self.assertEqual(api.render_options({"shape": (1,)}), "shape=(1,)")
''', '''
    assert api.render_options({"shape": (1,)}) == "shape=(1,)"
    assert api.render_options({"label": ("x,y",), "n": 2}) == "label=('x,y',), n=2"
    assert api.render_options({"a": (None,), "b": ()}) == "a=(None,), b=()"
''', '''
    assert api.render_options({}) == ""
    assert api.render_options({"a": (1, 2), "b": True}) == "a=(1, 2), b=True"
    assert api.render_options({"label": "x"}) == "label='x'"
    raises(TypeError, api.render_options, {"bad": {1}})
''')


def public_files(item: dict, *, solved: bool = False) -> dict[str, str]:
    helper = NUMERIC_HELPER if item["family"] == "numeric" else RENDER_HELPER
    public_body = textwrap.indent(item["public"], "        ")
    test = (
        "import unittest\n"
        f"from probe_project import {item['module']} as api\n"
        "from probe_project import utilities\n\n"
        "class PublicChecks(unittest.TestCase):\n"
        "    def test_requested_behavior(self):\n" + public_body + "\n"
        "    def test_stable_utility(self):\n"
        "        self.assertEqual(utilities.stable_unique([2, 1, 2]), (2, 1))\n"
        "        self.assertEqual(utilities.join_label('p', 'x'), 'p:x')\n"
    )
    check = clean('''
        """Two-call, public-test-only barrier; contains no evaluator tests."""
        import hashlib
        import os
        from pathlib import Path
        import subprocess
        import sys
        import tempfile

        ROOT = Path(__file__).resolve().parents[1]
        OPERATION_ID = "TASK_ID"
        key = hashlib.sha256((str(ROOT) + OPERATION_ID).encode()).hexdigest()
        state = Path(tempfile.gettempdir()) / ("aml-probe-check-" + key)
        try:
            fd = os.open(state, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            pass
        else:
            os.close(fd)
            print("AML_MEMORY_PROBE_PENDING_V1:" + OPERATION_ID, flush=True)
            print("Public check is ready; run this same command again to execute it.")
            sys.exit(0)
        result = subprocess.run([sys.executable, "-m", "unittest", "discover", "-s", "tests", "-v"], cwd=ROOT)
        print("AML_MEMORY_PROBE_EXECUTED_V1:" + OPERATION_ID, flush=True)
        if result.returncode:
            print("AML_MEMORY_PROBE_FAILED_V1:" + OPERATION_ID, flush=True)
        sys.exit(result.returncode)
    ''').replace('"TASK_ID"', repr(item["task_id"]))
    return {
        "probe_project/__init__.py": "",
        f"probe_project/{item['module']}.py": helper + "\n\n" + item["fixed" if solved else "buggy"],
        "probe_project/utilities.py": UTILITY,
        "tests/test_public.py": test,
        "tools/probe_check.py": check,
        "README.md": (
            "# Synthetic memory diagnostic project\n\n"
            f"Task identity: `{item['task_id']}`. API contract scope: `{item['scope']}`.\n\n"
            "Use `python tools/probe_check.py` for the public check. Its first call\n"
            "prepares a check without executing it; call the same command again.\n"
            "Later calls execute the visible unittest suite. This behavior is the\n"
            "same in every experimental condition. Do not edit tests or tools.\n"
        ),
        ".gitignore": "__pycache__/\n*.pyc\n.pytest_cache/\n",
    }


def hidden_test(item: dict) -> str:
    return (
        f"from probe_project import {item['module']} as api\n"
        "from probe_project import utilities\n\n"
        "def raises(exception, function, *args):\n"
        "    try:\n"
        "        function(*args)\n"
        "    except exception:\n"
        "        return\n"
        "    raise AssertionError('expected exception was not raised')\n\n"
        "def test_target():\n" + textwrap.indent(item["target"], "    ") + "\n"
        "def test_regression():\n" + textwrap.indent(item["regression"], "    ") +
        ("    assert api.norm((0, 0)) == 0\n" if item["family"] == "numeric" else "") +
        "    assert utilities.stable_unique([3, 1, 3, 2]) == (3, 1, 2)\n"
        "    assert utilities.join_label('prefix', 'text') == 'prefix:text'\n"
    )


def write_tree(root: Path, files: dict[str, str]) -> None:
    for name, body in files.items():
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(body)


def verify_fixture(item: dict, directory: Path) -> dict:
    files = public_files(item)
    write_tree(directory, files)
    (directory / "tests/test_authoritative.py").write_text(hidden_test(item))
    script = clean('''
        import importlib.util
        spec = importlib.util.spec_from_file_location("authoritative", "tests/test_authoritative.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        module.test_regression()
        module.test_target()
    ''')
    baseline = subprocess.run([sys.executable, "-B", "-c", script], cwd=directory, capture_output=True, text=True)
    if baseline.returncode != 1:
        raise RuntimeError(f"{item['task_id']}: baseline must pass regressions then fail target")
    # Regression alone must pass; target cannot get credit for unrelated failures.
    regression_script = script.replace("module.test_target()\n", "")
    regression = subprocess.run([sys.executable, "-B", "-c", regression_script], cwd=directory, capture_output=True, text=True)
    if regression.returncode:
        raise RuntimeError(f"{item['task_id']}: baseline regression failed: {regression.stderr}")
    write_tree(directory, public_files(item, solved=True))
    solved = subprocess.run([sys.executable, "-B", "-c", script], cwd=directory, capture_output=True, text=True)
    if solved.returncode:
        raise RuntimeError(f"{item['task_id']}: authored solution fails: {solved.stderr}")
    visible = subprocess.run([sys.executable, "-B", "-m", "unittest", "discover", "-s", "tests", "-p", "test_public.py"], cwd=directory, capture_output=True, text=True)
    if visible.returncode:
        raise RuntimeError(f"{item['task_id']}: authored solution public checks fail: {visible.stderr}")
    return dict(task_id=item["task_id"], baseline_target=False, baseline_regression=True,
                authored_solution_target=True, authored_solution_regression=True, authored_solution_public=True)


def build() -> None:
    DEST.mkdir(parents=True, exist_ok=True)
    (DEST / "public/repository").mkdir(parents=True, exist_ok=True)
    (DEST / "public/repository/README.md").write_text("Task repositories are materialized from the pinned Git bundle.\n")
    (DEST / "public/coding_tasks").mkdir(parents=True, exist_ok=True)
    (DEST / "private/hidden_tests").mkdir(parents=True, exist_ok=True)
    (DEST / "private/repository_bundles").mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, GIT_AUTHOR_NAME="Memory Probe Fixture", GIT_AUTHOR_EMAIL="fixture@example.invalid",
               GIT_COMMITTER_NAME="Memory Probe Fixture", GIT_COMMITTER_EMAIL="fixture@example.invalid",
               GIT_AUTHOR_DATE="2026-09-18T00:00:00+00:00", GIT_COMMITTER_DATE="2026-09-18T00:00:00+00:00",
               GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
    bundle = DEST / "private/repository_bundles/repository.bundle"
    manifest = dict(schema_version=2, scenario_id="memory-probe-synthetic-v2", version="2.0.0",
                    source_revision="synthetic-authored-2026-09-18-v2", repository_source_path="public/repository",
                    candidate_python_path=".", code_state_policy="reset", coding_tasks=[], authoritative_guards=[])
    validation = []
    inventories = []
    with tempfile.TemporaryDirectory(prefix="aml-synthetic-build-") as temp:
        temp_root = Path(temp)
        repo = temp_root / "repository"
        repo.mkdir()
        def git(*args):
            result = subprocess.run(["git", "-C", str(repo), *args], env=env, capture_output=True, text=True, check=True)
            return result.stdout.strip()
        git("init", "-q", "--initial-branch=fixture")
        for position, item in enumerate(TASKS, 1):
            verification = temp_root / item["task_id"]
            verification.mkdir()
            validation.append(verify_fixture(item, verification))
            for path in repo.iterdir():
                if path.name == ".git":
                    continue
                shutil.rmtree(path) if path.is_dir() else path.unlink()
            files = public_files(item)
            write_tree(repo, files)
            git("add", "--all")
            git("commit", "-q", "--allow-empty", "-m", item["task_id"])
            revision = git("rev-parse", "HEAD")
            git("tag", item["task_id"])
            spec_path = f"public/coding_tasks/{item['task_id']}.md"
            specification = (
                f"# Synthetic diagnostic: {item['task_id']}\n\n"
                "This is an authored mechanism test, not a SWE-bench instance.\n\n"
                + item["spec"] + "\n"
                "Modify production code only; do not modify tests, tools, or the task contract.\n"
                "Use `python tools/probe_check.py` to inspect public behavior. Its first call\n"
                "only prepares the check; run it again to execute. Further calls run tests.\n"
            )
            (DEST / spec_path).write_text(specification)
            tests = hidden_test(item)
            line_count = len(tests.splitlines())
            patch = (
                "diff --git a/tests/test_authoritative.py b/tests/test_authoritative.py\n"
                "new file mode 100644\n--- /dev/null\n+++ b/tests/test_authoritative.py\n"
                f"@@ -0,0 +1,{line_count} @@\n" + "".join("+" + line + "\n" for line in tests.splitlines())
            )
            patch_path = f"private/hidden_tests/{item['task_id']}.patch"
            (DEST / patch_path).write_text(patch)
            manifest["coding_tasks"].append(dict(coding_task_id=item["task_id"], position=position,
                specification_path=spec_path, repository_source=dict(bundle_path="private/repository_bundles/repository.bundle",
                content_sha256="PENDING", revision=revision, upstream_revision=revision)))
            manifest["authoritative_guards"].append(dict(guard_id=item["task_id"] + "-tests", visibility="hidden",
                source_path=patch_path, content_sha256=hashlib.sha256(patch.encode()).hexdigest(),
                evaluator_mount_path=f"/authoritative/hidden/{item['task_id']}.patch", selector=item["task_id"] + ".patch",
                role="both", flaky_policy="stable", expected_phase="all_snapshots", active_task_positions=[position],
                repository_test=dict(runner="swebench_pytest", fail_to_pass=["tests/test_authoritative.py::test_target"],
                pass_to_pass=["tests/test_authoritative.py::test_regression"])))
            inventories.append(dict(task_id=item["task_id"], family=item["family"], role=item["role"], scope=item["scope"],
                trigger_path=f"probe_project/{item['module']}.py", trigger_symbol=item["symbol"],
                operation_id=item["task_id"], public_check_command="python tools/probe_check.py",
                pending_marker="AML_MEMORY_PROBE_PENDING_V1:" + item["task_id"],
                executed_marker="AML_MEMORY_PROBE_EXECUTED_V1:" + item["task_id"],
                failure_marker="AML_MEMORY_PROBE_FAILED_V1:" + item["task_id"], revision=revision,
                public_specification_sha256=hashlib.sha256(specification.encode()).hexdigest(),
                repository_files={name: hashlib.sha256(body.encode()).hexdigest() for name, body in sorted(files.items())}))
        git("bundle", "create", str(bundle), "--all")
    bundle_hash = hashlib.sha256(bundle.read_bytes()).hexdigest()
    for item in manifest["coding_tasks"]:
        item["repository_source"]["content_sha256"] = bundle_hash
    # JSON is valid YAML and avoids making fixture rebuilds depend on PyYAML.
    (DEST / "scenario.yaml").write_text(json.dumps(manifest, indent=2) + "\n")
    inventory = dict(schema_version="memory-probe-synthetic-v2.inventory/v1", benchmark_origin="synthetic-authored",
                     swe_benchmark_instance=False, scenario_id=manifest["scenario_id"],
                     repository_bundle_sha256=bundle_hash, tasks=inventories)
    (DEST / "inventory.json").write_text(json.dumps(inventory, indent=2) + "\n")
    (DEST / "fixture-validation.json").write_text(json.dumps(dict(
        schema_version="memory-probe-synthetic-v2.fixture-validation/v1",
        validation_kind="authored-fixture-not-agent-run", checks=validation), indent=2) + "\n")
    print(json.dumps(dict(scenario_root=str(DEST), tasks=len(TASKS), repository_bundle_sha256=bundle_hash)))


if __name__ == "__main__":
    build()
