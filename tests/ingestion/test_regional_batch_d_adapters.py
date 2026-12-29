"""Batch D regional parser adapters (arenas 38/19/42/33). Extract only, fixture-driven."""
from __future__ import annotations

import json
from datetime import date, datetime, time, timezone
from pathlib import Path

import pytest

from src.ingestion.adapters_regional_batch_d import (
    BobruiskArenaParser,
    GomelLdsParser,
    MolodechnoSrcParser,
    ShklovArenaParser,
    SoligorskSzkParser,
    _bobruisk_schedule_slots,
    _gomel_find_latest_post,
    _molodechno_schedule_slots,
    _shklov_find_latest_post,
)
from src.shared.schedule_basis import SCHEDULE_BASIS_LIVE
from src.ingestion.normalize import IceSessionNormalizer
from src.ingestion.seed_config_regional_batch_d import (
    BOBRUISK_ARENA_CONFIG,
    GOMEL_LDS_CONFIG,
    MOLODECHNO_SRC_CONFIG,
    PARSER_KEY_BOBRUISK_ARENA,
    PARSER_KEY_GOMEL_LDS,
    PARSER_KEY_MOLODECHNO_SRC,
    PARSER_KEY_SHKLOV_ARENA,
    PARSER_KEY_SOLIGORSK_SZK,
    SHKLOV_ARENA_CONFIG,
    SOLIGORSK_SZK_CONFIG,
)
from src.ingestion.types import ParserJob
from src.ingestion.validate import IceSessionValidator
from tests.ingestion.tesseract_util import skip_unless_tesseract_rus

ROOT = Path(__file__).resolve().parents[2]
_FIXTURES = ROOT / "data/fixtures"
_NOW = datetime(2026, 8, 20, tzinfo=timezone.utc)


def _job(*, arena_id: int, parser_key: str, config: dict, job_id: int) -> ParserJob:
    return ParserJob(
        id=job_id,
        arena_id=arena_id,
        parser_key=parser_key,
        is_enabled=True,
        cadence="daily",
        next_run_at=_NOW,
        last_run_at=None,
        config=config,
    )


def _bobruisk_job() -> ParserJob:
    cfg = dict(BOBRUISK_ARENA_CONFIG)
    cfg["fixture_dir"] = str(_FIXTURES / "bobruisk-arena")
    cfg["run_year"] = 2026
    return _job(arena_id=38, parser_key=PARSER_KEY_BOBRUISK_ARENA, config=cfg, job_id=101)


def _soligorsk_job() -> ParserJob:
    cfg = dict(SOLIGORSK_SZK_CONFIG)
    cfg["fixture_dir"] = str(_FIXTURES / "soligorsk-szk")
    cfg["run_year"] = 2026
    return _job(arena_id=19, parser_key=PARSER_KEY_SOLIGORSK_SZK, config=cfg, job_id=102)


def _molodechno_job(**config_overrides) -> ParserJob:
    cfg = dict(MOLODECHNO_SRC_CONFIG)
    cfg["fixture_dir"] = str(_FIXTURES / "molodechno-src")
    cfg["run_date"] = "2026-10-22"
    cfg.update(config_overrides)
    return _job(arena_id=18, parser_key=PARSER_KEY_MOLODECHNO_SRC, config=cfg, job_id=105)


def _shklov_job() -> ParserJob:
    cfg = dict(SHKLOV_ARENA_CONFIG)
    cfg["fixture_dir"] = str(_FIXTURES / "shklov-arena")
    return _job(arena_id=42, parser_key=PARSER_KEY_SHKLOV_ARENA, config=cfg, job_id=103)


def _gomel_job() -> ParserJob:
    cfg = dict(GOMEL_LDS_CONFIG)
    cfg["fixture_dir"] = str(_FIXTURES / "gomel-lds")
    return _job(arena_id=33, parser_key=PARSER_KEY_GOMEL_LDS, config=cfg, job_id=104)


def _validated(extraction, job):
    return IceSessionValidator().validate(IceSessionNormalizer().normalize(extraction, job, now=_NOW))


def test_gomel_find_latest_post_parses_four_digit_year_dates() -> None:
    index_html = (_FIXTURES / "gomel-lds/news-index.html").read_text(encoding="utf-8")
    href = _gomel_find_latest_post(index_html, "Расписание массовых катаний")
    assert href == "/news/sobytie/news445332.html"


