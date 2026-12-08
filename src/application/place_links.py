"""
Адреса публичной страницы места и входы из неё в Telegram (TASK-146).

Почему своя страница, а не ссылка на бота. До этой задачи «Поделиться» отдавало
``t.me/<bot>?start=…``: превью такой ссылки рисует Telegram по профилю бота, и
получатель видит «бот Glide», а не «Сб 20:30, Минск-Арена, 25 BYN». В Viber и
WhatsApp она вообще не открывается без Telegram. Поэтому шерим HTTPS-страницу
места — её превью наше (og-теги + картинка), её индексирует поиск, и она
открывается у любого человека. Вход в Telegram — кнопка на самой странице.

Один модуль на все адреса, чтобы страница, шер-эндпоинт, бот и диплинки мини-аппа
не собирали URL каждый по-своему.
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlencode

from src.application.ice_city_day import city_slug
from src.application.trainer_invite_links import normalize_client_bot_username

PLACE_PATH_PREFIX = "/p"

#: ``arena_<id>`` — по id, а не по slug: slug уникален только внутри города.
PLACE_START_PREFIX = "arena_"
#: ``catalog_<city_id>`` или ``catalog_<city_id>_<intent>`` — отфильтрованный каталог.
CATALOG_START_PREFIX = "catalog_"
#: ``trainer_<id>`` или ``trainer_<id>_a_<arena_id>`` — карточка тренера; с катка «Назад» ведёт на каток.
TRAINER_START_PREFIX = "trainer_"
#: ``kkm_<match_id>`` или ``kkm_<match_id>_<код компании>`` — страница домашнего матча Динамо (TASK-304).
MATCH_START_PREFIX = "kkm_"

# Ограничения Telegram на start/startapp: до 64 символов, только [A-Za-z0-9_-].
_START_PARAM_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_TRAINER_VIA_RE = re.compile(r"^[pck][1-9][0-9]{0,8}$")

#: Токены startapp. shop/gym/ice/… — фильтр типа места; skate/coach — интент вкладки;
#: ohm — любительский хоккей; service — раздел «Заточка».
CATALOG_LINK_TOKENS = (
    "skate",
    "coach",
    "shop",
    "gym",
    "ice",
    "outdoor",
    "choreo",
    "pool",
    "other",
    "ohm",
    "service",
)
#: Окно, которое умеет унести диплинк. ``any`` и ``auto`` в ссылку не кладём.
CATALOG_WHEN_TOKENS = ("today_evening", "today", "tomorrow", "weekend")
_WHEN_WITH = frozenset({"skate", "ice", "outdoor", "ohm"})

#: Канал шаринга в query ``src`` (TASK-223). Неизвестное значение не попадает в URL и метрики.
SHARE_SRC_VALUES = ("tg", "vb", "wa", "vk", "copy", "story", "sys", "img")
_SHARE_SRC_SET = frozenset(SHARE_SRC_VALUES)


def clean_share_src(raw: str | None) -> str | None:
    """Нормализует ``src`` из ссылки; мусор и неизвестные токены → ``None``."""
    value = (raw or "").strip().lower()
    return value if value in _SHARE_SRC_SET else None


def place_path(*, city_name: str, slug: str) -> str:
    """``/p/minsk/minsk-arena``."""
    return f"{PLACE_PATH_PREFIX}/{city_slug(city_name)}/{slug}"


def place_query(
    *,
    session_id: int | None = None,
    invite: bool = False,
    src: str | None = None,
) -> str:
    params: dict[str, str] = {}
    if session_id is not None and int(session_id) > 0:
        params["s"] = str(int(session_id))
    if invite:
        params["i"] = "1"
    cleaned_src = clean_share_src(src)
    if cleaned_src:
        params["src"] = cleaned_src
    return ("?" + urlencode(params)) if params else ""


def join_public_origin(canonical_url: str, path: str) -> str:
    """Абсолютный URL, если у канонической страницы есть origin, иначе сам ``path``.

    Канонические адреса каталога — ``/p/``, ``/c/``, ``/ice/``. Всё до этого маркера
    и есть схема с хостом (``https://glide.example``); в тестах база бывает пустой,
    и тогда ссылка остаётся корневой.
    """
    for marker in ("/ice/", "/c/", "/p/"):
        idx = canonical_url.find(marker)
        if idx > 0:
            return canonical_url[:idx] + path
    return path


def breadcrumb_script(canonical_url: str, crumbs: list[tuple[str, str]]) -> str:
    """Отдельный блок BreadcrumbList: в выдаче вместо адреса — «glideclub.by › Минск › Замок».

    Ставится в конец страницы, чтобы основная разметка места оставалась первой.
    Без origin у канонического адреса (тесты) ссылки не абсолютные — блок не выводим.
    """
    from src.shared.html_template import json_for_script

    items = []
    for position, (name, path) in enumerate(crumbs, start=1):
        url = path if path.startswith("http") else join_public_origin(canonical_url, path)
        if not url.startswith("http"):
            return ""
        items.append({"@type": "ListItem", "position": position, "name": name, "item": url})
    data = {"@context": "https://schema.org", "@type": "BreadcrumbList", "itemListElement": items}
    return f'<script type="application/ld+json">{json_for_script(data)}</script>'


def place_page_url(
    *,
    base_url: str,
    city_name: str,
    slug: str,
    session_id: int | None = None,
    invite: bool = False,
    src: str | None = None,
) -> str:
    base = (base_url or "").strip().rstrip("/")
    return (
        base + place_path(city_name=city_name, slug=slug) + place_query(session_id=session_id, invite=invite, src=src)
    )


def place_image_path(
    *,
    city_name: str,
    slug: str,
    session_id: int | None = None,
    story: bool = False,
) -> str:
    """Путь к og.png / story.png. Сеанс в path, не только в ?s= — иначе CDN/Telegram кэшируют одну картинку."""
    name = "story.png" if story else "og.png"
    path = place_path(city_name=city_name, slug=slug)
    if session_id is not None and int(session_id) > 0:
        return f"{path}/session/{int(session_id)}/{name}"
    return f"{path}/{name}"


def place_image_url(
    *,
    base_url: str,
    city_name: str,
    slug: str,
    session_id: int | None = None,
    invite: bool = False,
    story: bool = False,
) -> str:
    """og.png (1200×630) или story.png (1080×1920) — тот же рисунок в двух форматах."""
    base = (base_url or "").strip().rstrip("/")
    in_path = session_id is not None and int(session_id) > 0
    return (
        base
        + place_image_path(city_name=city_name, slug=slug, session_id=session_id, story=story)
        + place_query(session_id=None if in_path else session_id, invite=invite)
    )


def is_valid_start_param(value: str) -> bool:
    return bool(_START_PARAM_RE.match(value or ""))


# TASK-330: колокольчик с сайта — ``/start watch_<arena_id>`` в чат бота (TASK-328 AC7).
WATCH_START_PREFIX = "watch_"
# TASK-428: ``watch_<id>_o`` — та же подписка, но из предложения на странице катка (для воронки).
WATCH_OFFER_SUFFIX = "_o"
_WATCH_START_RE = re.compile(r"^watch_(\d{1,9})(_o)?$")


def watch_start_param(arena_id: int, *, offer: bool = False) -> str:
    return f"{WATCH_START_PREFIX}{int(arena_id)}{WATCH_OFFER_SUFFIX if offer else ''}"


def parse_watch_start_param(value: str | None) -> int | None:
    match = _WATCH_START_RE.match((value or "").strip())
    if not match or int(match.group(1)) <= 0:
        return None
    return int(match.group(1))


def is_offer_watch_start(value: str | None) -> bool:
    """``watch_<id>_o`` — подписка пришла из предложения на странице катка."""
    match = _WATCH_START_RE.match((value or "").strip())
    return bool(match and match.group(2) and int(match.group(1)) > 0)


# «Я иду» с сайта: ``/start go_<ice_session_id>`` или ``go_<id>_<токен>``.
# Токен одноразовый: бот подтверждает его, страница спрашивает статус и только тогда пишет «Ты идёшь».
GOING_START_PREFIX = "go_"
_GOING_TOKEN = r"[A-Za-z0-9_-]{16,43}"
_GOING_START_RE = re.compile(rf"^go_(\d{{1,9}})(?:_({_GOING_TOKEN}))?$")


def going_start_param(session_id: int, token: str | None = None) -> str:
    param = f"{GOING_START_PREFIX}{int(session_id)}"
    if token:
        param = f"{param}_{token}"
    return param


def parse_going_start_param(value: str | None) -> int | None:
    match = _GOING_START_RE.match((value or "").strip())
    if not match or int(match.group(1)) <= 0:
        return None
    return int(match.group(1))


# «Передумал»: ``/start ungo_<ice_session_id>`` или ``ungo_<id>_<токен>``. Тоже чат бота, не мини-апп.
UNGOING_START_PREFIX = "ungo_"
_UNGOING_START_RE = re.compile(rf"^ungo_(\d{{1,9}})(?:_({_GOING_TOKEN}))?$")


def ungoing_start_param(session_id: int, token: str | None = None) -> str:
    param = f"{UNGOING_START_PREFIX}{int(session_id)}"
    if token:
        param = f"{param}_{token}"
    return param


def parse_ungoing_start_param(value: str | None) -> int | None:
    match = _UNGOING_START_RE.match((value or "").strip())
    if not match or int(match.group(1)) <= 0:
        return None
    return int(match.group(1))


def parse_going_launch(value: str | None) -> tuple[int, str | None, bool] | None:
    """``(session_id, token | None, undo)``. ``undo`` — ссылка ``ungo_``."""
    raw = (value or "").strip()
    undo = bool(_UNGOING_START_RE.match(raw))
    match = (_UNGOING_START_RE if undo else _GOING_START_RE).match(raw)
    if not match or int(match.group(1)) <= 0:
        return None
    return int(match.group(1)), match.group(2), undo


# Колокольчик сайта: ``follow_arena_<id>`` открывает мини-апп, оформляет подписку на каток и просит
# разрешение писать. Отдельный от ``arena_<id>`` токен: у шеринга и прочих ссылок поведения нет.
FOLLOW_START_PREFIX = "follow_arena_"
_FOLLOW_START_RE = re.compile(r"^follow_arena_([1-9][0-9]{0,8})$")


def follow_start_param(arena_id: int) -> str:
    return f"{FOLLOW_START_PREFIX}{int(arena_id)}"


def parse_follow_start_param(value: str | None) -> int | None:
    """``follow_arena_42`` → ``42``; всё остальное, включая ``arena_42``, → ``None``."""
    match = _FOLLOW_START_RE.match((value or "").strip())
    return int(match.group(1)) if match else None


def telegram_bot_start_link(*, client_bot_username: str | None, start_param: str) -> str | None:
    """``t.me/<bot>?start=…`` — всегда чат бота, не мини-апп: команду ``/start`` получает бот."""
    bot = normalize_client_bot_username(client_bot_username)
    if not bot or not is_valid_start_param(start_param):
        return None
    return f"https://t.me/{bot}?start={start_param}"


def place_start_param(arena_id: int, session_id: int | None = None) -> str:
    """``arena_42`` или ``arena_42_s_9001`` — карточка на конкретном сеансе."""
    param = f"{PLACE_START_PREFIX}{int(arena_id)}"
    if session_id is not None and int(session_id) > 0:
        param += f"_s_{int(session_id)}"
    return param


#: ``kkn_<матч>_<h|a>_<метка>`` — ход за сторону с сайта: тот же ход, что из кнопки напоминания, плюс метка места.
PICK_START_PREFIX = "kkn_"


def pick_start_param(match_id: int, side: str, src: str) -> str:
    """``kkn_394_h_sitematch``: Mini App сразу делает ход и считает заход по метке ``src``."""
    return f"{PICK_START_PREFIX}{int(match_id)}_{'h' if side == 'home' else 'a'}_{src}"


def match_start_param(match_id: int, company_code: str | None = None) -> str:
    """``kkm_12`` или ``kkm_12_k3x9abcd`` — страница домашнего матча, из приглашения — с кодом компании."""
    param = f"{MATCH_START_PREFIX}{int(match_id)}"
    if company_code:
        param += f"_{company_code}"
    return param


#: Действие, которое Mini App выполняет сразу при открытии карточки тренера (кнопки на сайте):
#: сохранить тренера / оставить ему заявку. Хвост ``_i_save`` / ``_i_request``.
TRAINER_INTENTS = frozenset({"save", "request"})


def trainer_start_param(
    trainer_id: int,
    arena_id: int | None = None,
    slot_id: int | None = None,
    via: str | None = None,
    intent: str | None = None,
) -> str:
    """``trainer_7`` / ``trainer_7_a_3`` — карточка тренера в мини-аппе, как тап по тренеру на катке;
    ``trainer_7_s_55`` (``…_a_3_s_55``) — сразу запись на это время (TASK-357).

    ``via`` — метка источника записи (``booking_source.place_via``: ``p3`` / ``c1`` / ``k1``),
    хвостом ``_v_p3`` (TASK-351). Экран Mini App она не меняет. Хвосты — в
    ``parse_trainer_start_param``; Telegram ограничивает start_param 64 символами ``[A-Za-z0-9_-]``.
    """
    param = f"{TRAINER_START_PREFIX}{int(trainer_id)}"
    if arena_id is not None and int(arena_id) > 0:
        param += f"_a_{int(arena_id)}"
    if slot_id is not None and int(slot_id) > 0:
        param += f"_s_{int(slot_id)}"
    if via and _TRAINER_VIA_RE.match(via):
        param += f"_v_{via}"
    if intent in TRAINER_INTENTS:
        param += f"_i_{intent}"
    return param


def catalog_start_param(city_id: int, intent: str | None = None, when: str | None = None) -> str:
    """``catalog_12`` / ``catalog_12_coach`` / ``catalog_12_skate_weekend`` / ``catalog_12_ohm_weekend``.

    Неизвестный токен не попадает в ссылку. Окно времени остаётся у льда
    (``skate`` / ``ice`` / ``outdoor``) и хоккея (``ohm``): без ``intent=skate``
    сохранённая вкладка «Тренеры» съедает окно. У магазина, зала и услуг
    (``service``) окна нет, ``when`` отбрасывается.
    """
    token = intent if intent in CATALOG_LINK_TOKENS else None
    when_ok = when if when in CATALOG_WHEN_TOKENS else None
    if when_ok and token not in _WHEN_WITH:
        if token is None:
            token = "skate"
        else:
            when_ok = None
    param = f"{CATALOG_START_PREFIX}{int(city_id)}"
    if token:
        param += f"_{token}"
    if when_ok:
        param += f"_{when_ok}"
    return param


#: Голый «catalog» — маркетинговый вход (/go): каталог без города, город — по геолокации.
CATALOG_START_ANY = "catalog"


def parse_catalog_start_param(value: str | None) -> tuple[int | None, str | None, str | None] | None:
    """``catalog_12_skate_weekend`` → ``(12, "skate", "weekend")``.

    ``catalog`` → ``(None, None, None)`` (маркетинговый вход). Чужой payload → ``None``.
    Неизвестный токен после города отбрасывается, город остаётся: ``catalog_12_sauna`` → ``(12, None, None)``.
    """
    raw = (value or "").strip()
    if raw == CATALOG_START_ANY:
        return None, None, None
    if not raw.startswith(CATALOG_START_PREFIX):
        return None
    rest = raw[len(CATALOG_START_PREFIX) :]
    when: str | None = None
    for key in ("today_evening", "tomorrow", "weekend", "today"):
        suffix = "_" + key
        if rest.endswith(suffix):
            when = key
            rest = rest[: -len(suffix)]
            break
    city_part, _, token = rest.partition("_")
    if not city_part.isdigit() or int(city_part) <= 0:
        return None
    if token and token not in CATALOG_LINK_TOKENS:
        token = ""
        when = None
    if when and token and token not in _WHEN_WITH:
        when = None
    return int(city_part), (token or None), when


_PLACE_DEEP_RE = re.compile(r"^arena_([1-9][0-9]*)(?:_s_([1-9][0-9]*))?$")


_TRAINER_DEEP_RE = re.compile(r"^trainer_([1-9][0-9]*)((?:_[a-z]+_[A-Za-z0-9]+)*)$", re.IGNORECASE)
_TRAINER_TAIL_RE = re.compile(r"_([a-z]+)_([A-Za-z0-9]+)", re.IGNORECASE)
_POSITIVE_INT_RE = re.compile(r"^[1-9][0-9]*$")


def parse_trainer_start_param(value: str | None) -> dict[str, Any] | None:
    """``trainer_<id>`` + хвосты ``_<ключ>_<значение>`` в любом порядке после id.

    * ``_a_<arena_id>`` — пришли с катка;
    * ``_s_<slot_id>`` — запись сразу на это время (TASK-357);
    * ``_v_<via>`` — откуда пришли (TASK-351), например ``_v_p3``;
    * ``_i_<save|request>`` — действие сразу при открытии (кнопки «Сохранить» / «Оставить заявку» на сайте).

    Незнакомые хвосты игнорируются; повтор ключа — берётся первый. Кривой хвост
    (``trainer_7_a_``) — не ссылка тренера. → ``{"trainer_id", "arena_id", "slot_id", "via", "intent"}``.
    """
    match = _TRAINER_DEEP_RE.match((value or "").strip())
    if match is None:
        return None
    out: dict[str, Any] = {
        "trainer_id": int(match.group(1)),
        "arena_id": None,
        "slot_id": None,
        "via": None,
        "intent": None,
    }
    for key, val in _TRAINER_TAIL_RE.findall(match.group(2) or ""):
        key = key.lower()
        num = int(val) if _POSITIVE_INT_RE.match(val) else None
        if key == "a" and num and out["arena_id"] is None:
            out["arena_id"] = num
        elif key == "s" and num and out["slot_id"] is None:
            out["slot_id"] = num
        elif key == "v" and out["via"] is None and _TRAINER_VIA_RE.match(val.lower()):
            out["via"] = val.lower()
        elif key == "i" and out["intent"] is None and val.lower() in TRAINER_INTENTS:
            out["intent"] = val.lower()
    return out


def parse_trainer_deep_link(value: str | None) -> tuple[int, int | None] | None:
    """``trainer_7`` → ``(7, None)``; ``trainer_7_a_3`` / ``trainer_7_s_9_a_3`` → ``(7, 3)``."""
    parsed = parse_trainer_start_param(value)
    if parsed is None:
        return None
    return int(parsed["trainer_id"]), parsed["arena_id"]


#: ``via`` ссылки тренера и рекомендации: в контракт ``_v_`` не входят (там только ``p``/``c``/``k``).
_BOOKING_VIA = frozenset({"link", "share"})

#: Кэш-бастер старой формы записи. Новый адрес его не тащит.
_BOOK_CACHE_BUST = "20260420d"


def _unified_card_on() -> bool:
    from src.shared.config import Settings

    return bool(Settings().unified_trainer_card_enabled)


def _query(pairs: list[tuple[str, str]]) -> str:
    return urlencode(pairs)


def trainer_webapp_url(
    base: str,
    trainer_id: int,
    *,
    city_id: int | None = None,
    service_id: int | None = None,
    arena_id: int | None = None,
    slot_id: int | None = None,
    via: str | None = None,
    intent: str | None = None,
    legacy: str = "catalog",
) -> str:
    """Адрес Mini App на тренера.

    Флаг ``unified_trainer_card_enabled`` включён — единая карточка. Хвосты
    ``trainer_<id>[_a_][_s_][_v_][_i_]`` собирает только ``trainer_start_param``;
    в query попадают разобранные поля плюс то, чего в контракте нет
    (``service_id``, ``city_id``, ``via=link|share``). ``startapp`` в этот адрес
    не кладётся: редирект диплинка стёр бы ``via=link``.

    Флаг выключен — прежний адрес этого входа (``legacy``), байт в байт.
    """
    origin = (base or "").rstrip("/")
    if _unified_card_on():
        place_via = via if via and _TRAINER_VIA_RE.match(via) else None
        param = trainer_start_param(
            int(trainer_id),
            arena_id=arena_id,
            slot_id=slot_id,
            via=place_via,
            intent=intent,
        )
        parsed = parse_trainer_start_param(param) or {
            "trainer_id": int(trainer_id),
            "arena_id": None,
            "slot_id": None,
            "via": None,
            "intent": None,
        }
        pairs: list[tuple[str, str]] = [("trainer_id", str(int(parsed["trainer_id"])))]
        if parsed["slot_id"]:
            pairs.append(("slot_id", str(int(parsed["slot_id"]))))
        if parsed["arena_id"]:
            pairs.append(("arena_id", str(int(parsed["arena_id"]))))
        booking_via = via if via in _BOOKING_VIA else None
        shown_via = parsed["via"] or booking_via
        if shown_via:
            pairs.append(("via", str(shown_via)))
        if parsed["intent"]:
            pairs.append(("intent", str(parsed["intent"])))
        if service_id is not None and int(service_id) > 0:
            pairs.append(("service_id", str(int(service_id))))
        if city_id is not None and int(city_id) > 0:
            pairs.append(("city_id", str(int(city_id))))
        return f"{origin}/webapp/trainers?{_query(pairs)}"

    tid = int(trainer_id)
    if legacy == "book":
        url = f"{origin}/webapp/book?trainer_id={tid}&v={_BOOK_CACHE_BUST}"
        if service_id is not None:
            return url + f"&service_id={int(service_id)}"
        return url + "&force_service_choice=1"
    if legacy == "book_session":
        url = f"{origin}/webapp/book?trainer_id={tid}"
        if service_id is not None:
            return url + f"&service_id={int(service_id)}"
        return url
    if legacy == "book_plain":
        url = f"{origin}/webapp/book?trainer_id={tid}"
        if slot_id is not None:
            return url + f"&slot_id={int(slot_id)}"
        return url
    if legacy == "slot":
        return f"{origin}/webapp/trainers?trainer_id={tid}&slot_id={int(slot_id or 0)}&via={via or ''}"
    pairs = [("trainer_id", str(tid))]
    if legacy == "discovery":
        if city_id is not None:
            pairs.append(("city_id", str(int(city_id))))
        if service_id is not None and int(service_id) > 0:
            pairs.append(("service_id", str(int(service_id))))
        if arena_id is not None:
            pairs.append(("arena_id", str(int(arena_id))))
        return f"{origin}/webapp/catalog?{_query(pairs)}"
    if city_id is not None:
        pairs.append(("city_id", str(int(city_id))))
    if service_id is not None:
        pairs.append(("service_id", str(int(service_id))))
    if arena_id is not None:
        pairs.append(("arena_id", str(int(arena_id))))
    if via:
        pairs.append(("via", via))
    return f"{origin}/webapp/catalog?{_query(pairs)}"


def parse_place_deep_link(value: str | None) -> tuple[int, int | None] | None:
    """``arena_42`` → ``(42, None)``; ``arena_42_s_7`` → ``(42, 7)``. Slug не принимаем."""
    match = _PLACE_DEEP_RE.match((value or "").strip())
    if match is None:
        return None
    session_id = int(match.group(2)) if match.group(2) else None
    return int(match.group(1)), session_id


def parse_place_start_param(value: str | None) -> int | None:
    """``arena_42`` / ``arena_42_s_7`` → id места. Slug здесь не принимаем."""
    parsed = parse_place_deep_link(value)
    return parsed[0] if parsed is not None else None


def public_telegram_cta_url(
    base_url: str,
    *,
    start_param: str,
    surface: str,
    city_id: int | None = None,
    arena_id: int | None = None,
    share_src: str | None = None,
    session_id: int | None = None,
) -> str | None:
    """
    HTTPS-прокси перед ``t.me``: логируем клик «Открыть в Telegram», затем 302 в Telegram.
    """
    if not is_valid_start_param(start_param):
        return None
    params: dict[str, str] = {"startapp": start_param, "surface": surface}
    if city_id is not None and int(city_id) > 0:
        params["city_id"] = str(int(city_id))
    if arena_id is not None and int(arena_id) > 0:
        params["arena_id"] = str(int(arena_id))
    cleaned_src = clean_share_src(share_src)
    if cleaned_src:
        params["src"] = cleaned_src
    if session_id is not None and int(session_id) > 0:
        params["s"] = str(int(session_id))
    path = f"/api/public/catalog/open-telegram?{urlencode(params)}"
    base = (base_url or "").strip().rstrip("/")
    if not base:
        return path
    low = base.lower()
    if low.startswith("https://"):
        return f"{base}{path}"
    if low.startswith("http://") and ("localhost" in low or "127.0.0.1" in low):
        return f"{base}{path}"
    return None


def telegram_open_link(
    *,
    client_bot_username: str | None,
    mini_app_short_name: str | None,
    start_param: str,
    main_mini_app: bool = False,
) -> str | None:
    """
    Ссылка «Открыть в Telegram» с параметром.

    * Основное мини-приложение бота (BotFather → Main Mini App) — ``t.me/<bot>?startapp=…``:
      мини-апп открывается сразу на нужном экране, без сообщения от бота;
    * отдельный мини-апп с коротким именем (BotFather → /newapp) — ``t.me/<bot>/<app>?startapp=…``;
    * ни того ни другого — ``t.me/<bot>?start=…``: бот отвечает одной кнопкой на тот же
      экран (``cmd_start``). Худший случай — один лишний тап, а не блуждание по хабу.
    """
    bot = normalize_client_bot_username(client_bot_username)
    if not bot or not is_valid_start_param(start_param):
        return None
    app = (mini_app_short_name or "").strip().strip("/")
    if app and re.match(r"^[A-Za-z0-9_]{3,64}$", app):
        return f"https://t.me/{bot}/{app}?startapp={start_param}"
    if main_mini_app:
        return f"https://t.me/{bot}?startapp={start_param}"
    return f"https://t.me/{bot}?start={start_param}"


def public_telegram_entry_link(settings: Any, *, start_param: str) -> str | None:
    """Вход в Telegram с публичной точки (сайт, /kk, /go, открытка): куда ведёт «Открыть в Telegram».

    ``public_entry_via_start`` выключен — ровно ``telegram_open_link`` по настройкам мини-аппа.
    Включён — ``t.me/<bot>?start=…``: чат с ботом появляется у человека, бот отвечает кнопкой на
    тот же экран (``cmd_start``). Для ссылок внутри чата бота и мини-аппа не используется.
    """
    if getattr(settings, "public_entry_via_start", False):
        return telegram_bot_start_link(client_bot_username=settings.client_bot_username, start_param=start_param)
    return telegram_open_link(
        client_bot_username=settings.client_bot_username,
        mini_app_short_name=settings.client_mini_app_short_name,
        main_mini_app=settings.client_bot_main_mini_app,
        start_param=start_param,
    )
