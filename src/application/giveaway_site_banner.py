"""Полоска «Розыгрыш коньков» Glide × JUSTSKATE.BY на публичных страницах сайта.

Компактная кликабельная полоска над содержимым страницы ведёт в клиентский бот
(t.me/<bot>?start=giveaway). Крестик прячет её в localStorage. Полоски нет,
когда выключен GIVEAWAY_BANNER_ENABLED, когда конкурс закончился (GIVEAWAY_ENDS_AT)
или когда не задано имя клиентского бота.
"""

from __future__ import annotations

import html
import re
from datetime import datetime, timezone

from src.application.place_links import telegram_bot_start_link
from src.shared.config import Settings

DISMISS_KEY = "glide_giveaway_banner_dismissed_v1"
_MARKER = 'id="glide-giveaway-banner"'
_BODY_RE = re.compile(r"<body\b[^>]*>", re.IGNORECASE)

_STYLE = (
    "<style>"
    ".gwb{max-width:640px;margin:8px auto 0;padding:0 12px;box-sizing:border-box;"
    'font-family:"Golos Text",var(--g-font,system-ui),sans-serif}'
    ".gwb[hidden]{display:none!important}"
    ".gwb__in{display:flex;align-items:center;gap:8px;min-height:56px;padding:6px 6px 6px 8px;"
    "box-sizing:border-box;background:#fff;border:1px solid rgba(17,17,17,.08);border-radius:16px;"
    "box-shadow:0 1px 2px rgba(17,17,17,.04),0 6px 16px rgba(17,17,17,.05)}"
    ".gwb__link{flex:1 1 auto;min-width:0;display:flex;align-items:center;gap:10px;color:#111;"
    "text-decoration:none;border-radius:12px}"
    ".gwb__thumb{flex:none;width:40px;height:40px;border-radius:10px;object-fit:cover;"
    "object-position:82% 50%;background:#fff;border:1px solid rgba(17,17,17,.06);box-sizing:border-box}"
    ".gwb__txt{flex:1 1 auto;min-width:0;display:flex;flex-direction:column;gap:2px;line-height:1.15}"
    ".gwb__title{font-weight:700;font-size:14px;color:#111;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}"
    ".gwb__sub{font-weight:600;font-size:11px;letter-spacing:.02em;color:#0B6E70;white-space:nowrap;"
    "overflow:hidden;text-overflow:ellipsis}"
    ".gwb__cta{flex:none;display:inline-flex;align-items:center;min-height:32px;padding:0 12px;border-radius:999px;"
    "background:#FFB400;color:#111;font-weight:700;font-size:13px;white-space:nowrap}"
    ".gwb__x{flex:none;width:36px;height:36px;border:0;border-radius:50%;background:transparent;color:#6b7576;"
    "font-size:22px;line-height:1;cursor:pointer;display:inline-flex;align-items:center;justify-content:center}"
    ".gwb__x:hover{background:#F3F5F6;color:#111}"
    "@media (max-width:340px){.gwb__cta{padding:0 9px;font-size:12px}.gwb__thumb{width:36px;height:36px}}"
    "</style>"
)

_SCRIPT = (
    "<script>(function(){var b=document.getElementById('glide-giveaway-banner');if(!b)return;"
    "var k=b.getAttribute('data-dismiss-key');var hide=false;"
    "try{hide=localStorage.getItem(k)==='1';}catch(e){}"
    "var end=Date.parse(b.getAttribute('data-ends-at')||'');"
    "if(end&&Date.now()>end)hide=true;"
    "if(hide){b.hidden=true;return;}"
    "var x=b.querySelector('.gwb__x');if(x)x.addEventListener('click',function(){"
    "b.hidden=true;try{localStorage.setItem(k,'1');}catch(e){}});})();</script>"
)


def giveaway_banner_html(*, now: datetime | None = None, settings: Settings | None = None) -> str:
    """HTML полоски или пустая строка, если её показывать не нужно."""
    from src.application.giveaway import contest_window

    cfg = settings or Settings()
    if not bool(getattr(cfg, "giveaway_banner_enabled", True)):
        return ""
    href = telegram_bot_start_link(client_bot_username=cfg.client_bot_username, start_param="giveaway")
    if not href:
        return ""
    try:
        _, ends = contest_window(cfg)
    except (TypeError, ValueError):
        return ""
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    if current > ends:
        return ""
    ends_iso = html.escape(ends.isoformat(), quote=True)
    return (
        f'<aside class="gwb" {_MARKER} data-ends-at="{ends_iso}" data-dismiss-key="{DISMISS_KEY}"'
        ' aria-label="Розыгрыш коньков">'
        f'<div class="gwb__in"><a class="gwb__link" href="{html.escape(href, quote=True)}"'
        ' target="_blank" rel="noopener">'
        '<img class="gwb__thumb" src="/static/webapp/giveaway-banner.jpg?v=2" width="40" height="40"'
        ' alt="" loading="lazy" decoding="async">'
        '<span class="gwb__txt"><span class="gwb__title">Розыгрыш коньков</span>'
        '<span class="gwb__sub">Glide × JUSTSKATE.BY</span></span>'
        '<span class="gwb__cta">Участвовать</span></a>'
        '<button type="button" class="gwb__x" aria-label="Скрыть розыгрыш">×</button>'
        f"</div></aside>{_STYLE}{_SCRIPT}"
    )


def inject_giveaway_banner(page_html: str) -> str:
    """Вставить полоску сразу после <body> публичной страницы стиля B."""
    if _MARKER in page_html:
        return page_html
    match = _BODY_RE.search(page_html)
    if match is None or 'class="b' not in match.group(0):
        return page_html
    try:
        banner = giveaway_banner_html()
    except Exception:  # полоска не должна ронять страницу
        return page_html
    if not banner:
        return page_html
    return page_html[: match.end()] + "\n  " + banner + page_html[match.end() :]
