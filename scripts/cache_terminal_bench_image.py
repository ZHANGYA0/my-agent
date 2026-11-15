"""Reuse verified public task images, or pull pinned mirror/canonical content.

Every download/cache hit is checked against a digest obtained from Docker Hub.
Existing local tags with different content are never silently overwritten.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
import tomllib
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.prepare_terminal_bench import CommandJournal


def hub_reference(reference: str) -> tuple[str, str]:
    name = reference.removeprefix("docker.io/")
    if "@" in name:
        raise ValueError("Digest-only task references need a canonical manifest metadata path")
    repository, separator, tag = name.rpartition(":")
    if not separator or not tag or not repository:
        raise ValueError("An explicit Docker Hub tag is required")
    if "/" not in repository:
        repository = "library/" + repository
    if "." in repository.split("/")[0] or ":" in repository.split("/")[0]:
        raise ValueError("This adapter only supports Docker Hub task images")
    return repository, tag


def verified_identity(data: dict[str, Any], digest: str) -> bool:
    return (
        data.get("Architecture") == "amd64"
        and data.get("Os") == "linux"
        and any(value.endswith("@" + digest) for value in data.get("RepoDigests", []))
    )


def cache_image(task: Path, output: Path) -> dict[str, Any]:
    config = tomllib.loads(task.read_text(encoding="utf-8"))
    original = str(config["environment"]["docker_image"])
    repository, tag = hub_reference(original)
    output.mkdir(parents=True, exist_ok=False)
    journal = CommandJournal(output / "commands.db")
    metadata = journal.run(
        "canonical_hub_metadata",
        [
            "curl.exe",
            "-sS",
            "--fail",
            "--retry",
            "1",
            "--max-time",
            "30",
            f"https://hub.docker.com/v2/repositories/{quote(repository, safe='/')}/tags/"
            f"{quote(tag, safe='')}/",
        ],
        timeout=65,
    )
    if metadata["exit_code"] != 0:
        raise RuntimeError("Cannot verify canonical image identity; mirror not used")
    payload = json.loads(metadata["stdout"])
    if not any(
        item.get("architecture") == "amd64" and item.get("os") == "linux"
        for item in payload["images"]
    ):
        raise RuntimeError("Official image has no linux/amd64 entry")
    digest = str(payload["digest"])
    if not digest.startswith("sha256:") or len(digest) != 71:
        raise ValueError("Invalid official image digest")
    mirrored = f"m.daocloud.io/docker.io/{repository}@{digest}"
    receipt: dict[str, Any] = {
        "original_reference": original,
        "mirror_reference": mirrored,
        "canonical_digest": digest,
        "status": "checking_local_cache",
        "started_at": datetime.now(UTC).isoformat(),
    }
    record_path = output / "manifest.json"
    record_path.write_text(json.dumps(receipt, indent=2), encoding="utf-8")

    def inspect(reference: str, name: str) -> dict[str, Any] | None:
        probe = journal.run(
            name,
            [
                "wsl",
                "-d",
                "Ubuntu",
                "--exec",
                "docker",
                "image",
                "inspect",
                reference,
                "--format",
                "{{json .}}",
            ],
            timeout=20,
        )
        if probe["exit_code"] == 0:
            return json.loads(probe["stdout"])
        # Only a definitive cache miss may lead to pulling/tagging. Engine and
        # permission failures must not be mistaken for absence.
        if probe["exit_code"] == 1 and "No such image" in probe["stderr"]:
            return None
        raise RuntimeError("Local image inspection failed: " + name)

    cached = inspect(original, "existing_original_identity")
    if cached is not None:
        if not verified_identity(cached, digest):
            receipt.update(
                status="local_identity_mismatch", finished_at=datetime.now(UTC).isoformat()
            )
            record_path.write_text(json.dumps(receipt, indent=2), encoding="utf-8")
            raise RuntimeError(
                "Existing original image identity/platform not verified; not overwritten"
            )
        receipt.update(
            status="verified_cached",
            source="verified_local_original",
            image_id=cached["Id"],
            exit_code=0,
            finished_at=datetime.now(UTC).isoformat(),
        )
        record_path.write_text(json.dumps(receipt, indent=2), encoding="utf-8")
        return receipt

    data = inspect(mirrored, "existing_mirror_identity")
    if data is not None and not verified_identity(data, digest):
        raise RuntimeError("Existing mirrored image identity/platform not verified")
    source = mirrored
    code: int | None = 0
    if data is None:
        receipt.update(status="pulling", pull_attempts=[])
        deadline = time.monotonic() + 900
        for index, source in enumerate((mirrored, f"docker.io/{repository}@{digest}")):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            prefix = "pull" if index == 0 else "canonical-pull"
            attempt: dict[str, Any] = {
                "reference": source,
                "started_at": datetime.now(UTC).isoformat(),
                "timeout_seconds": remaining,
            }
            receipt["pull_attempts"].append(attempt)
            with (
                (output / (prefix + ".stdout.txt")).open("xb") as stdout,
                (output / (prefix + ".stderr.txt")).open("xb") as stderr,
            ):
                process = subprocess.Popen(
                    [
                        "wsl",
                        "-d",
                        "Ubuntu",
                        "--exec",
                        "docker",
                        "pull",
                        "--platform",
                        "linux/amd64",
                        source,
                    ],
                    stdout=stdout,
                    stderr=stderr,
                )
                receipt["pid"] = process.pid
                attempt["pid"] = process.pid
                record_path.write_text(json.dumps(receipt, indent=2), encoding="utf-8")
                try:
                    code = process.wait(timeout=remaining)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
                    attempt["timed_out"] = True
                    receipt["timed_out"] = True
                    code = None
            attempt.update(exit_code=code, finished_at=datetime.now(UTC).isoformat())
            record_path.write_text(json.dumps(receipt, indent=2), encoding="utf-8")
            if code == 0 or code is None:
                break
        if code == 0:
            data = inspect(source, "verified_image")
            if data is None or not verified_identity(data, digest):
                raise RuntimeError("Downloaded image identity/platform not verified")
    receipt.update(exit_code=code, finished_at=datetime.now(UTC).isoformat())
    if code == 0 and data is not None:
        old = journal.run(
            "existing_original_tag",
            [
                "wsl",
                "-d",
                "Ubuntu",
                "--exec",
                "docker",
                "image",
                "inspect",
                original,
                "--format",
                "{{json .Id}}",
            ],
            timeout=20,
        )
        if old["exit_code"] == 0 and json.loads(old["stdout"]) != data["Id"]:
            raise RuntimeError("Existing original tag has different content; not overwritten")
        if old["exit_code"] != 0 and not (
            old["exit_code"] == 1 and "No such image" in old["stderr"]
        ):
            raise RuntimeError("Cannot recheck original tag before tagging")
        result = journal.run(
            "tag_original_reference",
            ["wsl", "-d", "Ubuntu", "--exec", "docker", "tag", source, original],
            timeout=20,
        )
        receipt["status"] = "verified_cached" if result["exit_code"] == 0 else "tag_failed"
        receipt["image_id"] = data["Id"]
        receipt["source"] = source
    else:
        receipt["status"] = "pull_failed"
    record_path.write_text(json.dumps(receipt, indent=2), encoding="utf-8")
    return receipt


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--task-config", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = cache_image(args.task_config, args.output)
    print(json.dumps(result), flush=True)
    if result["status"] != "verified_cached":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
