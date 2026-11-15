"""Existing20 rejection/claim tests plus honest v3/CPU readiness boundaries."""

import importlib.util
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import run_terminal_bench_authorized_envfix_v2 as runner
from scripts import run_terminal_bench_envfix_v2 as envfix
from scripts.prepare_terminal_bench import digest

spec = importlib.util.spec_from_file_location(
    "preserved_authorized_tests",
    Path(__file__).with_name("test_terminal_bench_authorized_retry.py"),
)
old = importlib.util.module_from_spec(spec)
spec.loader.exec_module(old)


class V3AuthorizedTests(old.AuthorizedRetryTests):
    def setUp(self):
        self.addCleanup(patch.stopall)
        patch.object(old, "runner", runner).start()
        patch.object(
            runner, "validate_readiness", return_value={"receipt_sha256": "synthetic-ready"}
        ).start()
        patch.dict(
            runner.ALLOWED_ORIGINALS,
            {"synthetic-task": "20261020-my-agent-idle-preparation-recovery-v3"},
            clear=True,
        ).start()
        super().setUp()
        oldroot = self.base / "20261020-my-agent-idle-preparation-recovery-v4"
        newroot = self.base / "20261020-my-agent-idle-preparation-recovery-v3"
        relative = self.trial.relative_to(oldroot)
        oldroot.rename(newroot)
        self.trial = newroot / relative
        self.row["original_trial"] = str(self.trial)
        self.row["historical_execution_files_sha256"] = {
            p: digest(Path(p)) for p in envfix.execution_evidence(self.base, self.task)
        }
        self.plan["readiness_receipt_sha256"] = "synthetic-ready"

    def test_forged_v4_origin_rejected(self):
        self.row["original_trial"] = str(self.trial).replace("recovery-v3", "recovery-v4")
        self.rejects()

    def test_wrong_ready_receipt_rejected(self):
        self.plan["readiness_receipt_sha256"] = "changed"
        self.rejects()

    def test_cpu_gate_cannot_authorize_cuda_recovery(self):
        with self.assertRaises(ValueError):
            self.validate(["pytorch-model-recovery"])

    def test_nested_trial_not_original_identity(self):
        self.row["original_trial"] = str(self.trial / "nested/synthetic-task__forged")
        self.rejects()

    def test_no_global_selector_mutation_on_import(self):
        self.assertNotEqual(runner.previous.MODE, runner.MODE)
        self.assertIsNot(runner.previous.validate_selection, runner.validate_selection)

    def test_selector_restores_after_error(self):
        before = runner.previous.validate_selection
        with self.assertRaises(RuntimeError):
            with runner.bound_selector():
                self.assertIs(runner.previous.validate_selection, runner.validate_selection)
                raise RuntimeError("synthetic")
        self.assertIs(runner.previous.validate_selection, before)


class RealReadinessBoundary(unittest.TestCase):
    def test_real_cpu_receipt_integrity(self):
        base = Path(__file__).resolve().parents[1] / "workspace/public-benchmarks/terminal-bench"
        if not (base / runner.READINESS).is_file():
            self.skipTest("Optional local CPU receipt is not distributed with the repository")
        self.assertLess(runner.validate_readiness(base)["prerequisite_seconds"], 720)

    def test_production_origin_only_cli_v3(self):
        self.assertEqual(
            runner.ALLOWED_ORIGINALS,
            {"pytorch-model-cli": "20261020-my-agent-idle-preparation-recovery-v3"},
        )

    def test_preserved_host_source_identity(self):
        self.assertEqual(digest(Path(runner.previous.__file__)), runner.V1_SHA)


if __name__ == "__main__":
    unittest.main()
