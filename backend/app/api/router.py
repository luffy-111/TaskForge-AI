"""API router aggregation."""

from __future__ import annotations

from fastapi import APIRouter

from app.api import approvals, auth, conversations, runs, tasks

api_router = APIRouter()
api_router.include_router(auth.router)
api_router.include_router(conversations.router)
api_router.include_router(tasks.router)
api_router.include_router(runs.router)
api_router.include_router(approvals.router)
