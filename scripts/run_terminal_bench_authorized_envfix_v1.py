"""One explicitly authorized fresh attempt after original-state/env review.

This separate host composition does not relax the unexecuted-task runner or change
the frozen Agent. Original trials and their complete execution evidence stay bound
to the approval. The only environment overlay is the reviewed verifier-stage v2.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

from scripts import run_terminal_bench as original
from scripts import run_terminal_bench_envfix_v2 as envfix
from scripts.prepare_terminal_bench import digest

MODE = 'authorized_independent_envfix_agent_retry_v1'
APPROVAL = '允许独立重跑，保留原始成绩'


def inside(path: str | Path, boundary: Path) -> Path:
    resolved = Path(path).resolve()
    if not resolved.is_relative_to(boundary.resolve()):
        raise ValueError('Evidence outside benchmark boundary')
    return resolved


def validate_selection(boundary: Path, proof_path: Path, tasks: list[str], output: Path) -> dict:
    plan = json.loads(inside(proof_path, boundary).read_text(encoding='utf8'))
    if set(plan) != {'mode', 'human_approval', 'original_scores_modified', 'max_new_agent_attempts_per_task', 'intended_output', 'rows'}:
        raise ValueError('Unknown plan fields; no answer/hint/prompt injection')
    if plan.get('mode') != MODE or plan.get('human_approval') != APPROVAL:
        raise ValueError('Explicit matching human approval required')
    if plan.get('original_scores_modified') is not False or plan.get('max_new_agent_attempts_per_task') != 1:
        raise ValueError('Independent one-attempt score boundary required')
    if inside(plan['intended_output'], boundary) != output.resolve():
        raise ValueError('Approval does not bind this independent output')
    if output.resolve() == boundary.resolve():
        raise ValueError('Independent output required')
    allowed_keys = {'task', 'original_trial', 'original_result_sha256', 'historical_execution_files_sha256', 'recoverability_review', 'recoverability_review_sha256'}
    rows = plan.get('rows', [])
    if any(set(row) != allowed_keys for row in rows):
        raise ValueError('Unexpected fields; no answer/prompt/oracle payload supported')
    if not tasks or len(set(tasks)) != len(tasks) or len({row['task'] for row in rows}) != len(rows):
        raise ValueError('Empty or duplicate selection')
    selected = []
    for task in tasks:
        matches = [row for row in rows if row['task'] == task]
        if len(matches) != 1:
            raise ValueError('Task not authorized')
        row = matches[0]
        trial = inside(row['original_trial'], boundary)
        if not trial.is_relative_to(boundary / '20261020-my-agent-idle-preparation-recovery-v4/tasks' / task):
            raise ValueError('Original task/trial binding invalid')
        if digest(trial / 'result.json') != row['original_result_sha256']:
            raise ValueError('Original result changed')
        review = inside(row['recoverability_review'], boundary)
        if digest(review) != row['recoverability_review_sha256']:
            raise ValueError('Recoverability review changed')
        expected = {str(inside(p, boundary)): sha for p, sha in row['historical_execution_files_sha256'].items()}
        if not expected or not all(Path(p).is_relative_to(trial) for p in expected):
            raise ValueError('Expected execution must belong to the original bound trial')
        actual = {str(Path(p).resolve()) for p in envfix.execution_evidence(boundary, task)}
        if actual != set(expected):
            raise ValueError('New/unreviewed Agent execution exists; refuse duplicate')
        if any(digest(Path(p)) != sha for p, sha in expected.items()):
            raise ValueError('Original execution evidence changed')
        if (output / 'attempt-claims' / (task + '.json')).exists():
            raise ValueError('Fresh attempt already claimed; inspect, never relaunch')
        if any(boundary.glob('2026*/attempt-claims/' + task + '.json')):
            raise ValueError('Another independent attempt already reserved this task')
        selected.append({'task': task, 'original_trial': str(trial), 'historical_execution_files': sorted(actual)})
    return {'proof_sha256': digest(proof_path), 'checked_at': datetime.now(UTC).isoformat(), 'rows': selected}


class LaunchProxy:
    def __init__(self, boundary, proof, tasks, solver, output):
        self.boundary, self.proof, self.tasks, self.solver, self.output = boundary, proof, tasks, solver, output

    def Popen(self, argv, **kwargs):
        task = Path(argv[argv.index('-p') + 1]).name
        if task not in self.tasks:
            raise ValueError('Unexpected task launch')
        selection = validate_selection(self.boundary, self.proof, [task], self.output)
        envfix.validate_solver(self.solver)
        overlay = self.output / 'environment-overlay'
        for name, sha in json.loads((overlay / 'manifest.json').read_text())['files_sha256'].items():
            if digest(overlay / name) != sha:
                raise ValueError('Reviewed verifier overlay changed')
        argv[:] = envfix.adapt_argv(argv, self.solver, overlay)
        claim = {'task': task, 'selection': selection, 'started_at': datetime.now(UTC).isoformat(), 'argv': argv,
            'original_scores_modified': False, 'experiment_kind': MODE, 'launch_phase': 'reserved_before_Popen'}
        claims = self.output / 'attempt-claims'
        claims.mkdir(exist_ok=True)
        # Atomic reservation before Popen: even a failed launch needs explicit review.
        claim_path = claims / (task + '.json')
        with claim_path.open('x', encoding='utf8') as stream:
            json.dump(claim, stream, indent=2)
        with (self.output / 'actual-launches.jsonl').open('a', encoding='utf8') as stream:
            stream.write(json.dumps(claim) + '\n')
        try:
            child = subprocess.Popen(argv, **kwargs)
        except Exception as error:
            claim.update(launch_phase='Popen_failed_no_child_returned', launch_error_type=type(error).__name__)
            claim_path.write_text(json.dumps(claim, indent=2), encoding='utf8')
            raise
        claim.update(launch_phase='harbor_process_started', harbor_launcher_pid=child.pid)
        claim_path.write_text(json.dumps(claim, indent=2), encoding='utf8')
        with (self.output / 'actual-launches.jsonl').open('a', encoding='utf8') as stream:
            stream.write(json.dumps(claim) + '\n')
        return child


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('dataset', 'output', 'solver-snapshot', 'selection-proof', 'storage-guard-path'):
        parser.add_argument('--' + name, type=Path, required=True)
    parser.add_argument('--task', action='append', required=True)
    parser.add_argument('--check-only', action='store_true')
    args = parser.parse_args()
    project = Path(__file__).resolve().parents[1]
    boundary = project / 'workspace/public-benchmarks/terminal-bench'
    output, solver = args.output.resolve(), args.solver_snapshot.resolve()
    if output.exists() or output == boundary or not output.is_relative_to(boundary):
        raise ValueError('New independent output required')
    if not solver.is_relative_to(boundary):
        raise ValueError('Frozen solver outside approved workspace')
    envfix.validate_solver(solver)
    selection = validate_selection(boundary, args.selection_proof, args.task, output)
    metadata = {'experiment_kind': MODE, 'original_scores_modified': False, 'selection': selection,
        'solver_sha256': envfix.SOLVER_SHA, 'adapter_sha256': envfix.ADAPTER_SHA, 'bootstrap_sha256': envfix.BOOTSTRAP_SHA,
        'official_budgets_unchanged': True, 'check_only': args.check_only, 'started_at': datetime.now(UTC).isoformat()}

    def scoped_snapshot(_project, target):
        snapshot = envfix.stage_sources(project, solver, target)
        (output / 'environment-experiment.json').write_text(json.dumps(metadata, indent=2), encoding='utf8')
        return snapshot

    if args.check_only:
        output.mkdir(exist_ok=False)
        scoped_snapshot(project, output / 'source-snapshot')
        print(json.dumps({'status': 'authorized_retry_staged_no_launch', 'model_calls': 0, 'tasks': args.task}))
        return
    old_snapshot, old_subprocess, old_argv = original.source_snapshot, original.subprocess, sys.argv
    original.source_snapshot = scoped_snapshot
    original.subprocess = LaunchProxy(boundary, args.selection_proof, args.task, solver, output)
    sys.argv = [str(original.__file__), '--mode', 'agent']
    for name in ('dataset', 'output', 'solver-snapshot', 'storage-guard-path'):
        sys.argv += ['--' + name, str(getattr(args, name.replace('-', '_')))]
    for task in args.task:
        sys.argv += ['--task', task]
    try:
        original.main()
    finally:
        original.source_snapshot, original.subprocess, sys.argv = old_snapshot, old_subprocess, old_argv


if __name__ == '__main__':
    main()