def test_bobruisk_modern_schedule_page_extracts_public_skate_slots() -> None:
    html = (_FIXTURES / "bobruisk-arena/ice-rink-schedule.html").read_text(encoding="utf-8")
    slots = _bobruisk_schedule_slots(html, reference=date(2026, 7, 1))
    assert slots
    assert all("массовое катание" not in start for _, start, _ in slots)
    sun27 = [s for s in slots if s[0] == date(2026, 9, 27)]
    assert {(start, end) for _, start, end in sun27} == {
        ("18:00", "18:45"),
        ("19:15", "20:00"),
        ("20:30", "21:15"),
    }


@pytest.mark.asyncio
async def test_bobruisk_arena_matches_expected_fixture() -> None:
    expected = json.loads((_FIXTURES / "bobruisk-arena/expected.json").read_text(encoding="utf-8"))
    job = _bobruisk_job()
    extraction = await BobruiskArenaParser().extract(job)
    slots = _validated(extraction, job)

    assert len(slots) == len(expected["sessions"]) == 15
    assert all(slot.kind == "public_skate" for slot in slots)
    assert all(slot.price_child_minor == slot.price_adult_minor for slot in slots)

    by_key = {(s.local_date, s.starts_at_local.strftime("%H:%M")): s for s in slots}
    for gold in expected["sessions"]:
        hit = by_key[(date.fromisoformat(gold["local_date"]), gold["starts_at_local"])]
        assert hit.ends_at_local.strftime("%H:%M") == gold["ends_at_local"]
        assert hit.price_adult_minor == gold["price_adult_minor"]
        assert hit.price_rental_minor == gold["price_rental_minor"]

    # weekend row: Saturday 12 Sept has no header in the source (SPEC gotcha) — must not be dropped
    sat12 = [s for s in slots if s.local_date == date(2026, 9, 12)]
    assert {s.starts_at_local for s in sat12} == {time(19, 15), time(20, 30), time(21, 45)}
    assert all(s.price_adult_minor == 700 for s in sat12)  # weekend price, not weekday 550


@pytest.mark.asyncio
async def test_molodechno_src_matches_expected_fixture() -> None:
    expected = json.loads((_FIXTURES / "molodechno-src/expected.json").read_text(encoding="utf-8"))
    job = _molodechno_job()
    extraction = await MolodechnoSrcParser().extract(job)
    assert extraction.schedule_basis == SCHEDULE_BASIS_LIVE
    slots = _validated(extraction, job)

    assert len(slots) == len(expected["sessions"]) == 6
    assert all(slot.kind == "public_skate" for slot in slots)
    assert all(slot.schedule_basis == SCHEDULE_BASIS_LIVE for slot in slots)
    assert all(slot.age_note == "детский до 14 лет" for slot in slots)

    by_key = {(s.local_date, s.starts_at_local.strftime("%H:%M")): s for s in slots}
    for gold in expected["sessions"]:
        hit = by_key[(date.fromisoformat(gold["local_date"]), gold["starts_at_local"])]
        assert hit.ends_at_local.strftime("%H:%M") == gold["ends_at_local"]
        assert hit.price_adult_minor == gold["price_adult_minor"]
        assert hit.price_child_minor == gold["price_child_minor"]
        assert hit.price_rental_minor is None


def test_molodechno_accepts_date_without_trailing_dot() -> None:
    html = """
    <p><strong>Сеансы массового катания:</strong></p>
    <p><strong>24.10. в 14:15, 16:00</strong></p>
    <p><strong>25.10 в 13:15, 15:00</strong></p>
    """
    got = _molodechno_schedule_slots(html, reference=date(2026, 10, 22), duration_minutes=45)
    assert {(d.isoformat(), start, end) for d, start, end in got} == {
        ("2026-10-24", "14:15", "15:00"),
        ("2026-10-24", "16:00", "16:45"),
        ("2026-10-25", "13:15", "14:00"),
        ("2026-10-25", "15:00", "15:45"),
    }


def test_molodechno_year_rollover_december_to_january() -> None:
    html = """
    <p><strong>Сеансы массового катания:</strong></p>
    <p><strong>30.12. в 18:00</strong></p>
    <p><strong>02.01. в 19:00</strong></p>
    """
    reference = date(2026, 12, 29)
    got = _molodechno_schedule_slots(html, reference=reference, duration_minutes=45)
    assert {d.isoformat() for d, _, _ in got} == {"2026-12-30", "2027-01-02"}


