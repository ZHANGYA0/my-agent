from scripts.export_gaia_review import public_tool_scene


def test_review_export_keeps_actual_denial_reason_and_attribution() -> None:
    data = {
        "reason": "Inspect existing evidence before repeating the download.",
        "source": "reviewer", "internal_trace": "not for the review document",
    }
    assert public_tool_scene(data) == {"reason": data["reason"], "source": "reviewer"}


def test_review_export_preserves_success_and_fixed_failure_evidence() -> None:
    data = {
        "call": {"name": "example", "arguments": {}}, "output": "actual tool output",
        "error_type": "PublicToolError", "error_summary": "fixed guidance",
        "reasoning": "must not be included by this helper",
    }
    assert public_tool_scene(data) == {key: value for key, value in data.items()
                                       if key != "reasoning"}
