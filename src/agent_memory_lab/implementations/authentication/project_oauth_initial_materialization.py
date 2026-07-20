"""Failure-only diagnostics for initial reusable project OAuth materialization."""

from __future__ import annotations

from enum import Enum


class ProjectOAuthInitialMaterializationPhase(str, Enum):
    """Closed, secret-free phase vocabulary for one initial project-source load."""

    STORE_PREPARE = "store_prepare"
    PROVIDER_REFRESH_PROCESS = "provider_refresh_process"
    PROVIDER_PROCESS_QUIESCENCE = "provider_process_quiescence"
    CREDENTIAL_SCAN = "credential_scan"
    ROTATION_EXPORT = "rotation_export"
    KEYCHAIN_WRITEBACK = "keychain_writeback"
    DEADLINE_COMMIT = "deadline_commit"