@pytest.mark.asyncio
async def test_molodechno_src_empty_when_no_schedule_lines(tmp_path: Path) -> None:
    (tmp_path / "ledovaya-arena.html").write_text(
        "<html><body><p>Сеансы массового катания:</p><p>Телефон для справок</p></body></html>",
        encoding="utf-8",
    )
    cfg = dict(MOLODECHNO_SRC_CONFIG)
    cfg["fixture_dir"] = str(tmp_path)
    job = _job(arena_id=18, parser_key=PARSER_KEY_MOLODECHNO_SRC, config=cfg, job_id=106)
    extraction = await MolodechnoSrcParser().extract(job)
    assert extraction.slots == []


@pytest.mark.asyncio
async def test_soligorsk_szk_matches_expected_fixture_and_handles_midnight_crossing() -> None:
    expected = json.loads((_FIXTURES / "soligorsk-szk/expected.json").read_text(encoding="utf-8"))
    job = _soligorsk_job()
    extraction = await SoligorskSzkParser().extract(job)
    slots = _validated(extraction, job)

    assert len(slots) == len(expected["sessions"]) == 11
    assert all(slot.kind == "public_skate" for slot in slots)
    assert all(slot.age_note == "детский до 16 лет" for slot in slots)

    by_key = {(s.local_date, s.starts_at_local.strftime("%H:%M")): s for s in slots}
    for gold in expected["sessions"]:
        hit = by_key[(date.fromisoformat(gold["local_date"]), gold["starts_at_local"])]
        assert hit.ends_at_local.strftime("%H:%M") == gold["ends_at_local"]
        assert hit.price_adult_minor == gold["price_adult_minor"]
        assert hit.price_child_minor == gold["price_child_minor"]
        assert hit.price_rental_minor == gold["price_rental_minor"]
        assert hit.session_label == gold["session_label"]

    # AC: 23:00-00:00 night session — must not be dropped or mis-dated across midnight.
    night = by_key[(date(2026, 9, 5), "23:00")]
    assert night.local_date == date(2026, 9, 5)
    assert night.ends_at_local == time(0, 0)
    assert night.session_label == "Рок-хиты"
    assert (night.ends_at_utc - night.starts_at_utc).total_seconds() == 3600


@pytest.mark.asyncio
async def test_soligorsk_szk_multi_day_single_h3_layout_2026_10_06(tmp_path: Path) -> None:
    """С октября 2026 szk.by держит все дни в одном <h3>, разделённых <br> (live-снимок 2026-10-06)."""
    (tmp_path / "massovoe-katanie.html").write_bytes(
        (_FIXTURES / "soligorsk-szk/massovoe-katanie-2026-10-06.html").read_bytes()
    )
    cfg = dict(SOLIGORSK_SZK_CONFIG)
    cfg["fixture_dir"] = str(tmp_path)
    cfg["run_date"] = "2026-10-06"
    extraction = await SoligorskSzkParser().extract(
        _job(arena_id=19, parser_key=PARSER_KEY_SOLIGORSK_SZK, config=cfg, job_id=104)
    )
    got = sorted((s.local_date, s.starts_at_local, s.ends_at_local) for s in extraction.slots)
    assert got == [
        ("2026-10-06", "21:00", "21:45"),
        ("2026-10-07", "21:00", "21:45"),
        ("2026-10-08", "21:00", "21:45"),
        ("2026-10-09", "21:00", "21:45"),
        ("2026-10-10", "16:00", "16:45"),
        ("2026-10-10", "21:00", "21:45"),
        ("2026-10-11", "15:00", "15:45"),
        ("2026-10-11", "21:00", "21:45"),
    ]
    assert all(s.price_adult == 660 and s.price_child == 500 for s in extraction.slots)


@pytest.mark.asyncio
async def test_shklov_arena_ocr_matches_expected_fixture() -> None:
    skip_unless_tesseract_rus()
    expected = json.loads((_FIXTURES / "shklov-arena/expected.json").read_text(encoding="utf-8"))
    job = _shklov_job()
    extraction = await ShklovArenaParser().extract(job)
    slots = _validated(extraction, job)

    assert len(slots) == len(expected["sessions"]) == 16
    assert all(slot.kind == "public_skate" for slot in slots)
    assert all(slot.price_adult_minor == 510 for slot in slots)
    assert all(slot.price_child_minor == 420 for slot in slots)
    assert all(slot.price_rental_minor == 420 for slot in slots)

    by_key = {(s.local_date, s.starts_at_local.strftime("%H:%M")): s for s in slots}
    for gold in expected["sessions"]:
        hit = by_key[(date.fromisoformat(gold["local_date"]), gold["starts_at_local"])]
        assert hit.ends_at_local.strftime("%H:%M") == gold["ends_at_local"]

    # Monday 31 Aug is not on the poster — must not be invented.
    assert all(s.local_date != date(2026, 8, 31) for s in slots)
    # Sat/Sun get the 4-session grid, weekdays only 2.
    sat = [s for s in slots if s.local_date == date(2026, 9, 5)]
    assert len(sat) == 4


