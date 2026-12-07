"""Pinned PSF httpbin service for qualified Requests evaluators."""

from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path

from . import clbench_checks as local
from .evoagentbench_runtime import _pinned_file


ASSETS = "preflight/requests-1766-fixture-001"
ARTIFACTS_SHA256 = "9ff53afbab88d4f46cad702b7fda56a419ca64e0ab2a8d6fcd608d6077d1d0b5"
REQUIREMENTS_SHA256 = "d81ba7e2e7f56304116a9f2b598a24917188c2ceab32557c2b0ff139ca8bccd7"
WHEEL_SHA256 = "8e28e67f72ead4419977c9f2dba4ce86ce08768ada30ef9a87288527bb925d00"
COMMIT = "888754822b81c9d8f1202a079c207ce8d9b8c037"
VERSION = "0.10.2"
URL = "http://127.0.0.1:18080/"
PYTHON = "/opt/miniconda3/envs/testbed/bin/python"
DESTINATION = "/tmp/aml-evo-httpbin"
EXPECTED_READINESS = {"get_status": 200, "digest_status": 401,
                      "digest_challenge": True, "challenge_cookie": True}


@dataclass(frozen=True)
class CasePins:
    commit: str
    public_witness_path: str
    public_witness_sha256: str
    controls_path: str
    controls_summary_sha256: str
    controls_closure_sha256: str
    official_script_sha256: str


CASES = {
    "psf__requests-1766": CasePins(
        "847735553aeda6e6633f2b32e14ba14ba86887a4",
        "preflight/httpbin-scope-extension-001/public-source-1766.json",
        "e9d74308818778916c7ae4ff066a8425a5c2e02890ddabc83d054330f61b726f",
        ASSETS + "/controls-002",
        "e2d0d04083ee31b096c0be3f8148e62dcc3890fb1a4cabbabe40b6c3f57ba004",
        "d8fea6a2c319a68cba090ddce95480063d73ebc81fc30405a8580cfb6604084b",
        "b145627c44c11bae0945a5fb4a1c857b28045d23c9411a52bed9da15d50a2373",
    ),
    "psf__requests-1921": CasePins(
        "3c88e520da24ae6f736929a750876e7654accc3d",
        "preflight/requests-1921-fixture-probe-001/public-source.json",
        "a2b4bb5e4913e78d25ba5436f6351ebe454042f105852085974ee15a070bd70d",
        "preflight/requests-1921-fixture-probe-001/controls-001",
        "7d947f2af4be419b3ff8018596f8fa813c075114667283472bbe73e749348822",
        "568c3986851c46b1aa611d7cfe54f960548c48eccb73719631a4376eff11f4bf",
        "4c596c4b6ececabff5f78c68fe25149ca8cd844f8a1004bf7f0c012dc1d1d3fb",
    ),
}

CHECK_WHEELS = """
import hashlib, json, pathlib, sys
wheelhouse = pathlib.Path(sys.argv[1])
observed = {file.name: hashlib.sha256(file.read_bytes()).hexdigest() for file in wheelhouse.iterdir()}
raise SystemExit(int(observed != json.load(sys.stdin)))
"""

READINESS = """
import json, time, urllib.error, urllib.request
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
for _ in range(80):
    try:
        with opener.open('http://127.0.0.1:18080/get', timeout=1) as response:
            assert response.status == 200
        break
    except OSError:
        time.sleep(0.25)
else:
    raise SystemExit(1)
try:
    opener.open('http://127.0.0.1:18080/digest-auth/auth/fixture-user/fixture-value', timeout=2)
except urllib.error.HTTPError as response:
    print(json.dumps({'get_status': 200, 'digest_status': response.code,
        'digest_challenge': response.headers.get('WWW-Authenticate', '').startswith('Digest '),
        'challenge_cookie': bool(response.headers.get('Set-Cookie'))}))
else:
    raise SystemExit(2)
"""


