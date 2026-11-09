from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from scripts import cache_terminal_bench_image as cache

DIGEST = "sha256:" + "a" * 64
IMAGE = {"Id": "sha256:" + "b" * 64, "Architecture": "amd64", "Os": "linux",
         "RepoDigests": ["example/task@" + DIGEST]}


def setup_cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                original: dict[str, Any] | None = None,
                mirror: dict[str, Any] | None = None,
                metadata_ok: bool = True) -> tuple[Path, Path, list[str], list[list[str]]]:
    config = tmp_path / "task.toml"
    config.write_text('[environment]\ndocker_image="example/task:v1"\n', encoding="utf-8")
    calls: list[str] = []
    pulls: list[list[str]] = []

    def run(self: Any, name: str, argv: list[str], *, timeout: float = 20) -> dict[str, Any]:
        del self, argv, timeout
        calls.append(name)
        if name == "canonical_hub_metadata":
            return {"exit_code": 0 if metadata_ok else 28, "stderr": "",
                    "stdout": json.dumps({"digest": DIGEST, "images": [
                        {"architecture": "amd64", "os": "linux"}]})}
        data = {"existing_original_identity": original,
                "existing_mirror_identity": mirror, "verified_image": IMAGE}.get(name)
        if name == "tag_original_reference":
            return {"exit_code": 0, "stdout": "", "stderr": ""}
        if data is not None:
            return {"exit_code": 0, "stdout": json.dumps(data), "stderr": ""}
        return {"exit_code": 1, "stdout": "", "stderr": "Error: No such image: example/task:v1"}

    class Child:
        pid = 1234

        def __init__(self, argv: list[str], **kwargs: Any) -> None:
            del kwargs
            self.argv = argv
            pulls.append(argv)

        def wait(self, timeout: float | None = None) -> int:
            del timeout
            return 1 if self.argv[-1].startswith("m.daocloud.io/") else 0

    monkeypatch.setattr(cache.CommandJournal, "run", run)
    monkeypatch.setattr(cache.subprocess, "Popen", Child)
    return config, tmp_path / "output", calls, pulls


def test_verified_local_image_does_not_require_available_mirror(tmp_path: Path,
                                                              monkeypatch: pytest.MonkeyPatch):
    config, output, calls, pulls = setup_cache(tmp_path, monkeypatch, original=IMAGE)
    result = cache.cache_image(config, output)
    assert result["status"] == "verified_cached"
    assert result["source"] == "verified_local_original"
    assert calls == ["canonical_hub_metadata", "existing_original_identity"]
    assert not pulls


@pytest.mark.parametrize("changed", [
    {"RepoDigests": ["example/task@sha256:" + "c" * 64]},
    {"RepoDigests": []}, {"Architecture": "arm64"}, {"Os": "windows"},
])
def test_wrong_existing_identity_never_pulled_or_overwritten(tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch, changed: dict[str, Any]):
    config, output, calls, pulls = setup_cache(tmp_path, monkeypatch, original=IMAGE | changed)
    with pytest.raises(RuntimeError, match="not overwritten"):
        cache.cache_image(config, output)
    assert "tag_original_reference" not in calls
    assert not pulls


def test_cached_mirror_can_be_verified_and_tagged_without_pulling(tmp_path: Path,
                                                               monkeypatch: pytest.MonkeyPatch):
    config, output, calls, pulls = setup_cache(tmp_path, monkeypatch, mirror=IMAGE)
    result = cache.cache_image(config, output)
    assert result["status"] == "verified_cached"
    assert "tag_original_reference" in calls
    assert not pulls


def test_mirror_failure_uses_identical_canonical_digest_and_platform(tmp_path: Path,
                                                                 monkeypatch: pytest.MonkeyPatch):
    config, output, calls, pulls = setup_cache(tmp_path, monkeypatch)
    result = cache.cache_image(config, output)
    assert result["status"] == "verified_cached"
    assert [argv[-1] for argv in pulls] == [
        "m.daocloud.io/docker.io/example/task@" + DIGEST, "docker.io/example/task@" + DIGEST]
    assert all(argv[-3:-1] == ["--platform", "linux/amd64"] for argv in pulls)
    assert [x["exit_code"] for x in result["pull_attempts"]] == [1, 0]
    assert (result["pull_attempts"][1]["timeout_seconds"]
            <= result["pull_attempts"][0]["timeout_seconds"])
    assert "verified_image" in calls


def test_local_cache_is_not_trusted_when_canonical_metadata_unavailable(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    config, output, calls, pulls = setup_cache(tmp_path, monkeypatch, original=IMAGE,
                                              metadata_ok=False)
    with pytest.raises(RuntimeError, match="Cannot verify canonical"):
        cache.cache_image(config, output)
    assert calls == ["canonical_hub_metadata"]
    assert not pulls
