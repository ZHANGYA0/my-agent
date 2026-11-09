"""Dependency-only preparation for NEW verifier containers, never solver images.

Official test scripts, suites, assertions and pinned Python requirements are not
rewritten. Only Debian transport origins change, preserving archive signatures,
TLS verification, suites/components and Signed-By. Every subprocess is recorded.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import time
import urllib.request
from pathlib import Path

MIRRORS = {"https://mirrors.ustc.edu.cn", "https://mirrors.tuna.tsinghua.edu.cn"}


def rewrite_sources(text: str, mirror: str) -> str:
    if mirror not in MIRRORS:
        raise ValueError("Only reviewed HTTPS mirrors allowed")
    if re.search(r"(?i)trusted\s*=\s*yes|allow-insecure\s*=\s*yes", text):
        raise ValueError("Insecure source options are forbidden")
    result = text
    for origin in (
        "http://deb.debian.org",
        "https://deb.debian.org",
        "http://security.debian.org",
        "https://security.debian.org",
    ):
        result = re.sub(re.escape(origin) + r"(?=/)", mirror, result)
    return result


def requirements(script: str) -> tuple[list[str], str | None]:
    """Read literal bootstrap package names only; never evaluate shell text."""
    packages = set()
    for line in script.splitlines():
        match = re.fullmatch(r"\s*apt-get install -y ([a-zA-Z0-9+.:=\- ]+)\s*", line)
        if match:
            packages.update(match.group(1).split())
    versions = set(
        re.findall(r"https://astral\.sh/uv/([0-9]+\.[0-9]+\.[0-9]+)/install\.sh", script)
    )
    if len(versions) > 1:
        raise ValueError("Conflicting uv bootstrap versions")
    return sorted(packages), next(iter(versions), None)


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def prepare(test_script: Path, output: Path, mirror: str, budget: float = 600) -> dict:
    if os.environ.get("TB_VERIFIER_ISOLATED") != "1" or not Path("/.dockerenv").exists():
        raise RuntimeError(
            "Refusing to change anything outside an explicit isolated verifier container"
        )
    output.mkdir(parents=True, exist_ok=False)
    tick = time.monotonic()
    evidence = {
        "status": "preparing",
        "test_script_sha256_before": sha(test_script),
        "mirror": mirror,
        "commands": [],
        "sources": [],
        "packages": [],
        "security": "TLS and Debian archive signature/hash verification remain enabled",
    }

    def save():
        (output / "manifest.json").write_text(json.dumps(evidence, indent=2), encoding="utf-8")

    def run(label, argv):
        remaining = budget - (time.monotonic() - tick)
        if remaining <= 0:
            raise TimeoutError("Environment preparation budget exhausted")
        start = time.monotonic()
        try:
            result = subprocess.run(argv, capture_output=True, timeout=remaining, check=False)
            code, stdout, stderr, timed_out = result.returncode, result.stdout, result.stderr, False
        except subprocess.TimeoutExpired as error:
            code, stdout, stderr, timed_out = None, error.stdout or b"", error.stderr or b"", True
        index = len(evidence["commands"]) + 1
        (output / f"{index:02d}-{label}.stdout").write_bytes(stdout)
        (output / f"{index:02d}-{label}.stderr").write_bytes(stderr)
        evidence["commands"].append(
            {
                "label": label,
                "argv": argv,
                "exit_code": code,
                "timed_out": timed_out,
                "seconds": time.monotonic() - start,
            }
        )
        save()
        if code != 0 or timed_out:
            raise RuntimeError(f"Environment command failed: {label}; see recorded stderr")
        return stdout

    save()
    try:
        packages, uv_version = requirements(test_script.read_text())
        candidates = [
            Path("/etc/apt/sources.list"),
            *Path("/etc/apt/sources.list.d").glob("*.list"),
            *Path("/etc/apt/sources.list.d").glob("*.sources"),
        ]
        for path in candidates:
            if not path.is_file():
                continue
            original = path.read_text()
            replacement = rewrite_sources(original, mirror)
            name = f"{len(evidence['sources']):02d}-{path.name}"
            (output / (name + ".before")).write_text(original)
            (output / (name + ".after")).write_text(replacement)
            if original != replacement:
                path.write_text(replacement)
            evidence["sources"].append(
                {
                    "path": str(path),
                    "changed": original != replacement,
                    "before_sha256": hashlib.sha256(original.encode()).hexdigest(),
                    "after_sha256": hashlib.sha256(replacement.encode()).hexdigest(),
                }
            )
        save()
        options = [
            "-o",
            "APT::Update::Error-Mode=any",
            "-o",
            "Acquire::Retries=1",
            "-o",
            "Acquire::https::Verify-Peer=true",
            "-o",
            "Acquire::https::Verify-Host=true",
        ]
        if packages:
            run("signed-apt-update", ["apt-get", *options, "update"])
            run(
                "download-original-dependencies",
                ["apt-get", *options, "install", "-y", "--download-only", *packages],
            )
            evidence["packages"] = [
                {"file": p.name, "sha256": sha(p), "bytes": p.stat().st_size}
                for p in Path("/var/cache/apt/archives").glob("*.deb")
            ]
            evidence["signed_indexes"] = [
                {"file": p.name, "sha256": sha(p)}
                for p in Path("/var/lib/apt/lists").glob("*InRelease")
            ]
            save()
            run("install-original-dependencies", ["apt-get", *options, "install", "-y", *packages])
            run("installed-package-versions", ["dpkg-query", "-W", *packages])
        if uv_version:
            wheels = output / "wheels"
            wheels.mkdir()
            run(
                "download-pinned-uv",
                [
                    "python",
                    "-m",
                    "pip",
                    "download",
                    "--disable-pip-version-check",
                    "--index-url",
                    "https://pypi.org/simple",
                    "--no-deps",
                    "--only-binary=:all:",
                    "--dest",
                    str(wheels),
                    f"uv=={uv_version}",
                ],
            )
            with urllib.request.urlopen(
                f"https://pypi.org/pypi/uv/{uv_version}/json", timeout=20
            ) as response:
                metadata = json.load(response)
            (output / "uv-pypi-metadata.json").write_text(json.dumps(metadata), encoding="utf-8")
            files = list(wheels.glob("*.whl"))
            if len(files) != 1:
                raise ValueError("Expected one pinned uv wheel")
            wheel = files[0]
            expected = next(
                r["digests"]["sha256"] for r in metadata["urls"] if r["filename"] == wheel.name
            )
            if sha(wheel) != expected:
                raise ValueError("Official PyPI uv wheel digest mismatch")
            evidence["uv"] = {"version": uv_version, "wheel": wheel.name, "sha256": expected}
            save()
            run(
                "install-pinned-uv",
                [
                    "python",
                    "-m",
                    "pip",
                    "install",
                    "--disable-pip-version-check",
                    "--no-deps",
                    "--no-index",
                    str(wheel),
                ],
            )
            uv_bin = Path(
                run("locate-uv", ["python", "-c", "import uv; print(uv.find_uv_bin())"])
                .decode()
                .strip()
            )
            local = Path("/root/.local/bin")
            local.mkdir(parents=True, exist_ok=True)
            for name in ("uv", "uvx"):
                source = uv_bin.parent / name
                if not source.is_file():
                    raise ValueError(f"Pinned wheel missing executable {name}")
                target = local / name
                if target.exists() or target.is_symlink():
                    raise FileExistsError(
                        f"Refusing to replace existing bootstrap executable {target}"
                    )
                target.symlink_to(source)
            (local / "env").write_text('export PATH="/root/.local/bin:$PATH"\n')
            run("pinned-uv-version", [str(local / "uv"), "--version"])
        evidence["test_script_sha256_after"] = sha(test_script)
        if evidence["test_script_sha256_after"] != evidence["test_script_sha256_before"]:
            raise ValueError("Official test script changed")
        evidence["status"] = "passed"
    except Exception as error:
        evidence.update(status="failed", error_type=type(error).__name__, error=str(error))
        raise
    finally:
        evidence["seconds"] = time.monotonic() - tick
        save()
    return evidence


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--test-script", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--mirror", choices=sorted(MIRRORS), default="https://mirrors.ustc.edu.cn")
    parser.add_argument("--budget", type=float, default=600)
    args = parser.parse_args()
    result = prepare(args.test_script, args.output, args.mirror, args.budget)
    print(json.dumps({"status": result["status"], "seconds": result["seconds"]}))


if __name__ == "__main__":
    main()
