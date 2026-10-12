"""Small deterministic arithmetic tool with no code execution or I/O."""

from __future__ import annotations

import ast
from decimal import ROUND_HALF_EVEN, Decimal, DecimalException, localcontext
from typing import Any

from my_agent.domain.models import RiskLevel, ToolSpec
from my_agent.tools.protocol import ToolExecutionContext


class CalculateTool:
    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="calculate",
            description=(
                "Evaluate a bounded arithmetic expression without executing code or "
                "accessing files/network. Supports +, -, *, /, //, %, ** and "
                "abs/min/max/round. Prefer this over run_command for arithmetic."
            ),
            input_schema={
                "type": "object",
                "properties": {"expression": {"type": "string", "minLength": 1, "maxLength": 300}},
                "required": ["expression"],
                "additionalProperties": False,
            },
            output_schema={
                "type": "object",
                "properties": {
                    "expression": {"type": "string"},
                    "result": {"type": "string"},
                },
                "required": ["expression", "result"],
                "additionalProperties": False,
            },
            risk_level=RiskLevel.R0_READ_ONLY,
            resource_scopes=[],
            max_result_bytes=2_048,
        )

    async def execute(
        self, arguments: dict[str, Any], context: ToolExecutionContext
    ) -> dict[str, str]:
        del context
        expression = str(arguments["expression"])
        if len(expression) > 300:
            raise ValueError("Arithmetic expression is too long.")
        try:
            tree = ast.parse(expression, mode="eval")
        except SyntaxError as error:
            raise ValueError("Invalid arithmetic expression.") from error
        if len(list(ast.walk(tree))) > 64:
            raise ValueError("Arithmetic expression is too complex.")
        try:
            with localcontext() as arithmetic_context:
                arithmetic_context.prec = 60
                value = _calculate(tree.body)
                result = format(value.normalize(), "f")
        except (DecimalException, ZeroDivisionError, OverflowError) as error:
            raise ValueError("Arithmetic expression cannot be evaluated safely.") from error
        if len(result) > 500:
            raise ValueError("Arithmetic result is too large.")
        return {"expression": expression, "result": result}


def _bounded(value: Decimal) -> Decimal:
    if not value.is_finite() or (value and abs(value.adjusted()) > 500):
        raise ValueError("Arithmetic value is outside the supported range.")
    return value


def _calculate(node: ast.AST) -> Decimal:
    if isinstance(node, ast.Constant) and type(node.value) in {int, float}:
        return _bounded(Decimal(str(node.value)))
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
        operand = _calculate(node.operand)
        return _bounded(operand if isinstance(node.op, ast.UAdd) else -operand)
    if isinstance(node, ast.BinOp):
        left, right = _calculate(node.left), _calculate(node.right)
        operation = node.op
        if isinstance(operation, ast.Add):
            return _bounded(left + right)
        if isinstance(operation, ast.Sub):
            return _bounded(left - right)
        if isinstance(operation, ast.Mult):
            return _bounded(left * right)
        if isinstance(operation, ast.Div):
            return _bounded(left / right)
        if isinstance(operation, ast.FloorDiv):
            return _bounded(left // right)
        if isinstance(operation, ast.Mod):
            return _bounded(left % right)
        if isinstance(operation, ast.Pow):
            if right != right.to_integral_value() or not -100 <= right <= 100:
                raise ValueError("Exponent must be an integer between -100 and 100.")
            return _bounded(left ** int(right))
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and not node.keywords:
        name = node.func.id
        values = [_calculate(argument) for argument in node.args]
        if name == "abs" and len(values) == 1:
            return abs(values[0])
        if name == "min" and 1 <= len(values) <= 10:
            return min(values)
        if name == "max" and 1 <= len(values) <= 10:
            return max(values)
        if name == "round" and len(values) in {1, 2}:
            places = values[1] if len(values) == 2 else Decimal(0)
            if places != places.to_integral_value() or not -100 <= places <= 100:
                raise ValueError("round places must be an integer between -100 and 100.")
            return _bounded(values[0].quantize(
                Decimal(1).scaleb(-int(places)), rounding=ROUND_HALF_EVEN
            ))
    raise ValueError("Only bounded arithmetic is supported; code execution is not allowed.")
