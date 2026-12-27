"""Бренды в магазинах: примерный ассортимент для вкладки «Магазины».

Источник — поле ``brands`` в ``data/catalog/shops-<город>.json``, тот же файл, из
которого магазины загружаются в каталог. Читаем его при запросе, поэтому бренды
появляются сразу после деплоя и не требуют ни миграции, ни повторного импорта в базу.
Магазин находится по городу и имени — так же, как его ищет импорт.

Это ориентир «какие фирмы тут бывают», а не обещание наличия: в интерфейсе так и
подписано.
"""

from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterable, Mapping

from src.application.catalog_coverage import normalize_name

_CATALOG_DIR = Path(__file__).resolve().parents[2] / "data" / "catalog"

MAX_BRANDS = 12
_BRAND_MAX_LEN = 40


def clean_brands(raw: Any) -> list[str]:
    """Список брендов без пустых строк и повторов, в порядке из файла."""
    if not isinstance(raw, list):
        return []
    out: list[str] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, str):
            continue
        name = re.sub(r"\s+", " ", item).strip()
        if not name or len(name) > _BRAND_MAX_LEN:
            continue
        key = name.casefold()
        if key in seen:
            continue
        seen.add(key)
        out.append(name)
        if len(out) >= MAX_BRANDS:
            break
    return out


def load_shop_brands(catalog_dir: Path = _CATALOG_DIR) -> dict[tuple[str, str], list[str]]:
    index: dict[tuple[str, str], list[str]] = {}
    for path in sorted(catalog_dir.glob("shops-*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        city = normalize_name(data.get("city"))
        for raw in data.get("shops") or []:
            if not isinstance(raw, Mapping):
                continue
            brands = clean_brands(raw.get("brands"))
            if not brands:
                continue
            index[(city, normalize_name(raw.get("name")))] = brands
    return index


@lru_cache(maxsize=1)
def _index() -> dict[tuple[str, str], list[str]]:
    return load_shop_brands()


def brands_for_shop(city_name: Any, name: Any) -> list[str]:
    return list(_index().get((normalize_name(city_name), normalize_name(name)), []))


def attach_shop_brands(payload: dict[str, Any], *, city_name: Any = None, name: Any = None) -> None:
    """Кладёт ``shop_brands`` в ответ магазина; у магазина без данных — пустой список."""
    payload["shop_brands"] = brands_for_shop(
        city_name if city_name is not None else payload.get("city_name"),
        name if name is not None else payload.get("name"),
    )


def brands_text(brands: Iterable[str]) -> str:
    return " ".join(str(b) for b in brands)
