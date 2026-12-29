"""Ледовый маршрут клиента Mini App."""

from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from src.api.deps import get_session
from src.api.miniapp_auth import MiniAppPrincipal, client_catalog_telegram_key, get_client_miniapp_principal
from src.application.ice_route import CheckinError, checkin, ice_route, summary

router = APIRouter(prefix="/client/ice-route", tags=["webapp"])


class CheckinIn(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    mode: Literal["mass", "training"]
    arena_id: int = Field(strict=True, ge=1, le=2_147_483_647)
    session_id: int | None = Field(default=None, strict=True, ge=1, le=2_147_483_647)
    latitude: float = Field(strict=True, ge=-90, le=90)
    longitude: float = Field(strict=True, ge=-180, le=180)
    accuracy: float = Field(strict=True, gt=0, le=100)
    measured_at: AwareDatetime


class TrainingWindow(BaseModel):
    started_at: datetime
    confirm_from: datetime
    expires_at: datetime


class Reward(BaseModel):
    threshold: int
    title: str
    file: str


class Badge(Reward):
    awarded_at: datetime


class Slot(BaseModel):
    session_id: int
    kind: str
    starts_at: datetime
    ends_at: datetime
    checkin_from: datetime
    checkin_until: datetime
    active_now: bool
    hall: str | None
    counted: bool = False


class RouteRink(BaseModel):
    rink_id: int
    arena_id: int | None
    city: str
    name: str
    address: str
    url: str
    center: tuple[float, float] | None
    sessions: list[Slot]
    visits: int
    rewards: list[Reward]
    badges: list[Badge]
    pending_training: TrainingWindow | None
    training_counted: bool = False


class IceRouteOut(BaseModel):
    server_time: datetime
    rinks: list[RouteRink]


class PreviewBadge(BaseModel):
    file: str
    visits: int


class SummaryOut(BaseModel):
    visits: int
    rinks_unlocked: int
    badges_unlocked: int
    rinks_total: int
    badges_total: int
    preview: list[PreviewBadge]


class PendingOut(BaseModel):
    status: Literal["pending"]
    pending_training: TrainingWindow


class CountedOut(BaseModel):
    status: Literal["counted"]
    visits: int
    new_badge: Badge | None
    session_id: int | None


def _account(response: Response, principal: MiniAppPrincipal = Depends(get_client_miniapp_principal)) -> int:
    response.headers["Cache-Control"] = "private, no-store"
    return client_catalog_telegram_key(principal)


@router.get("", response_model=IceRouteOut)
async def get_route(
    arena_id: int | None = None, session: AsyncSession = Depends(get_session), account: int = Depends(_account)
):
    """All route positions, including unmapped rinks, with recently ended, ongoing and upcoming sessions for seven days."""
    return await ice_route(session, account, only_arena=arena_id)


@router.get("/summary", response_model=SummaryOut)
async def get_summary(session: AsyncSession = Depends(get_session), account: int = Depends(_account)):
    return await summary(session, account)


@router.post("/checkin", response_model=PendingOut | CountedOut)
async def post_checkin(body: CheckinIn, session: AsyncSession = Depends(get_session), account: int = Depends(_account)):
    """Send a fresh GPS fix. Repeat training on the same arena after 30–180 minutes."""
    try:
        result = await checkin(session, account, **body.model_dump())
    except CheckinError as exc:
        code = str(exc)
        if code == "unknown_arena":
            raise HTTPException(404, detail=code) from exc
        if code in ("session_already_counted", "training_already_counted", "no_active_session"):
            raise HTTPException(409, detail=code) from exc
        raise HTTPException(422, detail=code) from exc
    await session.commit()
    return result
