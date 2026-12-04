"""Mini App: отметить «Я иду» на сеанс."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from src.api.client_bootstrap import ensure_acting_client_id
from src.api.deps import get_session
from src.api.miniapp_auth import MiniAppPrincipal, get_client_miniapp_principal
from src.api.miniapp_auth.deps import MiniappCredentialIn, require_miniapp_credential_in
from src.api.routes.webapp_client_trainer_edges import _parse_profile_id_header
from src.application.ice_session_going import IceGoingError, set_going

router = APIRouter(tags=["webapp"])


class IceGoingBody(BaseModel):
    session_id: int = Field(..., ge=1)


def _http(exc: IceGoingError) -> HTTPException:
    return HTTPException(status_code=exc.status, detail=str(exc))


@router.post("/client/ice-going")
async def post_client_ice_going(
    body: IceGoingBody,
    x_profile_id: str | None = Header(None),
    session: AsyncSession = Depends(get_session),
    principal: MiniAppPrincipal = Depends(get_client_miniapp_principal),
    cred: MiniappCredentialIn = Depends(require_miniapp_credential_in),
):
    client_id = await ensure_acting_client_id(
        session, principal, cred.raw, _parse_profile_id_header(x_profile_id)
    )
    try:
        return await set_going(session, client_id=client_id, ice_session_id=int(body.session_id), going=True)
    except IceGoingError as exc:
        raise _http(exc) from exc


@router.delete("/client/ice-going/{session_id:int}")
async def delete_client_ice_going(
    session_id: int,
    x_profile_id: str | None = Header(None),
    session: AsyncSession = Depends(get_session),
    principal: MiniAppPrincipal = Depends(get_client_miniapp_principal),
    cred: MiniappCredentialIn = Depends(require_miniapp_credential_in),
):
    client_id = await ensure_acting_client_id(
        session, principal, cred.raw, _parse_profile_id_header(x_profile_id)
    )
    try:
        return await set_going(session, client_id=client_id, ice_session_id=int(session_id), going=False)
    except IceGoingError as exc:
        raise _http(exc) from exc
