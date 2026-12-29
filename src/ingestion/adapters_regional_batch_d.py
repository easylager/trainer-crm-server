"""Regional batch D IceParser strategies (arenas 38/18/19/42/33/20). Extract only — no DB writes.

Follows the style of ``src/ingestion/adapters.py``. Sources and gotchas: ``.ai/parsers/*.md``.
"""
from __future__ import annotations

import re
import subprocess
import logging
from datetime import date, datetime, timedelta
from pathlib import Path


from src.ingestion.dates import infer_date_from_day_month, minsk_today, parser_reference_date
from src.ingestion.htmlutil import html_unescape_cell, parse_tables
from src.ingestion.normalize import parse_price_to_minor
from src.ingestion.parsers import IceParser
from src.ingestion.seed_config_regional_batch_d import (
    PARSER_KEY_BOBRUISK_ARENA,
    PARSER_KEY_GOMEL_LDS,
    PARSER_KEY_MOLODECHNO_SRC,
    PARSER_KEY_SHKLOV_ARENA,
    PARSER_KEY_SOLIGORSK_SZK,
    PARSER_KEY_ZHODINO_SDYUSHOR,
)
from src.shared.schedule_basis import SCHEDULE_BASIS_LIVE
from src.ingestion.cpu_work import run_cpu_bound
from src.ingestion.source_io import fetch_http_bytes, fetch_http_text, load_source_text
from src.ingestion.types import ExtractedSlot, Extraction, ParserJob

_log = logging.getLogger(__name__)

_MONTHS = {
    "января": 1,
    "февраля": 2,
    "марта": 3,
    "апреля": 4,
    "мая": 5,
    "июня": 6,
    "июля": 7,
    "августа": 8,
    "сентября": 9,
    "октября": 10,
    "ноября": 11,
    "декабря": 12,
}

_TAG = re.compile(r"<[^>]+>")
_BR = re.compile(r"<br\s*/?>", re.I)
_TIME_RANGE_DOT = re.compile(r"(\d{1,2})[.:](\d{2})\s*-\s*(\d{1,2})[.:](\d{2})")
_DATE_IN_TEXT = re.compile(
    r"(\d{1,2})\s+(января|февраля|марта|апреля|мая|июня|июля|августа|сентября|октября|ноября|декабря)",
    re.I,
)


def _fmt(hour: int, minute: int) -> str:
    return f"{hour:02d}:{minute:02d}"


def _unescape(text: str) -> str:
    return (
        text.replace("&nbsp;", " ")
        .replace("&ndash;", "–")
        .replace("&mdash;", "—")
        .replace("&laquo;", "«")
        .replace("&raquo;", "»")
        .replace("&amp;", "&")
    )


def _detag_join(raw: str) -> str:
    """Strip tags without inserting spaces at tag boundaries (glued <strong> spans)."""
    text = _TAG.sub("", raw)
    text = _unescape(text)
    return re.sub(r"\s+", " ", text).strip()


def _detag_lines(fragment: str) -> list[str]:
    """<br> becomes a line break; everything else collapses. Drops blank lines."""
    text = _BR.sub("\n", fragment)
    text = _TAG.sub("", text)
    text = _unescape(text)
    lines = [re.sub(r"\s+", " ", ln).strip() for ln in text.split("\n")]
    return [ln for ln in lines if ln]


async def _fetch_bytes(url: str) -> bytes:
    return await fetch_http_bytes(url, timeout_s=25)


# --------------------------------------------------------------------------
# Бобруйск-арена (arena_id 38)
# --------------------------------------------------------------------------

_P = re.compile(r"<p[^>]*>(.*?)</p>", re.S)
_TWO_DECIMALS = re.compile(r"(\d+[.,]\d+)")


def _bobruisk_lang_ru_fragment(html: str) -> str:
    start = html.find('class="col-lg-8 col-md-8 lang_ru"')
    if start < 0:
        return html
    start = html.find(">", start) + 1
    end = html.find('class="col-lg-8 col-md-8 lang_by"', start)
    return html[start:end] if end > start else html[start:]


def _bobruisk_is_legacy_schedule(html: str) -> bool:
    return "post__raspisanie" in html or 'class="col-lg-8 col-md-8 lang_ru"' in html


_DAY_HEADER = re.compile(
    r"^(?:Понедельник|Вторник|Среда|Четверг|Пятница|Суббота|Воскресенье)\s+"
    r"(\d{1,2})\s+(января|февраля|марта|апреля|мая|июня|июля|августа|сентября|октября|ноября|декабря)",
    re.I,
)


def _bobruisk_schedule_slots_modern(html: str, *, reference: date) -> list[tuple[date, str, str]]:
    """WordPress block layout (2026 site relaunch): day header in its own <p>, slots in the next."""
    results: list[tuple[date, str, str]] = []
    current_date: date | None = None
    for match in _P.finditer(html):
        raw = match.group(1)
        header_text = _detag_join(raw)
        if not header_text:
            continue
        header = _DAY_HEADER.match(header_text)
        if header:
            month = _MONTHS[header.group(2).lower()]
            current_date = infer_date_from_day_month(int(header.group(1)), month, reference)
            continue
        if current_date is None:
            continue
        for line in _detag_lines(raw):
            if "массовое катание" not in line.lower():
                continue
            tm = _TIME_RANGE_DOT.search(line)
            if not tm:
                continue
            start = _fmt(int(tm.group(1)), int(tm.group(2)))
            end = _fmt(int(tm.group(3)), int(tm.group(4)))
            results.append((current_date, start, end))
    return results


