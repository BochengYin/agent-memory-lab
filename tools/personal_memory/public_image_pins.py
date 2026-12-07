"""Record anonymous Docker Hub metadata for the frozen Evo and Vibe intakes."""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
import hashlib
import json
from pathlib import Path
import re
import subprocess
from threading import Lock
import time

ROOT = Path(__file__).resolve().parents[2] / "artifacts/memory-rule-search"
SCOPES = {
    "evo": ("evoagentbench-online-20261124-001", "intake-003", "swebench", 128,
            "87e3b2875599f90bf20114996659b8896c9c617018d36dc230c28ee0f91f5b44"),
    "vibe": ("vibemembench-online-20261124-001", "intake-001", "swerebenchv2", 2472,
             "4dcc7bdf74bcf5943337fa2d2559baa61888b87c6ab9cba4ca4e19a2d8a292f6"),
}
INDEX = "https://hub.docker.com/v2/repositories/"
IMAGE = re.compile(r"(?:docker\.io/)?([a-z0-9._-]+/[a-z0-9._-]+):([\w.-]+)\Z", re.ASCII)
DIGEST = re.compile(r"sha256:[0-9a-f]{64}\Z")
WORKERS = 4
INTERVAL_SECONDS = 0.43
MAX_PAGES = 40
PAGE_SIZE = 100


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _save(path: Path, payload: dict) -> None:
    with path.open("x", encoding="utf-8") as file:
        json.dump(payload, file, indent=2, sort_keys=True)
        file.write("\n")


@dataclass(frozen=True)
class Wanted:
    instance_id: str
    repository: str
    tag: str
    image_name: str


def _load(benchmark: str) -> tuple[Path, str, list[Wanted]]:
    experiment, intake, namespace, count, expected = SCOPES[benchmark]
    directory = ROOT / experiment / "preflight"
    raw = (directory / intake / "solver-input-projection.json").read_bytes()
    if _sha(raw) != expected:
        raise ValueError("active public solver projection changed")
    data = json.loads(raw)["tasks"]
    tasks = []
    for instance_id, row in data.items():
        name = row["image_name"]
        match = IMAGE.fullmatch(name)
        if not match or match[1].partition("/")[0] != namespace:
            raise ValueError("image is outside the official Docker Hub namespace")
        tasks.append(Wanted(instance_id, match[1], match[2], name))
    if len(tasks) != count or len({task.image_name for task in tasks}) != count:
        raise ValueError("active image population differs from intake pin")
    return directory, expected, tasks


class Registry:
    def __init__(self, seconds: int):
        self.deadline = time.monotonic() + seconds
        self.lock = Lock()
        self.next_request = 0.0
        self.rate_closed = False

    def _slot(self) -> str | None:
        with self.lock:
            if self.rate_closed:
                return "rate_limited_unattempted"
            now = time.monotonic()
            start = max(now, self.next_request)
            if start >= self.deadline:
                return "deadline_unattempted"
            time.sleep(start - now)
            self.next_request = time.monotonic() + INTERVAL_SECONDS
        return None

    @staticmethod
    def _retry_after(value: str) -> float:
        if not value:
            return 3.0
        try:
            return max(1.0, float(value))
        except ValueError:
            try:
                return max(1.0, parsedate_to_datetime(value).timestamp() - time.time())
            except (ValueError, TypeError, OverflowError):
                return 3.0

    def get(self, url: str, journal: list[dict]) -> tuple[dict | None, str, dict | None]:
        for attempt in (1, 2):
            if stop := self._slot():
                return None, stop, None
            event = {"url": url, "attempt": attempt, "utc": _now()}
            try:
                result = subprocess.run(
                    ("/usr/bin/curl", "-q", "--silent", "--show-error", "--proto", "=https",
                     "--connect-timeout", "5", "--max-time", "12", "--max-filesize", "4194304",
                     "--write-out", "\n%{response_code}\n%header{retry-after}\n%header{x-ratelimit-remaining}",
                     "--", url),
                    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                    check=False, timeout=14,
                )
                body, status, wait, remaining = result.stdout.rsplit(b"\n", 3)
                http = int(status)
                event.update(curl_exit=result.returncode, http_status=http,
                             rate_remaining=remaining.decode("ascii", errors="replace"))
            except (OSError, ValueError, subprocess.TimeoutExpired):
                event["transport"] = "unavailable"
                journal.append(event)
                if attempt == 1:
                    continue
                return None, "transport_unavailable", event
            journal.append(event)
            if http == 429:
                delay = self._retry_after(wait.decode("ascii", errors="replace"))
                event["retry_after_seconds"] = delay
                with self.lock:
                    if attempt == 2 or delay > 15:
                        self.rate_closed = True
                    else:
                        self.next_request = max(self.next_request, time.monotonic() + delay)
                if not self.rate_closed:
                    continue
                return None, "rate_limited", event
            if http == 404:
                return None, "registry_not_found", event
            if result.returncode or http != 200:
                if attempt == 1 and (result.returncode or 500 <= http < 600):
                    continue
                return None, "registry_error" if http else "transport_unavailable", event
            try:
                document = json.loads(body)
            except (ValueError, UnicodeError):
                return None, "malformed_registry_response", event
            if not isinstance(document, dict):
                return None, "malformed_registry_response", event
            return document, "present", event
        raise AssertionError("registry retry loop exhausted")


