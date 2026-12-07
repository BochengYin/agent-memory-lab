"""Reuse the capture permission contract against the exact new memory-client image."""
import pytest

from tests.integration import test_memory_probe_capture_mount as contract

IMAGE = ('agent-memory-lab-codex01591-probe-solver@'
         'sha256:77a8902d8bcb2264a9b02a4b408eabc3bc9d02b53bf3eb65f5eb93fa29537858')


@pytest.mark.parametrize('codex_sandbox', [False, True], ids=['outer-docker', 'codex-sandbox'])
def test_new_memory_client_image_has_exact_readonly_capture_file_binding(
    tmp_path, monkeypatch, codex_sandbox,
):
    monkeypatch.setattr(contract, 'FROZEN_AGENT_IMAGE', IMAGE)
    contract.test_readonly_capture_exposes_exact_writable_file_at_workspace_cwd(
        tmp_path, codex_sandbox, 'complete', codex_cli_version='0.159.1')