def _bobruisk_schedule_slots(html: str, *, reference: date) -> list[tuple[date, str, str]]:
    if not _bobruisk_is_legacy_schedule(html):
        return _bobruisk_schedule_slots_modern(html, reference=reference)
    fragment = _bobruisk_lang_ru_fragment(html)
    paragraphs = [_detag_join(m.group(1)) for m in _P.finditer(fragment)]

    blocks: list[list[str]] = []
    current: list[str] = []
    for text in paragraphs:
        if not text:
            if current:
                blocks.append(current)
                current = []
            continue
        current.append(text)
    if current:
        blocks.append(current)

    results: list[tuple[date, str, str]] = []
    current_date: date | None = None
    for block in blocks:
        first = block[0]
        date_match = _DATE_IN_TEXT.search(first)
        if date_match and not _TIME_RANGE_DOT.search(first):
            month = _MONTHS[date_match.group(2).lower()]
            current_date = infer_date_from_day_month(int(date_match.group(1)), month, reference)
            if current_date is None:
                continue  # header outside the inference window — skip the day, never emit date=None
            lines = block[1:]
        else:
            # No header paragraph: closed day rolled into the next calendar day (SPEC gotcha).
            if current_date is None:
                continue
            current_date = current_date + timedelta(days=1)
            lines = block
        for line in lines:
            if "массовое катание" not in line.lower():
                continue
            tm = _TIME_RANGE_DOT.search(line)
            if not tm:
                continue
            start = _fmt(int(tm.group(1)), int(tm.group(2)))
            end = _fmt(int(tm.group(3)), int(tm.group(4)))
            results.append((current_date, start, end))
    return results


def _bobruisk_prices(html: str) -> tuple[int | None, int | None, int | None, int | None]:
    weekday_adult = weekend_adult = weekday_rental = weekend_rental = None
    for table in parse_tables(html):
        for row in table:
            if len(row) < 3:
                continue
            label = row[0].lower()
            if "дискотек" in label:
                continue  # different product/price, not the plain MK row (SPEC: none on this snapshot)
            if "массов" in label and "будни" in label:
                weekday_adult = parse_price_to_minor(row[-1], already_minor=False)
            elif "массов" in label and "выходны" in label:
                weekend_adult = parse_price_to_minor(row[-1], already_minor=False)
            elif "прокат коньков" in label:
                nums = _TWO_DECIMALS.findall(row[-1])
                if len(nums) >= 2:
                    weekday_rental = parse_price_to_minor(nums[0], already_minor=False)
                    weekend_rental = parse_price_to_minor(nums[1], already_minor=False)
    return weekday_adult, weekend_adult, weekday_rental, weekend_rental


class BobruiskArenaParser(IceParser):
    parser_key = PARSER_KEY_BOBRUISK_ARENA

    async def extract(self, job: ParserJob) -> Extraction:
        schedule_html = await load_source_text(job, filename="raspisanie.html", url_keys=("schedule_url",))
        prices_html = await load_source_text(job, filename="massovye-kataniya.html", url_keys=("prices_url",))
        reference = parser_reference_date(job.config)
        weekday_adult, weekend_adult, weekday_rental, weekend_rental = _bobruisk_prices(prices_html)
        slots: list[ExtractedSlot] = []
        for local_date, start, end in _bobruisk_schedule_slots(schedule_html, reference=reference):
            weekend = local_date.weekday() >= 5
            slots.append(
                ExtractedSlot(
                    local_date=local_date.isoformat(),
                    starts_at_local=start,
                    ends_at_local=end,
                    kind_raw="Массовое катание",
                    price_adult=weekend_adult if weekend else weekday_adult,
                    price_child=None,
                    price_rental=weekend_rental if weekend else weekday_rental,
                )
            )
        return Extraction(
            arena_id=job.arena_id,
            parser_key=self.parser_key,
            snapshot={"schedule": schedule_html, "prices": prices_html},
            slots=slots,
            schedule_basis=SCHEDULE_BASIS_LIVE,
        )


# --------------------------------------------------------------------------
# СЗК Солигорск (arena_id 19)
# --------------------------------------------------------------------------

_H3 = re.compile(r"<h3[^>]*>(.*?)</h3>", re.S)
_DAY_LINE_DASH = re.compile(
    r"^(\d{1,2})\s+(января|февраля|марта|апреля|мая|июня|июля|августа|сентября|октября|ноября|декабря)"
    r"\s*-\s*(.+)$",
    re.I,
)


def _soligorsk_prices(html: str) -> tuple[int | None, int | None, int | None]:
    idx = html.find("Стоимость билетов")
    chunk = html[idx : idx + 1500] if idx >= 0 else html
    text = _detag_join(chunk)
    adult = child = rental = None
    m = re.search(r"Взрослый билет\s*-\s*([\d,]+)", text)
    if m:
        adult = parse_price_to_minor(m.group(1), already_minor=False)
    m = re.search(r"Детский\s*\(до 16 лет\)[^,]*,\s*пенсионный\s*-\s*([\d,]+)", text)
    if m:
        child = parse_price_to_minor(m.group(1), already_minor=False)
    m = re.search(r"Прокат коньков \(1 пара\)\s*-\s*([\d,]+)", text)
    if m:
        rental = parse_price_to_minor(m.group(1), already_minor=False)
    return adult, child, rental


