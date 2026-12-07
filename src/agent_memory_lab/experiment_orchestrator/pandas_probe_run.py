"""Versioned offline Pandas calibration; expansion requires a verified source."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from agent_memory_lab.experiment_orchestrator.memory_probe_study_run import ROOT, Study
from agent_memory_lab.experiment_orchestrator.pandas_probe_policy import pandas_runtime_profile


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--agent", choices=("codex", "claude-code"), default="codex")
    parser.add_argument("--stage", default="stage1-source-calibration")
    parser.add_argument("--task", default="large-test-all-methods")
    args = parser.parse_args()
    proof = ROOT / "artifacts/pandas-memory-v1/preflight/network-proof-003.json"
    network = json.loads(proof.read_text())
    if network.get("credentials_forwarded") is not False or len(network["providers"]) != 2:
        raise ValueError("Missing offline preflight evidence")
    for provider in network["providers"]:
        if not provider["cleanup_proven"] or not provider["agent_network_internal"]:
            raise ValueError("Offline preflight did not prove isolation and cleanup")
        checks = provider["checks"]
        if checks["hosted_tool_statuses"] != [403, 403, 403]:
            raise ValueError("Hosted tools were not denied")
        if any(not checks[key]["denied"] for key in (
            "public_dns_resolution", "public_ip_http", "public_ip_https",
            "external_hostname_https", "external_dns_tcp", "host_bridge_https")):
            raise ValueError("Public egress was not denied")
    study = Study(ROOT / "artifacts/pandas-memory-v1" / args.agent,
        source_seconds=600, reader_seconds=600, source_attempts=2,
        reader_effort="low", agent_id=args.agent, evaluation_seconds=180,
        solver_lock=ROOT / "artifacts/memory-probe-pandas-v1/environment/build-001/solver-image.lock.json",
        profile_transform=pandas_runtime_profile, success_capture=False)
    row = dict(cell_id="source-" + args.task, task_id=args.task,
        scenario_id="featurebench-pandas-large-3", dataset="featurebench-pandas",
        arm="source", family="pandas-groupby", repetition=1)
    study.freeze_stage(args.stage, [row], notes={
        "purpose": "Minimum-effort offline source calibration before memory expansion",
        "source_cost_counted": True, "success_capture": "independent writer after verification",
        "internet": "OS internal network plus fail-closed provider tool guard",
        "network_preflight": str(proof.relative_to(ROOT)),
        "network_preflight_sha256": hashlib.sha256(proof.read_bytes()).hexdigest(),
        "source_gate": "Target AND declared regression pass; no admitted cards otherwise",
        "budget": "At most two candidates, 600 seconds each, with public tool tests allowed",
        "expansion": "Separate sealed stages after source admission; no same-task replay claimed as transfer",
    })
    result, _ = study.execute(args.stage, row, source=True)
    print(json.dumps({"source_gate_passed": result["target_pass"] is True
        and result["regression_pass"] is True and result["cleanup_proven"],
        "cell": result}, sort_keys=True), flush=True)


if __name__ == "__main__":
    main()
