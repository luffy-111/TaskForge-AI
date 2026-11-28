"""Stage-level outcomes produced by the Graph and consumed by the Manager.

``stage_completed`` remains an in-memory Runtime result. It is never a database
Run/Task status; 03-D will perform the graph-external terminal commit.
"""

from __future__ import annotations

from typing import Literal

StageOutcome = Literal[
    "verified",
    "verification_failed",
    "invalid_plan",
    "replan_exhausted",
    "budget_exhausted",
    "deadline_exceeded",
    "execution_blocked",
    "incomplete",
    # 03-B compatibility values; finalize maps them to an explicit outcome.
    "completed",
    "failed",
]