class SoligorskSzkParser(IceParser):
    parser_key = PARSER_KEY_SOLIGORSK_SZK

    async def extract(self, job: ParserJob) -> Extraction:
        html = await load_source_text(job, filename="massovoe-katanie.html", url_keys=("url",))
        reference = parser_reference_date(job.config)
        adult, child, rental = _soligorsk_prices(html)
        start_idx = html.upper().find("РАСПИСАНИЕ МАССОВЫХ КАТАНИЙ")
        end_idx = html.find("Продолжительность", start_idx) if start_idx >= 0 else -1
        region = html[start_idx:end_idx] if start_idx >= 0 and end_idx > start_idx else html
        slots: list[ExtractedSlot] = []
        # Одна строка расписания на <h3> (старая вёрстка) или несколько дней
        # в одном <h3>, разделённых <br> (с октября 2026) — разбираем по строкам.
        day_lines = [line for block in _H3.finditer(region) for line in _detag_lines(block.group(1))]
        for text in day_lines:
            m = _DAY_LINE_DASH.match(text)
            if not m:
                continue
            month = _MONTHS.get(m.group(2).lower())
            if month is None:
                continue
            local_date = infer_date_from_day_month(int(m.group(1)), month, reference)
            if local_date is None:
                continue
            for seg in re.split(r"[;,]", m.group(3)):  # «16.00-16.45 , 21.00-21.45» — через запятую
                tm = _TIME_RANGE_DOT.search(seg)
                if not tm:
                    continue
                start = _fmt(int(tm.group(1)), int(tm.group(2)))
                end = _fmt(int(tm.group(3)), int(tm.group(4)))
                label = "Рок-хиты" if "рок-хиты" in seg.lower() else None
                slots.append(
                    ExtractedSlot(
                        local_date=local_date.isoformat(),
                        starts_at_local=start,
                        ends_at_local=end,
                        kind_raw="Массовое катание",
                        price_adult=adult,
                        price_child=child,
                        price_rental=rental,
                        session_label=label,
                        age_note="детский до 16 лет",
                    )
                )
        return Extraction(arena_id=job.arena_id, parser_key=self.parser_key, snapshot=html, slots=slots)


# --------------------------------------------------------------------------
# СРЦ Молодечно (arena_id 18)
# --------------------------------------------------------------------------

# Живая страница то пишет «24.10. в», то «25.10 в» — вторая точка после месяца необязательна.
_MOLODECHNO_DAY_LINE = re.compile(r"^(\d{1,2})\.(\d{1,2})\.?\s*в\s*(.+)$", re.I)
_TIME_HM = re.compile(r"(\d{1,2}):(\d{2})")
_MOLODECHNO_AGE_NOTE = "детский до 14 лет"


def _molodechno_end_time(start_h: int, start_m: int, duration_minutes: int) -> str:
    end = datetime(2000, 1, 1, start_h, start_m) + timedelta(minutes=duration_minutes)
    return _fmt(end.hour, end.minute)


def _molodechno_prices(html: str) -> tuple[int | None, int | None]:
    adult = child = None
    for table in parse_tables(html):
        for row in table:
            if len(row) < 3:
                continue
            label = row[0].lower()
            unit = row[2].lower()
            if "сеанс свободного катания" not in label:
                continue
            if "45" not in unit:
                continue
            price = parse_price_to_minor(row[1], already_minor=False)
            if "до 14" in label:
                child = price
            elif "взросл" in label:
                adult = price
    return adult, child


def _molodechno_schedule_slots(
    html: str,
    *,
    reference: date,
    duration_minutes: int,
) -> list[tuple[date, str, str]]:
    marker = html.lower().find("сеансы массового катания")
    region = html[marker : marker + 4000] if marker >= 0 else html
    results: list[tuple[date, str, str]] = []
    for line in _detag_lines(region):
        m = _MOLODECHNO_DAY_LINE.match(line)
        if not m:
            continue
        local_date = infer_date_from_day_month(int(m.group(1)), int(m.group(2)), reference)
        if local_date is None:
            continue
        for seg in re.split(r",", m.group(3)):
            tm = _TIME_HM.search(seg)
            if not tm:
                continue
            start = _fmt(int(tm.group(1)), int(tm.group(2)))
            end = _molodechno_end_time(int(tm.group(1)), int(tm.group(2)), duration_minutes)
            results.append((local_date, start, end))
    return results


