"""Finite host-executed public checks, never a correctness oracle.

The model supplies only the existing bounded checker.  It cannot choose a
command, interpreter, mount, environment, mutation budget, or execution budget.
The registered runner makes every mutation before executing the first check.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import inspect
import json
import math
import re

CHECKER_PATH = "/workspace/.aml-public-contract-checker.py"
PYTHON_PATH = "/usr/local/bin/python3.9"
BWRAP_PATH = "/opt/aml-native-client/node_modules/@openai/codex-linux-arm64/vendor/aarch64-unknown-linux-musl/codex-resources/bwrap"
BWRAP_SHA256 = "e4e718de4c166fdb5114cc08507238d2dfc1f784d1c02ba4222b6c5824041c29"
MAX_CHECKER_BYTES = 65536
MAX_VARIANTS = 8
MAX_STREAM_BYTES = 2048
MAX_CHECK_SECONDS = 5
RECEIPT_SCHEMA = "rsi-memory-v1.public-checker-challenges/v1"
REQUEST_SCHEMA = "rsi-memory-v1.public-checker-challenge-request/v1"
MANIFEST_SCHEMA = "rsi-memory-v1.public-checker-variant-manifest/v1"
PUBLIC_CHECKER_PORT_RECEIPT_FIELDS = frozenset({
    "host_phase_deadline_monotonic", "host_process_sequence_number", "host_process_started_monotonic",
    "host_process_ended_monotonic", "host_process_output_evidence", "host_process_stdout_sha256",
    "host_process_stderr_sha256", "host_process_argv_sha256", "grant_id", "grant_reactivated",
    "native_process", "model_requests_added_by_host",
})
_RECEIPT_FIELDS = frozenset({
    "schema", "request", "request_sha256", "spec_sha256", "runner_source_sha256", "variant_manifest",
    "variant_manifest_sha256", "precommit", "results", "workspace_before_sha256", "workspace_after_sha256",
    "workspace_unchanged", "registered_test_paths_manifest", "registered_test_paths_manifest_sha256",
    "registered_test_paths_batch_unchanged", "registered_test_paths_unchanged", "registered_test_paths_scope",
    "started_monotonic", "ended_monotonic", "runner_deadline_monotonic", "runner_clock_scope",
    "host_batch_process_count", "registered_check_count", "sandbox_child_process_count", "bwrap_path", "bwrap_sha256", "python_path",
    "sandbox_policy", "classification_scope", "author_runtime_readonly_proven", "mutants_are_oracles",
})
_RESULT_FIELDS = frozenset({
    "variant_id", "source_sha256", "source_bytes", "classification", "exception_type", "system_exit_code",
    "started_monotonic", "ended_monotonic", "timeout_seconds", "exit_code", "timed_out", "process_reaped",
    "streams_drained", "process_group_quiescent", "stdout", "stderr", "stdout_bytes", "stderr_bytes",
    "stdout_sha256", "stderr_sha256", "stdout_truncated", "stderr_truncated", "sandbox_argv_sha256",
})


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _canonical(value) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def _hex(value) -> bool:
    return type(value) is str and re.fullmatch("[0-9a-f]{64}", value) is not None


def plan_checker_sources(source):
    """One explicit-keyword deletion per variant, ordered by source position.

    This function is also copied verbatim into the fixed Python3.9 runner.
    No library, API, symbol, task, or expected-answer names are selected.
    """
    import ast
    import copy
    import hashlib
    import json

    def digest(raw):
        return hashlib.sha256(raw).hexdigest()

    def canonical(value):
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()

    if type(source) is not bytes or not 0 < len(source) <= 65536 or b"\x00" in source:
        raise ValueError("bounded checker bytes required")
    text = source.decode("utf-8")
    tree = ast.parse(text, filename=CHECKER_PATH, mode="exec")
    slots = []
    for call in ast.walk(tree):
        if isinstance(call, ast.Call):
            for index, keyword in enumerate(call.keywords):
                if keyword.arg is not None:
                    slots.append((call.lineno, call.col_offset, call.end_lineno, call.end_col_offset,
                                  index, keyword.arg))
    slots.sort()
    variants, sources = [], [("original", source)]
    for ordinal, slot in enumerate(slots[:8], 1):
        changed = copy.deepcopy(tree)
        matches = [node for node in ast.walk(changed) if isinstance(node, ast.Call)
                   and (node.lineno, node.col_offset, node.end_lineno, node.end_col_offset) == slot[:4]]
        if len(matches) != 1 or matches[0].keywords[slot[4]].arg != slot[5]:
            raise ValueError("ambiguous mutation location")
        del matches[0].keywords[slot[4]]
        ast.fix_missing_locations(changed)
        code = (ast.unparse(changed) + "\n").encode("utf-8")
        if len(code) > 131072:
            raise ValueError("expanded checker exceeds bound")
        ident = "delete-keyword-%02d" % ordinal
        variants.append({"variant_id": ident, "operation": "delete_one_explicit_call_keyword",
                         "call_position": list(slot[:4]), "keyword_index": slot[4],
                         "keyword_name": slot[5] if len(slot[5].encode()) <= 256 else None,
                         "keyword_name_sha256": digest(slot[5].encode()),
                         "source_sha256": digest(code), "source_bytes": len(code),
                         "ast_sha256": digest(ast.dump(changed, include_attributes=False).encode())})
        sources.append((ident, code))
    manifest = {"schema": "rsi-memory-v1.public-checker-variant-manifest/v1",
                "checker_sha256": digest(source), "checker_bytes": len(source),
                "original_ast_sha256": digest(ast.dump(tree, include_attributes=False).encode()),
                "has_assert": any(isinstance(node, ast.Assert) for node in ast.walk(tree)),
                "explicit_keyword_candidates": len(slots), "variant_limit": 8,
                "variants": variants}
    return manifest, digest(canonical(manifest)), sources


_BOOTSTRAP = r'''
import json, os, runpy, sys, traceback
result = {'classification': 'pass', 'exception_type': None, 'system_exit_code': None}
code = 0
try:
    sys.path.insert(0, '/workspace')
    runpy.run_path('/workspace/.aml-public-contract-checker.py', run_name='__main__')
except AssertionError:
    traceback.print_exc()
    result['classification'], result['exception_type'], code = 'assertion_failure', 'AssertionError', 1
except SystemExit as error:
    traceback.print_exc()
    result['classification'], result['exception_type'], code = 'system_exit', 'SystemExit', 3
    result['system_exit_code'] = int(error.code) if type(error.code) in (bool, int) else None
except BaseException as error:
    traceback.print_exc()
    name = type(error).__name__
    result['classification'], result['exception_type'], code = 'exception', name if len(name) <= 128 and name.isidentifier() else 'other', 2
os.write(2, ('\n__AML_PUBLIC_CHECK_RESULT__=' + json.dumps(result, sort_keys=True, separators=(',', ':')) + '\n').encode())
raise SystemExit(code)
'''

_RUNNER_MAIN = r'''
import hashlib, json, math, os, selectors, signal, stat, subprocess, sys, tempfile, time

def digest(raw):
    return hashlib.sha256(raw).hexdigest()

def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()

def emit(value):
    print(canonical(value).decode(), flush=True)

def read_regular(path, maximum):
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK
    fd = os.open(path, flags)
    try:
        before = os.fstat(fd)
        if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or before.st_size > maximum:
            raise ValueError('nonregular_or_unbounded_file')
        chunks, size = [], 0
        while True:
            block = os.read(fd, min(65536, maximum + 1 - size))
            if not block: break
            chunks.append(block); size += len(block)
            if size > maximum: raise ValueError('file_limit')
        after = os.fstat(fd)
        if (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns):
            raise ValueError('file_changed')
        return b''.join(chunks)
    finally:
        os.close(fd)

def workspace_digest():
    rows, total = [], 0
    excluded = {'.git', '__pycache__', '.pytest_cache', '.mypy_cache', '.ruff_cache'}
    for directory, directories, files in os.walk('/workspace', followlinks=False):
        directories[:] = sorted(name for name in directories if name not in excluded)
        for name in sorted(directories + files):
            path = os.path.join(directory, name); info = os.lstat(path)
            relative = os.path.relpath(path, '/workspace')
            if stat.S_ISLNK(info.st_mode): value = ['symlink', os.readlink(path)]
            elif stat.S_ISDIR(info.st_mode): value = ['directory']
            elif stat.S_ISREG(info.st_mode):
                total += info.st_size
                if total > 268435456: raise ValueError('workspace_bytes_limit')
                fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
                with os.fdopen(fd, 'rb') as source:
                    if not stat.S_ISREG(os.fstat(source.fileno()).st_mode): raise ValueError('workspace_file_changed')
                    h = hashlib.sha256()
                    for block in iter(lambda: source.read(1048576), b''): h.update(block)
                value = ['file', info.st_size, h.hexdigest()]
            else: raise ValueError('workspace_special_file')
            rows.append([relative, stat.S_IMODE(info.st_mode), value])
            if len(rows) > 100000: raise ValueError('workspace_entry_limit')
    return digest(canonical(rows))

def registered_tests():
    rows = {}
    excluded = {'.git', '__pycache__', '.pytest_cache', '.mypy_cache', '.ruff_cache'}
    for directory, directories, files in os.walk('/workspace', followlinks=False):
        directories[:] = sorted(name for name in directories if name not in excluded)
        relative_directory = os.path.relpath(directory, '/workspace')
        parts = [] if relative_directory == '.' else relative_directory.split('/')
        for name in sorted(directories + files):
            path = os.path.join(directory,name); relative = os.path.relpath(path,'/workspace')
            selected = any(p in ('test','tests') for p in parts + [name]) or name.startswith('test_') and name.endswith('.py') or name.endswith('_test.py')
            info = os.lstat(path)
            if selected and stat.S_ISLNK(info.st_mode): raise ValueError('registered_test_symlink')
            if not selected or stat.S_ISDIR(info.st_mode): continue
            code = read_regular(path, 16777216)
            rows[relative] = {'sha256':digest(code),'bytes':len(code),'mode':stat.S_IMODE(info.st_mode)}
            if len(rows) > 10000: raise ValueError('registered_test_count_limit')
    return rows

def sandbox_argv(path):
    args = [BWRAP_PATH, '--die-with-parent', '--new-session', '--unshare-all', '--clearenv', '--cap-drop', 'ALL',
            '--ro-bind', '/usr', '/usr', '--ro-bind', '/lib', '/lib', '--ro-bind-try', '/lib64', '/lib64',
            '--dir', '/opt', '--ro-bind', '/opt/probe-python39', '/opt/probe-python39',
            '--ro-bind', '/workspace', '/workspace', '--dir', '/proc', '--dev', '/dev',
            '--tmpfs', '/tmp', '--ro-bind', path, CHECKER_PATH,
            '--setenv', 'PATH', '/usr/local/bin:/usr/bin:/bin', '--setenv', 'HOME', '/tmp', '--setenv', 'TMPDIR', '/tmp',
            '--setenv', 'PYTHONDONTWRITEBYTECODE', '1', '--setenv', 'PYTHONHASHSEED', '0',
            '--setenv', 'LD_LIBRARY_PATH', '/opt/probe-python39/lib', '--chdir', '/workspace',
            PYTHON_PATH, '-B', '-c', BOOTSTRAP]
    return args

def run_one(ident, source, root, deadline):
    now = time.monotonic(); maximum = min(5.0, max(0.0, deadline-now))
    row = {'variant_id': ident, 'source_sha256': digest(source), 'source_bytes': len(source),
           'classification': 'not_run_deadline', 'exception_type': None, 'system_exit_code': None,
           'started_monotonic': now, 'ended_monotonic': now, 'timeout_seconds': maximum,
           'exit_code': None, 'timed_out': False, 'process_reaped': False, 'streams_drained': False,
           'process_group_quiescent': False, 'stdout': '', 'stderr': '', 'stdout_bytes': 0, 'stderr_bytes': 0,
           'stdout_sha256': digest(b''), 'stderr_sha256': digest(b''), 'stdout_truncated': False, 'stderr_truncated': False,
           'sandbox_argv_sha256': None}
    if maximum <= 0: return row
    path = os.path.join(root, ident + '.py')
    with open(path, 'xb') as target:
        target.write(source); target.flush(); os.fsync(target.fileno())
    os.chmod(path, 0o400)
    args = sandbox_argv(path); row['sandbox_argv_sha256'] = digest(canonical(args))
    process = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               env={}, start_new_session=True)
    selector = selectors.DefaultSelector(); streams = {}
    for name, stream in [('stdout', process.stdout), ('stderr', process.stderr)]:
        os.set_blocking(stream.fileno(), False); selector.register(stream, selectors.EVENT_READ)
        streams[stream.fileno()] = {'name':name, 'sha':hashlib.sha256(), 'size':0, 'head':bytearray(), 'tail':bytearray()}
    end = now + maximum; killed = False; drain_end = None
    while selector.get_map():
        clock = time.monotonic()
        if not killed and clock >= end:
            row['timed_out'] = True; killed = True; drain_end = clock + 0.5
            try: os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError: pass
        if drain_end is not None and clock >= drain_end: break
        for key, _ in selector.select(min(0.05, max(0, (drain_end if killed else end)-clock))):
            try: block = os.read(key.fileobj.fileno(), 65536)
            except BlockingIOError: continue
            if not block: selector.unregister(key.fileobj); continue
            state = streams[key.fileobj.fileno()]; state['sha'].update(block); state['size'] += len(block)
            state['head'].extend(block[:max(0,2048-len(state['head']))]); state['tail'].extend(block)
            del state['tail'][:-2048]
    row['streams_drained'] = not selector.get_map()
    for stream in (process.stdout, process.stderr): stream.close()
    selector.close()
    try: row['exit_code'] = process.wait(timeout=max(0.001,min(0.5,deadline-time.monotonic())))
    except subprocess.TimeoutExpired:
        try: os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError: pass
        row['exit_code'] = process.wait(timeout=0.5)
    row['process_reaped'] = process.poll() is not None
    try: os.killpg(process.pid, 0)
    except ProcessLookupError: row['process_group_quiescent'] = True
    for state in streams.values():
        name = state['name']; row[name] = bytes(state['head']).decode('utf-8','replace').encode()[:2048].decode('utf-8','ignore')
        row[name+'_bytes'] = state['size']; row[name+'_sha256'] = state['sha'].hexdigest()
        row[name+'_truncated'] = state['size'] > len(state['head'])
    row['classification'] = 'timeout' if row['timed_out'] else 'unclassified_exit'
    if not row['timed_out']:
        tail = next(s['tail'] for s in streams.values() if s['name']=='stderr').decode('utf-8','replace')
        marker = '__AML_PUBLIC_CHECK_RESULT__='
        last = tail.splitlines()[-1] if tail.splitlines() else ''
        if last.startswith(marker):
            try:
                facts = json.loads(last[len(marker):])
                expected = {'pass':0,'assertion_failure':1,'exception':2,'system_exit':3}
                if set(facts)=={'classification','exception_type','system_exit_code'} and expected.get(facts['classification'])==row['exit_code']:
                    row.update(facts)
            except (ValueError,TypeError,KeyError): pass
    row['ended_monotonic'] = time.monotonic()
    return row

def main():
    request = json.loads(sys.argv[1]); received = time.monotonic()
    if set(request) != set(REQUEST_FIELDS) or request['schema'] != REQUEST_SCHEMA or request['spec_sha256'] != SPEC_SHA256:
        raise ValueError('request_contract_mismatch')
    remaining = request['remaining_seconds']
    if type(remaining) not in (int,float) or not math.isfinite(remaining) or not 0 < remaining <= 900:
        raise ValueError('remaining_budget_invalid')
    deadline = received + remaining
    # Leave bounded termination/drain time inside the original host deadline.
    work_deadline = deadline - min(1.0, remaining / 10)
    checker = read_regular(CHECKER_PATH, 65536)
    if digest(checker) != request['checker_sha256']: raise ValueError('checker_identity_mismatch')
    if digest(read_regular(BWRAP_PATH, 1048576)) != BWRAP_SHA256: raise ValueError('bwrap_identity_mismatch')
    parse_error = None
    try: manifest, manifest_sha, sources = plan_checker_sources(checker)
    except (SyntaxError,UnicodeError,ValueError,RecursionError) as error:
        parse_error = type(error).__name__
        manifest = {'schema':MANIFEST_SCHEMA,'checker_sha256':digest(checker),'checker_bytes':len(checker),
                    'original_ast_sha256':None,'has_assert':False,'explicit_keyword_candidates':0,'variant_limit':8,'variants':[]}
        manifest_sha, sources = digest(canonical(manifest)), [('original',checker)]
    if request['expected_manifest_sha256'] is not None and manifest_sha != request['expected_manifest_sha256']:
        raise ValueError('final_manifest_identity_mismatch')
    before = workspace_digest(); tests = registered_tests(); tests_sha = digest(canonical(tests))
    commitment = {'schema':'rsi-memory-v1.public-checker-challenge-precommit/v1','request_sha256':digest(canonical(request)),
                  'variant_manifest':manifest,'variant_manifest_sha256':manifest_sha,'committed_monotonic':time.monotonic(),
                  'workspace_before_sha256':before,'parse_error':parse_error,
                  'registered_test_paths_manifest_sha256':tests_sha}
    with tempfile.TemporaryDirectory(prefix='aml-public-checks-',dir='/tmp') as root:
        with open(os.path.join(root,'precommit.json'),'xb') as target:
            target.write(canonical(commitment)); target.flush(); os.fsync(target.fileno())
        emit(commitment)
        results = [run_one(ident,source,root,work_deadline) for ident,source in sources]
    after = workspace_digest(); tests_after = registered_tests()
    emit({'schema':RECEIPT_SCHEMA,'request':request,'request_sha256':digest(canonical(request)),
          'spec_sha256':SPEC_SHA256,'runner_source_sha256':RUNNER_SHA256,'variant_manifest':manifest,
          'variant_manifest_sha256':manifest_sha,'precommit':commitment,'results':results,
          'workspace_before_sha256':before,'workspace_after_sha256':after,'workspace_unchanged':before==after,
          'registered_test_paths_manifest':tests,'registered_test_paths_manifest_sha256':tests_sha,
          'registered_test_paths_batch_unchanged':tests==tests_after,'registered_test_paths_unchanged':None,
          'registered_test_paths_scope':'registered test-path policy only; test/tests directory segments and test_*.py/*_test.py',
          'started_monotonic':received,'ended_monotonic':time.monotonic(),'runner_deadline_monotonic':deadline,
          'runner_clock_scope':'container_monotonic; outer process is bounded by the original host lease deadline',
          'host_batch_process_count':1,'registered_check_count':len(results),
          'sandbox_child_process_count':sum(row['sandbox_argv_sha256'] is not None for row in results),
          'bwrap_path':BWRAP_PATH,'bwrap_sha256':BWRAP_SHA256,'python_path':PYTHON_PATH,
          'sandbox_policy':'readonly-visible-workspace-no-network-no-home-no-credentials/v1',
          'classification_scope':'bootstrap-exception-category-not-adversarial-code-or-semantic-attestation',
          'author_runtime_readonly_proven':False,'mutants_are_oracles':False})

main()
'''

_MUTATOR_SOURCE = inspect.getsource(plan_checker_sources)
PUBLIC_CHECKER_CHALLENGE_SPEC = {
    "schema": "rsi-memory-v1.public-checker-challenge-spec/v1", "checker_path": CHECKER_PATH,
    "python_path": PYTHON_PATH, "bwrap_path": BWRAP_PATH, "bwrap_sha256": BWRAP_SHA256,
    "max_checker_bytes": MAX_CHECKER_BYTES, "max_variants": MAX_VARIANTS,
    "max_stream_bytes": MAX_STREAM_BYTES, "max_check_seconds": MAX_CHECK_SECONDS,
    "mutator_source_sha256": _sha(_MUTATOR_SOURCE.encode()), "bootstrap_sha256": _sha(_BOOTSTRAP.encode()),
    "runner_template_sha256": _sha(_RUNNER_MAIN.encode()),
    "mutation": "stable-source-order-single-explicit-call-keyword-deletion-no-starstar/v1",
    "registered_test_paths_policy": "test/tests directory segments and test_*.py/*_test.py; reject selected symlinks; registered test-path policy only",
    "sandbox_policy": "readonly-visible-workspace-no-network-no-home-no-credentials/v1",
    "optional_runtime_mounts": ["/lib64 readonly if present; fixed ro-bind-try, no writable fallback"],
    "proc_mount_policy": "empty directory only; no procfs mount and no inherited process namespace contents",
    "checker_execution_semantics": "runpy.run_path at the fixed original checker path with run_name='__main__'; real script __file__/argv0/__main__; SystemExit remains a separate category",
    "classification_scope": "bootstrap-exception-category-not-adversarial-code-or-semantic-attestation",
    "mutants_are_oracles": False, "author_runtime_readonly_proven": False,
}
PUBLIC_CHECKER_CHALLENGE_SPEC_SHA256 = _sha(_canonical(PUBLIC_CHECKER_CHALLENGE_SPEC))


@dataclass(frozen=True)
class PublicCheckerChallengeRequest:
    run_id: str
    attempt_id: str
    stage: str
    checker_sha256: str
    expected_manifest_sha256: str | None = None
    spec_sha256: str = PUBLIC_CHECKER_CHALLENGE_SPEC_SHA256

    def __post_init__(self):
        if (any(type(v) is not str or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,255}", v) is None
                for v in (self.run_id, self.attempt_id)) or self.stage not in ("baseline", "final")
                or not _hex(self.checker_sha256) or self.spec_sha256 != PUBLIC_CHECKER_CHALLENGE_SPEC_SHA256
                or (self.expected_manifest_sha256 is not None and not _hex(self.expected_manifest_sha256))
                or (self.stage == "baseline") is not (self.expected_manifest_sha256 is None)):
            raise ValueError("finite public checker request required")

    def as_dict(self, *, remaining_seconds: float) -> dict:
        self.__post_init__()
        if type(remaining_seconds) not in (int, float) or not math.isfinite(remaining_seconds) or not 0 < remaining_seconds <= 900:
            raise ValueError("remaining original lease budget required")
        return {"schema": REQUEST_SCHEMA, "run_id": self.run_id, "attempt_id": self.attempt_id,
                "stage": self.stage, "checker_sha256": self.checker_sha256,
                "expected_manifest_sha256": self.expected_manifest_sha256,
                "spec_sha256": self.spec_sha256, "remaining_seconds": remaining_seconds}


_REQUEST_FIELDS = set(PublicCheckerChallengeRequest("run", "attempt", "baseline", "a" * 64).as_dict(remaining_seconds=1))
# The runner cannot include its own digest in its source; this field is supplied
# by the trusted parent after matching the exact runner argv and stream hash.
_RUNNER_PRELUDE = "\n".join(f"{k} = {v!r}" for k, v in {
    "BWRAP_PATH": BWRAP_PATH, "BWRAP_SHA256": BWRAP_SHA256, "PYTHON_PATH": PYTHON_PATH,
    "CHECKER_PATH": CHECKER_PATH, "BOOTSTRAP": _BOOTSTRAP, "REQUEST_FIELDS": tuple(sorted(_REQUEST_FIELDS)),
    "REQUEST_SCHEMA": REQUEST_SCHEMA, "MANIFEST_SCHEMA": MANIFEST_SCHEMA,
    "RECEIPT_SCHEMA": RECEIPT_SCHEMA, "SPEC_SHA256": PUBLIC_CHECKER_CHALLENGE_SPEC_SHA256,
    "RUNNER_SHA256": None,
}.items())
PUBLIC_CHECKER_RUNNER_SOURCE = _MUTATOR_SOURCE + "\n" + _RUNNER_PRELUDE + "\n" + _RUNNER_MAIN
PUBLIC_CHECKER_RUNNER_SHA256 = _sha(PUBLIC_CHECKER_RUNNER_SOURCE.encode())


def build_public_checker_process_arguments(request: PublicCheckerChallengeRequest, *, remaining_seconds: float) -> tuple[str, ...]:
    if type(request) is not PublicCheckerChallengeRequest:
        raise TypeError("exact public checker request required")
    return (PYTHON_PATH, "-I", "-c", PUBLIC_CHECKER_RUNNER_SOURCE,
            _canonical(request.as_dict(remaining_seconds=remaining_seconds)).decode())


def is_public_checker_process_arguments(arguments) -> bool:
    if (type(arguments) is not tuple or len(arguments) != 5
            or arguments[:4] != (PYTHON_PATH, "-I", "-c", PUBLIC_CHECKER_RUNNER_SOURCE)):
        return False
    try:
        value = json.loads(arguments[4])
        request = PublicCheckerChallengeRequest(**{k: value[k] for k in (
            "run_id", "attempt_id", "stage", "checker_sha256", "expected_manifest_sha256", "spec_sha256")})
        return value == request.as_dict(remaining_seconds=value["remaining_seconds"]) and _canonical(value).decode() == arguments[4]
    except (ValueError, TypeError, KeyError):
        return False


@dataclass(frozen=True)
class PublicCheckerChallengeResult:
    receipt: dict

    def __post_init__(self):
        validate_public_checker_receipt(self.receipt)

    def as_dict(self) -> dict:
        return json.loads(_canonical(self.receipt))

    @property
    def mechanism_eligible(self) -> bool:
        p = self.receipt
        original = p["results"][0]
        return (p["workspace_unchanged"] is True and p["variant_manifest"]["has_assert"] is True
                and p["registered_test_paths_batch_unchanged"] is True and p["registered_test_paths_unchanged"] is True
                and len(p["variant_manifest"]["variants"]) >= 1
                and all(row["process_reaped"] and row["streams_drained"] and row["process_group_quiescent"]
                        for row in p["results"])
                and original["classification"] == ("assertion_failure" if p["request"]["stage"] == "baseline" else "pass"))

    @property
    def public_report(self) -> str:
        p = self.receipt
        packet = {"schema": "rsi-memory-v1.public-checker-challenge-packet/v1", "stage": p["request"]["stage"],
                  "spec_sha256": p["spec_sha256"], "checker_sha256": p["request"]["checker_sha256"],
                  "variant_manifest_sha256": p["variant_manifest_sha256"], "variants": p["variant_manifest"]["variants"],
                  "results": [{k: row[k] for k in ("variant_id", "classification", "exception_type", "system_exit_code",
                       "exit_code", "timed_out", "stdout", "stderr", "stdout_truncated", "stderr_truncated")}
                              for row in p["results"]],
                  "interpretation": "These are executed public challenges, not oracles. Judge each omission against the original public contract; unsupported or inapplicable cases need not pass. Do not weaken the original contract or existing tests."}
        value = _canonical(packet).decode()
        if len(value.encode()) > 65536:
            raise ValueError("challenge packet exceeds public input bound")
        return value


def validate_public_checker_receipt(payload: dict) -> None:
    """Validate finite identities and raw result bounds, not semantic validity."""
    if (type(payload) is not dict or payload.get("schema") != RECEIPT_SCHEMA
            or set(payload) not in (_RECEIPT_FIELDS, _RECEIPT_FIELDS | PUBLIC_CHECKER_PORT_RECEIPT_FIELDS)):
        raise ValueError("public checker receipt schema differs")
    request = payload.get("request", {})
    try:
        typed = PublicCheckerChallengeRequest(**{k: request[k] for k in (
            "run_id", "attempt_id", "stage", "checker_sha256", "expected_manifest_sha256", "spec_sha256")})
        if request != typed.as_dict(remaining_seconds=request["remaining_seconds"]):
            raise ValueError("public checker request differs")
        manifest = payload["variant_manifest"]
        variants, results = manifest["variants"], payload["results"]
        if (type(manifest) is not dict or set(manifest) != {"schema", "checker_sha256", "checker_bytes", "original_ast_sha256",
                "has_assert", "explicit_keyword_candidates", "variant_limit", "variants"}
                or manifest["schema"] != MANIFEST_SCHEMA or manifest["variant_limit"] != 8
                or type(manifest["checker_bytes"]) is not int or not 0 < manifest["checker_bytes"] <= 65536
                or type(manifest["explicit_keyword_candidates"]) is not int or manifest["explicit_keyword_candidates"] < 0
                or type(variants) is not list or len(variants) != min(8, manifest["explicit_keyword_candidates"])
                or type(results) is not list or not results):
            raise ValueError("public checker manifest shape differs")
        for ordinal, variant in enumerate(variants, 1):
            if (type(variant) is not dict or set(variant) != {"variant_id", "operation", "call_position", "keyword_index",
                    "keyword_name", "keyword_name_sha256", "source_sha256", "source_bytes", "ast_sha256"}
                    or variant["variant_id"] != f"delete-keyword-{ordinal:02d}"
                    or variant["operation"] != "delete_one_explicit_call_keyword"
                    or type(variant["call_position"]) is not list or len(variant["call_position"]) != 4
                    or any(type(v) is not int or v < 0 for v in variant["call_position"])
                    or variant["call_position"][0] < 1 or variant["call_position"][2] < variant["call_position"][0]
                    or type(variant["keyword_index"]) is not int or variant["keyword_index"] < 0
                    or variant["keyword_name"] is not None and (type(variant["keyword_name"]) is not str
                        or not variant["keyword_name"].isidentifier() or len(variant["keyword_name"].encode()) > 256
                        or _sha(variant["keyword_name"].encode()) != variant["keyword_name_sha256"])
                    or any(not _hex(variant[k]) for k in ("keyword_name_sha256", "source_sha256", "ast_sha256"))
                    or type(variant["source_bytes"]) is not int or not 0 < variant["source_bytes"] <= 131072):
                raise ValueError("public checker mutation shape differs")
        if (payload["request_sha256"] != _sha(_canonical(request))
                or payload["spec_sha256"] != PUBLIC_CHECKER_CHALLENGE_SPEC_SHA256
                or payload["runner_source_sha256"] != PUBLIC_CHECKER_RUNNER_SHA256
                or payload["variant_manifest_sha256"] != _sha(_canonical(manifest))
                or manifest["checker_sha256"] != typed.checker_sha256
                or type(manifest["has_assert"]) is not bool or type(variants) is not list or len(variants) > 8
                or len(results) != len(variants) + 1
                or [row["variant_id"] for row in results] != ["original"] + [v["variant_id"] for v in variants]
                or payload["precommit"]["variant_manifest"] != manifest
                or payload["precommit"]["variant_manifest_sha256"] != payload["variant_manifest_sha256"]
                or payload["precommit"]["request_sha256"] != payload["request_sha256"]
                or typed.expected_manifest_sha256 is not None and typed.expected_manifest_sha256 != payload["variant_manifest_sha256"]
                or payload["bwrap_path"] != BWRAP_PATH or payload["bwrap_sha256"] != BWRAP_SHA256
                or payload["python_path"] != PYTHON_PATH or type(payload["host_batch_process_count"]) is not int or payload["host_batch_process_count"] != 1
                or type(payload["registered_check_count"]) is not int or payload["registered_check_count"] != len(results)
                or type(payload["sandbox_child_process_count"]) is not int
                or payload["sandbox_child_process_count"] != sum(r["sandbox_argv_sha256"] is not None for r in results)
                or payload["author_runtime_readonly_proven"] is not False or payload["mutants_are_oracles"] is not False
                or any(not _hex(payload[k]) for k in ("workspace_before_sha256", "workspace_after_sha256"))
                or payload["workspace_unchanged"] is not (payload["workspace_before_sha256"] == payload["workspace_after_sha256"])):
            raise ValueError("public checker receipt identity differs")
        times = [payload[k] for k in ("started_monotonic", "ended_monotonic", "runner_deadline_monotonic")]
        if (any(type(v) not in (int, float) or not math.isfinite(v) for v in times)
                or not times[0] <= times[1] <= times[2]
                or abs(times[2] - times[0] - request["remaining_seconds"]) > 1e-6
                or payload["sandbox_policy"] != PUBLIC_CHECKER_CHALLENGE_SPEC["sandbox_policy"]
                or payload["classification_scope"] != PUBLIC_CHECKER_CHALLENGE_SPEC["classification_scope"]
                or payload["runner_clock_scope"] != "container_monotonic; outer process is bounded by the original host lease deadline"):
            raise ValueError("public checker timing/policy differs")
        commitment = payload["precommit"]
        if (set(commitment) != {"schema", "request_sha256", "variant_manifest", "variant_manifest_sha256", "committed_monotonic",
                "workspace_before_sha256", "parse_error", "registered_test_paths_manifest_sha256"}
                or commitment["schema"] != "rsi-memory-v1.public-checker-challenge-precommit/v1"
                or commitment["workspace_before_sha256"] != payload["workspace_before_sha256"]
                or commitment["parse_error"] not in (None, "SyntaxError", "UnicodeDecodeError", "ValueError", "RecursionError")
                or type(commitment["committed_monotonic"]) not in (int, float)
                or not times[0] <= commitment["committed_monotonic"] <= times[1]):
            raise ValueError("public checker precommit differs")
        if (payload["registered_test_paths_manifest_sha256"] != _sha(_canonical(payload["registered_test_paths_manifest"]))
                or payload["precommit"]["registered_test_paths_manifest_sha256"] != payload["registered_test_paths_manifest_sha256"]
                or type(payload["registered_test_paths_batch_unchanged"]) is not bool
                or type(payload["registered_test_paths_unchanged"]) is not bool
                or payload["registered_test_paths_scope"] != "registered test-path policy only; test/tests directory segments and test_*.py/*_test.py"):
            raise ValueError("registered test-path evidence differs")
        tests = payload["registered_test_paths_manifest"]
        if type(tests) is not dict or len(tests) > 10000:
            raise ValueError("registered test-path manifest is unbounded")
        for path, identity in tests.items():
            parts = path.split("/") if type(path) is str else []
            if (not parts or path.startswith("/") or any(p in ("", ".", "..") for p in parts)
                    or not (any(p in ("test", "tests") for p in parts) or parts[-1].startswith("test_") and parts[-1].endswith(".py") or parts[-1].endswith("_test.py"))
                    or type(identity) is not dict or set(identity) != {"sha256", "bytes", "mode"}
                    or not _hex(identity["sha256"]) or type(identity["bytes"]) is not int or not 0 <= identity["bytes"] <= 16777216
                    or type(identity["mode"]) is not int or not 0 <= identity["mode"] <= 4095):
                raise ValueError("registered test-path entry differs")
        source_identities = [(typed.checker_sha256, manifest["checker_bytes"])] + [(v["source_sha256"], v["source_bytes"]) for v in variants]
        previous_end = commitment["committed_monotonic"]
        for row, identity in zip(results, source_identities):
            if (type(row) is not dict or set(row) != _RESULT_FIELDS
                    or row["classification"] not in ("pass", "assertion_failure", "exception", "system_exit", "timeout", "unclassified_exit", "not_run_deadline")
                    or type(row["timed_out"]) is not bool
                    or any(type(row[k]) is not bool for k in ("process_reaped", "streams_drained", "process_group_quiescent"))
                    or (row["source_sha256"], row["source_bytes"]) != identity
                    or type(row["source_bytes"]) is not int
                    or row["exception_type"] is not None and (type(row["exception_type"]) is not str or not row["exception_type"].isidentifier() or len(row["exception_type"]) > 128)
                    or row["exit_code"] is not None and type(row["exit_code"]) is not int
                    or row["system_exit_code"] is not None and type(row["system_exit_code"]) is not int
                    or any(type(row[k]) not in (int, float) or not math.isfinite(row[k]) for k in ("started_monotonic", "ended_monotonic", "timeout_seconds"))
                    or not previous_end <= row["started_monotonic"] <= row["ended_monotonic"] <= times[1]
                    or not 0 <= row["timeout_seconds"] <= 5
                    or row["classification"] == "timeout" and not row["timed_out"]
                    or row["timed_out"] and row["classification"] != "timeout"):
                raise ValueError("public checker result shape differs")
            previous_end = row["ended_monotonic"]
            category = row["classification"]
            if ((category == "not_run_deadline") is not (row["sandbox_argv_sha256"] is None)
                    or row["sandbox_argv_sha256"] is not None and not _hex(row["sandbox_argv_sha256"])):
                raise ValueError("public checker actual-start boundary differs")
            if (category in ("pass", "assertion_failure", "exception", "system_exit") and (
                    row["exit_code"] != {"pass": 0, "assertion_failure": 1, "exception": 2, "system_exit": 3}[category]
                    or not all(row[k] for k in ("process_reaped", "streams_drained", "process_group_quiescent")))
                    or category == "assertion_failure" and row["exception_type"] != "AssertionError"
                    or category == "system_exit" and row["exception_type"] != "SystemExit"
                    or category == "pass" and (row["exception_type"] is not None or row["system_exit_code"] is not None)
                    or category == "exception" and (type(row["exception_type"]) is not str or not row["exception_type"].isidentifier() or len(row["exception_type"]) > 128)):
                raise ValueError("public checker exception classification differs")
            for stream in ("stdout", "stderr"):
                if (type(row[stream]) is not str or len(row[stream].encode()) > 2048
                        or type(row[stream + "_bytes"]) is not int or row[stream + "_bytes"] < 0
                        or not _hex(row[stream + "_sha256"]) or type(row[stream + "_truncated"]) is not bool
                        or row[stream + "_truncated"] is not (row[stream + "_bytes"] > 2048)):
                    raise ValueError("public checker stream evidence differs")
    except (KeyError, TypeError) as error:
        raise ValueError("public checker receipt fields are missing") from error


def parse_public_checker_output(stdout: str, request: PublicCheckerChallengeRequest, *, remaining_seconds: float,
                                baseline_test_manifest_sha256: str | None = None) -> PublicCheckerChallengeResult:
    if type(stdout) is not str or len(stdout.encode()) > 4194304:
        raise ValueError("bounded public checker output required")
    lines = stdout.splitlines()
    if len(lines) != 2:
        raise ValueError("public checker needs one precommit and one result")
    precommit, payload = (json.loads(line) for line in lines)
    if (payload.get("precommit") != precommit or payload.get("request") != request.as_dict(remaining_seconds=remaining_seconds)
            or payload.get("runner_source_sha256") is not None):
        raise ValueError("public checker precommit/request differs")
    payload["runner_source_sha256"] = PUBLIC_CHECKER_RUNNER_SHA256
    payload["registered_test_paths_unchanged"] = (
        request.stage == "baseline" if baseline_test_manifest_sha256 is None
        else payload["registered_test_paths_manifest_sha256"] == baseline_test_manifest_sha256)
    return PublicCheckerChallengeResult(payload)
