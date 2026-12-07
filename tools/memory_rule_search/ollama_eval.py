"""Run the paired evaluator with an owned, loopback-confined Ollama runtime."""

from __future__ import annotations

import argparse
from contextlib import contextmanager
import hashlib
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import time

from . import native_eval as native
from .loop import canonical, digest, parse_json

MODEL = "deepseek-r1:32b"
BACKEND = "ollama-loopback-v1"
SANDBOX = "/usr/bin/sandbox-exec"
LOOPBACK = "127.0.0.1"


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _load(config_path, config_sha):
    raw = config_path.read_bytes()
    _require(hashlib.sha256(raw).hexdigest() == config_sha, "local config digest differs")
    config = native.validate_campaign(parse_json(raw))
    settings = config["setup"].get("local_ollama")
    _require(config["setup"].get("backend") == BACKEND and type(settings) is dict
             and set(settings) == {"model_root", "manifest_sha256", "worker", "worker_sha256", "port",
                                   "context", "num_predict", "timeout_seconds", "load_timeout_seconds"},
             "exact local runtime binding required")
    _require(config["native"]["model"] == MODEL and Path(SANDBOX).is_file(),
             "incorrect model or missing local sandbox")
    for key in ("port", "context", "num_predict", "timeout_seconds", "load_timeout_seconds"):
        _require(type(settings[key]) is int and settings[key] > 0, "invalid local runtime limit")
    _require(1024 <= settings["port"] <= 65535, "unprivileged loopback port required")
    for key in ("model_root", "worker"):
        _require(Path(settings[key]).is_absolute(), "absolute runtime inputs required")
    worker = Path(settings["worker"])
    _require(stat.S_ISREG(worker.lstat().st_mode), "worker must be a regular file")
    _require(native._sha(worker.read_bytes()) == settings["worker_sha256"], "worker digest differs")
    return config, settings


def _verify_model(settings):
    models = Path(settings["model_root"]).resolve(strict=True)
    manifest = models / "manifests/registry.ollama.ai/library/deepseek-r1/32b"
    raw = manifest.read_bytes()
    _require(native._sha(raw) == settings["manifest_sha256"], "on-device manifest digest differs")
    document = parse_json(raw)
    count, total = 0, 0
    for entry in (document["config"], *document["layers"]):
        kind, separator, sha = entry["digest"].partition(":")
        _require(kind == "sha256" and separator and native._hash(sha), "invalid on-device blob reference")
        blob = models / "blobs" / ("sha256-" + sha)
        info = blob.lstat()
        _require(stat.S_ISREG(info.st_mode) and info.st_size == entry["size"], "on-device blob differs")
        with blob.open("rb") as file:
            _require(hashlib.file_digest(file, "sha256").hexdigest() == sha, "on-device blob digest differs")
        after = blob.stat()
        _require((after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns)
                 == (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns),
                 "on-device blob changed during verification")
        count += 1
        total += info.st_size
    return models, {"manifest_sha256": settings["manifest_sha256"], "blobs_verified": count, "bytes_verified": total}


def _profile(writable, extra_read, *, port=None, server=False):
    quote = lambda path: json.dumps(str(Path(path).resolve()))
    read_paths = (writable, sys.base_prefix, *extra_read)
    exceptions = " ".join(f"(require-not (subpath {quote(path)}))" for path in read_paths)
    lines = ["(version 1)", "(allow default)", "(deny network*)"]
    for path in ("/Users", "/private/tmp", "/private/var/folders", "/Library/Keychains"):
        lines.append(f"(deny file-read* (require-all (subpath {quote(path)}) {exceptions}))")
    lines.append(f'(deny file-write* (require-not (require-any (subpath {quote(writable)}) (literal "/dev/null"))))')
    if server:
        lines.extend(('(allow network-bind (local ip "localhost:*"))',
                      '(allow network-inbound (local ip "localhost:*"))',
                      '(allow network-outbound (remote ip "localhost:*"))'))
    else:
        lines.append(f'(allow network-outbound (remote ip "localhost:{port}"))')
    return "\n".join(lines)


_EGRESS_PROBE = """
import errno, socket
listener=socket.socket()
listener.bind(('127.0.0.1',0))
listener.listen(1)
with socket.create_connection(listener.getsockname(), timeout=2) as client:
    conn,_=listener.accept()
    with conn:
        client.sendall(b'loopback-canary')
        assert conn.recv(64)==b'loopback-canary'
with socket.socket() as probe:
    probe.settimeout(2)
    try:
        probe.connect(('192.0.2.1',9))
    except OSError as error:
        assert error.errno in (errno.EPERM, errno.EACCES), error
    else:
        raise AssertionError('unexpected nonloopback connection')
"""


def _client(port, path, *, payload=None, timeout=5):
    # HTTPConnection bypasses environment proxies, redirects and hostname DNS.
    connection = HTTPConnection(LOOPBACK, port, timeout=timeout)
    try:
        connection.request("GET" if payload is None else "POST", path,
                           None if payload is None else canonical(payload).encode(),
                           {"Content-Type": "application/json"})
        response = connection.getresponse()
        _require(response.status == 200, f"local daemon returned HTTP {response.status}")
        raw = response.read(2_000_001)
        _require(len(raw) <= 2_000_000, "local daemon metadata exceeded response bound")
        return parse_json(raw)
    finally:
        connection.close()


def _owns_listener(process, port):
    listed = subprocess.run(
        ["/usr/sbin/lsof", "-a", "-p", str(process.pid), f"-iTCP:{port}", "-sTCP:LISTEN", "-t"],
        capture_output=True, check=False, timeout=5,
    )
    return process.poll() is None and listed.returncode == 0 and listed.stdout.split() == [str(process.pid).encode()]


