import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import run_terminal_bench_authorized_envfix_v1 as runner
from scripts import run_terminal_bench_envfix_v2 as envfix
from scripts.prepare_terminal_bench import digest


class AuthorizedRetryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name).resolve()
        self.task = "synthetic-task"
        self.trial = (
            self.base
            / (
                "20261020-my-agent-idle-preparation-recovery-v4/"
                "tasks/synthetic-task/jobs/trial/synthetic-task__original"
            )
        )
        agent = self.trial / "agent"
        agent.mkdir(parents=True)
        (agent / "bridge-launch.json").write_text('{"fixture":true}')
        (self.trial / "result.json").write_text('{"finished_at":"synthetic","reward":0}')
        self.review = self.base / "review.md"
        self.review.write_text("Synthetic retained-state audit, no real task answer")
        self.output = self.base / "20261021-independent-fixture-v1"
        self.proof = self.base / "approval.json"
        self.row = {
            "task": self.task,
            "original_trial": str(self.trial),
            "original_result_sha256": digest(self.trial / "result.json"),
            "historical_execution_files_sha256": {
                p: digest(Path(p)) for p in envfix.execution_evidence(self.base, self.task)
            },
            "recoverability_review": str(self.review),
            "recoverability_review_sha256": digest(self.review),
        }
        self.plan = {
            "mode": runner.MODE,
            "human_approval": runner.APPROVAL,
            "original_scores_modified": False,
            "max_new_agent_attempts_per_task": 1,
            "intended_output": str(self.output),
            "rows": [self.row],
        }

    def validate(self, tasks=None, output=None):
        self.proof.write_text(json.dumps(self.plan), encoding="utf8")
        return runner.validate_selection(
            self.base, self.proof, tasks or [self.task], output or self.output
        )

    def rejects(self):
        with self.assertRaises(ValueError):
            self.validate()

    def test_original_execution_allowed_only_by_explicit_binding(self):
        self.assertEqual(self.validate()["rows"][0]["task"], self.task)

    def test_old_unexecuted_guard_still_rejects(self):
        self.proof.write_text(
            json.dumps(
                {
                    "mode": "candidate_selection_only_no_launch",
                    "rows": [{"task": self.task, "eligible_as_unexecuted": True}],
                }
            )
        )
        with self.assertRaises(ValueError):
            envfix.validate_selection(self.base, self.proof, [self.task])

    def test_absent_approval(self):
        self.plan["human_approval"] = ""
        self.rejects()

    def test_wrong_mode(self):
        self.plan["mode"] = "unexecuted"
        self.rejects()

    def test_two_attempts_not_allowed(self):
        self.plan["max_new_agent_attempts_per_task"] = 2
        self.rejects()

    def test_original_score_boundary(self):
        self.plan["original_scores_modified"] = True
        self.rejects()

    def test_original_result_changed(self):
        (self.trial / "result.json").write_text("{}")
        self.rejects()

    def test_original_execution_changed(self):
        (self.trial / "agent/bridge-launch.json").write_text("{}")
        self.rejects()

    def test_review_changed(self):
        self.review.write_text("changed")
        self.rejects()

    def test_foreign_execution_blocks(self):
        agent = self.base / ("20261021-other/tasks/" + self.task + "/agent")
        agent.mkdir(parents=True)
        (agent / "bridge-launch.json").write_text("{}")
        self.rejects()

    def test_duplicate_task_selection(self):
        with self.assertRaises(ValueError):
            self.validate([self.task, self.task])

    def test_unapproved_task(self):
        with self.assertRaises(ValueError):
            self.validate(["other-task"])

    def test_output_bound(self):
        with self.assertRaises(ValueError):
            self.validate(output=self.base / "different-output")

    def test_row_answer_injection(self):
        self.row["answer"] = "forbidden"
        self.rejects()

    def test_plan_hint_injection(self):
        self.plan["prompt_hint"] = "forbidden"
        self.rejects()

    def test_original_evidence_must_be_original_trial(self):
        p = self.base / "outside-trial.json"
        p.write_text("{}")
        self.row["historical_execution_files_sha256"] = {str(p): digest(p)}
        self.rejects()

    def test_missing_original_evidence(self):
        self.row["historical_execution_files_sha256"] = {}
        self.rejects()

    def test_claim_blocks_duplicate(self):
        p = self.output / "attempt-claims" / (self.task + ".json")
        p.parent.mkdir(parents=True)
        p.write_text("{}")
        self.rejects()

    def test_other_cohort_claim_blocks_duplicate(self):
        p = self.base / "20261021-other/attempt-claims" / (self.task + ".json")
        p.parent.mkdir(parents=True)
        p.write_text("{}")
        self.rejects()

    def test_atomic_claim_precedes_failed_launch(self):
        self.validate()
        overlay = self.output / "environment-overlay"
        overlay.mkdir(parents=True)
        (overlay / "manifest.json").write_text('{"files_sha256":{}}')
        proxy = runner.LaunchProxy(
            self.base, self.proof, [self.task], self.base / "frozen-fixture", self.output
        )
        with (
            patch.object(envfix, "validate_solver"),
            patch.object(envfix, "adapt_argv", side_effect=lambda a, *_: a),
            patch.object(
                runner.subprocess, "Popen", side_effect=OSError("synthetic Popen failure")
            ),
        ):
            with self.assertRaises(OSError):
                proxy.Popen(["fixture", "-p", self.task])
        self.assertTrue((self.output / "attempt-claims" / (self.task + ".json")).exists())
        self.rejects()


if __name__ == "__main__":
    unittest.main()
