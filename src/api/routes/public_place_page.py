"""
Публичная страница места ``/p/{city}/{slug}`` и её картинки (TASK-146).

Как и «Лёд сегодня» (``public_ice_page``) — не API, а страница для человека по
ссылке из чата и для поисковика, поэтому без префикса ``/api`` и без авторизации.

* ``?s=<session_id>`` — ссылка на конкретный сеанс: он первым на странице и на картинке.
* ``?i=1`` — тон «Позвать с собой»: заголовок-вопрос вместо объявления.

Обе формы не индексируются (``noindex``): в поиск идёт только каноническая страница.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Mapping

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from src.api.deps import get_session
from src.application.ice_city_day import (
    aliased_city_slug,
    city_slug,
    ice_city_day_page_url,
    list_public_cities,
    render_unknown_city_html,
    resolve_city_by_ref,
)
from src.application.indexnow import CATALOG_PLACE_WHERE_SQL
from src.application.place_card_image import render_place_card, share_display_path
from src.application.arena_media import MEDIA_OWNER_ARENA, load_media_for_owners, pick_hero_media
from src.infrastructure import s3
from src.application.arena_public_use_cases import resolve_merged_arena_id
from src.application.png_render_cache import render_png_cached
from src.application.place_links import (
    clean_share_src,
    place_image_url,
    place_page_url,
    place_path,
    place_start_param,
    public_telegram_cta_url,
)
from src.application.place_page import load_place_view, render_place_page, share_payload
from src.shared.config import Settings
from src.shared.glide_city_cookie import apply_glide_city_cookie
from src.shared.ice_discovery_scope import PUBLIC_ARENA_VISIBLE_SQL, public_scope_params

router = APIRouter(tags=["public-place"])


@router.get("/privacy", response_class=HTMLResponse)
async def privacy_page() -> HTMLResponse:
    from src.application.public_legal_page import render_legal_page

    base = _base()
    trainers = f"{base}/trainers" if base else "/trainers"
    return HTMLResponse(
        render_legal_page("privacy", trainers_href=trainers),
        media_type="text/html",
        headers=_PAGE_CACHE,
    )


@router.get("/suggest", response_class=HTMLResponse)
async def suggest_page(
    city: int | None = Query(default=None, ge=1),
    session: AsyncSession = Depends(get_session),
) -> HTMLResponse:
    """«Предложить место» (PDEC-028). ``?city=<id>`` — ссылка со страницы города."""
    from src.application.public_suggest_page import load_prefill_city, render_suggest_page

    base = _base()
    trainers = f"{base}/trainers" if base else "/trainers"
    prefill = await load_prefill_city(session, city)
    return HTMLResponse(
        render_suggest_page(trainers_href=trainers, prefill_city=prefill),
        media_type="text/html",
        headers=_PAGE_CACHE,
    )


@router.get("/terms", response_class=HTMLResponse)
async def terms_page() -> HTMLResponse:
    from src.application.public_legal_page import render_legal_page

    base = _base()
    trainers = f"{base}/trainers" if base else "/trainers"
    return HTMLResponse(
        render_legal_page("terms", trainers_href=trainers),
        media_type="text/html",
        headers=_PAGE_CACHE,
    )


@router.api_route("/", methods=["GET", "HEAD"], response_class=HTMLResponse)
async def catalog_home_page(
    request: Request,
    when: str | None = Query(None, description="Период: today|tomorrow|weekend|day|any"),
    d: str | None = Query(None, description="Дата для when=day: YYYY-MM-DD"),
    session: AsyncSession = Depends(get_session),
):
    """Потребительская главная каталога Glide (TASK-191-A, TASK-210-A)."""
    if request.method == "HEAD":
        return Response(status_code=200, headers=_HOME_CACHE)
    from src.application.catalog_home_page import (
        catalog_home_og_image_url,
        load_catalog_home_view,
        render_catalog_home_page,
    )
    from src.application.place_links import CATALOG_START_ANY, public_telegram_cta_url

    base = _base()

    # TASK-210: читаем cookie glide_city
    user_city_slug = request.cookies.get("glide_city", "").strip().lower() or None

    # TASK-210: варианты с ?when= — noindex, follow, canonical на /
    robots = "index, follow"
    canonical = f"{base}/" if base else "/"
    if when and when.strip().lower() in ("today", "tomorrow", "weekend", "day", "any"):
        robots = "noindex, follow"

    view = await load_catalog_home_view(
        session,
        when=when,
        day_date=d,
        user_city_slug=user_city_slug,
    )
    html = render_catalog_home_page(
        view,
        canonical_url=canonical,
        og_image_url=catalog_home_og_image_url(base),
        cta_url=public_telegram_cta_url(
            base,
            start_param=CATALOG_START_ANY,
            surface="catalog_home",
        ),
        trainers_url=f"{base}/trainers" if base else "/trainers",
        robots=robots,
    )

    return HTMLResponse(content=html, media_type="text/html", headers=_HOME_CACHE)


# Просмотр /, /c/, /p/ — sendBeacon (см. public-page-view-beacon.js), не GET HTML (prefetch/bfcache).
# private: общий кэш нельзя. Главная рисует город из cookie glide_city.
# /c/ и /p/ ставят куку в ответе и ещё раз на pageshow (glide-city-pin.js):
# повтор из HTTP-кэша и bfcache не исполняют Set-Cookie.
# max-age=30 + stale-while-revalidate: повторный заход в том же браузере сразу показывает страницу
# и тихо сверяется с сервером. bfcache по-прежнему жив (нет no-store).
_PAGE_CACHE_VALUE = "private, max-age=30, stale-while-revalidate=300"
_PAGE_CACHE = {"Cache-Control": _PAGE_CACHE_VALUE}
# Число мест не должно залипать дольше минуты. Без stale-while-revalidate.
_SEATS_PAGE_CACHE = {"Cache-Control": "private, max-age=60"}
_HOME_CACHE = {**_PAGE_CACHE, "Vary": "Cookie"}
_PIN_NO_STORE = {"Cache-Control": "no-store"}


class GlideCityPinBody(BaseModel):
    slug: str = Field(min_length=1, max_length=80)


@router.post("/api/public/glide-city", status_code=204)
async def pin_glide_city(
    body: GlideCityPinBody,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> Response:
    """Кука города с открытой страницы. Только same-origin: чужой сайт город не подменяет."""
    site = (request.headers.get("sec-fetch-site") or "").strip().lower()
    if site != "same-origin":
        return Response(status_code=403, headers=_PIN_NO_STORE)
    city = await resolve_city_by_ref(session, body.slug)
    if city is None:
        return Response(status_code=404, headers=_PIN_NO_STORE)
    response = Response(status_code=204, headers=_PIN_NO_STORE)
    apply_glide_city_cookie(response, slug=city_slug(str(city["name"])))
    return response
_IMAGE_CACHE = {"Cache-Control": "public, max-age=900"}
_IMAGE_CACHE_SESSION = {"Cache-Control": "public, max-age=300, stale-while-revalidate=60"}


def _base() -> str:
    return (Settings().webapp_base_url or "").strip().rstrip("/")


def _int_or_none(raw: str | None) -> int | None:
    value = (raw or "").strip()
    return int(value) if value.isdigit() and 0 < int(value) < 2**31 else None


def _flag(raw: str | None) -> bool:
    return (raw or "").strip().lower() in ("1", "true", "yes")


async def _arena_id_in_city(session: AsyncSession, city_id: int, slug: str) -> int | None:
    row = (
        await session.execute(
            text("""
                SELECT p.arena_id FROM arena_profiles p
                WHERE p.city_id = :cid AND p.slug = :slug
                LIMIT 1
                """),
            {"cid": int(city_id), "slug": slug.strip().lower()},
        )
    ).first()
    return int(row[0]) if row else None


_NOT_FOUND_HTML = """<!DOCTYPE html>
<html lang="ru"><head><meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<meta name="robots" content="noindex" />
<title>Место не найдено — Glide</title>
<meta property="og:title" content="Glide — карта льда" />
<meta property="og:description" content="Где покататься сегодня: катки, расписание и цены." />
__PUBLIC_FONTS_HEAD__
<style>body{font-family:'Golos Text',-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;background:#f4f6f7;color:#0d1b26;
margin:0;padding:48px 20px;text-align:center}h1{font-weight:600;letter-spacing:-.01em}a{color:#0B6E70;font-weight:600}</style></head>
<body><h1>Этого места больше нет в каталоге</h1>
<p>Возможно, оно закрылось или переехало. Посмотрите, где покататься сегодня:</p>
<p><a href="__HOME__">Открыть каталог Glide</a></p></body></html>"""


def _catalog_home(base: str) -> str:
    return base + "/" if base else "/"


def _not_found(home: str) -> HTMLResponse:
    # 404, а не 200: поисковик должен забыть адрес. Человеку — понятная страница с выходом.
    from src.application.style_b import public_fonts_head_html

    html = _NOT_FOUND_HTML.replace("__PUBLIC_FONTS_HEAD__", public_fonts_head_html()).replace("__HOME__", home)
    return HTMLResponse(html, status_code=404)


async def _merged_redirect(session: AsyncSession, arena_id: int, request: Request) -> RedirectResponse | None:
    """301 from a retired duplicate (``arenas.merged_into_arena_id``) to the canonical page.

    TASK-177: duplicates are retired into one canonical id; links to the old card that
    already live in chats and search indexes keep working and pass their weight on.
    """
    target_id = await resolve_merged_arena_id(session, int(arena_id))
    if target_id is None:
        return None
    view = await load_place_view(session, str(target_id))
    if view is None or not view["card"].get("slug"):
        return None
    card = view["card"]
    target = place_path(city_name=str(card.get("city_name") or ""), slug=str(card["slug"]))
    q = request.url.query
    return RedirectResponse(url=target + (f"?{q}" if q else ""), status_code=301)


async def _slug_redirect(session: AsyncSession, city_id: int, slug: str, request: Request) -> RedirectResponse | None:
    """301 со старого slug (переименование, слияние дублей, TASK-343) на актуальную страницу точки."""
    from src.application.arena_slug_redirects import lookup_redirect

    arena_id = await lookup_redirect(session, int(city_id), slug)
    if arena_id is None:
        return None
    view = await load_place_view(session, str(arena_id))
    if view is None or not view["card"].get("slug"):
        return await _merged_redirect(session, arena_id, request)
    card = view["card"]
    target = place_path(city_name=str(card.get("city_name") or ""), slug=str(card["slug"]))
    q = request.url.query
    return RedirectResponse(url=target + (f"?{q}" if q else ""), status_code=301)


async def _resolve(session: AsyncSession, city_ref: str, slug: str):
    city = await resolve_city_by_ref(session, city_ref)
    if city is None:
        return None, None
    arena_id = await _arena_id_in_city(session, int(city["id"]), slug)
    return city, arena_id


@router.get("/p/{arena_id:int}")
async def place_by_id(arena_id: int, request: Request, session: AsyncSession = Depends(get_session)):
    """Короткая форма по id (бот, админка) → 301 на каноническую ``/p/{city}/{slug}``."""
    view = await load_place_view(session, str(arena_id))
    if view is None or not view["card"].get("slug"):
        merged = await _merged_redirect(session, arena_id, request)
        return merged or _not_found(_catalog_home(_base()))
    card = view["card"]
    target = place_path(city_name=str(card.get("city_name") or ""), slug=str(card["slug"]))
    q = request.url.query
    return RedirectResponse(url=target + (f"?{q}" if q else ""), status_code=301)


@router.api_route("/p/{city_ref}/{slug}", methods=["GET", "HEAD"], response_class=HTMLResponse)
async def place_page(
    city_ref: str,
    slug: str,
    request: Request,
    s: str | None = Query(None, description="id сеанса, на который ведёт ссылка"),
    i: str | None = Query(None, description="1 — тон «Позвать с собой»"),
    src: str | None = Query(None, description="канал шаринга: tg|vb|wa|vk|copy|story|sys|img"),
    session: AsyncSession = Depends(get_session),
):
    if request.method == "HEAD":
        return Response(status_code=200, headers=_SEATS_PAGE_CACHE)
    base = _base()
    city, arena_id = await _resolve(session, city_ref, slug)
    if city is not None and arena_id is None:
        moved = await _slug_redirect(session, int(city["id"]), slug, request)
        if moved is not None:
            return moved
    if city is None or arena_id is None:
        return _not_found(_catalog_home(base))
    # TASK-343: зимняя точка из seed живёт на этом же адресе, но страница у неё своя.
    from src.api.routes.winter_pages import maybe_winter_point_response

    winter = await maybe_winter_point_response(session, request, city, arena_id, city_ref=city_ref, slug=slug)
    if winter is not None:
        return winter
    session_id = _int_or_none(s)
    invite = _flag(i)
    share_src = clean_share_src(src)
    view = await load_place_view(session, str(arena_id), session_id=session_id)
    if view is None:
        merged = await _merged_redirect(session, arena_id, request)
        return merged or _not_found(_catalog_home(base))
    card = view["card"]
    city_name = str(card.get("city_name") or city["name"])
    if city_ref != city_slug(city_name) or slug != card.get("slug"):
        q = request.url.query
        target = place_path(city_name=city_name, slug=str(card["slug"]))
        return RedirectResponse(url=target + (f"?{q}" if q else ""), status_code=301)

    canonical = place_page_url(base_url=base, city_name=city_name, slug=str(card["slug"]))
    # Пересылаем то, что открыто: выбранный сеанс сохраняется, «позвать» — нет
    # (получатель, пересылая дальше, сам решит, зовёт он или нет).
    share_url = place_page_url(
        base_url=base,
        city_name=city_name,
        slug=str(card["slug"]),
        session_id=session_id if view.get("focus") is not None else None,
        src=share_src,
    )
    image_kwargs = {
        "base_url": base,
        "city_name": city_name,
        "slug": str(card["slug"]),
        "session_id": session_id if view.get("focus") is not None else None,
        "invite": invite,
    }
    # TASK-354: единый блок «Учиться с тренером» после расписания; не каток — блока нет.
    from src.shared.venue_types import has_public_skating

    if has_public_skating(card.get("venue_type")):
        from src.application.site_learn_block import learn_block, load_learn_data

        view["learn"] = learn_block(await load_learn_data(session, city), "arena", arena_id=int(card["id"]))
    settings = Settings()
    if city_ref == "minsk" and has_public_skating(card.get("venue_type")):
        from src.application import hockey_event, site_matches, winter_public
        from src.application.winter_page import winter_city_path

        related = []
        if settings.seasonal_rinks_enabled:
            winter = await winter_public.city_summary(session, int(city["id"]), now=datetime.now(timezone.utc))
            if winter["total"]:
                related.append((winter_city_path(city_name), "Зимние катки и коробки"))
        if site_matches.site_enabled(settings):
            related.append((site_matches.SITE_PATH, "Расписание хоккейных матчей"))
        if site_matches.scope_of(settings).dinamo:
            related.append((site_matches.DINAMO_HOME_PATH, "Домашние матчи «Динамо-Минск»"))
        if hockey_event.enabled(settings):
            related.append(("/kk?from=siteplace", "Игра «КТО КОГО»"))
        view["related_links"] = related
    html = render_place_page(
        view,
        canonical_url=canonical,
        base_path=place_path(city_name=city_name, slug=str(card["slug"])),
        og_image_url=place_image_url(**image_kwargs),
        story_image_url=place_image_url(**image_kwargs, story=True),
        cta_url=public_telegram_cta_url(
            base,
            start_param=place_start_param(
                int(card["id"]),
                int(view["focus"]["id"]) if view.get("focus") is not None else None,
            ),
            surface="place_page",
            city_id=int(city["id"]),
            arena_id=int(card["id"]),
            share_src=share_src,
            session_id=session_id,
        ),
        city_page_url=ice_city_day_page_url(base_url=base, city_name=city_name),
        share=share_payload(view, page_url=share_url, invite=False),
        invite=invite,
        share_src=share_src,
        country=str(city.get("country") or ""),
        noindex=s is not None or "when" in request.query_params,
    )
    response = HTMLResponse(content=html, media_type="text/html", headers=_SEATS_PAGE_CACHE)
    apply_glide_city_cookie(response, slug=city_slug(city_name))
    return response


async def _arena_hero_bytes(session: AsyncSession | None, arena_id: int) -> tuple[bytes | None, str]:
    """Байты обложки из хранилища, без HTTP. Нет фото — карточка остаётся на градиенте."""
    if session is None:
        return None, ""
    by_owner = await load_media_for_owners(session, MEDIA_OWNER_ARENA, [arena_id])
    hero = pick_hero_media(by_owner.get(arena_id, []))
    if not hero:
        return None, ""
    variants = hero.get("variants") if isinstance(hero.get("variants"), Mapping) else {}
    seen: set[str] = set()
    for raw in ((variants or {}).get("card"), (variants or {}).get("hero"), hero.get("storage_key")):
        key = str(raw or "").strip()
        if not key or ".." in key or key in seen:
            continue
        if key.startswith(("http://", "https://", "/")):
            continue
        seen.add(key)
        found = s3.get_photo(key)
        if found:
            return found[0], key
    return None, ""


async def _image(
    session: AsyncSession, city_ref: str, slug: str, s: str | None, i: str | None, *, story: bool
) -> Response:
    city, arena_id = await _resolve(session, city_ref, slug)
    if city is None or arena_id is None:
        return Response(status_code=404)
    focus_id = _int_or_none(s)
    view = await load_place_view(session, str(arena_id), session_id=focus_id)
    if view is None:
        return Response(status_code=404)
    card = view["card"]
    invite = _flag(i)
    page = place_page_url(
        base_url=_base(),
        city_name=str(card.get("city_name") or ""),
        slug=str(card.get("slug") or ""),
        session_id=focus_id,
        invite=invite,
    )
    kwargs = {"invite": invite, "story": story}
    if story:
        kwargs["share_url"] = page
        kwargs["display_path"] = share_display_path(page)
    cover_bytes, photo_key = await _arena_hero_bytes(session, int(arena_id))
    if cover_bytes:
        kwargs["cover_bytes"] = cover_bytes
    png = await render_png_cached(
        "place_story" if story else "place_og",
        {
            "arena_id": arena_id,
            "session": focus_id,
            "invite": invite,
            "page": page,
            "photo": photo_key,
        },
        view,
        render_place_card,
        view,
        **kwargs,
    )
    cache = _IMAGE_CACHE_SESSION if focus_id is not None else _IMAGE_CACHE
    return Response(content=png, media_type="image/png", headers=cache)


@router.api_route("/p/{city_ref}/{slug}/og.png", methods=["GET", "HEAD"])
@router.api_route("/p/{city_ref}/{slug}/session/{session_id}/og.png", methods=["GET", "HEAD"])
async def place_og_image(
    city_ref: str,
    slug: str,
    session_id: int | None = None,
    s: str | None = None,
    i: str | None = None,
    session: AsyncSession = Depends(get_session),
) -> Response:
    """og:image 1200×630 — превью ссылки в Telegram/Viber/VK."""
    sid = str(session_id) if session_id is not None else s
    return await _image(session, city_ref, slug, sid, i, story=False)


@router.api_route("/p/{city_ref}/{slug}/story.png", methods=["GET", "HEAD"])
@router.api_route("/p/{city_ref}/{slug}/session/{session_id}/story.png", methods=["GET", "HEAD"])
async def place_story_image(
    city_ref: str,
    slug: str,
    session_id: int | None = None,
    s: str | None = None,
    i: str | None = None,
    session: AsyncSession = Depends(get_session),
) -> Response:
    """9:16 для историй Instagram/VK — у них нет API «опубликовать», только «сохранить и выложить»."""
    sid = str(session_id) if session_id is not None else s
    return await _image(session, city_ref, slug, sid, i, story=True)


# ---------------------------------------------------------------------------
# Поиск: sitemap и robots (Q-004). Каталог «вся страна» растёт органикой из
# поиска — «массовое катание <город> расписание», «заточка коньков <район>».
# ---------------------------------------------------------------------------

# Видимость — тот же предикат, что у списка и карточки (TASK-177). Свой фильтр не копируем.
# lastmod места — что новее: правка профиля или последнее подтверждение расписания источником
# (ice_sessions.observed_at). Начало будущего сеанса — не правка: раньше оно упиралось в «сейчас»
# и менялось на каждом запросе. Нет ни того, ни другого — lastmod не пишем.
_SITEMAP_SQL = text(f"""
    SELECT c.name AS city_name, p.slug, a.venue_type,
           GREATEST(p.updated_at, sess.last_at) AS lastmod
    FROM arenas a
    JOIN arena_profiles p ON p.arena_id = a.id
    JOIN cities c ON c.id = a.city_id
    LEFT JOIN (
        SELECT arena_id, MAX(observed_at) AS last_at
        FROM ice_sessions
        GROUP BY arena_id
    ) sess ON sess.arena_id = a.id
    WHERE {CATALOG_PLACE_WHERE_SQL}
    ORDER BY c.sort_order, c.id, a.id
    """)


def _aware(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _sitemap_lastmod(value: datetime | None, *, now: datetime | None = None) -> str | None:
    """Дата правки не бывает в будущем: самый поздний сеанс ещё не наступил, а
    Google перестаёт верить lastmod всего файла, увидев дату из будущего."""
    if value is None:
        return None
    stamp = min(_aware(value), now or datetime.now(timezone.utc))
    return stamp.strftime("%Y-%m-%dT%H:%M:%SZ")


def _newer(left: datetime | None, right: datetime | None) -> datetime | None:
    if left is None:
        return right
    if right is None:
        return left
    return left if _aware(left) >= _aware(right) else right


@router.api_route("/sitemap.xml", methods=["GET", "HEAD"])
async def sitemap(request: Request, session: AsyncSession = Depends(get_session)) -> Response:
    from xml.sax.saxutils import escape

    sitemap_headers = {"Cache-Control": "public, max-age=3600"}
    if request.method == "HEAD":
        return Response(content=b"", media_type="application/xml", headers=sitemap_headers)

    base = _base()
    rows = (await session.execute(_SITEMAP_SQL, public_scope_params())).mappings().all()
    # «/» — главная каталога; «/trainers» — лендинг тренера. Варианты /c/?t= не кладём:
    # noindex и канон на базовый /c/{город}.
    by_city: dict[str, list[tuple[str, str, datetime | None]]] = {}
    city_stamp: dict[str, datetime | None] = {}
    order: list[str] = []
    site_stamp: datetime | None = None
    for row in rows:
        city_name = str(row["city_name"])
        if city_name not in by_city:
            by_city[city_name] = []
            order.append(city_name)
            city_stamp[city_name] = None
        stamp = row["lastmod"] if isinstance(row["lastmod"], datetime) else None
        city_stamp[city_name] = _newer(city_stamp[city_name], stamp)
        site_stamp = _newer(site_stamp, stamp)
        freq = "daily" if row["venue_type"] == "ice" else "weekly"
        loc = place_page_url(base_url=base, city_name=city_name, slug=str(row["slug"]))
        by_city[city_name].append((loc, freq, stamp, "0.7"))
    # Зимой (TASK-343): страницы города «Зимой» и индексируемые точки; за флагом, как и сами страницы.
    winter_urls: list[tuple[str, str, datetime | None, str | None]] = []
    if Settings().seasonal_rinks_enabled:
        from src.application import winter_public
        from src.application.winter_page import winter_city_path

        now = datetime.now(timezone.utc)
        winter_city_stamp, winter_point_stamp = await winter_public.sitemap_stamps(session, now=now)
        for city_name in await winter_public.cities_with_points(session, now=now):
            winter_urls.append(
                (f"{base}{winter_city_path(city_name)}", "daily", winter_city_stamp.get(city_name), "0.6")
            )
        for point in await winter_public.sitemap_points(session, now=now):
            winter_urls.append(
                (
                    place_page_url(base_url=base, city_name=point["city"], slug=point["slug"]),
                    "daily",
                    winter_point_stamp.get(point["slug"]),
                    "0.5",
                )
            )
    urls: list[tuple[str, str, datetime | None, str | None]] = [
        (f"{base}/", "daily", site_stamp, "1.0"),
        # Без lastmod: свежесть катков к лендингу отношения не имеет, а ложная дата
        # учит поисковик не верить lastmod всего файла.
        (f"{base}/trainers", "weekly", None, "0.4"),
    ]
    from src.application import hockey_event

    if hockey_event.enabled():
        urls.append((f"{base}/kk", "weekly", None, "0.6"))
    for city_name in order:
        stamp = city_stamp[city_name]
        # Подборка города — ответ на «где покататься в <город>» (TASK-146).
        urls.append((f"{base}/c/{city_slug(city_name)}", "daily", stamp, "0.9"))
        urls.extend(by_city[city_name])
    # TASK-347: матчи — страницы событий; за флагом, тот же предикат видимости, что у самих страниц.
    from src.application import site_matches

    if site_matches.site_enabled():
        match_rows = await site_matches.sitemap_rows(session, now=datetime.now(timezone.utc))
        if match_rows:
            urls.append((f"{base}{site_matches.SITE_PATH}", "daily", max(stamp for _p, stamp in match_rows), "0.6"))
        for path, stamp in match_rows:
            urls.append((f"{base}{path}", "daily", stamp, "0.5"))
    if site_matches.scope_of().dinamo:
        urls.append((f"{base}{site_matches.DINAMO_HOME_PATH}", "daily", None, "0.6"))
    urls.extend(winter_urls)
    # TASK-350: страницы тренеров — только кто в каталоге (тот же предикат, что у списка в Mini App).
    from src.application import site_trainer_page

    for path, stamp in await site_trainer_page.sitemap_rows(session):
        urls.append((f"{base}{path}", "weekly", stamp, "0.6"))
    # TASK-355: каталог тренеров — направления города, где есть тренеры.
    from src.application import site_trainer_catalog

    for path, stamp in await site_trainer_catalog.sitemap_rows(session):
        urls.append((f"{base}{path}", "weekly", stamp, "0.6"))
    body = ['<?xml version="1.0" encoding="UTF-8"?>', '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">']
    for loc, freq, stamp, priority in urls:
        lastmod = _sitemap_lastmod(stamp)
        parts = [f"<loc>{escape(loc)}</loc>"]
        if lastmod:
            parts.append(f"<lastmod>{escape(lastmod)}</lastmod>")
        parts.append(f"<changefreq>{freq}</changefreq>")
        if priority:
            parts.append(f"<priority>{priority}</priority>")
        body.append(f"<url>{''.join(parts)}</url>")
    body.append("</urlset>")
    return Response(
        content="\n".join(body),
        media_type="application/xml",
        headers=sitemap_headers,
    )


_ROBOTS_CACHE = {"Cache-Control": "public, max-age=86400"}


@router.api_route("/robots.txt", methods=["GET", "HEAD"])
async def robots(request: Request) -> Response:
    if request.method == "HEAD":
        return Response(content=b"", media_type="text/plain", headers=_ROBOTS_CACHE)
    # /webapp — оболочки мини-аппа без серверного контента; индексировать нечего.
    # Но публичные страницы берут оттуда CSS/JS, а фото — из /api/public/photos/:
    # без них Google рисует страницу без стилей и не видит фото катков. Правило
    # с более длинным префиксом побеждает (так считают и Google, и Яндекс).
    content = "\n".join(
        [
            "User-agent: *",
            "Allow: /",
            "Allow: /api/public/photos/",
            "Allow: /webapp/*.css",
            "Allow: /webapp/*.js",
            "Disallow: /api/",
            "Disallow: /webapp/",
            # Ловушка для обходчиков: ссылок сюда нет, вежливые роботы не заходят (см. scrape_guard).
            "Disallow: /export/",
            f"Sitemap: {_base()}/sitemap.xml",
            "",
        ]
    )
    return Response(content=content, media_type="text/plain", headers=_ROBOTS_CACHE)


# ---------------------------------------------------------------------------
# Подборка /c/{город}?t=<тип>&w=<окно> — то, чем делятся прямо из каталога.
# ---------------------------------------------------------------------------


@router.api_route("/c/{city_ref}", methods=["GET", "HEAD"], response_class=HTMLResponse)
async def selection_page(
    city_ref: str,
    request: Request,
    t: str | None = Query(None, description="Тип места: ice|shop|gym|…"),
    w: str | None = Query(None, description="Окно: today_evening|today|tomorrow|weekend"),
    kind: str | None = Query(None, description="Вид сеанса: ohm — раздел «С клюшкой»"),
    seg: str | None = Query(None, description="В разделе «С клюшкой»: ohm — сеансы, centers — центры по записи"),
    svc: str | None = Query(None, description="Услуга: sharpening|service — заточка, rental — прокат коньков"),
    page: int | None = Query(None, ge=1, description="Страница списка мест"),
    src: str | None = Query(None, description="канал шаринга: tg|vb|wa|vk|copy|story|sys|img"),
    session: AsyncSession = Depends(get_session),
):
    if request.method == "HEAD":
        return Response(status_code=200, headers=_PAGE_CACHE)
    from src.application.selection_page import (
        clean_kind,
        clean_page,
        clean_seg,
        clean_svc,
        clean_venue,
        clean_when,
        compose_selection_share,
        load_selection_view,
        render_selection_page,
        selection_image_path,
        selection_image_version,
        selection_path,
        selection_start_param,
    )
    from src.application.ice_time_windows import parse_hub_window

    base = _base()
    city = await resolve_city_by_ref(session, city_ref)
    if city is None:
        alias = await aliased_city_slug(session, city_ref)
        if alias:
            q = request.url.query
            return RedirectResponse(url=f"/c/{alias}" + (f"?{q}" if q else ""), status_code=301)
        cities = await list_public_cities(session)
        home = _catalog_home(base)
        return HTMLResponse(render_unknown_city_html(cities, home=home), status_code=404)
    venue, when, kind_value, svc_value = clean_venue(t), clean_when(w), clean_kind(kind), clean_svc(svc)
    seg_value = clean_seg(seg)
    if seg_value:
        kind_value = "ohm"
    share_src = clean_share_src(src)
    city_name = str(city["name"])
    # TASK-224: /c/{город} без параметров — маршрутизатор потребностей, не список.
    # TASK-326 (PDEC-026): одно окно (?w=today|tomorrow|weekend) — тот же хаб, открытый в этом окне.
    hub_when = parse_hub_window(w)
    if t is None and kind is None and svc is None and page is None and seg is None and (w is None or hub_when):
        return await _city_hub(
            session, request, city=city, city_ref=city_ref, base=base, share_src=share_src, when=hub_when
        )
    path_when = None if seg_value else when
    path = selection_path(
        city_name=city_name, venue=venue, when=path_when, kind=kind_value, svc=svc_value, seg=seg_value
    )
    if city_ref != city_slug(city_name):
        return RedirectResponse(url=path, status_code=301)
    view = await load_selection_view(
        session,
        city=city,
        venue=venue,
        when=when,
        page=clean_page(page),
        kind=kind_value,
        svc=svc_value,
        seg=seg_value,
    )
    # TASK-354: единый блок «Учиться с тренером» — внизу «Покататься» (с нуля) и «С клюшкой» (ОХМ).
    learn_place = (
        "hockey"
        if view.get("kind") == "ohm" and not view.get("svc") and not view.get("seg")
        else "skate"
        if venue == "ice" and not kind_value and not svc_value and not seg_value
        else None
    )
    if learn_place:
        from src.application.site_learn_block import learn_block, load_learn_data

        view["learn"] = learn_block(await load_learn_data(session, city), learn_place)
    # Любой ?t= / ?w= канонизируется на базовую подборку города. ?kind=ohm — свой канон.
    # ?seg=centers остаётся в каноне, чтобы ссылка открывала список центров.
    canonical_path = selection_path(
        city_name=city_name, venue=None, when=None, kind=kind_value, seg=seg_value
    )
    # ?v= — хэш данных превью: без него Telegram держит старую og-картинку по URL.
    og_image = base + selection_image_path(
        city_name=city_name,
        venue=venue,
        when=path_when,
        version=selection_image_version(view),
        kind=kind_value,
        svc=svc_value,
        seg=seg_value,
    )
    html = render_selection_page(
        view,
        canonical_url=base + canonical_path,
        og_image_url=og_image,
        cta_url=public_telegram_cta_url(
            base,
            start_param=selection_start_param(
                city_id=int(city["id"]), venue=venue, when=when, kind=kind_value, svc=svc_value
            ),
            surface="selection_page",
            city_id=int(city["id"]),
        ),
        share=compose_selection_share(view, page_url=base + path),
        # На самом списке «Лёд сегодня» ссылка вела бы на себя.
        city_page_url=None
        if path == ice_city_day_page_url(base_url="", city_name=city_name)
        else ice_city_day_page_url(base_url=base, city_name=city_name),
        story_image_url=og_image.replace("/og.png", "/story.png"),
        base_url=base,
    )
    response = HTMLResponse(content=html, media_type="text/html", headers=_PAGE_CACHE)
    apply_glide_city_cookie(response, slug=city_slug(city_name))
    return response


async def _city_hub(
    session: AsyncSession,
    request: Request,
    *,
    city: Mapping[str, Any],
    city_ref: str,
    base: str,
    share_src: str | None,
    when: str | None = None,
):
    """Маршрутизатор города (TASK-224): плитки-потребности, ближайшее на льду, все места.

    ``when`` — окно, пришедшее с главной (PDEC-026). Без него хаб берёт окно по правилу главной.
    """
    from src.application.city_hub_page import (
        city_hub_selection_preview_view,
        compose_city_hub_share,
        load_city_hub_view,
        render_city_hub_page,
    )
    from src.application.selection_page import (
        selection_image_path,
        selection_image_version,
        selection_share_description,
        selection_start_param,
    )

    city_name = str(city["name"])
    slug = city_slug(city_name)
    if city_ref != slug:
        return RedirectResponse(url=f"/c/{slug}" + (f"?w={when}" if when else ""), status_code=301)
    view = await load_city_hub_view(session, city=city, window=when or "auto", seo_text=True)
    # TASK-354: единый блок «Учиться с тренером» и пункты меню — из данных каталога города.
    from src.application.site_learn_block import hockey_count, learn_block, load_learn_data

    if view.get("trainer_count"):  # в городе нет опубликованных тренеров — каталог не читаем
        learn_data = await load_learn_data(session, city)
        view["learn"] = learn_block(learn_data, "city")
        view["learn_hockey"] = hockey_count(learn_data)
    # Картинка и ссылка в бота знают только три окна; день (TASK-337) — вариант страницы без своей картинки.
    share_when = when if when in ("today", "tomorrow", "weekend") else None
    preview = city_hub_selection_preview_view(view)
    inventory_line = selection_share_description(preview)
    page_url = f"{base}/c/{slug}"
    og_image = base + selection_image_path(
        city_name=city_name, venue=None, when=share_when, version=selection_image_version(preview)
    )
    html = render_city_hub_page(
        view,
        canonical_url=page_url,
        og_image_url=og_image,
        cta_url=public_telegram_cta_url(
            base,
            start_param=selection_start_param(city_id=int(city["id"]), venue=None, when=share_when),
            surface="selection_page",
            city_id=int(city["id"]),
        ),
        share=compose_city_hub_share(view, page_url=page_url, inventory_line=inventory_line),
        story_image_url=og_image.replace("/og.png", "/story.png"),
        base_url=base,
        og_description=inventory_line,
    )
    response = HTMLResponse(content=html, media_type="text/html", headers=_SEATS_PAGE_CACHE)
    apply_glide_city_cookie(response, slug=slug)
    return response


async def _selection_image(
    session: AsyncSession,
    city_ref: str,
    t: str | None,
    w: str | None,
    *,
    story: bool,
    kind: str | None = None,
    svc: str | None = None,
    seg: str | None = None,
):
    from src.application.place_card_image import render_selection_card
    from src.application.selection_page import (
        clean_kind,
        clean_seg,
        clean_svc,
        clean_venue,
        clean_when,
        load_selection_view,
        selection_path,
    )

    city = await resolve_city_by_ref(session, city_ref)
    if city is None:
        return Response(status_code=404)
    venue, when = clean_venue(t), clean_when(w)
    kind_value, svc_value = clean_kind(kind), clean_svc(svc)
    seg_value = clean_seg(seg)
    if seg_value:
        kind_value = "ohm"
        when = None
    view = await load_selection_view(
        session, city=city, venue=venue, when=when, kind=kind_value, svc=svc_value, seg=seg_value
    )
    page = _base() + selection_path(
        city_name=str(city["name"]),
        venue=venue,
        when=when,
        kind=kind_value,
        svc=svc_value,
        seg=seg_value,
    )
    view["share_url"] = page
    view["display_path"] = share_display_path(page)
    png = await render_png_cached(
        "selection_story" if story else "selection_og",
        {
            "venue": venue,
            "when": when,
            "kind": kind_value,
            "svc": svc_value,
            "seg": seg_value,
            "page": page,
        },
        view,
        render_selection_card,
        view,
        story=story,
    )
    return Response(content=png, media_type="image/png", headers=_IMAGE_CACHE)


@router.api_route("/c/{city_ref}/og.png", methods=["GET", "HEAD"])
async def selection_og_image(
    city_ref: str,
    t: str | None = None,
    w: str | None = None,
    kind: str | None = None,
    svc: str | None = None,
    seg: str | None = None,
    session: AsyncSession = Depends(get_session),
) -> Response:
    return await _selection_image(session, city_ref, t, w, story=False, kind=kind, svc=svc, seg=seg)


@router.api_route("/c/{city_ref}/story.png", methods=["GET", "HEAD"])
async def selection_story_image(
    city_ref: str,
    t: str | None = None,
    w: str | None = None,
    kind: str | None = None,
    svc: str | None = None,
    seg: str | None = None,
    session: AsyncSession = Depends(get_session),
) -> Response:
    return await _selection_image(session, city_ref, t, w, story=True, kind=kind, svc=svc, seg=seg)
