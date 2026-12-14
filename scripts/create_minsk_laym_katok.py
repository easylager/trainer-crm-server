"""Idempotent «Лайм-каток» (Минск, Manifest): catalog arena, winter point, manual_schedule_v1 job.

Does not touch other arenas. Default dry-run.

  PYTHONPATH=. python scripts/create_minsk_laym_katok.py
  PYTHONPATH=. python scripts/create_minsk_laym_katok.py --apply
  PYTHONPATH=. python scripts/create_minsk_laym_katok.py --apply --write-schedule-json
  PYTHONPATH=. python scripts/create_minsk_laym_katok.py --apply --publish-schedule --i-know-this-is-prod
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from scripts.laym_katok_schedule import (
    SCHEDULE_SOURCE,
    SEASON_END,
    SEASON_START,
    build_manual_schedule_spec,
    session_count,
)
from src.ingestion.manual_schedule_v1 import PARSER_KEY_MANUAL_SCHEDULE
from src.shared.config import Settings
from src.shared.ops_db_guard import (
    add_i_know_this_is_prod_argument,
    assert_database_url,
    warn_prod_ack,
)
from src.shared.winter_status import current_season, season_label

CITY_NAME = "Минск"
SLUG = "laym-katok"
ARENA_NAME = "Лайм-каток"
ARENA_ADDRESS = "ул. Кульман, 1/8, гастро-сквер «Манифест»"
ARENA_LAT = 53.918349
ARENA_LON = 27.583463
DISTRICT = "Центр"
PHONE = "+375293400540"
WEBSITE = "https://manifest.by/"
INSTAGRAM = "https://www.instagram.com/manifest.by/"
PROFILE_TIMEZONE = "Europe/Minsk"
JOB_CADENCE = "weekly"
SOURCE_KEY = "minsk-laym-katok-2026"
SCHEDULE_JSON = ROOT / "data" / "manual-schedules" / "minsk-laym-katok.json"

OPENING_HOURS = {
    "center_badge": "Синтетика",
    "weekly": {
        "mon": [["17:00", "22:00"]],
        "tue": [["17:00", "22:00"]],
        "wed": [["17:00", "22:00"]],
        "thu": [["17:00", "22:00"]],
        "fri": [["17:00", "22:00"]],
        "sat": [["12:15", "21:45"]],
        "sun": [["12:15", "21:45"]],
    },
}

VISIT_INFO = {
    "seats_total": 50,
    "tickets": {"mode": "free", "note": "Вход бесплатный"},
    "facts": {
        "warmth": {"state": "outdoor", "note": "Открытая площадка, синтетический лёд"},
    },
    "custom_facts": [
        {
            "icon": "info",
            "title": "Залог за прокат",
            "note": "20 BYN или телефон/ключи; возврат при сдаче коньков",
        },
    ],
}

SHORT_DESCRIPTION = (
    "Синтетический каток на гастро-сквере «Манифест»: бесплатный вход и прокат, "
    "сеансы по 30 минут, до 50 человек на льду."
)

HOURS_TEXT = (
    "Будни 17:00–22:00, выходные и праздники 12:15–21:45. "
    "Сеанс 30 мин, технический перерыв 15 мин."
)


@dataclass(frozen=True)
class LaymProvisionResult:
    city_id: int
    arena_id: int
    job_id: int | None
    created_arena: bool
    created_profile: bool
    created_job: bool
    updated_job: bool
    created_seasonal: bool
    sessions_in_spec: int


def _database_url() -> str:
    settings = Settings()
    url = settings.database_url_sync or settings.database_url
    if url.startswith("postgresql+asyncpg"):
        url = url.replace("postgresql+asyncpg", "postgresql+psycopg", 1)
    return url


def _find_city_id(session: Session) -> int | None:
    row = session.execute(
        text("SELECT id FROM cities WHERE name = :name AND country = 'BY' LIMIT 1"),
        {"name": CITY_NAME},
    ).fetchone()
    return int(row[0]) if row else None


def _find_arena_id(session: Session, city_id: int) -> int | None:
    row = session.execute(
        text(
            """
            SELECT p.arena_id
            FROM arena_profiles p
            JOIN arenas a ON a.id = p.arena_id
            WHERE a.city_id = :city_id AND p.slug = :slug
            LIMIT 1
            """
        ),
        {"city_id": city_id, "slug": SLUG},
    ).fetchone()
    return int(row[0]) if row else None


def _profile_payload() -> dict:
    return {
        "district": DISTRICT,
        "timezone": PROFILE_TIMEZONE,
        "phone": PHONE,
        "website_url": WEBSITE,
        "short_description": SHORT_DESCRIPTION,
        "opening_hours": json.dumps(OPENING_HOURS, ensure_ascii=False),
        "visit_info": json.dumps(VISIT_INFO, ensure_ascii=False),
        "amenities": json.dumps({"skate_rental": True}, ensure_ascii=False),
        "social_urls": json.dumps({"instagram": INSTAGRAM}, ensure_ascii=False),
    }


def apply_laym_katok(session: Session, *, now: datetime) -> LaymProvisionResult:
    created_arena = created_profile = created_job = created_seasonal = False
    updated_job = False
    job_id: int | None = None

    city_id = _find_city_id(session)
    if city_id is None:
        raise SystemExit(f"city {CITY_NAME!r} not found in DB — seed cities first")

    prof = _profile_payload()
    arena_id = _find_arena_id(session, city_id)
    if arena_id is None:
        arena_id = int(
            session.execute(
                text(
                    """
                    INSERT INTO arenas (city_id, name, address, latitude, longitude,
                                        venue_type, is_active, is_confirmed)
                    VALUES (:city_id, :name, :address, :lat, :lon, 'outdoor', true, true)
                    RETURNING id
                    """
                ),
                {
                    "city_id": city_id,
                    "name": ARENA_NAME,
                    "address": ARENA_ADDRESS,
                    "lat": ARENA_LAT,
                    "lon": ARENA_LON,
                },
            ).scalar_one()
        )
        created_arena = True
        session.execute(
            text(
                """
                INSERT INTO arena_profiles (
                    arena_id, city_id, slug, district, timezone, status,
                    phone, website_url, short_description, opening_hours, visit_info,
                    amenities, social_urls
                ) VALUES (
                    :aid, :city_id, :slug, :district, :timezone, 'published',
                    :phone, :website_url, :short_description,
                    CAST(:opening_hours AS jsonb), CAST(:visit_info AS jsonb),
                    CAST(:amenities AS jsonb), CAST(:social_urls AS jsonb)
                )
                """
            ),
            {"aid": arena_id, "city_id": city_id, "slug": SLUG, **prof},
        )
        created_profile = True
    else:
        session.execute(
            text(
                """
                UPDATE arena_profiles
                SET district = :district,
                    timezone = :timezone,
                    phone = :phone,
                    website_url = :website_url,
                    short_description = :short_description,
                    opening_hours = CAST(:opening_hours AS jsonb),
                    visit_info = CAST(:visit_info AS jsonb),
                    amenities = CAST(:amenities AS jsonb),
                    social_urls = CAST(:social_urls AS jsonb),
                    status = 'published'
                WHERE arena_id = :aid AND slug = :slug
                """
            ),
            {"aid": arena_id, "slug": SLUG, **prof},
        )
        session.execute(
            text(
                """
                UPDATE arenas
                SET name = :name, address = :address,
                    latitude = :lat, longitude = :lon, venue_type = 'outdoor',
                    is_active = true, is_confirmed = true
                WHERE id = :aid
                """
            ),
            {
                "aid": arena_id,
                "name": ARENA_NAME,
                "address": ARENA_ADDRESS,
                "lat": ARENA_LAT,
                "lon": ARENA_LON,
            },
        )

    season = current_season(now)
    row = session.execute(
        text("SELECT 1 FROM seasonal_rinks WHERE arena_id = :aid"),
        {"aid": arena_id},
    ).fetchone()
    if row is None:
        session.execute(
            text(
                """
                INSERT INTO seasonal_rinks (
                    arena_id, kind, operator, is_paid, often_hockey, geocode_precision,
                    source_key, name_source
                ) VALUES (
                    :aid, 'rink', :operator, false, false, 'house',
                    :source_key, 'admin'
                )
                """
            ),
            {"aid": arena_id, "operator": "Гастро-сквер «Манифест»", "source_key": SOURCE_KEY},
        )
        created_seasonal = True
    else:
        session.execute(
            text(
                """
                UPDATE seasonal_rinks
                SET kind = 'rink', is_paid = false, geocode_precision = 'house',
                    operator = :operator, source_key = COALESCE(source_key, :source_key)
                WHERE arena_id = :aid
                """
            ),
            {"aid": arena_id, "operator": "Гастро-сквер «Манифест»", "source_key": SOURCE_KEY},
        )

    session.execute(
        text(
            """
            INSERT INTO seasonal_rink_seasons (
                arena_id, season, state, state_source, hours_text, opening_hours, hours_known,
                hours_season, season_from, season_to, phone, source_url, source_kind, confidence
            ) VALUES (
                :aid, :season, 'flooded', 'import', :ht, CAST(:oh AS jsonb), true,
                :hs, :sf, :st, :phone, :url, 'admin', 'high'
            )
            ON CONFLICT (arena_id, season) DO UPDATE SET
                hours_text = EXCLUDED.hours_text,
                opening_hours = EXCLUDED.opening_hours,
                hours_known = EXCLUDED.hours_known,
                hours_season = EXCLUDED.hours_season,
                season_from = EXCLUDED.season_from,
                season_to = EXCLUDED.season_to,
                phone = EXCLUDED.phone,
                source_url = EXCLUDED.source_url,
                confidence = EXCLUDED.confidence,
                updated_at = now()
            """
        ),
        {
            "aid": arena_id,
            "season": season,
            "ht": HOURS_TEXT,
            "oh": json.dumps(OPENING_HOURS, ensure_ascii=False),
            "hs": season_label(season),
            "sf": SEASON_START.strftime("%m-%d"),
            "st": SEASON_END.strftime("%m-%d"),
            "phone": PHONE,
            "url": INSTAGRAM,
        },
    )

    job_row = session.execute(
        text(
            """
            SELECT id, parser_key FROM ice_parser_jobs
            WHERE arena_id = :aid AND parser_key = :parser_key
            """
        ),
        {"aid": arena_id, "parser_key": PARSER_KEY_MANUAL_SCHEDULE},
    ).fetchone()
    config_json = json.dumps({"kind": "public_skate", "timezone": PROFILE_TIMEZONE}, ensure_ascii=False)
    if job_row is None:
        other = session.execute(
            text("SELECT id, parser_key FROM ice_parser_jobs WHERE arena_id = :aid"),
            {"aid": arena_id},
        ).fetchone()
        if other is not None:
            raise SystemExit(
                f"arena_id={arena_id} already has ice_parser_jobs id={other[0]} "
                f"parser_key={other[1]} — refusing to add manual_schedule_v1"
            )
        job_id = int(
            session.execute(
                text(
                    """
                    INSERT INTO ice_parser_jobs (
                        arena_id, parser_key, is_enabled, cadence, next_run_at, config, notes
                    ) VALUES (
                        :arena_id, :parser_key, true, :cadence, :next_run_at,
                        CAST(:config AS jsonb), :notes
                    )
                    RETURNING id
                    """
                ),
                {
                    "arena_id": arena_id,
                    "parser_key": PARSER_KEY_MANUAL_SCHEDULE,
                    "cadence": JOB_CADENCE,
                    "next_run_at": now,
                    "config": config_json,
                    "notes": "Лайм-каток Manifest: hand schedule JSON",
                },
            ).scalar_one()
        )
        created_job = True
    else:
        job_id = int(job_row[0])
        session.execute(
            text(
                """
                UPDATE ice_parser_jobs
                SET is_enabled = true, cadence = :cadence, config = CAST(:config AS jsonb), notes = :notes
                WHERE id = :id AND parser_key = :parser_key
                """
            ),
            {
                "id": job_id,
                "parser_key": PARSER_KEY_MANUAL_SCHEDULE,
                "cadence": JOB_CADENCE,
                "config": config_json,
                "notes": "Лайм-каток Manifest: hand schedule JSON",
            },
        )
        updated_job = True

    return LaymProvisionResult(
        city_id=city_id,
        arena_id=arena_id,
        job_id=job_id,
        created_arena=created_arena,
        created_profile=created_profile,
        created_job=created_job,
        updated_job=updated_job,
        created_seasonal=created_seasonal,
        sessions_in_spec=session_count(),
    )


def _write_schedule_json(arena_id: int) -> Path:
    spec = build_manual_schedule_spec(arena_id)
    SCHEDULE_JSON.parent.mkdir(parents=True, exist_ok=True)
    SCHEDULE_JSON.write_text(
        json.dumps(spec, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return SCHEDULE_JSON


def provision(
    *,
    apply: bool,
    allow_prod: bool = False,
    write_schedule_json: bool = False,
    publish_schedule: bool = False,
) -> LaymProvisionResult:
    url = _database_url()
    assert_database_url(url, apply=apply, allow_prod=allow_prod)
    if allow_prod:
        warn_prod_ack()

    n = session_count()
    if not apply:
        print("Dry-run: would ensure Лайм-каток (catalog + winter + manual_schedule_v1).")
        print(f"  city: {CITY_NAME}, slug={SLUG}")
        print(f"  season: {SEASON_START} … {SEASON_END}, sessions in spec: {n}")
        print(f"  phone: {PHONE}, source: {SCHEDULE_SOURCE[:80]}…")
        return LaymProvisionResult(
            city_id=0,
            arena_id=0,
            job_id=None,
            created_arena=False,
            created_profile=False,
            created_job=False,
            updated_job=False,
            created_seasonal=False,
            sessions_in_spec=n,
        )

    engine = create_engine(url)
    now = datetime.now(timezone.utc)
    with Session(engine) as session:
        result = apply_laym_katok(session, now=now)
        session.commit()

    print(
        f"Result: city_id={result.city_id} arena_id={result.arena_id} job_id={result.job_id} "
        f"created_arena={result.created_arena} seasonal={result.created_seasonal} "
        f"sessions={result.sessions_in_spec}"
    )

    if write_schedule_json or publish_schedule:
        path = _write_schedule_json(result.arena_id)
        print(f"Wrote {path}")

    if publish_schedule:
        from src.application.manual_schedule_publish import publish_spec

        spec = build_manual_schedule_spec(result.arena_id)

        async def _run() -> None:
            for r in await publish_spec(spec):
                print(
                    f"publish arena_id={r.arena_id} status={r.status} published={r.slot_count} "
                    f"dropped={r.slots_dropped} code={r.error_code or ''}"
                )

        asyncio.run(_run())

    return result


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    parser.add_argument(
        "--write-schedule-json",
        action="store_true",
        help="after --apply, write data/manual-schedules/minsk-laym-katok.json",
    )
    parser.add_argument(
        "--publish-schedule",
        action="store_true",
        help="after provision, publish sessions via manual_schedule_v1 (needs --apply)",
    )
    add_i_know_this_is_prod_argument(parser)
    args = parser.parse_args()
    if args.publish_schedule and not args.apply:
        raise SystemExit("--publish-schedule requires --apply")
    provision(
        apply=args.apply,
        allow_prod=args.i_know_this_is_prod,
        write_schedule_json=args.write_schedule_json,
        publish_schedule=args.publish_schedule,
    )


if __name__ == "__main__":
    main()