class MolodechnoSrcParser(IceParser):
    parser_key = PARSER_KEY_MOLODECHNO_SRC

    async def extract(self, job: ParserJob) -> Extraction:
        html = await load_source_text(job, filename="ledovaya-arena.html", url_keys=("url",))
        reference = parser_reference_date(job.config)
        duration = int(job.config.get("default_duration_minutes") or 45)
        adult, child = _molodechno_prices(html)
        slots: list[ExtractedSlot] = []
        for local_date, start, end in _molodechno_schedule_slots(
            html, reference=reference, duration_minutes=duration
        ):
            slots.append(
                ExtractedSlot(
                    local_date=local_date.isoformat(),
                    starts_at_local=start,
                    ends_at_local=end,
                    kind_raw="Массовое катание",
                    price_adult=adult,
                    price_child=child,
                    price_rental=None,
                    age_note=_MOLODECHNO_AGE_NOTE,
                )
            )
        return Extraction(
            arena_id=job.arena_id,
            parser_key=self.parser_key,
            snapshot=html,
            slots=slots,
            schedule_basis=SCHEDULE_BASIS_LIVE,
        )


# --------------------------------------------------------------------------
# Шклов Ледовая арена (arena_id 42) — weekly poster, OCR'd (rus tesseract CLI)
# --------------------------------------------------------------------------

_ENTRY_TITLE_LINK = re.compile(r'<h2 class="entry-title"><a href="([^"]+)"[^>]*>([^<]*)</a></h2>', re.S)
# Клуб выкладывает то JPG, то PNG (16.11.2026 — «16-22.11.2026.png»).
_IMG_FULL = re.compile(r'<img[^>]+class="[^"]*size-full[^"]*"[^>]+src="([^"]+\.(?:jpe?g|png|webp))"', re.I)
# «19.10-25.10.2026», «16-22.11.2026» или без года: «28.12-03.01.jpg».
_WEEK_FILENAME = re.compile(r"(\d{1,2})(?:\.(\d{2}))?-(\d{1,2})\.(\d{2})(?:\.(\d{4}))?")
_SHKLOV_MASS_SKATE_TITLE = re.compile(r"массов\w+\s+катани\w*", re.IGNORECASE)
_SHKLOV_MASS_SKATE_PHRASES = ("массового катания", "массовых катаний", "массовое катание", "массовые катания")
_SHKLOV_POST_URL_DATE = re.compile(r"/(\d{4})/(\d{2})/(\d{2})/")
_SHKLOV_UPLOAD_URL_YM = re.compile(r"/wp-content/uploads/(\d{4})/(\d{2})/")
_SHKLOV_PUBLISHED_META = re.compile(
    r'(?:property="article:published_time"[^>]+content="|datetime=")(\d{4}-\d{2}-\d{2})',
    re.IGNORECASE,
)
_HEADER_DAY = re.compile(r"^\d{1,2}$")
_OCR_TIME_TOKEN = re.compile(r"^(\d{1,2})[.:](\d{2})-(\d{1,2})[.:](\d{2})$")
_WEEKDAY_TOKEN = re.compile(
    r"^\(?(понедельник|вторник|среда|четверг|пятница|суббота|воскресенье)\)?[,.]?$", re.IGNORECASE
)
_WEEKDAY_INDEX = {
    "понедельник": 0, "вторник": 1, "среда": 2, "четверг": 3,
    "пятница": 4, "суббота": 5, "воскресенье": 6,
}
_WEEKDAY_BELOW_PX = 90


def _shklov_find_latest_post(index_html: str, title_contains: str | None = None) -> str | None:
    needle = (title_contains or "").strip().lower()
    # На проде в конфиге стоит «катани»: это часть «массовых катаний», но подстрокой
    # ловит и «фигурному катанию». Любой фрагмент этих фраз ищем строгим выражением.
    use_default_re = (
        not needle
        or bool(_SHKLOV_MASS_SKATE_TITLE.search(needle))
        or (len(needle) >= 4 and any(needle in phrase for phrase in _SHKLOV_MASS_SKATE_PHRASES))
    )
    for href, title in _ENTRY_TITLE_LINK.findall(index_html):
        clean_title = html_unescape_cell(title).lower()
        if use_default_re:
            if _SHKLOV_MASS_SKATE_TITLE.search(clean_title):
                return href
        elif needle in clean_title:
            return href
    return None


def _shklov_post_reference_date(
    post_url: str | None,
    post_html: str | None,
    image_url: str | None,
    fallback: date,
) -> date:
    """Дата публикации поста Шклова (URL /YYYY/MM/DD/, meta/time, папка uploads) для вывода года."""
    if post_url:
        m = _SHKLOV_POST_URL_DATE.search(post_url)
        if m:
            try:
                return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
            except ValueError:
                pass
    if post_html:
        m = _SHKLOV_PUBLISHED_META.search(post_html)
        if m:
            try:
                return date.fromisoformat(m.group(1))
            except ValueError:
                pass
    if image_url:
        m = _SHKLOV_UPLOAD_URL_YM.search(image_url)
        if m:
            year, month = int(m.group(1)), int(m.group(2))
            if (year, month) == (fallback.year, fallback.month):
                return fallback
            try:
                return date(year, month, 15)
            except ValueError:
                pass
    return fallback


async def _fetch_shklov_index_html(job: ParserJob) -> str:
    title_contains = str(job.config.get("title_contains") or "массового катания")
    html = await fetch_http_text(str(job.config["index_url"]))
    if _shklov_find_latest_post(html, title_contains):
        return html
    fallback = job.config.get("fallback_index_url")
    if fallback:
        fallback_html = await fetch_http_text(str(fallback))
        if _shklov_find_latest_post(fallback_html, title_contains):
            return fallback_html
    return html


