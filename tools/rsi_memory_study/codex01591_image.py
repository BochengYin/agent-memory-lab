"""Pure request builder for one prospective Codex0.159.1 ARM64 image overlay.

Used only by the explicit finite NONE-only diagnostic runner opt-in.
A caller still needs reviewed build/artifact evidence, exact fresh image
inspection and separate native NONE-only qualification. Hooks/capture/memory
remain unsupported; this request builder grants none of those capabilities.
"""
from __future__ import annotations

from dataclasses import replace
import hashlib
import json
from pathlib import Path
import re

from agent_memory_lab.experiment_orchestrator.memory_probe_environment import (
    DEFAULT_PROBE_SOLVER_LOCK, probe_solver_admission_request,
)

SCHEMA = "rsi-memory-v1.codex01591-solver-overlay-lock/v1"
PARENT_ID = "sha256:782cacda4d45d4ec3430a31fecc46bad31421e6a7c33d8439001eb67ef118a41"
PARENT_LOCK_SHA256 = "0ce39e8ceec2df547f63894791c096221d73a793f9e7b4bdb59fb8b757977f0e"
METADATA = {
    "launcher_tarball_sha256": "ee2532f6abd38c08a7358c6a22fb4d5d58fe29f81812e11fe1842a0564e88016",
    "native_tarball_sha256": "c06c0bed5af67fc8d2815a9f756113855f97a05f7c755b45efea3b12bb060b1a",
    "launcher_response_sha256": "0bd6d6248491689f68d76e2d78e5563641c083bbe39b2d7b2f44020febbbd1e2",
    "native_response_sha256": "09e50375866a0a450f2385c1a9d95f554b2529dd84ad8b2695e492304b6a2c1a",
    "native_optional_alias": "npm:@openai/codex@0.159.1-linux-arm64",
    "launcher_integrity": "sha512-tCAmvOk40hcmVDefwV4Jae/i5eAMrl7qUCRYUq1uYiQGZoIIVSCa/b3Fs+0uXG46p4jaG2DzqhG/RIunvnOa1g==",
    "native_integrity": "sha512-SUuxUCTWkvmzrCPIpRHMlivwSsL2STeUv6Dqm/TkUwYFfaqAQqZ8uIq8+d3SnYJsXiz1bkoiIdy8CSuptfEBfQ==",
}
_HASH = re.compile(r"[a-f0-9]{64}\Z")
_KEYS = frozenset({
    "schema", "image_content_id", "image_reference", "platform",
    "parent_solver_image_content_id", "parent_solver_lock_sha256",
    "public_package_metadata", "artifact_file_manifest_sha256",
    "build_context_sha256", "image_admission_manifest_sha256",
})


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate overlay lock field")
        result[key] = value
    return result


def _reject_constant(_value):
    raise ValueError("nonfinite overlay lock value")


def codex01591_image_admission_request(lock_path: Path):
    """Declare one strict image check; never construct a trusted admission token.

    Artifact/build hashes below are commitments only. Their bytes and native
    qualification must be verified separately before any caller uses this helper.
    """
    raw = lock_path.read_bytes()
    if len(raw) > 64 * 1024:
        raise ValueError("overlay lock exceeds bound")
    lock = json.loads(raw, object_pairs_hook=_unique, parse_constant=_reject_constant)
    if type(lock) is not dict or set(lock) != _KEYS or lock["schema"] != SCHEMA:
        raise ValueError("unsupported exact overlay lock")
    if (lock["parent_solver_image_content_id"] != PARENT_ID
            or lock["parent_solver_lock_sha256"] != PARENT_LOCK_SHA256
            or lock["platform"] != "linux/arm64"
            or type(lock["public_package_metadata"]) is not dict
            or lock["public_package_metadata"] != METADATA):
        raise ValueError("overlay provenance differs from the finite client condition")
    for name in ("artifact_file_manifest_sha256", "build_context_sha256",
                 "image_admission_manifest_sha256"):
        if type(lock[name]) is not str or _HASH.fullmatch(lock[name]) is None:
            raise ValueError("overlay requires exact material commitments")
    image_id = lock["image_content_id"]
    if (type(image_id) is not str or re.fullmatch(r"sha256:[a-f0-9]{64}", image_id) is None
            or image_id == PARENT_ID
            or lock["image_reference"] != "agent-memory-lab-codex01591-probe-solver@" + image_id):
        raise ValueError("overlay requires its own immutable image identity")
    if hashlib.sha256(DEFAULT_PROBE_SOLVER_LOCK.read_bytes()).hexdigest() != PARENT_LOCK_SHA256:
        raise ValueError("frozen parent solver lock changed")
    parent = probe_solver_admission_request(DEFAULT_PROBE_SOLVER_LOCK)
    if (parent.image_reference != "agent-memory-lab-memory-probe-solver@" + PARENT_ID
            or parent.expected_platform != "linux/arm64"
            or {(item.cli_id, str(item.executable_path), item.version)
                for item in parent.expected_cli_versions} != {
                    ("codex", "/usr/local/bin/codex", "codex-cli 0.144.1"),
                    ("claude", "/usr/local/bin/claude", "2.1.185 (Claude Code)"),
                } or len(parent.expected_cli_versions) != 2):
        raise ValueError("frozen parent admission differs")
    return replace(parent, image_reference=lock["image_reference"],
        expected_cli_versions=tuple(
            replace(item, version="codex-cli 0.159.1") if item.cli_id == "codex" else item
            for item in parent.expected_cli_versions))
