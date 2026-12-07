"""Provision one exact public evaluator image for the external history campaign."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
from tempfile import TemporaryDirectory

from tools.memory_rule_search.loop import parse_json


SCHEMA = "personal-memory/external-history-image-provision/v1"
RETIRE_SCHEMA = "personal-memory/external-history-image-retirement/v1"
IMAGE_ID = re.compile(r"sha256:[a-f0-9]{64}\Z")
VIBE_REFERENCE = re.compile(r"docker\.io/swerebenchv2/[a-z0-9_.-]+@sha256:[a-f0-9]{64}\Z")
EVO_REFERENCE = re.compile(r"docker\.io/swebench/sweb\.eval\.x86_64\.[a-z0-9_.-]+@sha256:[a-f0-9]{64}\Z")
_INSPECT = "{{.Os}}/{{.Architecture}} {{.Id}}\n{{json .RepoDigests}}"
_VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+[-+.A-Za-z0-9]*\Z")


def _require(condition, stage):
    if not condition:
        raise ValueError(stage)


def _save(path, body):
    with path.open("x", encoding="utf-8") as file:
        json.dump(body, file, sort_keys=True, indent=2)
        file.write("\n")


def _docker(args, *, timeout=15, isolated=False, quiet=False):
    environment = {"PATH": os.environ.get("PATH", os.defpath), "LC_ALL": "C"} if isolated else None
    return subprocess.run(("docker", *args), env=environment, stdin=subprocess.DEVNULL,
                          stdout=subprocess.DEVNULL if quiet else subprocess.PIPE,
                          stderr=subprocess.DEVNULL if quiet else subprocess.PIPE,
                          timeout=timeout, check=False)


def _text(value):
    _require(type(value) is bytes and len(value) <= 4096, "unexpected Docker metadata size")
    try:
        return value.decode("ascii").strip()
    except UnicodeError:
        raise ValueError("unexpected Docker metadata encoding") from None


def _endpoint():
    result = _docker(("context", "inspect", "--format", '{{(index .Endpoints "docker").Host}}'))
    _require(result.returncode == 0 and not _text(result.stderr), "current Docker endpoint is unverified")
    endpoint = _text(result.stdout)
    address = endpoint.removeprefix("unix://")
    override = os.environ.get("DOCKER_HOST")
    _require(endpoint.startswith("unix:///") and address.startswith("/") and ".." not in Path(address).parts
             and all(32 <= ord(char) < 127 for char in address) and not any(char in address for char in ("?", "#"))
             and (not override or override == endpoint), "image provisioning requires the active unambiguous local Unix Docker endpoint")
    try:
        socket = stat.S_ISSOCK(Path(address).stat().st_mode)
    except OSError:
        socket = False
    _require(socket, "local Docker socket is unverified")
    return endpoint


def _healthy(command):
    result = _docker((*command, "version", "--format", "{{.Server.Version}}"), isolated=True)
    _require(result.returncode == 0 and not _text(result.stderr) and _VERSION.fullmatch(_text(result.stdout)),
             "local Docker daemon health is unverified")


def _inspect(command, reference, *, include_aliases=False):
    template = _INSPECT + "\n{{json .RepoTags}}" if include_aliases else _INSPECT
    result = _docker((*command, "image", "inspect", "--format", template, reference), isolated=True)
    stdout, stderr = _text(result.stdout), _text(result.stderr)
    if result.returncode != 0:
        names = (reference, reference.removeprefix("docker.io/"))
        absence = {f"{prefix}No such image: {name}" for name in names
                   for prefix in ("", "Error: ", "Error response from daemon: ")}
        _require(result.returncode == 1 and not stdout and stderr in absence, "image inspection error is not exact absence")
        return None
    lines = stdout.splitlines()
    _require(not stderr and len(lines) == (3 if include_aliases else 2), "cached image inspection metadata is incomplete")
    head = lines[0].split()
    try:
        digests = json.loads(lines[1])
        tags = json.loads(lines[2]) if include_aliases else None
    except json.JSONDecodeError:
        raise ValueError("cached image repository digest metadata is invalid") from None
    _require(len(head) == 2 and head[0] == "linux/amd64" and IMAGE_ID.fullmatch(head[1])
             and type(digests) is list and all(type(digest) is str for digest in digests)
             and reference.removeprefix("docker.io/") in {digest.removeprefix("docker.io/") for digest in digests},
             "cached image platform or repository digest differs from the exact pin")
    if include_aliases:
        _require(tags is None or type(tags) is list and all(type(tag) is str for tag in tags), "invalid image tag metadata")
        aliases = bool(tags) or len({value.removeprefix("docker.io/") for value in digests}) != 1
        return head[1], aliases
    return head[1]


def _vibe_reference(backend, task):
    case = backend.runtime.case(task)
    row = backend.rows[task]
    ref = case.platform_image
    _require(case.instance_id == task and case.repository == row["repository"] and case.base_commit == row["base_commit"]
             and VIBE_REFERENCE.fullmatch(ref) and ref.split("@", 1)[0] == row["official_image_tag"].rsplit(":", 1)[0],
             "Vibe image does not belong to the bound task and immutable platform pin")
    return ref


def _vibe(backend, task, audit):
    ref = _vibe_reference(backend, task)
    body = {"schema": SCHEMA, "instance_id": task, "platform_image": ref, "provider_called": False,
            "cached_before": None, "pull_exit": None, "image_id": None, "status": "blocked"}
    try:
        endpoint = _endpoint()
        body["local_endpoint_sha256"] = hashlib.sha256(endpoint.encode()).hexdigest()
        with TemporaryDirectory(prefix="aml-external-public-docker-config-") as tmp:
            # An explicit empty Hub entry prevents discovery of the normal credential store.
            _save(Path(tmp) / "config.json", {"auths": {"https://index.docker.io/v1/": {}}})
            command = ("--config", tmp, "--host", endpoint)
            _healthy(command)
            image = _inspect(command, ref)
            body["cached_before"] = image is not None
            if image is None:
                _save(audit.with_name(audit.stem + "-request.json"), {**body, "status": "exact_absence_pull_registered"})
                try:
                    pull = _docker((*command, "pull", "--platform=linux/amd64", ref),
                                   timeout=1800, isolated=True, quiet=True)
                except subprocess.TimeoutExpired:
                    body["pull_exit"] = "timeout"
                    raise ValueError("Vibe public image pull timed out") from None
                body["pull_exit"] = pull.returncode
                _require(pull.returncode == 0, "Vibe public image pull failed")
                image = _inspect(command, ref)
                _require(image is not None, "Vibe public image absent after successful pull")
            body.update(image_id=image, status="verified")
    except (OSError, subprocess.TimeoutExpired, ValueError) as exc:
        body["error_type"] = type(exc).__name__
        _save(audit, body)
        raise
    _save(audit, body)
    return image


def provision_image(backend, task, audit):
    """Return the immutable local image ID and write an exclusive ownership audit."""
    path = Path(audit)
    _require(path.parent.is_dir() and not path.exists() and not path.is_symlink(), "image provisioning audit must be exclusive")
    if backend.benchmark == "evoagentbench":
        image = backend.runtime.pull(task, path)
        _require(IMAGE_ID.fullmatch(image), "Evo pull did not return an exact image ID")
        return image
    _require(backend.benchmark == "vibemembench", "unsupported external benchmark image runtime")
    request = path.with_name(path.stem + "-request.json")
    _require(not request.exists() and not request.is_symlink(), "an earlier Vibe pull request already owns this audit")
    return _vibe(backend, task, path)


def _owned_audit(path):
    _require(path.is_file() and not path.is_symlink() and path.stat().st_size <= 8192,
             "ordinary bounded image audit required")
    raw = path.read_bytes()
    _require(len(raw) <= 8192, "image audit exceeded its metadata bound")
    body = parse_json(raw)
    _require(type(body) is dict, "image ownership audit must be an object")
    return body, hashlib.sha256(raw).hexdigest()


def _retire_vibe(provision, audit, result):
    result["phase"] = "absence_registration"
    prior, request_sha = _owned_audit(audit.with_name(audit.stem + "-request.json"))
    identity = ("schema", "instance_id", "platform_image", "local_endpoint_sha256")
    _require(all(prior.get(key) == provision.get(key) for key in identity)
             and prior.get("status") == "exact_absence_pull_registered" and prior.get("provider_called") is False
             and prior.get("cached_before") is False and prior.get("pull_exit") is None and prior.get("image_id") is None,
             "fresh image does not have an exact earlier absence registration")
    result["pull_request_sha256"] = request_sha
    result["phase"] = "endpoint"
    endpoint = _endpoint()
    _require(hashlib.sha256(endpoint.encode()).hexdigest() == provision.get("local_endpoint_sha256"),
             "retirement endpoint differs from the original pull")
    reference, image_id = provision["platform_image"], provision["image_id"]
    with TemporaryDirectory(prefix="aml-external-image-retirement-") as tmp:
        _save(Path(tmp) / "config.json", {"auths": {"https://index.docker.io/v1/": {}}})
        command = ("--config", tmp, "--host", endpoint)
        _healthy(command)
        result["phase"] = "pre_remove_inspection"
        present = _inspect(command, reference, include_aliases=True)
        if present is None:
            result.update(status="already_absent", exact_reference_absent=True)
            return
        _require(present[0] == image_id, "local image ID differs from this campaign's successful pull")
        if present[1]:
            result["status"] = "retained_shared_reference"
            return
        result["phase"] = "exact_remove"
        remove = _docker((*command, "image", "rm", "--no-prune", reference), timeout=60, isolated=True, quiet=True)
        result["remove_exit"] = remove.returncode
        result["phase"] = "post_remove_inspection"
        after = _inspect(command, reference)
        if after is None:
            status = "retired" if remove.returncode == 0 else "absent_after_remove_error"
            result.update(status=status, exact_reference_absent=True)
        else:
            _require(after == image_id, "local image changed during retirement")
            result["status"] = "retained_reference_present"


def retire_image(backend, task, provision_audit, output):
    """Retire an owned reference after the caller verifies exact container absence."""
    path, audit = Path(output), Path(provision_audit)
    _require(path.parent.is_dir() and not path.exists() and not path.is_symlink(), "image retirement audit must be exclusive")
    result = {"schema": RETIRE_SCHEMA, "instance_id": task, "provider_called": False,
              "status": "blocked", "phase": "ownership", "exact_reference_absent": False, "remove_exit": None}
    try:
        provision, audit_sha = _owned_audit(audit)
        result["provision_audit_sha256"] = audit_sha
        benchmark = backend.benchmark
        if benchmark == "vibemembench":
            reference = _vibe_reference(backend, task)
            _require(provision.get("schema") == SCHEMA and provision.get("status") == "verified",
                     "Vibe provision audit did not verify the exact image")
        else:
            _require(benchmark == "evoagentbench", "unsupported external benchmark image runtime")
            reference = backend.binding(task)["platform_image"]
            _require(EVO_REFERENCE.fullmatch(reference), "unexpected Evo immutable image namespace")
        image_id = provision.get("image_id")
        cached = provision.get("cached_before")
        exit_code = provision.get("pull_exit")
        _require(provision.get("instance_id") == task and provision.get("platform_image") == reference
                 and provision.get("provider_called") is False and IMAGE_ID.fullmatch(image_id or "")
                 and (cached is True and exit_code is None or cached is False and type(exit_code) is int and exit_code == 0),
                 "image provision audit does not establish valid ownership or existing cache")
        result.update(platform_image=reference, image_id=image_id)
        if cached:
            result["status"] = "retained_preexisting"
        elif benchmark == "evoagentbench":
            result["status"] = "retained_unbound_endpoint"
        else:
            _retire_vibe(provision, audit, result)
    except (KeyError, OSError, TypeError, subprocess.TimeoutExpired, ValueError) as exc:
        result["failure_type"] = type(exc).__name__
    _save(path, result)
    return result["status"]