def _row(task: Wanted, status: str, event: dict | None = None, **fields) -> dict:
    return {"instance_id": task.instance_id, "image_name": task.image_name,
            "registry_repository": task.repository, "registry_tag": task.tag, "status": status,
            "http_status": event.get("http_status") if event else None,
            "registry_url": event.get("url") if event else None, **fields}


def _digest(value: object) -> bool:
    return isinstance(value, str) and DIGEST.fullmatch(value) is not None


def _pin(task: Wanted, document: dict, event: dict) -> dict:
    if document.get("name") != task.tag or not isinstance(document.get("images"), list):
        return _row(task, "unexpected_registry_tag_record", event)
    platform = [item for item in document["images"] if isinstance(item, dict)
                and item.get("os") == "linux" and item.get("architecture") == "amd64"]
    if not platform:
        return _row(task, "linux_amd64_missing", event)
    active = [item for item in platform if item.get("status") == "active" and _digest(item.get("digest"))]
    if not active:
        return _row(task, "linux_amd64_digest_unverified", event)
    digests = {item["digest"] for item in active}
    if len(digests) != 1:
        return _row(task, "linux_amd64_digest_ambiguous", event)
    digest, = digests
    tag_digest = document.get("digest")
    size = active[0].get("size")
    return _row(task, "pinned", event, platform="linux/amd64", platform_manifest_digest=digest,
                tag_index_digest=tag_digest if _digest(tag_digest) else None,
                registry_compressed_size_bytes=size if type(size) is int and size >= 0 else None,
                immutable_image_name=f"docker.io/{task.repository}@{digest}", observed_utc=event["utc"])


def _exact(client: Registry, task: Wanted, journal: list[dict]) -> dict:
    doc, status, event = client.get(INDEX + f"{task.repository}/tags/{task.tag}", journal)
    return _pin(task, doc, event) if doc is not None and event is not None else _row(task, status, event)


def _repository(client: Registry, tasks: list[Wanted]) -> tuple[list[dict], list[dict]]:
    journal: list[dict] = []
    if len(tasks) == 1:
        return [_exact(client, tasks[0], journal)], journal
    repository = tasks[0].repository
    selected = {task.tag: task for task in tasks}
    pins: dict[str, dict] = {}
    status = "pagination_limit_reached"
    event = None
    for page in range(1, MAX_PAGES + 1):
        doc, status, event = client.get(INDEX + f"{repository}/tags?page_size={PAGE_SIZE}&page={page}", journal)
        if doc is None:
            break
        if not isinstance(doc.get("results"), list) or event is None:
            status = "malformed_registry_tag_page"
            break
        for tag in doc["results"]:
            if isinstance(tag, dict) and tag.get("name") in selected:
                task = selected[tag["name"]]
                found = _pin(task, tag, event)
                old = pins.get(task.tag)
                if old and old.get("platform_manifest_digest") != found.get("platform_manifest_digest"):
                    found = _row(task, "tag_changed_between_pages", event)
                pins[task.tag] = found
        if pins.keys() == selected.keys() or not doc.get("next"):
            status = "listing_complete"
            break
        status = "pagination_limit_reached"
    for tag, task in selected.items():
        if tag not in pins:
            pins[tag] = (_exact(client, task, journal) if status == "listing_complete"
                         else _row(task, status, event))
    return [pins[task.tag] for task in tasks], journal