def test_gomel_find_latest_post_missing_returns_none() -> None:
    html = '<div class="title"><a href="/news/sobytie/news999.html">Кубок Салея</a></div>'
    assert _gomel_find_latest_post(html, "Расписание массовых катаний") is None


def test_shklov_find_latest_post_absent_on_home_fixture() -> None:
    html = (_FIXTURES / "shklov-arena/home-no-schedule.html").read_text(encoding="utf-8")
    assert _shklov_find_latest_post(html, "массового катания") is None


@pytest.mark.asyncio
async def test_shklov_returns_empty_when_no_schedule_post(monkeypatch) -> None:
    html = (_FIXTURES / "shklov-arena/home-no-schedule.html").read_text(encoding="utf-8")

    async def _fake_index(_job):
        return html

    monkeypatch.setattr(
        "src.ingestion.adapters_regional_batch_d._fetch_shklov_index_html",
        _fake_index,
    )
    job = _job(arena_id=42, parser_key=PARSER_KEY_SHKLOV_ARENA, config=dict(SHKLOV_ARENA_CONFIG), job_id=203)
    extraction = await ShklovArenaParser().extract(job)
    assert extraction.slots == []


@pytest.mark.asyncio
async def test_gomel_lds_matches_expected_fixture() -> None:
    expected = json.loads((_FIXTURES / "gomel-lds/expected.json").read_text(encoding="utf-8"))
    job = _gomel_job()
    extraction = await GomelLdsParser().extract(job)
    slots = _validated(extraction, job)

    assert len(slots) == len(expected["sessions"]) == 7
    assert all(slot.kind == "public_skate" for slot in slots)
    assert all(slot.price_child_minor == slot.price_adult_minor for slot in slots)
    assert all(slot.price_rental_minor == 500 for slot in slots)
    assert all(slot.age_note == "детям до 10 лет вход после 21:00 запрещен" for slot in slots)

    by_key = {(s.local_date, s.starts_at_local.strftime("%H:%M")): s for s in slots}
    for gold in expected["sessions"]:
        hit = by_key[(date.fromisoformat(gold["local_date"]), gold["starts_at_local"])]
        assert hit.ends_at_local.strftime("%H:%M") == gold["ends_at_local"]
        assert hit.price_adult_minor == gold["price_adult_minor"]

    # Friday counts toward the weekend (пт-вс) price bucket on this site.
    fri = by_key[(date(2026, 9, 4), "20:00")]
    assert fri.price_adult_minor == 1200
    thu = by_key[(date(2026, 9, 3), "19:00")]
    assert thu.price_adult_minor == 1000


def test_shklov_resolve_date_fixes_typo_by_weekday_and_rejects_conflicts() -> None:
    from src.ingestion.adapters_regional_batch_d import _shklov_resolve_date, _shklov_week_window

    window = _shklov_week_window("19.10-25.10.2026.jpg")
    assert window == (date(2026, 10, 19), date(2026, 10, 25))
    # «15 октября (четверг)» — опечатка, 15-го нет в неделе; четверг этой недели — 22-е.
    assert _shklov_resolve_date(15, 3, window) == date(2026, 10, 22)
    assert _shklov_resolve_date(20, 1, window) == date(2026, 10, 20)
    # число есть в неделе, но день недели другой — не угадываем.
    assert _shklov_resolve_date(21, 4, window) is None
    # без дня недели опечатку не вылечить, слот не публикуем.
    assert _shklov_resolve_date(15, None, window) is None


def test_shklov_week_window_across_month_and_year_boundaries() -> None:
    from src.ingestion.adapters_regional_batch_d import _shklov_resolve_date, _shklov_week_window

    window = _shklov_week_window("26.10-01.11.2026.jpg")
    assert window == (date(2026, 10, 26), date(2026, 11, 1))
    assert _shklov_resolve_date(28, 2, window) == date(2026, 10, 28)
    assert _shklov_resolve_date(1, 6, window) == date(2026, 11, 1)
    assert _shklov_week_window("28.12-03.01.2027.jpg") == (date(2026, 12, 28), date(2027, 1, 3))