def _shklov_find_image_url(post_html: str) -> str | None:
    m = _IMG_FULL.search(post_html)
    return m.group(1) if m else None


async def _load_shklov_photo(job: ParserJob) -> tuple[bytes, str, date] | None:
    fallback_ref = parser_reference_date(job.config)
    fixture_dir = job.config.get("fixture_dir")
    if fixture_dir:
        filename = str(job.config.get("photo_filename") or "31.08-06.09.2026.jpg")
        return (Path(fixture_dir) / filename).read_bytes(), filename, fallback_ref
    index_html = await _fetch_shklov_index_html(job)
    href = _shklov_find_latest_post(index_html, str(job.config.get("title_contains") or "массового катания"))
    if not href:
        return None
    post_url = href if href.startswith("http") else "http://sportshklov.by" + href
    post_html = await fetch_http_text(post_url)
    image_url = _shklov_find_image_url(post_html)
    if not image_url:
        raise RuntimeError("Шклов: фото расписания не найдено в посте")
    filename = image_url.rsplit("/", 1)[-1]
    ref_date = _shklov_post_reference_date(post_url, post_html, image_url, fallback_ref)
    return await _fetch_bytes(image_url), filename, ref_date


def _shklov_week_window(filename: str, *, reference: date | None = None) -> tuple[date, date] | None:
    """Период недели из имени файла (с годом или без, например 28.12-03.01.jpg); переход через год учтён."""
    m = _WEEK_FILENAME.search(filename)
    if not m:
        return None
    start_day, end_day, end_month = int(m.group(1)), int(m.group(3)), int(m.group(4))
    start_month = int(m.group(2)) if m.group(2) else end_month
    year_str = m.group(5)
    if year_str is not None:
        year = int(year_str)
        try:
            end = date(year, end_month, end_day)
            start = date(year - 1 if start_month > end_month else year, start_month, start_day)
        except ValueError:
            return None
        return (start, end) if start <= end else None

    ref = reference or minsk_today()
    best: tuple[int, date, date] | None = None
    for start_year in (ref.year - 1, ref.year, ref.year + 1):
        end_year = start_year + 1 if start_month > end_month else start_year
        try:
            start = date(start_year, start_month, start_day)
            end = date(end_year, end_month, end_day)
        except ValueError:
            continue
        if start > end:
            continue
        dist = 0 if start <= ref <= end else min(abs((ref - start).days), abs((ref - end).days))
        if best is None or dist < best[0]:
            best = (dist, start, end)
    return (best[1], best[2]) if best is not None else None


def _shklov_resolve_date_without_window(
    day_num: int, weekday: int | None, reference: date
) -> date | None:
    """Вывод даты по числу (и дню недели) относительно даты поста, когда в имени файла нет периода."""
    ym_candidates = [
        (reference.year - 1, 12) if reference.month == 1 else (reference.year, reference.month - 1),
        (reference.year, reference.month),
        (reference.year + 1, 1) if reference.month == 12 else (reference.year, reference.month + 1),
    ]
    dates: list[date] = []
    for y, m in ym_candidates:
        try:
            dates.append(date(y, m, day_num))
        except ValueError:
            continue
    if not dates:
        return None
    nearby = [d for d in dates if -7 <= (d - reference).days <= 14]
    pool = nearby or dates
    if weekday is not None:
        pool = [d for d in pool if d.weekday() == weekday]
        if not pool:
            return None
    return min(pool, key=lambda d: abs((d - reference).days))


def _shklov_resolve_date(day_num: int, weekday: int | None, window: tuple[date, date]) -> date | None:
    """Дата сеанса внутри периода недели; ``None`` — данные противоречат друг другу.

    Опечатка в числе («15 октября (четверг)» вместо 22-го) лечится днём недели: в окне
    из семи дней у него ровно одна дата. Если число и день недели оба правдоподобны, но
    не сходятся, угадывать нельзя — слот не публикуем.
    """
    start, end = window
    days = [start + timedelta(days=i) for i in range((end - start).days + 1)]
    by_number = [d for d in days if d.day == day_num]
    by_weekday = [d for d in days if weekday is not None and d.weekday() == weekday]
    if by_number:
        picked = by_number[0]
        if weekday is not None and picked.weekday() != weekday:
            return None
        return picked
    if len(by_weekday) == 1:
        return by_weekday[0]
    return None


def _run_tesseract_tsv(image_bytes: bytes) -> str:
    proc = subprocess.run(
        ["tesseract", "stdin", "stdout", "-l", "rus", "--psm", "6", "tsv"],
        input=image_bytes,
        capture_output=True,
        check=True,
    )
    return proc.stdout.decode("utf-8", errors="replace")


async def _ocr_tsv(image_bytes: bytes) -> str:
    return await run_cpu_bound(_run_tesseract_tsv, image_bytes)


