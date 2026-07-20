"""Retired pre-D51 Claude v4 live entrypoint.

The historical acknowledgement is kept so old invocations receive a stable,
machine-readable refusal.  Current Claude evidence is produced only by the v5
READY-reuse entrypoint; this module never opens UI, Docker, OAuth, or a model.
"""

from __future__ import annotations

import json
import sys

from tools.feasibility_checks.container_execution_claude_declared_gateways_refresh.check import (  # noqa: E501
    CHECK_NAME,
)
from tools.feasibility_checks.container_execution_claude_declared_gateways_refresh.live_evidence import (  # noqa: E501
    CLAUDE_OAUTH_REFRESH_LIVE_RESULT_SCHEMA_VERSION,
)

LIVE_ACKNOWLEDGEMENT = "--acknowledge-real-claude-oauth-and-two-tool-free-model-turns"
LIVE_SCHEMA_VERSION = CLAUDE_OAUTH_REFRESH_LIVE_RESULT_SCHEMA_VERSION
HISTORICAL_RETIREMENT_GATE = "historical_v4_live_check_retired"


def main(argv: list[str] | None = None) -> int:
    arguments = sys.argv[1:] if argv is None else argv
    if arguments != [LIVE_ACKNOWLEDGEMENT]:
        return _emit(
            {
                "schema_version": LIVE_SCHEMA_VERSION,
                "check": CHECK_NAME,
                "status": "blocked",
                "gate": "exact_live_acknowledgement_required",
            },
            2,
        )
    return _emit(
        {
            "schema_version": LIVE_SCHEMA_VERSION,
            "check": CHECK_NAME,
            "status": "blocked",
            "gate": HISTORICAL_RETIREMENT_GATE,
        },
        2,
    )


def _emit(payload: dict[str, object], exit_code: int) -> int:
    print(json.dumps(payload, separators=(",", ":"), sort_keys=True))
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