def test_shklov_takes_png_poster_with_short_week_name() -> None:
    """16.11.2026 клуб выложил «16-22.11.2026.png»: парсер искал только .jpg и полный «16.11-22.11»."""
    from src.ingestion.adapters_regional_batch_d import _shklov_find_image_url, _shklov_week_window

    post = (
        '<img fetchpriority="high" class="size-full wp-image-2204 aligncenter" '
        'src="http://sportshklov.by/wp-content/uploads/2026/11/16-22.11.2026.png" alt="" width="1041">'
    )
    assert _shklov_find_image_url(post) == "http://sportshklov.by/wp-content/uploads/2026/11/16-22.11.2026.png"
    assert _shklov_week_window("16-22.11.2026.png") == (date(2026, 11, 16), date(2026, 11, 22))


@pytest.mark.asyncio
async def test_shklov_real_photo_with_typo_gets_corrected_dates() -> None:
    skip_unless_tesseract_rus()
    config = dict(SHKLOV_ARENA_CONFIG)
    config["photo_filename"] = "19.10-25.10.2026.jpg"
    job = ParserJob(
        id=1, arena_id=42, parser_key=PARSER_KEY_SHKLOV_ARENA, is_enabled=True, cadence="daily",
        next_run_at=None, last_run_at=None, config={**config, "fixture_dir": str(_FIXTURES / "shklov-arena")},
    )
    extraction = await ShklovArenaParser().extract(job)
    got = sorted((s.local_date, s.starts_at_local) for s in extraction.slots)
    assert got == [("2026-10-20", "14:00"), ("2026-10-21", "14:15"), ("2026-10-22", "13:30")]
    assert extraction.snapshot["date_conflicts"] == []

def test_shklov_find_latest_post_matches_singular_and_plural_mass_skate() -> None:
    plural_index = (
        '<h2 class="entry-title">'
        '<a href="https://sportshklov.by/2026/12/29/raspisanie-massovyh-katanij-28-dekabrya-03-yanvarya/">'
        "Расписание массовых катаний 28 декабря &#8212; 03 января</a></h2>"
    )
    singular_index = (
        '<h2 class="entry-title">'
        '<a href="https://sportshklov.by/2026/10/19/raspisanie-massovogo-kataniya/">'
        "Расписание массового катания 19-25 октября</a></h2>"
    )
    assert (
        _shklov_find_latest_post(plural_index, "массового катания")
        == "https://sportshklov.by/2026/12/29/raspisanie-massovyh-katanij-28-dekabrya-03-yanvarya/"
    )
    assert (
        _shklov_find_latest_post(singular_index, "массовых катаний")
        == "https://sportshklov.by/2026/10/19/raspisanie-massovogo-kataniya/"
    )
    assert (
        _shklov_find_latest_post(plural_index, "катани")
        == "https://sportshklov.by/2026/12/29/raspisanie-massovyh-katanij-28-dekabrya-03-yanvarya/"
    )


def test_shklov_find_latest_post_with_stem_config_skips_figure_skating() -> None:
    mass_href = "https://sportshklov.by/2026/12/29/raspisanie-massovyh-katanij-28-dekabrya-03-yanvarya/"
    index = (
        '<h2 class="entry-title">'
        '<a href="https://sportshklov.by/2026/12/30/raspisanie-zanyatij-po-figurnomu-kataniyu/">'
        "Расписание занятий по фигурному катанию</a></h2>"
        '<h2 class="entry-title">'
        f'<a href="{mass_href}">Расписание массовых катаний 28 декабря &#8212; 03 января</a></h2>'
    )
    for needle in ("катани", "катания", "массового катания", "массовых катаний", None):
        assert _shklov_find_latest_post(index, needle) == mass_href
    figure_only = (
        '<h2 class="entry-title">'
        '<a href="https://sportshklov.by/2026/12/30/raspisanie-zanyatij-po-figurnomu-kataniyu/">'
        "Расписание занятий по фигурному катанию</a></h2>"
    )
    assert _shklov_find_latest_post(figure_only, "катани") is None


