"""Recover captured text edits without executing any recorded shell/Python code.

This is provenance recovery, not an Agent or answer repair. A final checksum
observed in the original terminal output is mandatory. Unsupported transformations
fail closed; callers must not silently label a reconstruction an original snapshot.
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import re
import sqlite3
from pathlib import Path, PurePosixPath
from typing import Any


class UnsupportedEdit(ValueError):
    pass


class TextEdits:
    """A tiny interpreter for constants, virtual reads, and str.replace only."""

    def __init__(self, target: str, text: str):
        self.target, self.text = target, text
        self.names: dict[str, Any] = {}
        self.writes = 0

    def value(self, node: ast.AST) -> Any:
        if isinstance(node, ast.Constant) and isinstance(node.value, (str, int)):
            return node.value
        if isinstance(node, ast.Name) and node.id in self.names:
            return self.names[node.id]
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            left, right = self.value(node.left), self.value(node.right)
            if isinstance(left, str) and isinstance(right, str):
                return left + right
        if isinstance(node, ast.Call) and not node.keywords:
            if isinstance(node.func, ast.Attribute):
                if node.func.attr == "read" and not node.args:
                    opened = node.func.value
                    if (
                        isinstance(opened, ast.Call)
                        and isinstance(opened.func, ast.Name)
                        and opened.func.id == "open"
                        and len(opened.args) == 1
                        and self.value(opened.args[0]) == self.target
                    ):
                        return self.text
                if node.func.attr == "replace":
                    base = self.value(node.func.value)
                    args = [self.value(arg) for arg in node.args]
                    if (
                        isinstance(base, str)
                        and len(args) in (2, 3)
                        and all(isinstance(arg, str) for arg in args[:2])
                        and (len(args) == 2 or isinstance(args[2], int))
                    ):
                        return base.replace(*args)
        raise UnsupportedEdit(f"Unsupported expression: {type(node).__name__}")

    def apply(self, source: str) -> str:
        for statement in ast.parse(source).body:
            if (
                isinstance(statement, ast.Assign)
                and len(statement.targets) == 1
                and isinstance(statement.targets[0], ast.Name)
            ):
                self.names[statement.targets[0].id] = self.value(statement.value)
            elif isinstance(statement, ast.Assert):
                test = statement.test
                if (
                    not isinstance(test, ast.Compare)
                    or len(test.ops) != 1
                    or not isinstance(test.ops[0], ast.In)
                    or len(test.comparators) != 1
                ):
                    raise UnsupportedEdit("Only constant string membership assertions supported")
                if self.value(test.left) not in self.value(test.comparators[0]):
                    raise UnsupportedEdit("Original replacement precondition no longer holds")
            elif isinstance(statement, ast.Expr) and isinstance(statement.value, ast.Call):
                call = statement.value
                if isinstance(call.func, ast.Name) and call.func.id == "print":
                    continue  # Do not execute even the arguments of an observed print.
                if (
                    isinstance(call.func, ast.Attribute)
                    and call.func.attr == "write"
                    and len(call.args) == 1
                    and not call.keywords
                ):
                    opened = call.func.value
                    if (
                        isinstance(opened, ast.Call)
                        and isinstance(opened.func, ast.Name)
                        and opened.func.id == "open"
                        and len(opened.args) == 2
                        and self.value(opened.args[0]) == self.target
                        and self.value(opened.args[1]) == "w"
                    ):
                        result = self.value(call.args[0])
                        if isinstance(result, str):
                            self.text = result
                            self.writes += 1
                            continue
                raise UnsupportedEdit("Unsupported call in a target-writing block")
            else:
                raise UnsupportedEdit(f"Unsupported statement: {type(statement).__name__}")
        if not self.writes:
            raise UnsupportedEdit("No target write was interpreted")
        return self.text


def heredocs(command: str) -> list[tuple[str, str]]:
    lines = command.splitlines(keepends=True)
    result: list[tuple[str, str]] = []
    index = 0
    while index < len(lines):
        # Quoted literal delimiters only: no expansion or shell interpretation.
        match = re.search(r"<<['\"]([A-Za-z_][A-Za-z_0-9]*)['\"]\s*$", lines[index])
        if not match:
            index += 1
            continue
        header, delimiter = lines[index], match.group(1)
        index += 1
        start = index
        while index < len(lines) and lines[index].rstrip("\r\n") != delimiter:
            index += 1
        if index == len(lines):
            raise UnsupportedEdit("Unterminated literal heredoc")
        result.append((header.strip(), "".join(lines[start:index])))
        index += 1
    return result


def recover(rows: list[tuple[int, str, str | None]], target: str) -> tuple[bytes, dict[str, Any]]:
    if not PurePosixPath(target).is_absolute() or ".." in PurePosixPath(target).parts:
        raise ValueError("Target must be an absolute container path without traversal")
    text: str | None = None
    edits: list[int] = []
    checksum: tuple[int, str] | None = None
    for rpc_id, request_json, result_json in rows:
        command = json.loads(request_json).get("command", "")
        response: dict[str, Any] = json.loads(result_json) if result_json else {}
        if target in command and result_json is None:
            raise UnsupportedEdit("Target-related command has no observed result")
        for header, body in heredocs(command):
            direct = re.search(r"(?:^|&&\s*)cat\s+>\s*(\S+)\s+<<", header)
            if direct and direct.group(1) == target:
                text = body
                edits.append(rpc_id)
            elif target in body and re.search(r"\bpython(?:3)?\s+-\s+<<", header):
                tree = ast.parse(body)
                # A write to a *different* debug file must not mutate the target.
                names = {
                    n.targets[0].id: n.value.value
                    for n in tree.body
                    if isinstance(n, ast.Assign)
                    and len(n.targets) == 1
                    and isinstance(n.targets[0], ast.Name)
                    and isinstance(n.value, ast.Constant)
                    and isinstance(n.value.value, str)
                }
                writes_target = False
                for node in ast.walk(tree):
                    if (
                        isinstance(node, ast.Call)
                        and isinstance(node.func, ast.Attribute)
                        and node.func.attr == "write"
                        and isinstance(node.func.value, ast.Call)
                    ):
                        opened = node.func.value
                        if (
                            isinstance(opened.func, ast.Name)
                            and opened.func.id == "open"
                            and len(opened.args) == 2
                        ):
                            name = opened.args[0]
                            path = (
                                name.value
                                if isinstance(name, ast.Constant)
                                else names.get(name.id)
                                if isinstance(name, ast.Name)
                                else None
                            )
                            writes_target |= path == target
                if writes_target:
                    if text is None:
                        raise UnsupportedEdit("Edit before captured full file write")
                    text = TextEdits(target, text).apply(body)
                    edits.append(rpc_id)
        pattern = r"(?m)^([a-fA-F0-9]{32})\s+" + re.escape(target) + r"\s*$"
        matches = re.findall(pattern, response.get("stdout", ""))
        if matches:
            checksum = (rpc_id, matches[-1].lower())
    if text is None or checksum is None:
        raise UnsupportedEdit("Captured full write and final original checksum required")
    if edits[-1] > checksum[0]:
        raise UnsupportedEdit("Mutation after the latest original checksum")
    data = text.encode("utf-8")
    observed_md5 = hashlib.md5(data, usedforsecurity=False).hexdigest()
    if observed_md5 != checksum[1]:
        raise UnsupportedEdit("Recovered bytes do not match the original observed checksum")
    return data, {
        "target": target,
        "source": "captured_literal_edits_no_code_execution",
        "edit_rpc_ids": edits,
        "original_checksum_rpc": checksum[0],
        "original_observed_md5": checksum[1],
        "recovered_md5": observed_md5,
        "recovered_sha256": hashlib.sha256(data).hexdigest(),
        "bytes": len(data),
        "boundary": "Matches original observed MD5; original independent SHA256 not available.",
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--commands", type=Path, required=True)
    parser.add_argument("--target", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    with sqlite3.connect(args.commands.resolve().as_uri() + "?mode=ro", uri=True) as db:
        rows = db.execute(
            "SELECT rpc_id,request_json,result_json FROM commands ORDER BY rpc_id"
        ).fetchall()
    data, evidence = recover(rows, args.target)
    args.output.mkdir(parents=True, exist_ok=False)
    (args.output / PurePosixPath(args.target).name).write_bytes(data)
    evidence["original_commands_db"] = str(args.commands.resolve())
    (args.output / "provenance.json").write_text(json.dumps(evidence, indent=2), encoding="utf-8")
    print(json.dumps(evidence))


if __name__ == "__main__":
    main()
