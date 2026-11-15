"""Version 2: actual Harbor ExecResult.return_code; frozen v1 is preserved.

Harbor's existing verifier timeout encloses this entire verify method. No Agent
setup/run hook, prior answer, oracle, model call, or extra task budget is added.
Load this standalone module from an environment-only overlay, not project root.
"""

from __future__ import annotations

import hashlib
import json
import shlex
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path

from harbor.verifier.verifier import Verifier


class EnvironmentPreparedVerifier(Verifier):
    def __init__(self, *args, bootstrap_path: str, bootstrap_sha256: str, **kwargs):
        super().__init__(*args, **kwargs)
        self.bootstrap_path = Path(bootstrap_path).resolve()
        self.bootstrap_sha256 = bootstrap_sha256

    async def verify(self):
        if self.step_name is not None or self._skip_tests_upload:
            raise ValueError("Only original single-step uploaded-test verification supported")
        if not self.environment.capabilities.mounted:
            raise ValueError("This environment-only integration requires mounted Docker logs")
        if hashlib.sha256(self.bootstrap_path.read_bytes()).hexdigest() != self.bootstrap_sha256:
            raise ValueError("Reviewed environment bootstrap digest mismatch")
        _, _, script = self._resolve_tests()
        script_sha = hashlib.sha256(script.read_bytes()).hexdigest()
        budget = float(self.task.config.verifier.timeout_sec)
        if budget <= 0:
            raise ValueError("A positive official verifier budget is required")
        started = time.monotonic()
        scope = self.trial_paths.verifier_dir / "envfix-control"
        scope.mkdir(parents=True, exist_ok=False)
        evidence = {
            "mode": "verifier_stage_environment_only",
            "status": "preparing",
            "model_calls": 0,
            "started_at": datetime.now(UTC).isoformat(),
            "official_total_budget_seconds": budget,
            "bootstrap_sha256": self.bootstrap_sha256,
            "official_script_sha256_before": script_sha,
            "commands": [],
        }

        def save():
            (scope / "manifest.json").write_text(json.dumps(evidence, indent=2), encoding="utf-8")

        def remaining():
            value = budget - (time.monotonic() - started)
            if value <= 0:
                raise TimeoutError("Official verifier budget exhausted by environment preparation")
            return value

        async def execute(label, command, allowed=(0,)):
            limit = remaining()
            row = {"label": label, "command": command, "remaining_seconds": limit}
            evidence["commands"].append(row)
            save()
            result = await self.environment.exec(
                command=command,
                env={"TB_VERIFIER_ISOLATED": "1"},
                user="root",
                timeout_sec=limit,
            )
            row["exit_code"] = result.return_code
            row["stdout"] = result.stdout
            row["stderr"] = result.stderr
            save()
            if result.return_code not in allowed:
                raise RuntimeError(f"Verifier environment preparation failed: {label}")
            return result

        nonce = uuid.uuid4().hex
        runtime = "/tmp/tb-verifier-runtime-" + nonce
        bootstrap = "/tmp/tb-verifier-bootstrap-" + nonce + ".py"
        original_script_copy = "/tmp/tb-verifier-original-script-" + nonce + ".sh"
        phase = "environment_preparation"
        save()
        try:
            await execute(
                "isolation-guard", 'test "$TB_VERIFIER_ISOLATED" = 1 && test -f /.dockerenv'
            )
            probe = await execute(
                "python-probe",
                'for candidate in python python3; do if command -v "$candidate" >/dev/null 2>&1 '
                '&& "$candidate" -c "import venv,ensurepip" >/dev/null 2>&1; then '
                'command -v "$candidate"; exit 0; fi; done; exit 1',
                allowed=(0, 1),
            )
            if probe.return_code == 1:
                options = (
                    "-o APT::Update::Error-Mode=any -o Acquire::Retries=1 "
                    "-o Acquire::https::Verify-Peer=true -o Acquire::https::Verify-Host=true"
                )
                await execute("signed-runtime-update", "apt-get " + options + " update")
                await execute(
                    "runtime-packages", "apt-get " + options + " install -y python3 python3-venv"
                )
                python = "/usr/bin/python3"
            else:
                python = probe.stdout.strip()
                if not python.startswith("/") or len(python.splitlines()) != 1:
                    raise ValueError("Invalid observed preparation Python path")
            await execute("private-runtime", shlex.quote(python) + " -m venv " + runtime)
            remaining()
            await self.environment.upload_file(
                source_path=self.bootstrap_path, target_path=bootstrap
            )
            await self.environment.upload_file(source_path=script, target_path=original_script_copy)
            # Preserve only known bootstrap tools in this isolated task container.
            # Never delete or overwrite an Agent-created tool to make preparation pass.
            await execute(
                "preserve-existing-bootstrap-tools",
                "backup=/logs/verifier/envfix-prior-bootstrap; "
                'test ! -e "$backup" && mkdir "$backup" || exit 1; '
                'for name in uv uvx env; do path="/root/.local/bin/$name"; '
                'if test -e "$path" || test -L "$path"; then '
                'test ! -d "$path" || exit 1; '
                'ls -ld "$path"; sha256sum "$path" 2>/dev/null || true; '
                'mv -- "$path" "$backup/$name" || exit 1; fi; done',
            )
            limit = min(600.0, remaining())
            path = runtime + "/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
            command = (
                "env PATH="
                + shlex.quote(path)
                + " "
                + runtime
                + "/bin/python "
                + bootstrap
                + " --test-script "
                + original_script_copy
                + " --output /logs/verifier/environment --budget "
                + str(limit)
            )
            await execute("original-dependency-bootstrap", command)
            if hashlib.sha256(script.read_bytes()).hexdigest() != script_sha:
                raise ValueError("Official test script changed during preparation")
            evidence.update(
                status="official_verifying", preparation_seconds=time.monotonic() - started
            )
            save()
            phase = "official_verification"
            # The original official verifier uploads and executes original tests,
            # reads rewards and downloads logs under Harbor's unchanged deadline.
            result = await super().verify()
            evidence.update(status="finished", rewards=result.rewards)
            return result
        except BaseException as error:
            evidence.update(status=phase + "_interrupted", error_type=type(error).__name__)
            raise
        finally:
            evidence.update(
                finished_at=datetime.now(UTC).isoformat(),
                total_seconds=time.monotonic() - started,
                official_script_sha256_after=hashlib.sha256(script.read_bytes()).hexdigest(),
            )
            save()
