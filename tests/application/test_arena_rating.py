"""Оценка катка: среднее, слова, карточка. Без оценок страница не меняется."""

from datetime import datetime, timezone
from decimal import Decimal

import pytest

from src.application.arena_rating import (
    clean_note,
    public_ice_note_text,
    public_name,
    ratings_view,
    ru_count,
    score_label,
    when_phrase,
)
from src.application.ice_going_ask import (
    ice_text,
    load_text,
    parse_callback,
    score_thanks_text,
)
from src.application.place_page import _b_hero, _b_rating_sheet


NOW = datetime(2026, 12, 7, 12, tzinfo=timezone.utc)


def test_labels_and_silence() -> None:
    assert ru_count(1, "оценка", "оценки", "оценок") == "1 оценка"
    assert ru_count(2, "оценка", "оценки", "оценок") == "2 оценки"
    assert ru_count(11, "оценка", "оценки", "оценок") == "11 оценок"
    assert ru_count(21, "оценка", "оценки", "оценок") == "21 оценка"
    assert score_label(Decimal("4.55")) == "4,6"
    assert clean_note("  лёд   ровный ") == "лёд ровный"
    assert clean_note("/start") is None
    assert clean_note("   ") is None
    assert public_ice_note_text("t.me/spam") is None
    assert public_ice_note_text("лед тебе понравился") == "лед тебе понравился"
    for blocked in (
        "ебаный персонал",
        "охуенно скользко",
        "заебись каток",
        "нахуй сюда",
        "похуй на очередь",
        "пиздецовый сервис",
        "полный пиздец на входе",
    ):
        assert public_ice_note_text(blocked) is None
    for safe in ("тебе", "себе", "ребёнок", "лебедь"):
        assert public_ice_note_text(f"лед {safe} понравился") == f"лед {safe} понравился"
    assert public_name("Саша Иванов") == "Саша"
    assert public_name("") == "Катающийся"
    assert when_phrase(datetime(2026, 12, 6, 18, tzinfo=timezone.utc), now=NOW) == "вчера"
    assert ratings_view([], now=NOW) is None
    assert ratings_view([{"ice_score": None, "ice_note": "текст"}], now=NOW) is None


def test_one_score_shows_and_empty_note_does_not() -> None:
    view = ratings_view(
        [{"ice_score": 4, "ice_note": "  ", "first_name": "Марина", "answered_at": NOW}],
        now=NOW,
    )
    assert view is not None
    assert view["score"] == "4,0"
    assert view["count_label"] == "1 оценка"
    assert view["notes"] == []
    assert view["bars"][1]["score"] == 4 and view["bars"][1]["n"] == 1 and view["bars"][1]["width"] == 100


def test_words_are_newest_first_and_escaped_on_the_page() -> None:
    view = ratings_view(
        [
            {
                "ice_score": 5,
                "ice_note": "ровный <script>",
                "first_name": "Саша",
                "answered_at": datetime(2026, 12, 7, 8, tzinfo=timezone.utc),
            },
            {
                "ice_score": 3,
                "ice_note": "ямы у борта",
                "first_name": "Илья",
                "answered_at": datetime(2026, 12, 1, 8, tzinfo=timezone.utc),
            },
        ],
        now=NOW,
    )
    assert view["score"] == "4,0"
    assert view["count_label"] == "2 оценки"
    assert view["notes"][0]["name"] == "Саша"
    assert view["notes"][0]["when"] == "сегодня"
    card = {"name": "Каток на Немиге", "ice_rating": view}
    hero = _b_hero(card)
    assert 'href="#bRateSheet"' in hero
    assert "4,0" in hero and "2 оценки" in hero
    sheet = _b_rating_sheet(card)
    assert sheet.count("<script>") == 1
    assert "&lt;script&gt;" in sheet
    assert "ямы у борта" in sheet
    assert _b_hero({"name": "Пустой"}) .count("b-rate") == 0
    assert _b_rating_sheet({"name": "Пустой"}) == ""


def test_bot_copy_has_no_skip_button() -> None:
    load = load_text(place="Каток на Немиге", when="вчера 19:15–20:00")
    assert "Сколько было народу?" in load
    assert "По твоему ответу кто-то выберет" in load
    assert "пропустить" not in load.lower()
    ice = ice_text()
    assert "А как лёд?" in ice and "1 · ямы" in ice and "5 · как стекло" in ice
    thanks = score_thanks_text(place="Каток на Немиге", score=4)
    assert "четвёрка" in thanks
    assert "Можно и не писать, ответ уже учтён" in thanks
    assert "пропустить" not in thanks.lower()
    assert parse_callback("ig:9:r4") == (9, "r4")
    assert parse_callback("ig:9:1") == (9, "1")
    assert parse_callback("ig:9:r9") is None


