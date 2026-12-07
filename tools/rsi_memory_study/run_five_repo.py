"""Explicit new-five entrypoint with a provider-free metadata preview.

Old four-repository commands retain their original finite choices. This entry
point requires one complete content-pinned extension and reuses the same native
implementation/review, capture, selection, evaluator, and independent auditors.
Preview reads pinned metadata without creating a Study or calling a provider;
normal interpreter bytecode-cache writes can occur during imports.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from tools.rsi_memory_study.multirepo_inventory import ROOT, qualification_spec, repo_spec, verify_repo_files
from tools.rsi_memory_study.five_repo_inventory import NEW_REPO_IDS, active_extension, load_extension


def prepare(provider, repo_id, manifest, manifest_sha256, *, image_binding_lock=None,
        continuation_checkpoint=None, continuation_checkpoint_sha256=None,
        continuation_checkpoint_v2=None, continuation_checkpoint_v2_sha256=None,
        continuation_checkpoint_v3=None, continuation_checkpoint_v3_sha256=None,
        continuation_checkpoint_v4=None, continuation_checkpoint_v4_sha256=None, trial_identity=None):
    """Return an admitted public configuration; does not create a Study."""
    load_extension(manifest, manifest_sha256)
    if repo_id != "qualification" and repo_id not in NEW_REPO_IDS:
        raise ValueError("explicit new-five repository or native qualification required")
    spec = qualification_spec() if repo_id == "qualification" else repo_spec(repo_id)
    if (continuation_checkpoint is not None or continuation_checkpoint_sha256 is not None) and (provider, repo_id) != ("codex", "pytest"):
        raise ValueError("checkpoint is exclusive to the authorized Codex/pytest suffix")
    if (continuation_checkpoint_v2 is not None or continuation_checkpoint_v2_sha256 is not None) and (provider, repo_id) != ("codex", "pylint"):
        raise ValueError("v2 checkpoint is exclusive to the authorized Codex/Pylint suffix")
    if (continuation_checkpoint_v3 is not None or continuation_checkpoint_v3_sha256 is not None) and (provider, repo_id) != ("codex", "matplotlib"):
        raise ValueError("v3 checkpoint is exclusive to the authorized Codex/Matplotlib suffix")
    if (continuation_checkpoint_v4 is not None or continuation_checkpoint_v4_sha256 is not None) and (provider, repo_id) != ("codex", "astropy"):
        raise ValueError("v4 checkpoint is exclusive to the authorized Codex/Astropy suffix")
    if provider == "claude":
        if image_binding_lock is not None:
            raise ValueError("Claude uses its exact canonical solver lock")
        from tools.rsi_memory_study import run_multirepo as runner
        binding = None
        config = runner.configuration(spec, trial_identity=trial_identity)
    elif provider == "codex":
        if image_binding_lock is None:
            raise ValueError("exact qualified Codex image binding lock required")
        from tools.rsi_memory_study import run_multirepo_codex as runner
        from tools.rsi_memory_study.codex_multirepo_images import read_image_binding
        binding = read_image_binding(image_binding_lock, data_root=ROOT)
        config = runner.configuration(spec, binding, continuation_checkpoint=continuation_checkpoint,
            continuation_checkpoint_sha256=continuation_checkpoint_sha256,
            continuation_checkpoint_v2=continuation_checkpoint_v2,
            continuation_checkpoint_v2_sha256=continuation_checkpoint_v2_sha256,
            continuation_checkpoint_v3=continuation_checkpoint_v3,
            continuation_checkpoint_v3_sha256=continuation_checkpoint_v3_sha256,
            continuation_checkpoint_v4=continuation_checkpoint_v4,
            continuation_checkpoint_v4_sha256=continuation_checkpoint_v4_sha256, trial_identity=trial_identity)
    else:
        raise ValueError("finite provider required")
    return runner, spec, binding, config


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("provider", choices=("claude", "codex"))
    parser.add_argument("repo", choices=(*NEW_REPO_IDS, "qualification"))
    parser.add_argument("output", type=Path)
    parser.add_argument("--extension-manifest", type=Path, required=True)
    parser.add_argument("--extension-manifest-sha256", required=True)
    parser.add_argument("--image-binding-lock", type=Path)
    parser.add_argument("--qualification-proof", type=Path)
    parser.add_argument("--environment-preflight", type=Path)
    parser.add_argument("--continuation-checkpoint", type=Path)
    parser.add_argument("--continuation-checkpoint-sha256")
    parser.add_argument("--continuation-checkpoint-v2", type=Path)
    parser.add_argument("--continuation-checkpoint-v2-sha256")
    parser.add_argument("--continuation-checkpoint-v3", type=Path)
    parser.add_argument("--continuation-checkpoint-v3-sha256")
    parser.add_argument("--continuation-checkpoint-v4", type=Path)
    parser.add_argument("--continuation-checkpoint-v4-sha256")
    parser.add_argument("--trial-identity")
    parser.add_argument("--run", action="store_true")
    args = parser.parse_args()
    runner, spec, binding, config = prepare(args.provider, args.repo, args.extension_manifest,
        args.extension_manifest_sha256, image_binding_lock=args.image_binding_lock,
        continuation_checkpoint=args.continuation_checkpoint,
        continuation_checkpoint_sha256=args.continuation_checkpoint_sha256,
        continuation_checkpoint_v2=args.continuation_checkpoint_v2,
        continuation_checkpoint_v2_sha256=args.continuation_checkpoint_v2_sha256,
        continuation_checkpoint_v3=args.continuation_checkpoint_v3,
        continuation_checkpoint_v3_sha256=args.continuation_checkpoint_v3_sha256,
        continuation_checkpoint_v4=args.continuation_checkpoint_v4,
        continuation_checkpoint_v4_sha256=args.continuation_checkpoint_v4_sha256, trial_identity=args.trial_identity)
    if not args.run:
        print(json.dumps({"status": "PREVIEW_METADATA_ONLY_NO_PROVIDER_CALLS", "provider": args.provider,
            "scope_extension": active_extension(), "configuration": config,
            "inventory": verify_repo_files(spec)}, sort_keys=True))
        return
    output = args.output.resolve()
    if (not output.is_relative_to(ROOT / "artifacts/rsi-memory-v1")
            or any(path.is_symlink() for path in (args.output, *args.output.parents))):
        raise ValueError("fresh ordinary study-owned artifact output required")
    kwargs = {"qualification_proof": args.qualification_proof, "environment_preflight": args.environment_preflight}
    if binding is not None:
        kwargs["image_binding"] = binding
    if args.trial_identity is not None:
        kwargs["trial_identity"] = args.trial_identity
    if args.continuation_checkpoint is not None or args.continuation_checkpoint_sha256 is not None:
        kwargs.update(continuation_checkpoint=args.continuation_checkpoint,
            continuation_checkpoint_sha256=args.continuation_checkpoint_sha256)
    if args.continuation_checkpoint_v2 is not None or args.continuation_checkpoint_v2_sha256 is not None:
        kwargs.update(continuation_checkpoint_v2=args.continuation_checkpoint_v2,
            continuation_checkpoint_v2_sha256=args.continuation_checkpoint_v2_sha256)
    if args.continuation_checkpoint_v3 is not None or args.continuation_checkpoint_v3_sha256 is not None:
        kwargs.update(continuation_checkpoint_v3=args.continuation_checkpoint_v3,
            continuation_checkpoint_v3_sha256=args.continuation_checkpoint_v3_sha256)
    if args.continuation_checkpoint_v4 is not None or args.continuation_checkpoint_v4_sha256 is not None:
        kwargs.update(continuation_checkpoint_v4=args.continuation_checkpoint_v4,
            continuation_checkpoint_v4_sha256=args.continuation_checkpoint_v4_sha256)
    runner.run(output, spec, **kwargs)


if __name__ == "__main__":
    main()
