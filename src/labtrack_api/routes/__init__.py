"""The routes, one module per thing the lab keeps track of."""

from __future__ import annotations

from fastapi import APIRouter

from . import devices, health, participants, recordings, reports, researchers, sessions, studies

routers: list[APIRouter] = [
    health.router,
    studies.router,
    participants.router,
    researchers.router,
    sessions.router,
    recordings.router,
    devices.router,
    reports.router,
]