@pytest.mark.asyncio
async def test_visit_score_shows_before_the_optional_word(db_session) -> None:
    from sqlalchemy import text

    from src.application.arena_rating import public_ice_rating
    from src.application.ice_going_ask import (
        LOAD_PACKED,
        STATUS_ICE,
        STATUS_NOTE,
        answer_load,
        answer_score,
        answer_went,
        save_note,
    )
    from tests.api.test_ice_session_going import _client_row, _rink_and_session, _tid

    await db_session.execute(
        text(
            """
            CREATE TABLE IF NOT EXISTS ice_going_asks (
              id BIGSERIAL PRIMARY KEY,
              client_id INTEGER NOT NULL REFERENCES clients(id) ON DELETE CASCADE,
              ice_session_id INTEGER REFERENCES ice_sessions(id) ON DELETE SET NULL,
              arena_id INTEGER REFERENCES arenas(id) ON DELETE CASCADE,
              session_weekday SMALLINT,
              session_starts_hhmm VARCHAR(5),
              status VARCHAR(16) NOT NULL DEFAULT 'sent',
              went BOOLEAN,
              load_level SMALLINT,
              ice_score SMALLINT,
              ice_note VARCHAR(400),
              telegram_message_id BIGINT,
              note_prompt_message_id BIGINT,
              note_prompt_at TIMESTAMPTZ,
              sent_at TIMESTAMPTZ,
              answered_at TIMESTAMPTZ,
              created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
              CONSTRAINT uq_ice_going_asks_client_session UNIQUE (client_id, ice_session_id)
            )
            """
        )
    )
    for stmt in (
        "ALTER TABLE ice_going_asks ADD COLUMN IF NOT EXISTS arena_id INTEGER",
        "ALTER TABLE ice_going_asks ADD COLUMN IF NOT EXISTS ice_score SMALLINT",
        "ALTER TABLE ice_going_asks ADD COLUMN IF NOT EXISTS ice_note VARCHAR(400)",
        "ALTER TABLE ice_going_asks ADD COLUMN IF NOT EXISTS session_weekday SMALLINT",
        "ALTER TABLE ice_going_asks ADD COLUMN IF NOT EXISTS session_starts_hhmm VARCHAR(5)",
        "ALTER TABLE ice_going_asks ADD COLUMN IF NOT EXISTS note_prompt_message_id BIGINT",
        "ALTER TABLE ice_going_asks ADD COLUMN IF NOT EXISTS note_prompt_at TIMESTAMPTZ",
    ):
        await db_session.execute(text(stmt))
    await db_session.commit()

    tid = _tid()
    client_id = await _client_row(db_session, telegram_id=tid, name="Саша")
    arena_id, sid = await _rink_and_session(db_session)
    ask_id = int(
        (
            await db_session.execute(
                text(
                    """
                    INSERT INTO ice_going_asks (
                        client_id, ice_session_id, arena_id, session_weekday, session_starts_hhmm, status
                    )
                    SELECT :c, s.id, s.arena_id,
                           EXTRACT(ISODOW FROM s.local_date)::int - 1,
                           to_char(s.starts_at_local, 'HH24:MI'),
                           'sent'
                    FROM ice_sessions s WHERE s.id = :s
                    RETURNING id
                    """
                ),
                {"c": client_id, "s": sid},
            )
        ).scalar_one()
    )
    await db_session.commit()
    now = datetime.now(timezone.utc)
    went = await answer_went(db_session, ask_id, tid, went=True, now=now)
    assert went is not None and went["status"] == "load"
    loaded = await answer_load(db_session, ask_id, tid, level=LOAD_PACKED, now=now)
    assert loaded is not None and loaded["status"] == STATUS_ICE and loaded["load_level"] == LOAD_PACKED
    scored = await answer_score(db_session, ask_id, tid, score=4, now=now)
    assert scored is not None and scored["status"] == STATUS_NOTE
    early = await public_ice_rating(db_session, arena_id, now=now)
    assert early is not None and early["score"] == "4,0" and early["notes"] == []
    await db_session.execute(
        text("UPDATE ice_going_asks SET note_prompt_message_id = 9001 WHERE id = :id"),
        {"id": ask_id},
    )
    await db_session.commit()
    saved = await save_note(db_session, tid, "лёд ровный", now=now, reply_to_message_id=9001)
    assert saved.kind == "ok"
    late = await public_ice_rating(db_session, arena_id, now=now)
    assert late is not None
    assert late["notes"][0]["text"] == "лёд ровный"
    assert late["notes"][0]["name"] == "Саша"
    assert (await save_note(db_session, tid, "ещё слово", now=now)).kind == "skip"
