"""Physical C5 evidence view for the unchanged Matplotlib environment verifier.

Only three explicitly named, hash-pinned historical router sources are read
from the real C5 archive. All other files must still match their original live
pins. Nothing is imported from the view and no verifier predicate is replaced.
Registered scenario assets are copied/hash-checked opaquely into a private
temporary directory, which is removed before this context returns to a solver.
"""

from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import stat
from tempfile import TemporaryDirectory

SCENARIO_ID = "swe-context-matplotlib-online10-v1"
STUDY = "artifacts/rsi-memory-v1/nine-repo-v2-medium-20261116-001/continuation-005"
ARCHIVE = STUDY + "/source-freeze-001/source-archive"
MANIFEST = {
    "path": STUDY + "/matplotlib-environment-001/qualification-001/environment-manifest.json",
    "sha256": "97fc70fdb2605a54d1c7783051e0adf2cffcfd0c5b89703a5134a01a290057fc",
}
RELOCATIONS = {
    "tools/rsi_memory_study/multirepo_codex_audit.py":
        "a3ee87bfe78bf305bc5b4110fba19f86efd4fdc2715ffa3eccef77a5e97aced6",
    "tools/rsi_memory_study/run_five_repo.py":
        "ec0a85a57535e1edd4acbadc6dae34f8a982326e163f6e5c7d712e5df96e52a4",
    "tools/rsi_memory_study/run_multirepo_codex.py":
        "ca3c8b5593128959b262e6f671d8e17d003bd8f1f8ca8a153916a11c599543e2",
}
SOURCE_COUNT = 346
MAX_FILES = 4096
MAX_TOTAL_BYTES = 768 * 1024 * 1024
MAX_FILE_BYTES = 128 * 1024 * 1024


def _require(condition, code):
    if not condition:
        raise ValueError(code)


def _digest(raw):
    return hashlib.sha256(raw).hexdigest()


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, allow_nan=False).encode()


def _hash(value):
    return type(value) is str and len(value) == 64 and all(x in "0123456789abcdef" for x in value)


def _relative(value):
    _require(type(value) is str and value and "\\" not in value and "\0" not in value,
             "evidence_view_invalid_relative_path")
    path = PurePosixPath(value)
    _require(not path.is_absolute() and path.as_posix() == value and path.parts
             and not any(part in (".", "..") for part in path.parts),
             "evidence_view_invalid_relative_path")
    return Path(*path.parts)


def _identity(value):
    return value.st_dev, value.st_ino, value.st_size, value.st_mtime_ns, value.st_ctime_ns


class _PhysicalView:
    def __init__(self, root, target):
        self.root, self.target = root, target
        self.rows = {}
        self.total = 0
        self.relocations = []

    def copy(self, logical, expected, *, archive=False):
        _require(_hash(expected), "evidence_view_invalid_digest")
        relative = _relative(logical)
        if logical in self.rows:
            _require(self.rows[logical]["sha256"] == expected, "evidence_view_conflicting_pin")
            return self.target / relative
        origin_relative = Path(ARCHIVE) / relative if archive else relative
        origin = self.root / origin_relative
        _require(not any(path.is_symlink() for path in (origin, *origin.parents)
                         if path != self.root and self.root in path.parents),
                 "evidence_view_symlink_origin")
        before = origin.stat()
        _require(stat.S_ISREG(before.st_mode) and before.st_nlink == 1,
                 "evidence_view_origin_not_regular")
        _require(len(self.rows) < MAX_FILES and before.st_size <= MAX_FILE_BYTES
                 and self.total + before.st_size <= MAX_TOTAL_BYTES,
                 "evidence_view_bounds_exceeded")
        destination = self.target / relative
        destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        digest = hashlib.sha256()
        with origin.open("rb") as source, destination.open("xb") as output:
            for chunk in iter(lambda: source.read(1024 * 1024), b""):
                digest.update(chunk)
                output.write(chunk)
        _require(digest.hexdigest() == expected and _identity(origin.stat()) == _identity(before),
                 "evidence_view_origin_pin_changed")
        destination.chmod(0o400)
        self.total += before.st_size
        self.rows[logical] = {"origin": origin_relative.as_posix(), "sha256": expected,
                              "bytes": before.st_size}
        if archive:
            current = self.root / relative
            current_sha = _digest(current.read_bytes())
            self.relocations.append({
                "logical_path": logical, "historical_sha256": expected,
                "origin": {"path": origin_relative.as_posix(), "sha256": expected},
                "live_current_sha256": current_sha,
                "live_current_matches_historical": current_sha == expected,
            })
        return destination

    def pin(self, reference):
        _require(type(reference) is dict and set(reference) == {"path", "sha256"},
                 "evidence_view_invalid_pin")
        return self.copy(reference["path"], reference["sha256"])

    def document(self, reference):
        value = json.loads(self.pin(reference).read_bytes())
        _require(type(value) is dict, "evidence_view_expected_metadata_object")
        return value

    def scenario(self, relative_root, yaml_sha256):
        _require(relative_root == "benchmarks/coding_agent_memory_continuity/repository_scenarios/" + SCENARIO_ID,
                 "evidence_view_outside_selected_scenario")
        directory = self.root / _relative(relative_root)
        _require(directory.is_dir() and not directory.is_symlink(), "evidence_view_scenario_not_directory")
        count = total = 0
        opaque_rows = []
        for parent, directories, files in os.walk(directory, followlinks=False):
            for name in directories:
                _require(not (Path(parent) / name).is_symlink(), "evidence_view_scenario_symlink")
            for name in sorted(files):
                source = Path(parent) / name
                _require(not source.is_symlink() and source.is_file(), "evidence_view_scenario_not_regular")
                # These are exactly the finite registered scenario's assets;
                # their contents and filenames never enter the public receipt.
                raw_sha = _digest(source.read_bytes())
                logical = source.relative_to(self.root).as_posix()
                self.copy(logical, raw_sha)
                count += 1
                total += self.rows[logical]["bytes"]
                opaque_rows.append({"path_sha256": _digest(logical.encode()),
                                    "sha256": raw_sha, "bytes": self.rows[logical]["bytes"]})
        yaml = self.target / relative_root / "scenario.yaml"
        _require(_digest(yaml.read_bytes()) == yaml_sha256, "evidence_view_scenario_manifest_changed")
        return {"files": count, "bytes": total,
                "opaque_inventory_sha256": _digest(_canonical(sorted(opaque_rows, key=lambda row: row["path_sha256"])))}

    def recheck(self):
        for logical, record in self.rows.items():
            origin = self.root / record["origin"]
            staged = self.target / logical
            _require(_digest(origin.read_bytes()) == record["sha256"]
                     and _digest(staged.read_bytes()) == record["sha256"],
                     "evidence_view_input_or_copy_changed")
        for relocated in self.relocations:
            _require(_digest((self.root / relocated["logical_path"]).read_bytes())
                     == relocated["live_current_sha256"], "evidence_view_current_source_changed")