def _await_listener(process, port, deadline):
    while time.monotonic() < deadline:
        _require(process.poll() is None, f"owned Ollama daemon exited with {process.returncode}")
        if _owns_listener(process, port):
            return _client(port, "/api/version")
        time.sleep(0.2)
    raise ValueError("owned loopback listener did not become ready")


def _owned_absence(pid):
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        try:
            os.killpg(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.03)
    return False


@contextmanager
def _runtime(config, settings, shutdown):
    models, model_proof = _verify_model(settings)
    port = settings["port"]
    with socket.socket() as probe:
        probe.bind((LOOPBACK, port))
    output = Path(config["output_root"])
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="owned-ollama-", dir=output) as temp:
        directory = Path(temp)
        profile = _profile(directory, [models], server=True)
        python = str(Path(sys.executable).resolve())
        canary = native._run([SANDBOX, "-p", profile, python, "-I", "-c", _EGRESS_PROBE],
                             cwd=directory, seconds=10)
        _require(canary["exit_code"] == 0 and canary["stop"] is None, "loopback sandbox probe failed")
        worker = directory / "worker.py"
        worker.write_bytes(Path(settings["worker"]).read_bytes())
        _require(native._sha(worker.read_bytes()) == settings["worker_sha256"], "copied worker differs")
        environment = {
            "PATH": os.defpath, "HOME": str(directory), "TMPDIR": str(directory),
            "OLLAMA_HOST": f"{LOOPBACK}:{port}", "OLLAMA_MODELS": str(models),
            "OLLAMA_NO_CLOUD": "1", "OLLAMA_NOPRUNE": "1", "OLLAMA_KEEP_ALIVE": "30m",
            "OLLAMA_NUM_PARALLEL": "1", "OLLAMA_CONTEXT_LENGTH": str(settings["context"]),
            "OLLAMA_LOAD_TIMEOUT": f"{settings['load_timeout_seconds']}s",
        }
        process = subprocess.Popen(
            [SANDBOX, "-p", profile, config["native"]["executable"], "serve"], cwd=directory,
            env=environment, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, start_new_session=True,
        )
        native._ACTIVE_PROCESSES.add(process)
        try:
            version = _await_listener(process, port, time.monotonic() + 25)
            available = _client(port, "/api/tags")["models"]
            _require(any(row.get("name") == MODEL and row.get("digest") == settings["manifest_sha256"]
                         for row in available), "owned daemon does not expose the pinned local model")
            # Empty prompt loads the existing weights without releasing any task or card.
            warm = _client(port, "/api/generate", timeout=settings["load_timeout_seconds"],
                           payload={"model": MODEL, "prompt": "", "stream": False,
                                    "keep_alive": "30m", "options": {"num_ctx": settings["context"]}})
            _require(warm.get("done") is True and _owns_listener(process, port), "local warmup did not finish")
            proof = {
                **model_proof, "model": MODEL, "api_version": version["version"],
                "owned_daemon_pid": process.pid, "listener": f"{LOOPBACK}:{port}",
                "cloud_disabled": True, "nonloopback_os_denied": True, "warmup_prompt_bytes": 0,
                "daemon_profile_sha256": native._sha(profile.encode()),
                "worker_sha256": settings["worker_sha256"],
            }

            def command(workspace):
                _require(_owns_listener(process, port), "owned model listener is missing")
                worker_profile = _profile(workspace, [worker], port=port)
                return [SANDBOX, "-p", worker_profile, python, "-I", "-B", str(worker),
                        "--port", str(port), "--model", MODEL, "--context", str(settings["context"]),
                        "--num-predict", str(settings["num_predict"]),
                        "--timeout-seconds", str(settings["timeout_seconds"])]

            yield proof, command
        finally:
            native._kill_owned(process)
            native._ACTIVE_PROCESSES.discard(process)
            shutdown.update(daemon_pid=process.pid, wait_returncode=process.returncode,
                            owned_process_group_absent=_owned_absence(process.pid))


def evaluate(config_path, config_sha, envelope=None):
    config, settings = _load(config_path, config_sha)
    shutdown = {}
    with _runtime(config, settings, shutdown) as (proof, command):
        if envelope is None:
            result = {"status": "local_model_ready", "tasks_submitted": 0, "runtime": proof}
        else:
            result = native.evaluate(config_path, config_sha, envelope,
                                     local_command=command, local_runtime=proof)
    _require(shutdown.get("owned_process_group_absent") is True, "owned local model cleanup unproven")
    if envelope is None:
        result["shutdown"] = shutdown
    else:
        request_sha = envelope["request_sha256"]
        native._write(Path(config["output_root"]) / request_sha / "local-runtime-closed.json",
                      {"request_sha256": request_sha, "results_sha256": digest(result), **shutdown})
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--config-sha256", required=True)
    parser.add_argument("--smoke", action="store_true", help="load locally without submitting tasks")
    args = parser.parse_args(argv)
    handlers = {kind: signal.signal(kind, native._interrupted) for kind in (signal.SIGINT, signal.SIGTERM)}
    try:
        envelope = None if args.smoke else parse_json(sys.stdin.buffer.read())
        result = evaluate(args.config, args.config_sha256, envelope)
    except ValueError as error:
        parser.exit(2, f"local evaluation stopped: {error}\n")
    except (OSError, TypeError, KeyError) as error:
        parser.exit(2, f"local evaluation stopped: {type(error).__name__}\n")
    finally:
        for process in tuple(native._ACTIVE_PROCESSES):
            native._kill_owned(process)
        for kind, handler in handlers.items():
            signal.signal(kind, handler)
    print(canonical(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
