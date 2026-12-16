"""Backwards-compatible façade re-exporting Staffing & Intake persistence services.

Implementation is modularized across:
- `backend.domains.intake.persistence`: T1/T1b surgical intake persistence & prior-state builder
- `backend.domains.staffing.plan_service`: Propose, AL decision, Staff check-in, Withdraw, Confirm, Escalate & PATCH
- `backend.domains.staffing.cutover_service`: R7 cutover execution & mid-flight slot replacement
- `backend.domains.staffing.read_models`: Active plan projection & cockpit staffing queue
"""

from __future__ import annotations

from backend.domains.intake.persistence import (
    _evaluated_request_fingerprint,
    _existing_request_fingerprint,
    build_prior_state_from_db,
    persist_intake_result,
    project_has_confirmed_staffing,
)
from backend.domains.staffing.cutover_service import (
    _r7_release_or_split_allocation,
    apply_cutover_change,
    assign_slot_replacement,
    describe_partial_cutover,
    get_partial_replacement_candidates,
)
from backend.domains.staffing.plan_service import (
    _close_open_alerts_for_request,
    _restore_request_status_after_proposal_cleared,
    _supersede_competing_soft_holds_for_confirmed,
    _supersede_request_active_plans,
    confirm_plan,
    decide_plan_by_account_lead,
    mark_request_unfilled_and_alert,
    patch_staffing_request,
    propose_plan_for_request,
    respond_staff_checkin,
    withdraw_plan,
)
from backend.domains.staffing.read_models import (
    build_active_plan_dict,
    build_staffing_queue,
)

__all__ = [
    "_close_open_alerts_for_request",
    "_evaluated_request_fingerprint",
    "_existing_request_fingerprint",
    "_r7_release_or_split_allocation",
    "_restore_request_status_after_proposal_cleared",
    "_supersede_competing_soft_holds_for_confirmed",
    "_supersede_request_active_plans",
    "apply_cutover_change",
    "assign_slot_replacement",
    "build_active_plan_dict",
    "build_prior_state_from_db",
    "build_staffing_queue",
    "confirm_plan",
    "decide_plan_by_account_lead",
    "describe_partial_cutover",
    "get_partial_replacement_candidates",
    "mark_request_unfilled_and_alert",
    "patch_staffing_request",
    "persist_intake_result",
    "project_has_confirmed_staffing",
    "propose_plan_for_request",
    "respond_staff_checkin",
    "withdraw_plan",
]
