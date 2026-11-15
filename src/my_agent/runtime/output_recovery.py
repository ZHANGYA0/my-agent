"""Output-limit recovery uses durable partial answers, never replays tool effects."""

from __future__ import annotations

from my_agent.domain.models import ModelResponse, RunState


def join_continuation(prefix: str, fragment: str) -> str:
    """Accept a genuine suffix, or a provider that repeats the entire prefix."""
    if prefix and fragment.startswith(prefix):
        return fragment
    if len(fragment.strip()) >= 16 and prefix.endswith(fragment):
        return prefix
    return prefix + fragment


def continuation_prompt(state: RunState, response: ModelResponse) -> str:
    partial = response.final_text or ""
    combined = join_continuation(state.output_continuation_text, partial)
    stalled = not combined[len(state.output_continuation_text) :].strip()
    prompt = (
        "The previous response reached its single-call output limit. Continue the unfinished "
        "task from the exact stopping point. Do not apologize, recap, or repeat completed "
        "content or tool actions. Break remaining work into smaller pieces. Complete the "
        "task before ending your response. This is an internal recovery instruction, "
        "not a new user request."
    )
    if not combined.strip():
        prompt = (
            "The previous request reached its output limit before delivering any answer text. "
            "No part of the answer has been shown to the user. Produce the complete answer "
            "to the original user request FROM THE BEGINNING. Do not skip material that "
            "appeared only in analysis or assume those notes were delivered. Avoid repeating "
            "analysis; take the next concrete task step or begin the answer immediately. "
            "Do not apologize or explain this recovery. This is an internal recovery "
            "instruction, not a new user request."
        )
    if response.tool_calls or response.provider_metadata.get("truncated_tool_calls"):
        prompt += (
            " The tool calls in the truncated response were NOT executed. Reissue the "
            "unfinished calls with complete, valid arguments, using smaller calls if needed. "
            "Previously completed tool calls and their results remain valid."
        )
    if stalled:
        prompt += (
            " The last attempt produced no new answer text. Avoid repeating analysis. "
            "Use the existing findings and take a concrete next step, or produce a concise "
            "answer supported by those findings."
        )
        if response.reasoning:
            prompt += (
                "\nLast partial analysis (not a completed answer):\n" + response.reasoning[-4000:]
            )
    return prompt