@dataclass(frozen=True)
class HttpbinFixture:
    wheelhouse: Path
    inventory: dict[str, str]
    requirements: bytes
    public_sources: dict[str, str]

    @classmethod
    def load(cls, study: Path):
        assets = study / ASSETS
        manifest = json.loads(_pinned_file(assets / "upstream-artifacts.json", ARTIFACTS_SHA256))
        requirements = _pinned_file(assets / "requirements.txt", REQUIREMENTS_SHA256)
        if (manifest["httpbin_release_commit"] != COMMIT or manifest["httpbin_release"] != VERSION
                or manifest["requirements_sha256"] != REQUIREMENTS_SHA256):
            raise ValueError("Evo httpbin provenance does not establish the pinned fixture")
        inventory = {item["file"]: item["sha256"] for item in manifest["dependency_artifacts"]}
        wheelhouse = assets / "wheelhouse"
        if (len(inventory) != 27 or inventory.get("httpbin-0.10.2-py2.py3-none-any.whl") != WHEEL_SHA256
                or wheelhouse.is_symlink() or set(inventory) != {file.name for file in wheelhouse.iterdir()}):
            raise ValueError("Evo httpbin wheelhouse has an unexpected inventory")
        for name, digest in inventory.items():
            _pinned_file(wheelhouse / name, digest)
        public_sources = {task: cls._verify_case(study, task, pins) for task, pins in CASES.items()}
        locked = requirements + f"\nhttpbin=={VERSION} --hash=sha256:{WHEEL_SHA256}\n".encode()
        return cls(wheelhouse, inventory, locked, public_sources)

    @staticmethod
    def _verify_case(study, task, pins):
        public = json.loads(_pinned_file(study / pins.public_witness_path, pins.public_witness_sha256))
        controls = study / pins.controls_path
        summary = json.loads(_pinned_file(controls / "summary.json", pins.controls_summary_sha256))
        closure = json.loads(_pinned_file(controls / "independent-closure-001.json", pins.controls_closure_sha256))
        base = summary.get("base", summary.get("baseline"))
        reference = summary["reference"]
        if (public["instance_id"] != task or public["base_commit"] != pins.commit
                or public["httpbin_url_lookup_line"] <= 0 or public["provider_called"] is not False
                or closure["instance_id"] != task or closure["controller_os_exit"] != 0
                or closure["post_exit_owned_absence"]["status"] != "absent"
                or closure["fixture_artifacts_sha256"] != ARTIFACTS_SHA256
                or closure["summary_sha256"] != pins.controls_summary_sha256 or closure["provider_called"] is not False
                or summary["instance_id"] != task or summary["provider_called"] is not False
                or summary["target_discriminates"] is not True
                or base["target"] is not False or reference["target"] is not True
                or any(result["official_shell_exit"] != 0 or result["official_parser_completed"] is not True
                       for result in (base, reference))
                or summary.get("official_exec_script_sha256", base.get("official_exec_script_sha256")) != pins.official_script_sha256):
            raise ValueError("Evo httpbin case lacks its own public base and green stock control proof")
        return public["public_source_sha256"]

    def binding(self, task, base_commit, official_script_sha256):
        pins = CASES[task]
        if base_commit != pins.commit or official_script_sha256 != pins.official_script_sha256:
            raise ValueError("Evo httpbin case differs from the qualified base or stock test script")
        return {"schema": "personal-memory/evo-httpbin-fixture/v2", "instance_id": task,
                "base_commit": pins.commit, "public_base_witness_sha256": pins.public_witness_sha256,
                "public_base_test_file_sha256": self.public_sources[task],
                "release": VERSION, "release_commit": COMMIT, "upstream_artifacts_sha256": ARTIFACTS_SHA256,
                "requirements_sha256": REQUIREMENTS_SHA256, "controls_summary_sha256": pins.controls_summary_sha256,
                "controls_closure_sha256": pins.controls_closure_sha256,
                "fixture_source_sha256": sha256(Path(__file__).read_bytes()).hexdigest(),
                "httpbin_url": URL, "container_network": "none"}

    def verify_public_base(self, container, task):
        raw = local._require(container.execute(
            "git", "-c", f"safe.directory={local.WORKDIR}", "show", "HEAD:test_requests.py",
        ), "evo_httpbin_public_base_unavailable")
        observed = sha256(raw).hexdigest()
        if observed != self.public_sources[task]:
            raise local.CLBenchEvaluationError("evo_httpbin_public_base_digest_differs")
        return observed

    def start(self, container):
        isolation = local._require(local._docker(
            "container", "inspect", "--format",
            "{{.HostConfig.NetworkMode}} {{.HostConfig.Privileged}} {{len .Mounts}} {{len .HostConfig.PortBindings}}",
            container.name,
        ), "evo_httpbin_isolation_query_failed").strip()
        if isolation != b"none false 0 0":
            raise local.CLBenchEvaluationError("evo_httpbin_container_isolation_unverified")
        wheelhouse = DESTINATION + "/wheelhouse"
        requirements = DESTINATION + "/requirements.txt"
        local._require(container.execute("mkdir", "-p", "-m", "700", wheelhouse), "evo_httpbin_directory_failed")
        local._require(local._docker("cp", str(self.wheelhouse) + "/.", container.name + ":" + wheelhouse),
                       "evo_httpbin_wheel_copy_failed")
        local._require(container.execute(PYTHON, "-c", CHECK_WHEELS, wheelhouse, data=json.dumps(self.inventory).encode()),
                       "evo_httpbin_copied_wheels_changed")
        local._require(container.execute(
            PYTHON, "-c", "import pathlib,sys; pathlib.Path(sys.argv[1]).write_bytes(sys.stdin.buffer.read())",
            requirements, data=self.requirements,
        ), "evo_httpbin_requirements_copy_failed")
        local._require(container.execute(
            PYTHON, "-m", "pip", "install", "--no-index", "--no-deps", "--no-build-isolation",
            "--disable-pip-version-check", "--no-input", "--require-hashes", "--find-links", wheelhouse,
            "--target", DESTINATION + "/site", "-r", requirements, cwd=DESTINATION, timeout=180,
        ), "evo_httpbin_offline_install_failed")
        local._require(local._docker(
            "exec", "-d", "-w", DESTINATION, "-e", "PYTHONPATH=" + DESTINATION + "/site", container.name,
            PYTHON, "-m", "gunicorn", "-b", "127.0.0.1:18080", "-k", "gevent", "httpbin:app",
        ), "evo_httpbin_start_failed")
        ready = json.loads(local._require(container.execute(PYTHON, "-c", READINESS, cwd=DESTINATION, timeout=30),
                                          "evo_httpbin_readiness_failed"))
        if ready != EXPECTED_READINESS:
            raise local.CLBenchEvaluationError("evo_httpbin_protocol_unverified")
        return ready