@contextmanager
def matplotlib_evidence_view(root: Path, manifest_pin: dict):
    """Yield a physical temporary root and payload-free historical-scope proof.

    Caller must invoke unchanged ``verify_task_environment(view, manifest_pin)``.
    This function itself starts no process and does not construct a capability.
    The verifier still checks every manifest/source/qualification hash normally.
    """
    _require(manifest_pin == MANIFEST, "evidence_view_requires_exact_C5_Matplotlib_manifest")
    root = Path(root).resolve(strict=True)
    receipt = {
        "schema": "memory-rule-search.matplotlib-physical-evidence-view/v1",
        "manifest": dict(manifest_pin), "source_scope": "historical_C5_source_evidence_not_live_source_equality",
        "verifier_predicates_replaced": False, "capability_fabricated": False,
        "archive_root": ARCHIVE, "temporary_view_removed": False,
        "helper_sha256": _digest(Path(__file__).read_bytes()),
    }
    with TemporaryDirectory(prefix="rsi-mpl-evidence-view-") as temporary:
        target = Path(temporary).resolve(strict=True)
        view = _PhysicalView(root, target)
        manifest = view.document(manifest_pin)
        _require(manifest.get("scenario_id") == SCENARIO_ID, "evidence_view_wrong_scenario")
        view.pin(manifest["solver_lock"])
        observations = view.document(manifest["matplotlib_diagnostic_artifact_observations"])
        pins = observations.get("source_pins")
        _require(type(pins) is dict and len(pins) == SOURCE_COUNT == observations.get("source_count")
                 and observations.get("source_pins_sha256") == _digest(_canonical(pins)),
                 "evidence_view_source_inventory_changed")
        for logical, expected in pins.items():
            _require(logical.startswith(("src/", "tools/", "tests/")), "evidence_view_non_source_pin")
            if logical in RELOCATIONS:
                _require(expected == RELOCATIONS[logical], "evidence_view_archive_alias_digest_changed")
            view.copy(logical, expected, archive=logical in RELOCATIONS)
        _require(set(RELOCATIONS) <= set(pins), "evidence_view_missing_archive_alias")
        for name in ("baseline_metadata", "synthetic_guards", "production_container_probe", "owned_absence"):
            view.pin(observations[name])
        for case in observations["cases"]:
            view.pin(case["command"])
        interpreter = view.document(manifest["task_interpreter_observations"])
        for row in interpreter["observations"].values():
            view.pin(row["owned_run_receipt"])
        view.pin(manifest["qualification_observations"])
        for row in manifest["qualifications"].values():
            _require(set(row) == {"baseline", "reference"}, "evidence_view_qualification_kinds_changed")
            for kind in ("baseline", "reference"):
                result_pin = row[kind]
                result = view.document(result_pin)
                directory = PurePosixPath(result_pin["path"]).parent.as_posix()
                request = view.document({"path": directory + "/request.json",
                                         "sha256": result["request_sha256"]})
                view.copy(directory + "/qualify.py", request["qualifier_sha256"])
        receipt["scenario_assets"] = view.scenario(manifest["scenario_root"], manifest["scenario_yaml_sha256"])
        receipt.update(
            source_count=len(pins), source_relocations=view.relocations,
            copied_files=len(view.rows), copied_bytes=view.total,
            physical_input_inventory_sha256=_digest(_canonical([
                {"logical_path_sha256": _digest(logical.encode()), **record}
                for logical, record in sorted(view.rows.items())
            ])),
        )
        view.recheck()
        try:
            yield target, receipt
        finally:
            view.recheck()
    receipt["temporary_view_removed"] = not target.exists()
    _require(receipt["temporary_view_removed"], "evidence_view_cleanup_unproven")
