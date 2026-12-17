"""Trusted metadata-only control contract, executed by Runtime, never an I/O tool."""

import hashlib

from my_agent.domain.models import RiskLevel, ToolIdempotency, ToolSideEffect, ToolSpec
from my_agent.domain.planning import PlanningPolicy, PlanUpdate, canonical_json

PLAN_TOOL_NAME = "update_plan"
PLAN_PROMPT = (
    "For complex, multi-stage or multi-deliverable work, first understand the\n"
    "necessary requirements and create a short actionable plan with update_plan. Skip "
    "planning\nfor simple requests. Include all requested deliverables and checkable "
    "completion conditions;\ndo not turn every read/search into a step or use vague "
    "analysis/execution/check labels.\n\nDuring execution, maintain the plan according "
    "to the execution guidance provided with the latest plan."
)

PLAN_EXECUTION_GUIDANCE = (
    "Plan execution guidance:\n\nUse the plan to organize next work and record real "
    "progress. Follow the latest plan while adjusting it to the user's requirements "
    "and actual evidence; do not merely backfill completion statuses at the end.\n\n1. "
    "Choose next work using the plan.\nReview the current in-progress step, its "
    "completion conditions and dependencies, and choose actions that advance it. If "
    "circumstances have made the arrangement unsuitable, revise the relevant plan "
    "before continuing rather than mechanically executing outdated steps.\n\n2. "
    "Synchronize progress at phase transitions.\nBefore entering a new major phase, "
    "check the previous phase's results, update its status, and mark the step you are "
    "about to undertake as in progress. Keep steps with remaining gaps unfinished and "
    "explain those gaps, so the plan does not lag behind actual work. You need not "
    "update for every read, search or tool call.\n\n3. Mark completion based on "
    "evidence.\nBefore completing a step, compare actual results with each completion "
    "condition and confirm the conditions meet the user's requirements. A generated "
    "file, a successful command and correct content are different facts; checks not "
    "performed or still awaiting results have not passed. Do not lower completion "
    "conditions to fit results already obtained.\n\n4. Record important new evidence and "
    "blockers promptly.\nWhen new evidence affects existing conclusions, completion "
    "conditions or next work, revise the relevant steps or notes before doing more "
    "work that depends on them. Reopen completed steps when needed and explain the "
    "evidence. If a blocker prevents progress, record its cause and next handling "
    "action to avoid following invalid assumptions or repeatedly trying the same path.\n"
    "\n5. Reconcile the plan with actual delivery before finishing.\nCheck that "
    "requested deliverables are present, necessary verification is done, and any "
    "unfinished steps are accounted for. Update completed work honestly and explain "
    "remaining gaps and reasons; do not mark everything complete just to finish. The "
    "plan does not replace actual delivery.\n\nThe plan grants no additional "
    "permissions. Revise it when it conflicts with the user's latest requirements or "
    "actual evidence."
)


def plan_tool_spec() -> ToolSpec:
    return ToolSpec(
        name=PLAN_TOOL_NAME,
        version="1",
        description=(
            "Create or replace the current Run's short task plan. Its latest full state and "
            "revision are supplied automatically. Use expected_revision=0 for an absent plan. "
            "Give stable step IDs, completion conditions, statuses and a brief change reason. "
            "Only one update per model response; at most one in_progress step. Unfinished "
            "steps cannot be omitted. This changes planning metadata only; it executes no work."
        ),
        input_schema=PlanUpdate.model_json_schema(),
        risk_level=RiskLevel.R1_WORKSPACE_WRITE,
        side_effect_type=ToolSideEffect.RUN_STATE,
        idempotency=ToolIdempotency.KEYED,
        resource_scopes=["run:current:plan"],
        max_result_bytes=65_536,
    )


def planning_policy() -> PlanningPolicy:
    return PlanningPolicy(
        tool_sha256=hashlib.sha256(
            canonical_json(plan_tool_spec().model_dump(mode="json")).encode()
        ).hexdigest(),
        prompt_sha256=hashlib.sha256(PLAN_PROMPT.encode()).hexdigest(),
        execution_guidance_sha256=hashlib.sha256(PLAN_EXECUTION_GUIDANCE.encode()).hexdigest(),
    )
