"""Публичная телеметрия каталога: CTA-редирект и (опционально) health для метрик."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.responses import RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from src.api.deps import get_session
from src.api.middleware.http_limits import client_ip_from_request
from src.application.catalog_consumer_events import (
    KIND_PUBLIC_TELEGRAM_CTA,
    classify_user_agent,
    is_prefetch_navigation_request,
    normalize_public_page_path,
    public_actor_hash,
    record_catalog_consumer_event,
    record_public_contact_click,
    record_public_page_view,
    resolve_entry_scope,
    resolve_public_page_view_scope,
)
from src.application.public_web_cta import (
    CONTACT_ACTION_DIRECTION,
    CONTACT_ACTION_PHONE,
    CONTACT_ACTION_RINK_CALL,
    CONTACT_ACTION_TELEGRAM,
    CONTACT_ACTION_TICKETS,
    COACH_ACTIONS,
    PARTNER_ACTIONS,
)
from src.shared.html_template import safe_external_url
from src.application.place_links import (
    clean_share_src,
    is_valid_start_param,
    parse_going_start_param,
    parse_ungoing_start_param,
    parse_watch_start_param,
    public_telegram_entry_link,
    telegram_bot_start_link,
)
from src.shared.config import Settings

router = APIRouter(prefix="/api/public/catalog", tags=["catalog-telemetry"])

_ALLOWED_SURFACES = frozenset(
    {
        "place_page",
        "selection_page",
        "ice_city_day",
        "catalog_home",
        "match_page",
        "matches_list",
        "trainer_page",
        "trainer_catalog",
    }
)

_CONTACT_ACTIONS = frozenset({CONTACT_ACTION_PHONE, CONTACT_ACTION_TICKETS, CONTACT_ACTION_DIRECTION})


@router.get("/open-telegram")
async def open_telegram_from_public_page(
    request: Request,
    startapp: str = Query(..., min_length=1, max_length=64),
    surface: str = Query(..., min_length=1, max_length=40),
    city_id: int | None = Query(None),
    arena_id: int | None = Query(None),
    src: str | None = Query(None, description="канал шаринга с публичной страницы"),
    s: str | None = Query(None, description="id сеанса из ссылки ?s="),
    via: str | None = Query(None, max_length=24, description="какая кнопка: app_button — закреплённая «Приложение»"),
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    """Клик «Открыть в Telegram» с /p/, /c/, «Лёд сегодня» → учёт → редирект в Telegram."""
    settings = Settings()
    base = (settings.webapp_base_url or "").rstrip("/") or ""
    if not is_valid_start_param(startapp):
        return RedirectResponse(url=f"{base}/webapp/ice", status_code=302, headers={"Cache-Control": "no-store"})
    surf = surface.strip().lower()
    if surf not in _ALLOWED_SURFACES:
        surf = "place_page"
    user_agent = request.headers.get("user-agent")
    # city_id/arena_id из query ничем не подписаны: считаем, что сказал startapp (его же откроет
    # Telegram). Несовпадающие значения не пишем в метрики, а только помечаем.
    scope_city, scope_arena = await resolve_entry_scope(
        session, start_param=startapp, city_id=None, arena_id=None
    )
    mismatch = (city_id is not None and city_id != scope_city) or (
        arena_id is not None and arena_id != scope_arena
    )
    actor = public_actor_hash(
        client_ip=client_ip_from_request(request),
        user_agent=user_agent,
    )
    cta_payload: dict[str, str | bool] = {
        "ingress": "public_cta",
        "ua_class": classify_user_agent(user_agent),
        "scope_mismatch": mismatch,
    }
    cleaned_src = clean_share_src(src)
    if cleaned_src:
        cta_payload["src"] = cleaned_src
    if (via or "").strip() == "app_button":
        cta_payload["via"] = "app_button"
    session_raw = (s or "").strip()
    if session_raw.isdigit() and 0 < int(session_raw) < 2**31:
        cta_payload["s"] = session_raw
    await record_catalog_consumer_event(
        session,
        kind=KIND_PUBLIC_TELEGRAM_CTA,
        surface=surf,
        actor_hash=actor,
        city_id=scope_city,
        arena_id=scope_arena,
        start_param=startapp,
        payload=cta_payload,
    )
    from src.application.winter_links import parse_winter_start

    if (
        parse_watch_start_param(startapp) is not None
        or parse_going_start_param(startapp) is not None
        or parse_ungoing_start_param(startapp) is not None
        or startapp.startswith("mbell_")
        or parse_winter_start(startapp) is not None
    ):
        # Колокольчик и «Я иду» ставит бот по /start: у сайта нет initData, мини-апп параметр не получила бы.
        link = telegram_bot_start_link(client_bot_username=settings.client_bot_username, start_param=startapp)
    else:
        # Флаг public_entry_via_start — тоже через /start, иначе как раньше (мини-апп сразу).
        link = public_telegram_entry_link(settings, start_param=startapp)
    if not link:
        base = (settings.webapp_base_url or "").rstrip("/")
        return RedirectResponse(url=f"{base}/webapp/ice", status_code=302, headers={"Cache-Control": "no-store"})
    return RedirectResponse(url=link, status_code=302, headers={"Cache-Control": "no-store"})


@router.post("/page-view")
async def public_page_view_beacon(
    request: Request,
    surface: str = Query(..., min_length=1, max_length=40),
    path: str = Query("", max_length=512, description="location.pathname страницы"),
    city_id: int | None = Query(None),
    arena_id: int | None = Query(None),
    s: str | None = Query(None, description="id сеанса из ?s="),
    src: str | None = Query(None, description="канал шаринга"),
    i: str | None = Query(None, description="1 — тон «Позвать с собой»"),
    # Без max_length: длинная или кривая метка просто не пишется, а просмотр учитывается (не 422).
    utm_source: str | None = Query(None, description="метка платной ссылки (TASK-428)"),
    bell: str | None = Query(None, max_length=8, description="1 — на странице показан колокольчик (TASK-436)"),
    session: AsyncSession = Depends(get_session),
) -> Response:
    """Просмотр /, /c/, /p/ с клиента (prefetch/bfcache-safe); GET HTML просмотр не пишет."""
    surf = surface.strip().lower()
    if surf not in _ALLOWED_SURFACES:
        return Response(status_code=400)
    page_path = normalize_public_page_path(path)
    if page_path is None:
        return Response(status_code=204)
    scope = await resolve_public_page_view_scope(session, city_id=city_id, arena_id=arena_id)
    if scope is None:
        return Response(status_code=204)
    scope_city, scope_arena = scope
    invite = (i or "").strip().lower() in ("1", "true", "yes")
    session_id = None
    raw_s = (s or "").strip()
    if raw_s.isdigit() and 0 < int(raw_s) < 2**31:
        session_id = int(raw_s)
    await record_public_page_view(
        session,
        request,
        surface=surf,
        city_id=scope_city,
        arena_id=scope_arena,
        page_path=page_path,
        extra_payload={
            "s": session_id,
            "i": "1" if invite else None,
            "src": clean_share_src(src),
            "utm_source": (utm_source or "")[:64] or None,
            "bell": bell,
        },
    )
    return Response(status_code=204)


@router.get("/watch-offer")
async def public_watch_offer_state(
    request: Request,
    response: Response,
    arena_id: int = Query(..., ge=1, lt=2**31),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """TASK-428: показать ли на /p/… предложение подписки (один раз на актёра и каток). Ошибка — нет."""
    from src.application.watch_offer import offer_state

    response.headers["Cache-Control"] = "no-store"
    if is_prefetch_navigation_request(request):
        return {"show": False}
    actor = public_actor_hash(
        client_ip=client_ip_from_request(request), user_agent=request.headers.get("user-agent")
    )
    return await offer_state(session, arena_id=int(arena_id), actor_hash=actor)


@router.post("/watch-offer")
async def public_watch_offer_event(
    request: Request,
    arena_id: int = Query(..., ge=1, lt=2**31),
    action: str = Query(..., min_length=1, max_length=16),
    session: AsyncSession = Depends(get_session),
) -> Response:
    """TASK-428: показ / нажатие / «Закрыть» предложения на сайте (``sendBeacon``)."""
    from src.application.watch_offer import ACTIONS, SURFACE_SITE, record_offer_event

    kind = ACTIONS.get(action.strip().lower())
    if kind is None:
        return Response(status_code=400)
    user_agent = request.headers.get("user-agent")
    actor = public_actor_hash(client_ip=client_ip_from_request(request), user_agent=user_agent)
    await record_offer_event(
        session,
        kind=kind,
        surface=SURFACE_SITE,
        arena_id=int(arena_id),
        actor_hash=actor,
        payload={"ua_class": classify_user_agent(user_agent)},
    )
    return Response(status_code=204)


@router.post("/contact-click")
async def public_contact_click_beacon(
    request: Request,
    action: str = Query(..., min_length=1, max_length=20),
    surface: str = Query(..., min_length=1, max_length=40),
    city_id: int | None = Query(None),
    arena_id: int | None = Query(None),
    partner: str | None = Query(None, max_length=64, description="slug партнёра для partner_*"),
    trainer_id: int | None = Query(None, description="тренер для telegram («Написать»)"),
    via: str | None = Query(None, max_length=24, description="откуда пришли на страницу: p3 / c1 / k1 / link / share"),
    session: AsyncSession = Depends(get_session),
) -> Response:
    """Учёт клика «Позвонить», «Написать» и партнёра рядом (``navigator.sendBeacon``); без JS клик не считается."""
    act = action.strip().lower()
    partner_slug = partner.strip() if isinstance(partner, str) else ""
    if (
        act != CONTACT_ACTION_PHONE
        and act != CONTACT_ACTION_RINK_CALL
        and act != CONTACT_ACTION_TELEGRAM
        and act not in PARTNER_ACTIONS
        and act not in COACH_ACTIONS
    ):
        return Response(status_code=400)
    if act in PARTNER_ACTIONS and not partner_slug:
        return Response(status_code=400)
    if act == CONTACT_ACTION_TELEGRAM and (trainer_id is None or surface.strip().lower() not in _ALLOWED_SURFACES):
        return Response(status_code=400)
    await record_public_contact_click(
        session,
        request,
        action=act,
        surface=surface,
        city_id=city_id,
        arena_id=arena_id,
        partner=partner_slug or None,
        trainer_id=trainer_id,
        via=via,
    )
    return Response(status_code=204)


@router.get("/outbound")
async def public_outbound_redirect(
    request: Request,
    action: str = Query(..., min_length=1, max_length=20),
    surface: str = Query(..., min_length=1, max_length=40),
    city_id: int | None = Query(None),
    arena_id: int | None = Query(None),
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    """Звонок / билеты / маршрут с SSR: метрика → редирект на tel, tickets_url или карту."""
    from sqlalchemy import text

    settings = Settings()
    base = (settings.webapp_base_url or "").rstrip("/") or "/"
    act = action.strip().lower()
    surf = surface.strip().lower()
    if surf not in _ALLOWED_SURFACES:
        surf = "place_page"
    if act not in _CONTACT_ACTIONS or act == CONTACT_ACTION_PHONE:
        return RedirectResponse(url=base, status_code=302, headers={"Cache-Control": "no-store"})
    target = base
    if arena_id is not None and int(arena_id) > 0:
        row = (
            await session.execute(
                text(
                    """
                    SELECT p.phone, p.tickets_url, a.latitude, a.longitude, a.city_id
                    FROM arenas a
                    LEFT JOIN arena_profiles p ON p.arena_id = a.id
                    WHERE a.id = :id
                    LIMIT 1
                    """
                ),
                {"id": int(arena_id)},
            )
        ).mappings().first()
        if row:
            if city_id is None and row.get("city_id") is not None:
                city_id = int(row["city_id"])
            if act == CONTACT_ACTION_TICKETS:
                url = safe_external_url(row.get("tickets_url"))
                if url:
                    target = url
            elif act == CONTACT_ACTION_DIRECTION:
                lat, lon = row.get("latitude"), row.get("longitude")
                if lat is not None and lon is not None:
                    target = f"https://www.google.com/maps/search/?api=1&query={lat},{lon}"
    await record_public_contact_click(
        session,
        request,
        action=act,
        surface=surf,
        city_id=city_id,
        arena_id=arena_id,
    )
    return RedirectResponse(url=target, status_code=302, headers={"Cache-Control": "no-store"})
