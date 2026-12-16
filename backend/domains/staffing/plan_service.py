"""Public Staffing Plan Service facade.

Delegates cleanly to the focused modules in `backend.domains.staffing.plans`:
- `plans/lifecycle_helpers.py`: supersession, collision arbitration, alerts & AL thread updates
- `plans/proposal.py`: propose, withdraw & unfilled escalation
- `plans/approvals.py`: Account Lead decisions & Specialist check-ins / reactive decline loop
- `plans/confirmation.py`: capacity validation & R5/R7 confirmation with audit honesty
"""

from __future__ import annotations

from backend.domains.staffing.plans import (
    close_open_alerts_for_request,
    confirm_plan,
    decide_plan_by_account_lead,
    mark_request_unfilled_and_alert,
    post_al_thread_update,
    propose_plan_for_request,
    respond_staff_checkin,
    restore_request_status_after_proposal_cleared,
    supersede_competing_soft_holds_for_confirmed,
    supersede_request_active_plans,
    validate_plan_allocations_capacity,
    withdraw_plan,
)

__all__ = [
    "close_open_alerts_for_request",
    "confirm_plan",
    "decide_plan_by_account_lead",
    "mark_request_unfilled_and_alert",
    "post_al_thread_update",
    "propose_plan_for_request",
    "respond_staff_checkin",
    "restore_request_status_after_proposal_cleared",
    "supersede_competing_soft_holds_for_confirmed",
    "supersede_request_active_plans",
    "validate_plan_allocations_capacity",
    "withdraw_plan",
]
