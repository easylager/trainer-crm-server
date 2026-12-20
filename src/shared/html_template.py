"""Подстановка плейсхолдеров ``__NAME__`` в статический HTML-шаблон — за один проход.

Последовательные ``str.replace`` небезопасны: если значение, вставленное раньше (имя арены
в ``og:title``), содержит более поздний плейсхолдер (``__JSONLD__``), тот разворачивается
внутри уже вставленного текста — сырой JSON оказывается в атрибуте. Один проход ``re.sub``
смотрит только на исходный шаблон, вставленные значения повторно не сканируются.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from typing import Any

_PLACEHOLDER_RE = re.compile(r"__[A-Z][A-Z0-9_]*__")

# Иконка бренда на каждой SSR-странице. Файл отдаёт маршрут ``/favicon.ico``.
PUBLIC_ICON_LINKS = (
    '<link rel="icon" href="/favicon.ico" type="image/png" />\n'
    '  <link rel="icon" type="image/png" sizes="120x120" href="/favicon-120.png?v=3" />\n'
    '  <link rel="apple-touch-icon" href="/logos/01-icon/glide-icon-teal-square-light-512.png" />'
)


#: Значения, с которыми страница живёт, если вызывающий их не задал: ``og:type`` в ``b.html`` есть у каждой
#: страницы шаблона, а своё значение (``profile``, ``place``) нужно только некоторым. Сырая метка в HTML не уходит.
DEFAULT_VALUES: Mapping[str, str] = {
    "__OG_TYPE__": "website",
    "__PUBLIC_ICON_LINKS__": PUBLIC_ICON_LINKS,
    # Волна 0: страницы без контекста es_* не подключают скрипт (пусто).
    "__GLIDE_TRACK__": "",
}


def fill_placeholders(template: str, values: Mapping[str, str]) -> str:
    """Заменить известные плейсхолдеры шаблона; незнакомые ``__X__`` остаются как есть.

    Не заданные вызывающим ``DEFAULT_VALUES`` берут значение по умолчанию.
    """
    merged = {**DEFAULT_VALUES, **values}

    def _sub(match: re.Match[str]) -> str:
        key = match.group(0)
        return merged[key] if key in merged else key

    rendered = _PLACEHOLDER_RE.sub(_sub, template)
    from src.application.giveaway_site_banner import inject_giveaway_banner

    return inject_lcp_preload(inject_giveaway_banner(rendered))


_LCP_IMG_RE = re.compile(r'<img\b(?=[^>]*\bfetchpriority="high")[^>]*>', re.IGNORECASE)
_ATTR_RE = re.compile(r'\b(src|srcset|sizes)="([^"]*)"')


def inject_lcp_preload(html: str) -> str:
    """Первая картинка героя начинает грузиться вместе со стилями, не после разбора всего тела."""
    if 'rel="preload" as="image"' in html:
        return html
    match = _LCP_IMG_RE.search(html)
    if not match:
        return html
    attrs = {name: value for name, value in _ATTR_RE.findall(match.group(0))}
    src = attrs.get("src")
    if not src:
        return html
    link = f'<link rel="preload" as="image" href="{src}" fetchpriority="high"'
    if attrs.get("srcset"):
        link += f' imagesrcset="{attrs["srcset"]}"'
    if attrs.get("sizes"):
        link += f' imagesizes="{attrs["sizes"]}"'
    link += " />"
    head = re.search(r"<head[^>]*>", html, re.IGNORECASE)
    if not head:
        return html
    at = head.end()
    return html[:at] + "\n  " + link + html[at:]


def html_lang_for_country(country: str | None) -> tuple[str, str]:
    """``(html lang, og:locale)`` страницы каталога по стране города.

    Белорусский город говорит по-русски в Беларуси (``ru-BY``), российский — ``ru-RU``.
    Страна неизвестна — прежний ``ru`` / ``ru_RU``, без выдуманного региона.
    """
    code = (country or "").strip().upper()
    if code == "BY":
        return "ru-BY", "ru_BY"
    if code == "RU":
        return "ru-RU", "ru_RU"
    return "ru", "ru_RU"


def json_for_script(payload: Any) -> str:
    """JSON для ``<script type="application/ld+json">``: ни ``</script>``, ни ``<!--`` не закроют тег.

    ``<``, ``>`` и ``&`` уходят в ``\\u003c``/``\\u003e``/``\\u0026`` — для JSON-парсера это те же символы.
    """
    return (
        json.dumps(payload, ensure_ascii=False).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    )


_SAFE_LINK_SCHEMES = ("https://", "http://")


def safe_external_url(value: Any) -> str | None:
    """Внешняя ссылка только со схемой http(s); ``javascript:``, ``data:`` и прочее — ``None``."""
    url = str(value or "").strip()
    return url if url.lower().startswith(_SAFE_LINK_SCHEMES) else None