def _shklov_parse_grid_with_weekdays(tsv_text: str) -> list[tuple[int, int | None, str, str]]:
    """(day_of_month, weekday|None, start, end) by column x-position of tesseract TSV tokens."""
    tokens: list[tuple[int, int, int, str]] = []
    lines = tsv_text.splitlines()
    for line in lines[1:]:
        cols = line.split("\t")
        if len(cols) < 12:
            continue
        if cols[0] != "5":
            continue
        text = cols[11].strip()
        if not text:
            continue
        try:
            left = int(cols[6])
            top = int(cols[7])
            width = int(cols[8])
        except ValueError:
            continue
        tokens.append((left, top, width, text))

    headers = sorted(
        ((left + width / 2, top, int(text)) for left, top, width, text in tokens if _HEADER_DAY.fullmatch(text)),
        key=lambda item: item[0],
    )
    if not headers:
        return []
    centers = [c for c, _, _ in headers]
    days = [d for _, _, d in headers]
    weekdays: list[int | None] = [None] * len(headers)
    for left, top, width, text in tokens:
        wm = _WEEKDAY_TOKEN.match(text)
        if not wm:
            continue
        center = left + width / 2
        idx = min(range(len(centers)), key=lambda i: abs(centers[i] - center))
        if 0 <= top - headers[idx][1] <= _WEEKDAY_BELOW_PX:
            weekdays[idx] = _WEEKDAY_INDEX[wm.group(1).lower()]

    sessions: list[tuple[int, int | None, str, str]] = []
    for left, _top, width, text in tokens:
        tm = _OCR_TIME_TOKEN.match(text)
        if not tm:
            continue
        center = left + width / 2
        idx = min(range(len(centers)), key=lambda i: abs(centers[i] - center))
        start = _fmt(int(tm.group(1)), int(tm.group(2)))
        end = _fmt(int(tm.group(3)), int(tm.group(4)))
        sessions.append((days[idx], weekdays[idx], start, end))
    return sessions


def _shklov_parse_grid(tsv_text: str) -> list[tuple[int, str, str]]:
    """(day_of_month, start, end) — прежний вид без дня недели."""
    return [(day, start, end) for day, _wd, start, end in _shklov_parse_grid_with_weekdays(tsv_text)]


def _shklov_prices(html: str) -> tuple[int | None, int | None, int | None]:
    adult = child = rental_adult = None
    section: str | None = None
    for table in parse_tables(html):
        for row in table:
            if not row:
                continue
            if len(row) == 1:
                joined = row[0].upper()
                if "МАССОВОЕ КАТАНИЕ" in joined and "ВЗРОСЛ" in joined:
                    section = "adult"
                elif "МАССОВОЕ КАТАНИЕ" in joined and "ДЕТ" in joined:
                    section = "child"
                elif "ПРОКАТ" in joined:
                    section = "rental"
                continue
            if len(row) < 4:
                continue
            label = row[1].strip().upper()
            price = row[3]
            if section == "adult" and adult is None and label == "ДЛЯ ВЗРОСЛЫХ":
                adult = parse_price_to_minor(price, already_minor=False)
            elif section == "child" and child is None and "ДЛЯ ДЕТЕЙ ДО 14" in label:
                child = parse_price_to_minor(price, already_minor=False)
            elif section == "rental" and rental_adult is None and label == "ДЛЯ ВЗРОСЛЫХ":
                rental_adult = parse_price_to_minor(price, already_minor=False)
    return adult, child, rental_adult


class ShklovArenaParser(IceParser):
    parser_key = PARSER_KEY_SHKLOV_ARENA

    async def extract(self, job: ParserJob) -> Extraction:
        loaded = await _load_shklov_photo(job)
        if loaded is None:
            return Extraction(arena_id=job.arena_id, parser_key=self.parser_key, snapshot="", slots=[])
        image_bytes, filename, ref_date = loaded
        prices_html = await load_source_text(job, filename="uslugi.html", url_keys=("prices_url",))
        window = _shklov_week_window(filename, reference=ref_date)
        adult, child, rental = _shklov_prices(prices_html)
        tsv_text = await _ocr_tsv(image_bytes)
        age_note = "детский до 14 лет; прокат дет. 4.10, в каноне взр. 4.20"
        slots: list[ExtractedSlot] = []
        date_conflicts: list[str] = []
        for day_num, weekday, start, end in _shklov_parse_grid_with_weekdays(tsv_text):
            if window is not None:
                local_date = _shklov_resolve_date(day_num, weekday, window)
            else:
                local_date = _shklov_resolve_date_without_window(day_num, weekday, ref_date)
            if local_date is None:
                date_conflicts.append(f"{day_num} / weekday={weekday} / {start}-{end}")
                continue
            slots.append(
                ExtractedSlot(
                    local_date=local_date.isoformat(),
                    starts_at_local=start,
                    ends_at_local=end,
                    kind_raw="Массовое катание",
                    price_adult=adult,
                    price_child=child,
                    price_rental=rental,
                    age_note=age_note,
                )
            )
        if date_conflicts:
            _log.warning("shklov: слоты пропущены, число и день недели не сходятся: %s (%s)", date_conflicts, filename)
        return Extraction(
            arena_id=job.arena_id,
            parser_key=self.parser_key,
            snapshot={
                "photo_filename": filename,
                "prices": prices_html,
                "ocr_tsv": tsv_text,
                "date_conflicts": date_conflicts,
            },
            slots=slots,
        )


# --------------------------------------------------------------------------
# Гомельский ЛДС (arena_id 33) — weekly news post
# --------------------------------------------------------------------------