def test_shklov_week_window_without_year_infers_new_year_from_post_date() -> None:
    from src.ingestion.adapters_regional_batch_d import (
        _shklov_post_reference_date,
        _shklov_resolve_date_without_window,
        _shklov_week_window,
    )

    ref_dec = _shklov_post_reference_date(
        "https://sportshklov.by/2026/12/29/raspisanie-massovyh-katanij-28-dekabrya-03-yanvarya/",
        "",
        "http://sportshklov.by/wp-content/uploads/2026/12/28.12-03.01.jpg",
        date(2026, 12, 29),
    )
    assert ref_dec == date(2026, 12, 29)
    assert _shklov_week_window("28.12-03.01.jpg", reference=ref_dec) == (date(2026, 12, 28), date(2027, 1, 3))
    assert _shklov_week_window("28.12-03.01.jpg", reference=date(2027, 1, 2)) == (date(2026, 12, 28), date(2027, 1, 3))
    assert _shklov_week_window("04.01-10.01.jpg", reference=date(2026, 12, 30)) == (date(2027, 1, 4), date(2027, 1, 10))
    assert _shklov_resolve_date_without_window(30, 2, date(2026, 12, 29)) == date(2026, 12, 30)
    assert _shklov_resolve_date_without_window(1, 4, date(2026, 12, 29)) == date(2027, 1, 1)
    assert _shklov_resolve_date_without_window(3, 6, date(2026, 12, 29)) == date(2027, 1, 3)


@pytest.mark.asyncio
async def test_shklov_extract_new_year_poster_without_year_in_filename(monkeypatch) -> None:
    index_html = (
        '<h2 class="entry-title">'
        '<a href="https://sportshklov.by/2026/12/29/raspisanie-massovyh-katanij-28-dekabrya-03-yanvarya/">'
        "Расписание массовых катаний 28 декабря &#8212; 03 января</a></h2>"
    )
    post_html = (
        '<img class="size-full aligncenter" '
        'src="http://sportshklov.by/wp-content/uploads/2026/12/28.12-03.01.jpg">'
    )
    prices_html = (_FIXTURES / "shklov-arena/uslugi.html").read_text(encoding="utf-8")

    def _tok(left: int, top: int, text: str) -> str:
        return f"5\t1\t1\t1\t1\t1\t{left}\t{top}\t40\t20\t95\t{text}"

    tsv_lines = [
        "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext",
        _tok(100, 100, "30"), _tok(100, 140, "среда"), _tok(100, 200, "13:30-14:15"), _tok(100, 240, "15:00-15:45"),
        _tok(250, 100, "31"), _tok(250, 140, "четверг"), _tok(250, 200, "13:30-14:15"), _tok(250, 240, "15:00-15:45"),
        _tok(400, 100, "1"), _tok(400, 140, "пятница"), _tok(400, 200, "13:30-14:15"), _tok(400, 240, "17:45-18:30"),
        _tok(550, 100, "2"), _tok(550, 140, "суббота"), _tok(550, 200, "19:15-20:00"),
        _tok(700, 100, "3"), _tok(700, 140, "воскресенье"), _tok(700, 200, "20:30-21:15"),
    ]
    fake_tsv = "\n".join(tsv_lines)

    async def _fake_fetch_text(url: str) -> str:
        if "category/raspisania" in url:
            return index_html
        if "raspisanie-massovyh-katanij" in url:
            return post_html
        if "uslugi" in url:
            return prices_html
        raise AssertionError(f"unexpected url: {url}")

    async def _fake_fetch_bytes(_url: str) -> bytes:
        return b"fake-jpeg"

    async def _fake_ocr(_img: bytes) -> str:
        return fake_tsv

    monkeypatch.setattr("src.ingestion.adapters_regional_batch_d.fetch_http_text", _fake_fetch_text)
    monkeypatch.setattr("src.ingestion.source_io.fetch_http_text", _fake_fetch_text)
    monkeypatch.setattr("src.ingestion.adapters_regional_batch_d._fetch_bytes", _fake_fetch_bytes)
    monkeypatch.setattr("src.ingestion.adapters_regional_batch_d._ocr_tsv", _fake_ocr)

    cfg = dict(SHKLOV_ARENA_CONFIG)
    cfg["title_contains"] = "массового катания"
    job = _job(arena_id=42, parser_key=PARSER_KEY_SHKLOV_ARENA, config=cfg, job_id=204)
    extraction = await ShklovArenaParser().extract(job)
    got = sorted((s.local_date, s.starts_at_local) for s in extraction.slots)
    assert got == [
        ("2026-12-30", "13:30"),
        ("2026-12-30", "15:00"),
        ("2026-12-31", "13:30"),
        ("2026-12-31", "15:00"),
        ("2027-01-01", "13:30"),
        ("2027-01-01", "17:45"),
        ("2027-01-02", "19:15"),
        ("2027-01-03", "20:30"),
    ]
    assert extraction.snapshot["date_conflicts"] == []
