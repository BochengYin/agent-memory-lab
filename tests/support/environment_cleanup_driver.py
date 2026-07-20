"""External-process fixture for formal emergency-cleanup contract tests."""

from __future__ import annotations

import json
import os
import signal
import sys
import time
from pathlib import Path


def _append(path: Path, value: str) -> None:
    with path.open("a", encoding="utf-8") as stream:
        stream.write(value + "\n")
        stream.flush()
        os.fsync(stream.fileno())


def main(arguments: list[str] | None = None) -> int:
    values = list(sys.argv[1:] if arguments is None else arguments)
    if len(values) < 2:
        return 64
    operation, order_path_text, *details = values
    order_path = Path(order_path_text)
    if operation == "absent" and len(details) == 1:
        _append(order_path, details[0])
        print(json.dumps({"resource_absent": True, "schema_version": 1}, sort_keys=True))
        return 0
    if operation == "unproven" and len(details) == 1:
        _append(order_path, details[0])
        print(json.dumps({"resource_absent": False, "schema_version": 1}, sort_keys=True))
        return 0
    if operation == "invalid" and len(details) == 1:
        _append(order_path, details[0])
        print(
            json.dumps(
                {"extra": "not-allowlisted", "resource_absent": True, "schema_version": 1},
                sort_keys=True,
            )
        )
        return 0
    if operation == "duplicate" and len(details) == 1:
        _append(order_path, details[0])
        print('{"schema_version":1,"schema_version":1,"resource_absent":true}')
        return 0
    if operation == "bool-schema" and len(details) == 1:
        _append(order_path, details[0])
        print(json.dumps({"resource_absent": True, "schema_version": True}, sort_keys=True))
        return 0
    if operation == "stderr" and len(details) == 1:
        _append(order_path, details[0])
        print(json.dumps({"resource_absent": True, "schema_version": 1}, sort_keys=True))
        print("unexpected cleanup diagnostic", file=sys.stderr)
        return 0
    if operation == "fatal" and len(details) == 1:
        _append(order_path, details[0])
        return 23
    if operation == "sandbox" and len(details) == 1:
        _append(order_path, details[0])
        sandboxed = (
            Path.cwd() == Path("/")
            and os.environ.get("HOME") == "/nonexistent"
            and os.environ.get("LANG") == "C"
            and os.environ.get("LC_ALL") == "C"
            and os.environ.get("PATH") == os.defpath
            and "AML_HOST_CLEANUP_SENTINEL" not in os.environ
        )
        print(
            json.dumps(
                {"resource_absent": sandboxed, "schema_version": 1},
                sort_keys=True,
            )
        )
        return 0
    if operation == "hang" and len(details) == 2:
        label, pid_path_text = details
        _append(order_path, label)
        Path(pid_path_text).write_text(str(os.getpid()), encoding="utf-8")
        signal.signal(signal.SIGTERM, lambda *_: None)
        while True:
            try:
                time.sleep(60)
            except BaseException:
                continue
    return 64


if __name__ == "__main__":
    raise SystemExit(main())