_GOMEL_POST_LINK = re.compile(r'<div class="title"><a href="([^"]+)">([^<]*)</a></div>', re.I)
_GOMEL_ITEM_DATE = re.compile(
    r'<i class="i-clock-gray"[^>]*></i>\s*(\d{1,2})\s+([а-яё]+)\s+(\d{4})',
    re.I,
)
_PUBLISHED_DATE = re.compile(r"i-clock-gray[^>]*></i>\s*(\d{1,2})\s+([а-яё]+)\s+(\d{4})", re.I)
_PUBLISHED_DATE_SHORT = re.compile(r"i-clock-gray[^>]*></i>\s*(\d{1,2})\s+([а-яё]+)'(\d{2})", re.I)
_GOMEL_DAY_LINE = re.compile(
    r"^(\d{1,2})\s+(января|февраля|марта|апреля|мая|июня|июля|августа|сентября|октября|ноября|декабря)"
    r"\s*\(([^)]*)\)\s*:\s*(.+)$",
    re.I,
)
_TIME_COLON = re.compile(r"(\d{1,2}):(\d{2})\s*-\s*(\d{1,2}):(\d{2})")


def _gomel_find_latest_post(index_html: str, title_contains: str) -> str | None:
    needle = title_contains.lower()
    best: tuple[date, str] | None = None
    for match in _GOMEL_POST_LINK.finditer(index_html):
        href, title = match.group(1), html_unescape_cell(match.group(2))
        if needle not in title.lower():
            continue
        tail = index_html[match.end() : match.end() + 500]
        dm = _GOMEL_ITEM_DATE.search(tail)
        found_date = date(2000, 1, 1)
        if dm:
            month = _MONTHS.get(dm.group(2).lower())
            if month is not None:
                found_date = date(int(dm.group(3)), month, int(dm.group(1)))
        if best is None or found_date > best[0]:
            best = (found_date, href)
    return best[1] if best else None


async def _load_gomel_post_html(job: ParserJob) -> str | None:
    fixture_dir = job.config.get("fixture_dir")
    if fixture_dir:
        filename = str(job.config.get("post_filename") or "news445332.html")
        return (Path(fixture_dir) / filename).read_text(encoding="utf-8")
    index_html = await fetch_http_text(str(job.config["news_index_url"]))
    href = _gomel_find_latest_post(
        index_html, str(job.config.get("title_contains") or "Расписание массовых катаний")
    )
    if not href:
        return None
    post_url = href if href.startswith("http") else "https://gomel.hockey.by" + href
    return await fetch_http_text(post_url)


def _gomel_publish_year(html: str) -> int | None:
    m = _PUBLISHED_DATE.search(html)
    if m:
        return int(m.group(3))
    m = _PUBLISHED_DATE_SHORT.search(html)
    return 2000 + int(m.group(3)) if m else None


def _gomel_schedule_region_lines(html: str) -> list[str]:
    start = html.find("Расписание массовых катаний")
    end = html.find("Справки по телефонам", start)
    region = html[start:end] if start >= 0 and end > start else html[start : start + 3000]
    return _detag_lines(region)


def _gomel_parse_lines(lines: list[str], *, year: int) -> list[tuple[date, str, str]]:
    slots: list[tuple[date, str, str]] = []
    for line in lines:
        m = _GOMEL_DAY_LINE.match(line)
        if not m:
            continue
        month = _MONTHS.get(m.group(2).lower())
        if month is None:
            continue
        local_date = date(year, month, int(m.group(1)))
        rest = m.group(4).rstrip(". ")
        for seg in rest.split(","):
            tm = _TIME_COLON.search(seg)
            if not tm:
                continue
            start_s = _fmt(int(tm.group(1)), int(tm.group(2)))
            end_s = _fmt(int(tm.group(3)), int(tm.group(4)))
            slots.append((local_date, start_s, end_s))
    return slots


def _gomel_prices(lines: list[str]) -> tuple[int | None, int | None, int | None]:
    joined = " ".join(lines)
    weekday_adult = weekend_adult = rental = None
    m = re.search(r"пн-чт\s*-\s*(\d+)\s*рубл", joined, re.I)
    if m:
        weekday_adult = parse_price_to_minor(m.group(1), already_minor=False)
    m = re.search(r"пт-вс\s*-\s*(\d+)\s*рубл", joined, re.I)
    if m:
        weekend_adult = parse_price_to_minor(m.group(1), already_minor=False)
    m = re.search(r"Прокат коньков:\s*(\d+)\s*рубл", joined, re.I)
    if m:
        rental = parse_price_to_minor(m.group(1), already_minor=False)
    return weekday_adult, weekend_adult, rental


class GomelLdsParser(IceParser):
    parser_key = PARSER_KEY_GOMEL_LDS

    async def extract(self, job: ParserJob) -> Extraction:
        html = await _load_gomel_post_html(job)
        if html is None:
            return Extraction(arena_id=job.arena_id, parser_key=self.parser_key, snapshot="", slots=[])
        year = _gomel_publish_year(html) or parser_reference_date(job.config).year
        lines = _gomel_schedule_region_lines(html)
        weekday_adult, weekend_adult, rental = _gomel_prices(lines)
        age_note = "детям до 10 лет вход после 21:00 запрещен"
        slots: list[ExtractedSlot] = []
        for local_date, start_s, end_s in _gomel_parse_lines(lines, year=year):
            weekend = local_date.weekday() >= 4  # site buckets пт-вс (Fri-Sun) as "weekend" price
            slots.append(
                ExtractedSlot(
                    local_date=local_date.isoformat(),
                    starts_at_local=start_s,
                    ends_at_local=end_s,
                    kind_raw="Массовое катание",
                    price_adult=weekend_adult if weekend else weekday_adult,
                    price_child=None,
                    price_rental=rental,
                    age_note=age_note,
                )
            )
        return Extraction(arena_id=job.arena_id, parser_key=self.parser_key, snapshot=html, slots=slots)