def _resume(path: Path, expected: str, tasks: list[Wanted]) -> dict[str, dict]:
    request = json.loads((path / "request.json").read_bytes())
    if request["projection_sha256"] != expected:
        raise ValueError("resume refers to a different input projection")
    allowed = {task.instance_id: task.image_name for task in tasks}
    aggregate = path / "image-pins.json"
    sources = [aggregate] if aggregate.is_file() else sorted((path / "journal").glob("*.json"))
    confirmed = {}
    for source in sources:
        for row in json.loads(source.read_bytes())["rows"]:
            instance = row["instance_id"]
            if row["status"] == "pinned":
                if allowed.get(instance) != row["image_name"] or not _digest(row["platform_manifest_digest"]):
                    raise ValueError("resume image pin does not match the active population")
                confirmed[instance] = row
    return confirmed


def run(benchmark: str, output: str, resume: str | None, seconds: int) -> dict:
    directory, expected, tasks = _load(benchmark)
    if not 30 <= seconds <= 900 or not re.fullmatch(r"image-pins-[0-9]{3}", output):
        raise ValueError("expected a bounded run and a new image-pins-NNN directory")
    if resume and (not re.fullmatch(r"image-pins-[0-9]{3}", resume) or resume == output):
        raise ValueError("resume requires an existing separate image-pins-NNN directory")
    confirmed = _resume(directory / resume, expected, tasks) if resume else {}
    destination = directory / output
    destination.mkdir()
    (destination / "journal").mkdir()
    _save(destination / "request.json", {"benchmark": benchmark, "projection_sha256": expected,
          "scope_count": len(tasks), "resume": resume, "reused_pins": len(confirmed), "started_utc": _now(),
          "workers": WORKERS, "min_request_interval_seconds": INTERVAL_SECONDS, "deadline_seconds": seconds,
          "locator_sha256": _sha(Path(__file__).read_bytes()), "docker_or_model_calls": 0})
    groups: dict[str, list[Wanted]] = defaultdict(list)
    for task in tasks:
        if task.instance_id not in confirmed:
            groups[task.repository].append(task)
    client = Registry(seconds)

    def work(group: list[Wanted]) -> list[dict]:
        rows, queries = _repository(client, group)
        _save(destination / "journal" / (group[0].repository.replace("/", "--") + ".json"),
              {"rows": rows, "queries": queries})
        return rows

    with ThreadPoolExecutor(max_workers=WORKERS) as executor:
        for rows in executor.map(work, groups.values()):
            confirmed.update((row["instance_id"], row) for row in rows)
    ordered = [confirmed[task.instance_id] for task in tasks]
    counts = dict(Counter(row["status"] for row in ordered))
    aggregate = {"schema": "personal-memory/public-image-registry-pins/v1", "benchmark": benchmark,
                 "projection_sha256": expected, "scope_count": len(tasks), "status_counts": counts,
                 "all_platform_digests_pinned": counts.get("pinned") == len(tasks), "dispatch_allowed": False,
                 "docker_or_model_calls": 0, "registry_only": True, "finished_utc": _now(), "rows": ordered}
    _save(destination / "image-pins.json", aggregate)
    return {"benchmark": benchmark, "status_counts": counts, "receipt_sha256": _sha((destination / "image-pins.json").read_bytes())}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--benchmark", required=True, choices=list(SCOPES))
    parser.add_argument("--output", default="image-pins-001")
    parser.add_argument("--resume")
    parser.add_argument("--seconds", type=int, default=420)
    args = parser.parse_args()
    print(json.dumps(run(args.benchmark, args.output, args.resume, args.seconds)), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