# ---------------------------------------------------------------------------
# zhodino-sdyushor (arena_id 20) — WordPress page with weekly <table> grids.
# Header row: "Понедельник 02.11.2026 г." ... ; body cells hold start times ("18.00").
# The body markup is broken (missing </tr>), so body cells are read as one flat
# stream after the header and mapped to columns by position (index % 7).
# Tables without a dated header (legend, opening hours) are skipped.
# ---------------------------------------------------------------------------

_ZHODINO_TABLE = re.compile(r"<table\b.*?</table>", re.S | re.I)
_ZHODINO_CELL = re.compile(r"<t[dh]\b[^>]*>(.*?)</t[dh]>", re.S | re.I)
_ZHODINO_DATE = re.compile(r"(\d{1,2})\.(\d{1,2})\.(\d{4})")
_ZHODINO_TIME = re.compile(r"\b(\d{1,2})[.:](\d{2})\b")
_ZHODINO_DURATION = re.compile(r"сеанс\s*:?\s*(\d{2,3})\s*мин", re.I)


def _zhodino_schedule(html: str) -> list[tuple[date, str]]:
    out: list[tuple[date, str]] = []
    for table in _ZHODINO_TABLE.findall(html):
        cells = [html_unescape_cell(c) for c in _ZHODINO_CELL.findall(table)]
        header: list[date] = []
        body_start = 0
        for idx, text in enumerate(cells):
            m = _ZHODINO_DATE.search(text)
            if not m:
                if header:
                    break
                continue
            try:
                header.append(date(int(m.group(3)), int(m.group(2)), int(m.group(1))))
            except ValueError:
                header = []
                break
            body_start = idx + 1
        if len(header) < 2:
            continue
        for idx, text in enumerate(cells[body_start:]):
            day = header[idx % len(header)]
            for hh, mm in _ZHODINO_TIME.findall(text):
                h, m_ = int(hh), int(mm)
                if h < 24 and m_ < 60:
                    out.append((day, _fmt(h, m_)))
    return sorted(set(out))


def _zhodino_prices(html: str) -> tuple[int | None, int | None, int | None, int | None]:
    """(adult, child, rental, duration_minutes) from the «цены» page."""
    adult = child = rental = None
    for row_html in re.findall(r"<tr\b.*?</tr>", html, re.S | re.I):
        cells = [html_unescape_cell(c) for c in _ZHODINO_CELL.findall(row_html)]
        if len(cells) < 2:
            continue
        label = cells[0].lower()
        if "абонемент" in label:
            continue
        if "сеанс массового катания" in label:
            adult = parse_price_to_minor(cells[1], already_minor=False)
            child = parse_price_to_minor(cells[2], already_minor=False) if len(cells) > 2 else None
        elif "прокат коньков" in label:
            rental = parse_price_to_minor(cells[1], already_minor=False)
    m = _ZHODINO_DURATION.search(html_unescape_cell(html))
    duration = int(m.group(1)) if m else None
    return adult, child, rental, duration


class ZhodinoSdyushorParser(IceParser):
    parser_key = PARSER_KEY_ZHODINO_SDYUSHOR

    async def extract(self, job: ParserJob) -> Extraction:
        schedule_html = await load_source_text(job, filename="raspisanie.html", url_keys=("schedule_url",))
        try:
            prices_html = await load_source_text(job, filename="ceny.html", url_keys=("prices_url",))
        except Exception:  # noqa: BLE001 — prices are optional, schedule still publishes
            _log.warning("zhodino: prices page unavailable", exc_info=True)
            prices_html = ""
        adult, child, rental, page_duration = _zhodino_prices(prices_html)
        duration = page_duration or int(job.config.get("default_duration_minutes") or 45)
        age_note = job.config.get("age_note")
        slots: list[ExtractedSlot] = []
        for local_date, start in _zhodino_schedule(schedule_html):
            h, m = (int(x) for x in start.split(":"))
            end = (datetime(2000, 1, 1, h, m) + timedelta(minutes=duration)).strftime("%H:%M")
            slots.append(
                ExtractedSlot(
                    local_date=local_date.isoformat(),
                    starts_at_local=start,
                    ends_at_local=end,
                    kind_raw="Массовое катание",
                    price_adult=adult,
                    price_child=child,
                    price_rental=rental,
                    session_label=None,
                    age_note=age_note,
                )
            )
        return Extraction(
            arena_id=job.arena_id,
            parser_key=self.parser_key,
            snapshot={"schedule": schedule_html, "prices": prices_html},
            slots=slots,
            schedule_basis=SCHEDULE_BASIS_LIVE,
        )
