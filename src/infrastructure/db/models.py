"""
DB models. One source of truth for schema; Alembic migrations follow these.
"""
from datetime import date, datetime, time
from typing import Optional

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Column,
    Date,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    SmallInteger,
    String,
    Table,
    Text,
    Time,
    UniqueConstraint,
    Boolean,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


# Lifecycle of the ACCOUNT. Public catalog membership is CATALOG_STATE_PUBLISHED
# (see below) — `status` no longer answers "is this trainer listed?" and an
# incomplete card no longer demotes the account (TASK-140, migration 0206).
TRAINER_STATUS_PENDING_PROFILE = "pending_profile"
TRAINER_STATUS_PENDING_CONTRACT = "pending_contract"
TRAINER_STATUS_PENDING_PAYMENT = "pending_payment"
TRAINER_STATUS_ACTIVE = "active"
TRAINER_STATUS_DEACTIVATED = "deactivated"

TRAINER_STATUSES = (
    TRAINER_STATUS_PENDING_PROFILE,
    TRAINER_STATUS_PENDING_CONTRACT,
    TRAINER_STATUS_PENDING_PAYMENT,
    TRAINER_STATUS_ACTIVE,
    TRAINER_STATUS_DEACTIVATED,
)

# Public catalog card state — the single source of truth for "is this trainer listed?".
# Defined in ``src.shared.catalog_visibility`` so application code and these models agree
# without either importing the other; re-exported here because most callers already import
# trainer constants from this module. Only
# ``src.application.trainer_catalog_state.set_catalog_state`` writes the column, and every
# write emits a ``trainer_catalog_events`` row — a card cannot leave the catalog without a
# reason and an author (TASK-140).
from src.shared.catalog_visibility import (  # noqa: E402  (re-export, kept next to statuses)
    CATALOG_ACTOR_API,
    CATALOG_ACTOR_MODERATOR,
    CATALOG_ACTOR_STUDIO,
    CATALOG_ACTOR_SYSTEM,
    CATALOG_ACTOR_TRAINER,
    CATALOG_ACTOR_TYPES,
    CATALOG_STATE_DRAFT,
    CATALOG_STATE_HIDDEN,
    CATALOG_STATE_NEEDS_REVISION,
    CATALOG_STATE_PAUSED,
    CATALOG_STATE_PENDING_REVIEW,
    CATALOG_STATE_PUBLISHED,
    CATALOG_STATES,
)


TRAINER_EDUCATION_TYPE_FORMAL = "formal_education"
TRAINER_EDUCATION_TYPE_COURSE = "course_or_certificate"
TRAINER_EDUCATION_TYPES = (
    TRAINER_EDUCATION_TYPE_FORMAL,
    TRAINER_EDUCATION_TYPE_COURSE,
)

TRAINER_EDU_MOD_PENDING = "pending_moderation"
TRAINER_EDU_MOD_APPROVED = "approved"
TRAINER_EDU_MOD_REJECTED = "rejected"
TRAINER_EDU_MOD_STATUSES = (
    TRAINER_EDU_MOD_PENDING,
    TRAINER_EDU_MOD_APPROVED,
    TRAINER_EDU_MOD_REJECTED,
)


class Trainer(Base):
    """Trainer: created on site (or by admin); telegram_id set when they open link."""
    __tablename__ = "trainers"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    telegram_id: Mapped[Optional[int]] = mapped_column(BigInteger, unique=True, nullable=True, index=True)
    vk_user_id: Mapped[Optional[int]] = mapped_column(BigInteger, unique=True, nullable=True, index=True)
    telegram_username: Mapped[Optional[str]] = mapped_column(String(64), nullable=True, index=True)
    status: Mapped[str] = mapped_column(
        Enum(*TRAINER_STATUSES, name="trainer_status_enum", create_constraint=True),
        nullable=False,
        default=TRAINER_STATUS_PENDING_PROFILE,
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    moderation_feedback: Mapped[Optional[str]] = mapped_column(Text(), nullable=True)  # shown on site when not approved
    # Set when trainer successfully queues for admin review; cleared when profile/photo/services/education change.
    moderation_submitted_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Active trainers: text edits queued here until admin approves; catalog reads trainer_profiles only.
    profile_pending: Mapped[Optional[dict]] = mapped_column(JSONB(), nullable=True)
    # Active trainers: new photo keys here until approve; catalog uses trainer_photos only.
    photo_pending: Mapped[Optional[dict]] = mapped_column(JSONB(), nullable=True)
    # Default venue for online booking when client did not pick a specific arena ("any").
    primary_arena_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("arenas.id", ondelete="SET NULL"), nullable=True, index=True
    )
    # When primary arena has no row in arena_schedule_presets, schedule editor uses this step (10/15/30/60).
    schedule_grid_step_minutes: Mapped[int] = mapped_column(
        SmallInteger(), nullable=False, default=15, server_default="15"
    )
    # Empty catalog fallback: mobile/outdoor format or pending arena request (TTV gate only).
    arena_work_format: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    arena_request_text: Mapped[Optional[str]] = mapped_column(Text(), nullable=True)
    arena_request_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    # Stable short code for referral deep links (e.g. t.me/bot?start=ref_ABC123)
    referral_code: Mapped[Optional[str]] = mapped_column(String(16), nullable=True, unique=True, index=True)
    # DEPRECATED (TASK-140): derived mirror of ``catalog_state == 'published'``, kept one
    # release so admin tooling and analytics that still read it keep working. Written only by
    # ``set_catalog_state`` — never set it directly. Read ``catalog_state`` instead.
    is_catalog_visible: Mapped[bool] = mapped_column(nullable=False, default=False, server_default="false")
    # Public catalog card state (migration 0206). The only gate the public catalog reads;
    # changed exclusively through ``src.application.trainer_catalog_state.set_catalog_state``,
    # which writes a ``trainer_catalog_events`` row in the same transaction.
    catalog_state: Mapped[str] = mapped_column(
        String(24), nullable=False, default=CATALOG_STATE_DRAFT, server_default=CATALOG_STATE_DRAFT
    )
    # Machine code for the current state (missing_phone, moderator_revision, …). The human
    # sentence shown to the trainer lives on the event, not here.
    catalog_state_reason: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    catalog_state_changed_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # First time trainer copied a client-facing invite or booking link in Mini App (growth funnel).
    client_invite_link_first_copied_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Europe/Minsk wall-clock hours for Telegram pushes from notification_service; NULL = platform default (8–22).
    push_notification_start_hour: Mapped[Optional[int]] = mapped_column(SmallInteger(), nullable=True)
    push_notification_end_hour: Mapped[Optional[int]] = mapped_column(SmallInteger(), nullable=True)
    # Daily/weekly digest ritual (notification_loops → run_daily_morning_digest_loop, run_weekly_sunday_digest_loop).
    digest_enabled: Mapped[bool] = mapped_column(nullable=False, default=True, server_default="true")
    # Europe/Minsk local time for morning digest; NULL = auto morning slot (~8:00), not tied to evening session time.
    digest_send_time: Mapped[Optional[time]] = mapped_column(Time(), nullable=True)

    link_tokens: Mapped[list["TrainerLinkToken"]] = relationship(back_populates="trainer", lazy="raise")
    profile: Mapped[Optional["TrainerProfile"]] = relationship(back_populates="trainer", uselist=False, lazy="raise")
    photos: Mapped[list["TrainerPhoto"]] = relationship(back_populates="trainer", lazy="raise")
    services: Mapped[list["Service"]] = relationship(
        "Service", secondary="trainer_services", back_populates="trainers", lazy="raise"
    )
    arenas: Mapped[list["Arena"]] = relationship(
        "Arena", secondary="trainer_arenas", back_populates="trainers", lazy="raise"
    )
    cities: Mapped[list["City"]] = relationship(
        "City", secondary="trainer_cities", lazy="raise"
    )


class TrainerLinkToken(Base):
    """One-time token for trainer to link Telegram. Issued after site registration/payment."""
    __tablename__ = "trainer_link_tokens"

    token: Mapped[str] = mapped_column(String(64), primary_key=True)
    # NULL for public landing tokens — trainer row is created when the user opens the bot link.
    trainer_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("trainers.id", ondelete="CASCADE"), nullable=True
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    used_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    # Optional entitlement attached by admin constructor at issue time; applied on first open.
    # welcome_grant_kind: 'trial' | 'paid' | NULL (legacy → trial on open).
    welcome_grant_kind: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    welcome_grant_modules: Mapped[Optional[dict]] = mapped_column(JSONB(), nullable=True)
    welcome_grant_period_months: Mapped[Optional[int]] = mapped_column(Integer(), nullable=True)
    welcome_grant_admin_id: Mapped[Optional[int]] = mapped_column(BigInteger(), nullable=True)
    welcome_grant_applied_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    trainer: Mapped[Optional["Trainer"]] = relationship(back_populates="link_tokens", lazy="raise")


class City(Base):
    """City for filtering trainers. Admin fills; trainer_profiles.city_id is the primary city.

    Catalog membership is ``trainer_cities`` (profile city plus cities of public arenas).

    ``country`` (ISO 3166-1 alpha-2: ``BY``/``RU``) drives display currency —
    see ``src.shared.currency.resolve_currency``. ``price_group`` selects which row of
    the subscription pricing tables applies (``BY_BASE``/``RU_BASE``/``RU_MOSCOW``/...) —
    see ``src.shared.currency.PRICE_GROUP_BY_COUNTRY``. Both default to the original
    all-Belarus behavior; only "Москва/МО" and "Санкт-Петербург/ЛО" differ so far.
    """
    __tablename__ = "cities"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    sort_order: Mapped[int] = mapped_column(Integer(), server_default="0", nullable=False)
    is_active: Mapped[bool] = mapped_column(nullable=False, server_default="true")
    country: Mapped[str] = mapped_column(String(2), server_default="BY", nullable=False)
    price_group: Mapped[str] = mapped_column(String(16), server_default="BY_BASE", nullable=False)
    #: TASK-170: тренер предложил город на онбординге; ``is_active=false`` до модерации.
    created_by_trainer_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("trainers.id", ondelete="SET NULL"), nullable=True, index=True
    )
    #: PDEC-028: центр города и регион — для нового города из заявки «места от людей».
    latitude: Mapped[Optional[float]] = mapped_column(nullable=True)
    longitude: Mapped[Optional[float]] = mapped_column(nullable=True)
    region: Mapped[Optional[str]] = mapped_column(String(160), nullable=True)


class Arena(Base):
    """Venue/arena in a city: real place with address and optional coords for map link.

    ``is_active`` is soft-delete. ``is_confirmed`` is post-hoc moderation of trainer-created
    workplaces (TASK-046) — not the Ice Discovery vitrine flag. Publication of the catalog
    card lives on ``ArenaProfile.status`` (draft|published|archived).
    """
    __tablename__ = "arenas"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    city_id: Mapped[int] = mapped_column(ForeignKey("cities.id", ondelete="CASCADE"), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    sort_order: Mapped[int] = mapped_column(Integer(), server_default="0", nullable=False)
    address: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    latitude: Mapped[Optional[float]] = mapped_column(nullable=True)
    longitude: Mapped[Optional[float]] = mapped_column(nullable=True)
    #: ice|gym|choreo|pool|outdoor|other|shop|school — см. src/shared/venue_types.py. Лёд здесь
    #: частный случай, а не синоним арены; дефолт сохраняет поведение старых строк.
    venue_type: Mapped[str] = mapped_column(String(16), nullable=False, server_default="ice")
    is_active: Mapped[bool] = mapped_column(nullable=False, server_default="true")
    created_by_trainer_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("trainers.id", ondelete="SET NULL"), nullable=True
    )
    is_confirmed: Mapped[bool] = mapped_column(nullable=False, server_default="true")
    confirmed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    confirmed_by_admin_id: Mapped[Optional[int]] = mapped_column(BigInteger(), nullable=True)
    # TASK-177: a retired duplicate points at its canonical arena; the public /p/ URLs of
    # the duplicate answer 301 to the canonical page instead of 404.
    merged_into_arena_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("arenas.id", ondelete="SET NULL"), nullable=True
    )

    trainers: Mapped[list["Trainer"]] = relationship(
        "Trainer", secondary= lambda: trainer_arenas_table, back_populates="arenas", lazy="raise"
    )
    profile: Mapped[Optional["ArenaProfile"]] = relationship(
        back_populates="arena", uselist=False, lazy="raise"
    )


class CityPick(Base):
    """Закреп места на позицию 1–3 подборки «Для вас» в городе."""

    __tablename__ = "city_picks"
    __table_args__ = (
        UniqueConstraint("city_id", "arena_id", name="uq_city_picks_city_arena"),
        CheckConstraint("position BETWEEN 1 AND 3", name="ck_city_picks_position"),
    )

    city_id: Mapped[int] = mapped_column(ForeignKey("cities.id", ondelete="CASCADE"), primary_key=True)
    position: Mapped[int] = mapped_column(Integer(), primary_key=True)
    arena_id: Mapped[int] = mapped_column(ForeignKey("arenas.id", ondelete="CASCADE"), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class ArenaProfile(Base):
    """
    Ice Discovery vitrine for one arena (1:1). Not parser config (see ice_parser_jobs).

    ``status`` publishes the catalog card (draft|published|archived). It is not
    ``arenas.is_confirmed``, which is post-hoc moderation of trainer-created workplaces.
    ``slug`` is unique per city and must stay stable after first issue — do not edit from
    admin without an explicit warning (future public URLs).
    """

    __tablename__ = "arena_profiles"
    __table_args__ = (
        UniqueConstraint("city_id", "slug", name="uq_arena_profiles_city_slug"),
        CheckConstraint(
            "status IN ('draft', 'published', 'archived')",
            name="ck_arena_profiles_status",
        ),
        CheckConstraint(
            "season_start_month IS NULL OR (season_start_month BETWEEN 1 AND 12)",
            name="ck_arena_profiles_season_start",
        ),
        CheckConstraint(
            "season_end_month IS NULL OR (season_end_month BETWEEN 1 AND 12)",
            name="ck_arena_profiles_season_end",
        ),
        CheckConstraint(
            "schedule_mode IN ('auto', 'phone', 'season_closed')",
            name="ck_arena_profiles_schedule_mode",
        ),
        CheckConstraint(
            "load_character IN ('quiet', 'steady', 'hot')",
            name="ck_arena_profiles_load_character",
        ),
    )

    arena_id: Mapped[int] = mapped_column(
        ForeignKey("arenas.id", ondelete="CASCADE"), primary_key=True
    )
    city_id: Mapped[int] = mapped_column(
        ForeignKey("cities.id", ondelete="CASCADE"), nullable=False, index=True
    )
    slug: Mapped[str] = mapped_column(String(160), nullable=False)
    district: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    timezone: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    short_description: Mapped[Optional[str]] = mapped_column(Text(), nullable=True)
    phone: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    website_url: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    tickets_url: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    social_urls: Mapped[dict] = mapped_column(JSONB(), nullable=False, server_default="{}")
    opening_hours: Mapped[Optional[dict]] = mapped_column(JSONB(), nullable=True)
    season_start_month: Mapped[Optional[int]] = mapped_column(SmallInteger(), nullable=True)
    season_end_month: Mapped[Optional[int]] = mapped_column(SmallInteger(), nullable=True)
    schedule_mode: Mapped[str] = mapped_column(String(20), nullable=False, server_default="auto")
    load_character: Mapped[str] = mapped_column(String(16), nullable=False, server_default="steady")
    reopen_date: Mapped[Optional[date]] = mapped_column(Date(), nullable=True)
    schedule_mode_note: Mapped[Optional[str]] = mapped_column(Text(), nullable=True)
    amenities: Mapped[dict] = mapped_column(JSONB(), nullable=False, server_default="{}")
    visit_info: Mapped[dict] = mapped_column(JSONB(), nullable=False, server_default="{}")
    #: PDEC-028: цены для посетителя из одобренной заявки (взрослый/детский/прокат), строки.
    visitor_prices: Mapped[Optional[dict]] = mapped_column(JSONB(), nullable=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False, server_default="published")
    verified_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    #: Последняя правка карточки в админке (TASK-146, Q-012). NULL — неизвестно.
    updated_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    verified_by_admin_id: Mapped[Optional[int]] = mapped_column(BigInteger(), nullable=True)
    #: TASK-343: закреп в ветке «Зимой» (1 = первым, Немига). NULL — без закрепа.
    catalog_pin: Mapped[Optional[int]] = mapped_column(SmallInteger(), nullable=True)

    arena: Mapped["Arena"] = relationship(back_populates="profile", lazy="raise")


class Media(Base):
    """Owner-typed image metadata (TASK-049). Files live in object storage; rows are not trainer_photos.

    ``owner_type`` is polymorphic (arena|coach|collective). Arena photos use this table;
    trainer catalog still reads ``trainer_photos``. Do not scrape search-engine images.
    """

    __tablename__ = "media"
    __table_args__ = (
        Index("ix_media_owner", "owner_type", "owner_id"),
        CheckConstraint(
            "owner_type IN ('arena', 'coach', 'collective')",
            name="ck_media_owner_type",
        ),
        CheckConstraint(
            "license IN ('own', 'operator', 'user', 'permitted')",
            name="ck_media_license",
        ),
        CheckConstraint(
            "status IN ('pending', 'published', 'rejected')",
            name="ck_media_status",
        ),
        CheckConstraint(
            "license = 'own' OR COALESCE(btrim(source_url), '') <> '' "
            "OR COALESCE(btrim(attribution), '') <> ''",
            name="ck_media_license_source",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    owner_type: Mapped[str] = mapped_column(String(20), nullable=False)
    owner_id: Mapped[int] = mapped_column(Integer(), nullable=False)
    storage_key: Mapped[str] = mapped_column(String(512), nullable=False)
    variants: Mapped[dict] = mapped_column(JSONB(), nullable=False, server_default="{}")
    width: Mapped[Optional[int]] = mapped_column(Integer(), nullable=True)
    height: Mapped[Optional[int]] = mapped_column(Integer(), nullable=True)
    blurhash: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    license: Mapped[str] = mapped_column(String(20), nullable=False)
    attribution: Mapped[Optional[str]] = mapped_column(String(256), nullable=True)
    source_url: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    sort_order: Mapped[int] = mapped_column(Integer(), server_default="0", nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, server_default="published")
    #: TASK-246: кадр на сайте в тоне (серый + бирюза), а не в цвете. Ставит менеджер.
    display_tone: Mapped[bool] = mapped_column(nullable=False, server_default="false")


class IceSession(Base):
    """Canonical public-skate / open-ice slot (TASK-050).

    Admin manual entry and later parsers write the same columns after transform+validate.
    Client Ice tab will read only ``public_skate`` and ``open_ice``. Recurrence instances
    share ``recurrence_key``; cancelling one row must not resurrect on rematerialize.
    """

    __tablename__ = "ice_sessions"
    __table_args__ = (
        Index("ix_ice_sessions_arena_starts", "arena_id", "starts_at_utc"),
        Index("ix_ice_sessions_local_date_arena", "local_date", "arena_id"),
        Index(
            "uq_ice_sessions_recurrence_date",
            "recurrence_key",
            "local_date",
            unique=True,
            postgresql_where=text("recurrence_key IS NOT NULL"),
        ),
        # TASK-187 (migration 0219): одна строка парсера на (арена, начало, вид).
        Index(
            "uq_ice_sessions_parser_slot",
            "arena_id",
            "starts_at_utc",
            "kind",
            unique=True,
            postgresql_where=text(
                "source_id IS NOT NULL AND source_id <> 'admin' AND source_id NOT LIKE 'etalon_%'"
            ),
        ),
        CheckConstraint(
            "kind IN ('public_skate', 'open_ice', 'rental', 'school_group', 'event', 'hockey_practice', "
            "'figure_free', 'family_skate')",
            name="ck_ice_sessions_kind",
        ),
        CheckConstraint(
            "status IN ('active', 'cancelled', 'superseded', 'expired')",
            name="ck_ice_sessions_status",
        ),
        CheckConstraint(
            "price_adult_minor IS NULL OR price_adult_minor >= 0",
            name="ck_ice_sessions_price_adult",
        ),
        CheckConstraint(
            "price_child_minor IS NULL OR price_child_minor >= 0",
            name="ck_ice_sessions_price_child",
        ),
        CheckConstraint(
            "price_rental_minor IS NULL OR price_rental_minor >= 0",
            name="ck_ice_sessions_price_rental",
        ),
        CheckConstraint(
            "EXTRACT(EPOCH FROM (ends_at_utc - starts_at_utc)) / 60 BETWEEN 30 AND 120 "
            "OR (kind IN ('public_skate', 'open_ice', 'family_skate') AND btrim(coalesce(price_note, '')) <> '' "
            "AND EXTRACT(EPOCH FROM (ends_at_utc - starts_at_utc)) / 60 > 120 "
            "AND EXTRACT(EPOCH FROM (ends_at_utc - starts_at_utc)) / 60 <= 480)",
            name="ck_ice_sessions_duration",
        ),
        CheckConstraint(
            "schedule_basis IN ('live', 'projected', 'photo', 'manual')",
            name="ck_ice_sessions_schedule_basis",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    arena_id: Mapped[int] = mapped_column(
        ForeignKey("arenas.id", ondelete="CASCADE"), nullable=False
    )
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    starts_at_utc: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ends_at_utc: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    local_date: Mapped[date] = mapped_column(Date(), nullable=False)
    starts_at_local: Mapped[time] = mapped_column(Time(), nullable=False)
    ends_at_local: Mapped[time] = mapped_column(Time(), nullable=False)
    price_adult_minor: Mapped[Optional[int]] = mapped_column(Integer(), nullable=True)
    price_child_minor: Mapped[Optional[int]] = mapped_column(Integer(), nullable=True)
    price_rental_minor: Mapped[Optional[int]] = mapped_column(Integer(), nullable=True)
    price_minor: Mapped[Optional[int]] = mapped_column(Integer(), nullable=True)
    currency_code: Mapped[str] = mapped_column(String(3), nullable=False)
    price_note: Mapped[Optional[str]] = mapped_column(String(256), nullable=True)
    session_label: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    age_note: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    capacity_note: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    capacity_checked_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    hall: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    price_tiers: Mapped[Optional[list]] = mapped_column(JSONB(), nullable=True)
    external_url: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False, server_default="active")
    recurrence_key: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    source_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    observed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    valid_until: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    confidence: Mapped[Optional[float]] = mapped_column(nullable=True)
    # TASK-179: откуда расписание — live / projected / photo / manual (migration 0218).
    schedule_basis: Mapped[str] = mapped_column(String(16), nullable=False, server_default="live")


class IceSessionGoing(Base):
    """Клиент отметил «Я иду» на публичный сеанс (TASK-453)."""

    __tablename__ = "ice_session_goings"
    __table_args__ = (
        UniqueConstraint("client_id", "ice_session_id", name="uq_ice_session_goings_client_session"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    client_id: Mapped[int] = mapped_column(ForeignKey("clients.id", ondelete="CASCADE"), nullable=False, index=True)
    ice_session_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("ice_sessions.id", ondelete="SET NULL"), nullable=True, index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    checkin_reminded_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class IceGoingAsk(Base):
    """После сеанса спрашиваем тех, кто жал «Я иду»: народ, лёд, по желанию слово."""

    __tablename__ = "ice_going_asks"
    __table_args__ = (
        UniqueConstraint("client_id", "ice_session_id", name="uq_ice_going_asks_client_session"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    client_id: Mapped[int] = mapped_column(ForeignKey("clients.id", ondelete="CASCADE"), nullable=False)
    ice_session_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("ice_sessions.id", ondelete="SET NULL"), nullable=True, index=True
    )
    arena_id: Mapped[int] = mapped_column(ForeignKey("arenas.id", ondelete="CASCADE"), nullable=False, index=True)
    session_weekday: Mapped[Optional[int]] = mapped_column(SmallInteger, nullable=True)
    session_starts_hhmm: Mapped[Optional[str]] = mapped_column(String(5), nullable=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="sent")
    went: Mapped[Optional[bool]] = mapped_column(Boolean, nullable=True)
    load_level: Mapped[Optional[int]] = mapped_column(SmallInteger, nullable=True)
    ice_score: Mapped[Optional[int]] = mapped_column(SmallInteger, nullable=True)
    ice_note: Mapped[Optional[str]] = mapped_column(String(400), nullable=True)
    telegram_message_id: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)
    note_prompt_message_id: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)
    note_prompt_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    sent_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    answered_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class IceSalesSnapshot(Base):
    """Point-in-time Korona ticket counters per arena session slot (TASK-295)."""

    __tablename__ = "ice_sales_snapshots"
    __table_args__ = (
        Index(
            "ix_ice_sales_snapshots_session_observed",
            "arena_id",
            "local_date",
            "starts_at_local",
            "observed_at",
        ),
        CheckConstraint("capacity >= 0", name="ck_ice_sales_snapshots_capacity"),
        CheckConstraint("sold >= 0", name="ck_ice_sales_snapshots_sold"),
        CheckConstraint("held >= 0", name="ck_ice_sales_snapshots_held"),
        CheckConstraint("source IN ('korona')", name="ck_ice_sales_snapshots_source"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    arena_id: Mapped[int] = mapped_column(ForeignKey("arenas.id", ondelete="CASCADE"), nullable=False)
    local_date: Mapped[date] = mapped_column(Date(), nullable=False)
    starts_at_local: Mapped[time] = mapped_column(Time(), nullable=False)
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    capacity: Mapped[int] = mapped_column(Integer(), nullable=False)
    sold: Mapped[int] = mapped_column(Integer(), nullable=False)
    held: Mapped[int] = mapped_column(Integer(), nullable=False)
    source: Mapped[str] = mapped_column(String(16), nullable=False)


class HockeyMatch(Base):
    """Матч Динамо-Минск для игры «Кто кого»: календарь и официальный итог (TASK-296)."""

    __tablename__ = "hockey_matches"
    __table_args__ = (
        UniqueConstraint("source", "source_match_id", name="uq_hockey_matches_source_id"),
        Index("ix_hockey_matches_status_starts", "status", "starts_at"),
        Index("ix_hockey_matches_league_starts", "league", "starts_at"),
        # Держать в синхроне с migrations/versions/0280_extraliga_matches.py.
        CheckConstraint("source IN ('hcdinamo', 'hockeyby')", name="ck_hockey_matches_source"),
        CheckConstraint("league IN ('khl', 'extraliga')", name="ck_hockey_matches_league"),
        CheckConstraint("status IN ('scheduled', 'final', 'review', 'cancelled')", name="ck_hockey_matches_status"),
        CheckConstraint(
            "decided_in IS NULL OR decided_in IN ('regulation', 'ot', 'so')",
            name="ck_hockey_matches_decided_in",
        ),
        CheckConstraint(
            "result_source IS NULL OR result_source IN ('auto', 'manual')",
            name="ck_hockey_matches_result_source",
        ),
        CheckConstraint(
            "status <> 'final' OR (home_score IS NOT NULL AND away_score IS NOT NULL"
            " AND home_score <> away_score AND decided_in IS NOT NULL AND result_source IS NOT NULL)",
            name="ck_hockey_matches_final_result",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    source: Mapped[str] = mapped_column(String(16), nullable=False)
    source_match_id: Mapped[str] = mapped_column(String(32), nullable=False)
    home_team: Mapped[str] = mapped_column(String(64), nullable=False)
    away_team: Mapped[str] = mapped_column(String(64), nullable=False)
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="scheduled")
    home_score: Mapped[int | None] = mapped_column(Integer(), nullable=True)
    away_score: Mapped[int | None] = mapped_column(Integer(), nullable=True)
    decided_in: Mapped[str | None] = mapped_column(String(16), nullable=True)
    result_source: Mapped[str | None] = mapped_column(String(16), nullable=True)
    review_reason: Mapped[str | None] = mapped_column(Text(), nullable=True)
    review_alerted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finalized_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Экстралига (TASK-340): лига, клубы hockey.by, арена, билеты и снимок страницы матча.
    league: Mapped[str] = mapped_column(String(16), nullable=False, server_default="khl")
    home_club_id: Mapped[str | None] = mapped_column(String(16), nullable=True)
    away_club_id: Mapped[str | None] = mapped_column(String(16), nullable=True)
    arena: Mapped[str | None] = mapped_column(Text(), nullable=True)
    city: Mapped[str | None] = mapped_column(Text(), nullable=True)
    tickets_url: Mapped[str | None] = mapped_column(Text(), nullable=True)
    details: Mapped[dict | None] = mapped_column(JSONB(), nullable=True)
    details_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Итог Экстралиги публикуется после двух одинаковых опросов подряд (TASK-334, миграция 0292).
    result_probe: Mapped[dict | None] = mapped_column(JSONB(), nullable=True)
    # Живой счёт: текущий и время опроса; итог и сверка итогов его не трогают (TASK-334 S4).
    live_home_score: Mapped[int | None] = mapped_column(Integer(), nullable=True)
    live_away_score: Mapped[int | None] = mapped_column(Integer(), nullable=True)
    live_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Сайт (TASK-347): сколько полных прогонов календаря подряд матча не было; время до последнего переноса.
    missed_runs: Mapped[int] = mapped_column(SmallInteger(), server_default="0", nullable=False)
    previous_starts_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class HockeySourceStatus(Base):
    """Когда источник матчей последний раз ответил и не ответил (TASK-364): заглушка статистики на сайте."""

    __tablename__ = "hockey_source_status"

    source: Mapped[str] = mapped_column(String(16), primary_key=True)
    ok_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    failed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class HockeyStanding(Base):
    """Место команды в таблице лиги (TASK-340): страница матча показывает «13-е · 9 очков»."""

    __tablename__ = "hockey_standings"
    __table_args__ = (CheckConstraint("league IN ('khl', 'extraliga')", name="ck_hockey_standings_league"),)

    league: Mapped[str] = mapped_column(String(16), primary_key=True)
    team: Mapped[str] = mapped_column(String(64), primary_key=True)
    place: Mapped[int] = mapped_column(Integer(), nullable=False)
    games: Mapped[int] = mapped_column(Integer(), nullable=False)
    points: Mapped[int] = mapped_column(Integer(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class ExtraligaKkSubscription(Base):
    """«Позвать, когда откроем» — подписка на «Кто кого» по клубу Экстралиги (TASK-340, срез 5)."""

    __tablename__ = "extraliga_kk_subscriptions"

    player_key: Mapped[int] = mapped_column(BigInteger(), primary_key=True)
    club: Mapped[str] = mapped_column(String(64), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    notified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class HockeyPlayer(Base):
    """Игрок «Кто кого»: ключ клиента Mini App и имя для таблиц (TASK-297)."""

    __tablename__ = "hockey_players"
    __table_args__ = (CheckConstraint("char_length(display_name) BETWEEN 1 AND 40", name="ck_hockey_players_name"),)

    player_key: Mapped[int] = mapped_column(BigInteger(), primary_key=True, autoincrement=False)
    display_name: Mapped[str] = mapped_column(String(40), nullable=False)
    # Имя задал человек в «Я» (TASK-367): ход больше не подставляет имя из Telegram.
    name_set_by_user: Mapped[bool] = mapped_column(Boolean(), nullable=False, server_default=text("false"))
    # Рекламная метка первого хода (миграция 0312): пишется при создании игрока, потом не меняется.
    first_src: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    # Публичное имя игрока для чужого стенда (миграция 0330): player_key — Telegram-id, наружу он не уходит.
    public_id: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        unique=True,
        server_default=text("substr(md5(random()::text || clock_timestamp()::text), 1, 12)"),
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class ClientAccountPrefs(Base):
    """«Мой каток» аккаунта Mini App. Ключ тот же, что у игрока «Кто кого» (TASK-367)."""

    __tablename__ = "client_account_prefs"

    account_key: Mapped[int] = mapped_column(BigInteger(), primary_key=True, autoincrement=False)
    home_arena_id: Mapped[Optional[int]] = mapped_column(
        Integer(), ForeignKey("arenas.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class HockeyEntryEvent(Base):
    """Заход в «Кто кого» по рекламной метке: только метка и время, без ключа игрока (миграция 0312)."""

    __tablename__ = "hockey_entry_events"
    __table_args__ = (Index("ix_hockey_entry_events_src", "src", "created_at"),)

    id: Mapped[int] = mapped_column(BigInteger(), primary_key=True, autoincrement=True)
    src: Mapped[str] = mapped_column(String(16), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class HockeyPlayerPrefs(Base):
    """Личные настройки игрока «Кто кого»: скрыть строку игры на матчах (TASK-304)."""

    __tablename__ = "hockey_player_prefs"

    player_key: Mapped[int] = mapped_column(BigInteger(), primary_key=True, autoincrement=False)
    kk_hidden: Mapped[bool] = mapped_column(Boolean(), nullable=False, server_default=text("false"))
    # Напомнить за час до матча и прислать итог в бот (TASK-335).
    remind: Mapped[bool] = mapped_column(Boolean(), nullable=False, server_default=text("false"))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class HockeyPick(Base):
    """Ход игрока на матч: сторона или точный счёт; очки после итога (TASK-297)."""

    __tablename__ = "hockey_picks"
    __table_args__ = (
        UniqueConstraint("match_id", "player_key", name="uq_hockey_picks_match_player"),
        Index("ix_hockey_picks_player", "player_key"),
        # Счётчики сторон по списку матчей (миграция 0311).
        Index("ix_hockey_picks_match_side", "match_id", "side"),
        CheckConstraint("side IN ('home', 'away')", name="ck_hockey_picks_side"),
        CheckConstraint("(home_score IS NULL) = (away_score IS NULL)", name="ck_hockey_picks_score_pair"),
        CheckConstraint(
            "home_score IS NULL OR (home_score >= 0 AND away_score >= 0 AND home_score <> away_score"
            " AND (side = 'home') = (home_score > away_score))",
            name="ck_hockey_picks_score_side",
        ),
        CheckConstraint("points IS NULL OR points IN (0, 10, 20, 30, 50)", name="ck_hockey_picks_points"),
    )

    id: Mapped[int] = mapped_column(BigInteger(), primary_key=True, autoincrement=True)
    match_id: Mapped[int] = mapped_column(ForeignKey("hockey_matches.id", ondelete="CASCADE"), nullable=False)
    player_key: Mapped[int] = mapped_column(
        BigInteger(), ForeignKey("hockey_players.player_key", ondelete="CASCADE"), nullable=False
    )
    side: Mapped[str] = mapped_column(String(8), nullable=False)
    home_score: Mapped[int | None] = mapped_column(SmallInteger(), nullable=True)
    away_score: Mapped[int | None] = mapped_column(SmallInteger(), nullable=True)
    points: Mapped[int | None] = mapped_column(SmallInteger(), nullable=True)
    # ×2 на матч месяца (TASK-335): ``points`` остаются базовыми, в таблицах умножаются.
    doubled: Mapped[bool] = mapped_column(Boolean(), nullable=False, server_default=text("false"))
    # Козырь недели: понедельник недели матча по Минску; один на игрока и неделю (TASK-334, миграция 0292).
    trump_week: Mapped[date | None] = mapped_column(Date(), nullable=True)
    picked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    scored_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class HockeyLeague(Base):
    """Лига друзей «Кто кого»: название, владелец, код приглашения (TASK-298)."""

    __tablename__ = "hockey_leagues"
    __table_args__ = (
        UniqueConstraint("invite_code", name="uq_hockey_leagues_invite_code"),
        CheckConstraint("char_length(btrim(name)) BETWEEN 1 AND 28", name="ck_hockey_leagues_name"),
        CheckConstraint(
            "stake_text IS NULL OR char_length(btrim(stake_text)) BETWEEN 1 AND 80", name="ck_hockey_leagues_stake_text"
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger(), primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(28), nullable=False)
    owner_key: Mapped[int] = mapped_column(
        BigInteger(), ForeignKey("hockey_players.player_key", ondelete="CASCADE"), nullable=False
    )
    invite_code: Mapped[str] = mapped_column(String(16), nullable=False)
    # Набор команд и срок (TASK-334 S3): all | extraliga | dinamo | clubs (+ clubs), term_kind и окно дат.
    scope: Mapped[str] = mapped_column(String(12), nullable=False, server_default="dinamo")
    clubs: Mapped[list[str]] = mapped_column(ARRAY(String(64)), nullable=False, server_default="{}")
    term_kind: Mapped[str] = mapped_column(String(12), nullable=False, server_default="season")
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ends_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    extended_from: Mapped[Optional[int]] = mapped_column(BigInteger(), nullable=True)
    # Лицо лиги (TASK-361, миграция 0317): картинка в хранилище и строка «на что играем» — задаёт владелец.
    image_key: Mapped[Optional[str]] = mapped_column(Text(), nullable=True)
    stake_text: Mapped[Optional[str]] = mapped_column(String(80), nullable=True)
    # Метка входа, с которого лига создана в один тап (миграция 0332, TASK-431): lg1/lg2/lg3 — недели приглашения.
    src: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class HockeyLeagueReport(Base):
    """Жалоба участника на лигу «Кто кого» (TASK-361): повторные за сутки сообщение админам не дублируют."""

    __tablename__ = "hockey_league_reports"
    __table_args__ = (Index("ix_hockey_league_reports_league_created", "league_id", "created_at"),)

    id: Mapped[int] = mapped_column(BigInteger(), primary_key=True, autoincrement=True)
    league_id: Mapped[int] = mapped_column(
        BigInteger(), ForeignKey("hockey_leagues.id", ondelete="CASCADE"), nullable=False
    )
    reporter_key: Mapped[int] = mapped_column(BigInteger(), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    alerted_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class HockeyLeagueMember(Base):
    """Участник лиги «Кто кого» (TASK-298)."""

    __tablename__ = "hockey_league_members"
    __table_args__ = (Index("ix_hockey_league_members_player", "player_key"),)

    league_id: Mapped[int] = mapped_column(
        BigInteger(), ForeignKey("hockey_leagues.id", ondelete="CASCADE"), primary_key=True
    )
    player_key: Mapped[int] = mapped_column(
        BigInteger(), ForeignKey("hockey_players.player_key", ondelete="CASCADE"), primary_key=True
    )
    joined_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class HockeyLeagueGesture(Base):
    """Жест в вечере лиги (TASK-431): «Стук клюшкой» или «2 минуты» — один от человека человеку за игровой день."""

    __tablename__ = "hockey_league_gestures"
    __table_args__ = (
        CheckConstraint("kind IN ('stick', 'pen')", name="ck_hockey_league_gestures_kind"),
        CheckConstraint("from_key <> to_key", name="ck_hockey_league_gestures_not_self"),
        Index("ix_hockey_league_gestures_to", "league_id", "to_key", "day"),
    )

    league_id: Mapped[int] = mapped_column(
        BigInteger(), ForeignKey("hockey_leagues.id", ondelete="CASCADE"), primary_key=True
    )
    day: Mapped[date] = mapped_column(Date(), primary_key=True)
    from_key: Mapped[int] = mapped_column(
        BigInteger(), ForeignKey("hockey_players.player_key", ondelete="CASCADE"), primary_key=True
    )
    to_key: Mapped[int] = mapped_column(
        BigInteger(), ForeignKey("hockey_players.player_key", ondelete="CASCADE"), primary_key=True
    )
    kind: Mapped[str] = mapped_column(String(8), nullable=False)
    # Облик (скин): смысл жеста — ``kind``, облик на счёт не влияет.
    skin: Mapped[str] = mapped_column(String(24), nullable=False, server_default="base")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class HockeyLeagueOutfit(Base):
    """Право капитана (TASK-432): капитан вечера выдаёт одну вещь экипировки за игровой день в лиге."""

    __tablename__ = "hockey_league_outfits"
    __table_args__ = (
        Index("ix_hockey_league_outfits_to", "to_key"),
        Index("ix_hockey_league_outfits_captain", "captain_key"),
    )

    league_id: Mapped[int] = mapped_column(
        BigInteger(), ForeignKey("hockey_leagues.id", ondelete="CASCADE"), primary_key=True
    )
    day: Mapped[date] = mapped_column(Date(), primary_key=True)
    captain_key: Mapped[int] = mapped_column(
        BigInteger(), ForeignKey("hockey_players.player_key", ondelete="CASCADE"), nullable=False
    )
    to_key: Mapped[int] = mapped_column(
        BigInteger(), ForeignKey("hockey_players.player_key", ondelete="CASCADE"), nullable=False
    )
    item: Mapped[str] = mapped_column(String(24), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    # Сообщение получателю: занято/ушло/сбой. Новый получатель — очередь заново.
    notice_claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    notice_sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    notice_failed: Mapped[bool] = mapped_column(Boolean(), nullable=False, server_default=text("false"))


class HockeyEveningBoard(Base):
    """Табло вечера (PDEC-038): сообщение итогов игрока за игровой день; следующие итоги правят его."""

    __tablename__ = "hockey_evening_boards"

    player_key: Mapped[int] = mapped_column(
        BigInteger(), ForeignKey("hockey_players.player_key", ondelete="CASCADE"), primary_key=True
    )
    day: Mapped[date] = mapped_column(Date(), primary_key=True)
    # Номер сообщения-табло в чате бота; NULL — табло не отправлялось (вечер ушёл сразу итогом).
    message_id: Mapped[int | None] = mapped_column(BigInteger(), nullable=True)
    # «Итог вечера» отправлен: табло больше не правим.
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class HockeyCardEvent(Base):
    """Карточка «Кто кого» в чате: отправили, открыли, вступили — без ключа игрока (TASK-300)."""

    __tablename__ = "hockey_card_events"
    __table_args__ = (
        CheckConstraint("kind IN ('shared', 'opened', 'joined')", name="ck_hockey_card_events_kind"),
        CheckConstraint("card IN ('result', 'league', 'crown', 'outfit')", name="ck_hockey_card_events_card"),
        Index("ix_hockey_card_events_created", "created_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger(), primary_key=True, autoincrement=True)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    card: Mapped[str] = mapped_column(String(8), nullable=False)
    league_id: Mapped[Optional[int]] = mapped_column(BigInteger(), nullable=True)
    match_id: Mapped[Optional[int]] = mapped_column(Integer(), nullable=True)
    prepared: Mapped[Optional[bool]] = mapped_column(Boolean(), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class ClientBroadcastLog(Base):
    """One delivery attempt of a client broadcast. Repeat runs skip existing rows."""

    __tablename__ = "client_broadcast_log"
    __table_args__ = (
        UniqueConstraint(
            "telegram_id",
            "campaign_key",
            name="uq_client_broadcast_log_telegram_campaign",
        ),
        CheckConstraint(
            "status IN ('sent', 'failed')",
            name="ck_client_broadcast_log_status",
        ),
        Index("ix_client_broadcast_log_campaign", "campaign_key"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    telegram_id: Mapped[int] = mapped_column(BigInteger(), nullable=False)
    campaign_key: Mapped[str] = mapped_column(String(64), nullable=False)
    sent_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    error: Mapped[Optional[str]] = mapped_column(Text(), nullable=True)


class ClientBroadcastOptout(Base):
    """Client asked not to receive a broadcast kind. Season-start ignores this table."""

    __tablename__ = "client_broadcast_optouts"
    __table_args__ = (
        CheckConstraint(
            "kind IN ('ice_forecast', 'kk_promo')",
            name="ck_client_broadcast_optouts_kind",
        ),
    )

    # Ключ (telegram_id, kind): отписка от одного вида рассылки не трогает другой (миграция 0312).
    telegram_id: Mapped[int] = mapped_column(BigInteger(), primary_key=True)
    kind: Mapped[str] = mapped_column(String(32), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class IceCityInterest(Base):
    """Client tap on Ice tab «скоро добавим катки» for a city without map rinks."""

    __tablename__ = "ice_city_interest"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    city_id: Mapped[int] = mapped_column(ForeignKey("cities.id", ondelete="CASCADE"), nullable=False, index=True)
    intent: Mapped[str] = mapped_column(String(16), nullable=False, server_default="skate")
    source: Mapped[str] = mapped_column(String(32), nullable=False, server_default="coming_soon_cta")
    # Client catalog key (``client_catalog_telegram_key``). NULL for anonymous taps: nobody to notify.
    telegram_id: Mapped[Optional[int]] = mapped_column(BigInteger(), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)

    __table_args__ = (
        Index(
            "uq_ice_city_interest_person",
            "city_id",
            "intent",
            "telegram_id",
            unique=True,
            postgresql_where=text("telegram_id IS NOT NULL"),
        ),
    )


#: PDEC-028 «места от людей». Держать в синхроне с миграцией 0279.
PLACE_SUGGESTION_KINDS = ("ice", "outdoor", "shop", "school")
PLACE_SUGGESTION_STATUSES = ("new", "needs_info", "approved", "rejected", "duplicate")
PLACE_SUGGESTION_SOURCES = ("site", "miniapp")
PLACE_SUGGESTION_CONTACT_KINDS = ("email", "telegram", "other")
PLACE_SUGGESTION_MESSAGE_DIRECTIONS = ("to_author", "from_author", "note")


def _sql_in(col: str, values: tuple[str, ...]) -> str:
    return f"{col} IN ({', '.join(repr(v) for v in values)})"


class PlaceSuggestion(Base):
    """Заявка «предложить место» с сайта или из Mini App. Каталог не трогает до одобрения.

    Город — либо ``city_id``, либо новый (``new_city_*``). ``details`` — поля по типу места,
    нормализует ``src.shared.place_suggestion.normalize_details``.
    """

    __tablename__ = "place_suggestions"
    __table_args__ = (
        CheckConstraint(_sql_in("kind", PLACE_SUGGESTION_KINDS), name="ck_place_suggestions_kind"),
        CheckConstraint(_sql_in("status", PLACE_SUGGESTION_STATUSES), name="ck_place_suggestions_status"),
        CheckConstraint(_sql_in("source", PLACE_SUGGESTION_SOURCES), name="ck_place_suggestions_source"),
        CheckConstraint(
            f"contact_kind IS NULL OR {_sql_in('contact_kind', PLACE_SUGGESTION_CONTACT_KINDS)}",
            name="ck_place_suggestions_contact_kind",
        ),
        CheckConstraint("city_id IS NOT NULL OR new_city_name IS NOT NULL", name="ck_place_suggestions_city"),
        Index("ix_place_suggestions_status", "status", "created_at"),
        Index("ix_place_suggestions_author", "author_telegram_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger(), primary_key=True, autoincrement=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    closed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="new")
    source: Mapped[str] = mapped_column(String(16), nullable=False)
    city_id: Mapped[Optional[int]] = mapped_column(ForeignKey("cities.id", ondelete="SET NULL"), nullable=True)
    new_city_name: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    new_city_country: Mapped[Optional[str]] = mapped_column(String(2), nullable=True)
    new_city_region: Mapped[Optional[str]] = mapped_column(String(160), nullable=True)
    new_city_lat: Mapped[Optional[float]] = mapped_column(nullable=True)
    new_city_lon: Mapped[Optional[float]] = mapped_column(nullable=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    address: Mapped[Optional[str]] = mapped_column(String(300), nullable=True)
    latitude: Mapped[Optional[float]] = mapped_column(nullable=True)
    longitude: Mapped[Optional[float]] = mapped_column(nullable=True)
    details: Mapped[dict] = mapped_column(JSONB(), nullable=False, server_default="{}")
    contact: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    contact_kind: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    author_telegram_id: Mapped[Optional[int]] = mapped_column(BigInteger(), nullable=True)
    bind_token: Mapped[Optional[str]] = mapped_column(String(32), nullable=True, unique=True)
    target_arena_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("arenas.id", ondelete="SET NULL"), nullable=True
    )
    result_arena_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("arenas.id", ondelete="SET NULL"), nullable=True
    )
    reject_reason: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    client_ip_hash: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    #: Ключ догрузки фото к свежей заявке (2 ч); стирается при закрытии.
    photo_token: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)


class PlaceSuggestionMessage(Base):
    """Переписка по заявке: владелец → автор, автор → владелец, заметка владельца."""

    __tablename__ = "place_suggestion_messages"
    __table_args__ = (
        CheckConstraint(
            _sql_in("direction", PLACE_SUGGESTION_MESSAGE_DIRECTIONS),
            name="ck_place_suggestion_messages_direction",
        ),
        Index("ix_place_suggestion_messages_sid", "suggestion_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger(), primary_key=True, autoincrement=True)
    suggestion_id: Mapped[int] = mapped_column(
        BigInteger(), ForeignKey("place_suggestions.id", ondelete="CASCADE"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    direction: Mapped[str] = mapped_column(String(16), nullable=False)
    body: Mapped[str] = mapped_column(Text(), nullable=False)


class PlaceSuggestionPhoto(Base):
    """Фото к заявке. Приватное (``suggestions/`` не отдаётся публично); при одобрении
    ``publish=true`` копируются в ``media`` нового места."""

    __tablename__ = "place_suggestion_photos"
    __table_args__ = (Index("ix_place_suggestion_photos_sid", "suggestion_id", "id"),)

    id: Mapped[int] = mapped_column(BigInteger(), primary_key=True, autoincrement=True)
    suggestion_id: Mapped[int] = mapped_column(
        BigInteger(), ForeignKey("place_suggestions.id", ondelete="CASCADE"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    storage_key: Mapped[str] = mapped_column(String(255), nullable=False)
    variants: Mapped[dict] = mapped_column(JSONB(), nullable=False, server_default="{}")
    width: Mapped[Optional[int]] = mapped_column(Integer(), nullable=True)
    height: Mapped[Optional[int]] = mapped_column(Integer(), nullable=True)
    publish: Mapped[bool] = mapped_column(Boolean(), nullable=False, server_default=text("true"))


# M2M: trainer works at these arenas; filter catalog by arena via this table
trainer_arenas_table = Table(
    "trainer_arenas",
    Base.metadata,
    Column("trainer_id", ForeignKey("trainers.id", ondelete="CASCADE"), nullable=False),
    Column("arena_id", ForeignKey("arenas.id", ondelete="CASCADE"), nullable=False),
    Column("is_public", Boolean(), nullable=False, server_default=text("true")),
    UniqueConstraint("trainer_id", "arena_id", name="uq_trainer_arenas_trainer_arena"),
)

# Catalog geography: profile city (is_primary) plus cities of public trainer_arenas.
trainer_cities_table = Table(
    "trainer_cities",
    Base.metadata,
    Column("trainer_id", ForeignKey("trainers.id", ondelete="CASCADE"), nullable=False),
    Column("city_id", ForeignKey("cities.id", ondelete="CASCADE"), nullable=False),
    Column("is_primary", Boolean(), nullable=False, server_default=text("false")),
    UniqueConstraint("trainer_id", "city_id", name="uq_trainer_cities_trainer_city"),
    Index("ix_trainer_cities_city_id", "city_id"),
    Index(
        "uq_trainer_cities_one_primary",
        "trainer_id",
        unique=True,
        postgresql_where=text("is_primary"),
    ),
)


class TrainerProfile(Base):
    """Trainer card. Managed on site; required fields are enforced by profile completeness rules."""
    __tablename__ = "trainer_profiles"

    trainer_id: Mapped[int] = mapped_column(ForeignKey("trainers.id", ondelete="CASCADE"), primary_key=True)
    first_name: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    last_name: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    age: Mapped[Optional[int]] = mapped_column(Integer(), nullable=True)
    birth_date: Mapped[Optional[date]] = mapped_column(Date(), nullable=True)
    city_id: Mapped[Optional[int]] = mapped_column(ForeignKey("cities.id", ondelete="SET NULL"), nullable=True)
    experience_years: Mapped[Optional[int]] = mapped_column(Integer(), nullable=True)
    #: Кто этот специалист своими словами: «Тренер», «Спортивный психолог», «Хореограф».
    #: Свободный текст с подсказками, не enum — см. src/shared/specialist_roles.py.
    #: NULL = анкета заполнялась до появления поля; читается как «Тренер».
    #: Кэш ``specialist_roles_join`` для каталога; канон — ``specialist_roles``.
    specialist_role: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    specialist_roles: Mapped[Optional[list]] = mapped_column(JSONB(), nullable=True)
    #: Работает ли онлайн. Независимо от trainers.arena_work_format='online': тот —
    #: fallback «физической площадки нет вообще», здесь — «есть зал И есть онлайн».
    online_enabled: Mapped[bool] = mapped_column(nullable=False, server_default="false")
    #: Когда специалист закончил первичную настройку. Отличает «ещё не настраивал»
    #: от «настроил и сознательно без расписания» — хаб по-разному ведёт себя в этих
    #: двух случаях (src/application/trainer_hub_action_inbox.py).
    onboarding_completed_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    description: Mapped[Optional[str]] = mapped_column(Text(), nullable=True)
    phone: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    contacts: Mapped[Optional[str]] = mapped_column(Text(), nullable=True)
    education: Mapped[Optional[str]] = mapped_column(Text(), nullable=True)
    rating_avg: Mapped[Optional[float]] = mapped_column(nullable=True)
    rating_count: Mapped[int] = mapped_column(Integer(), server_default="0", nullable=False)
    session_duration_minutes: Mapped[Optional[int]] = mapped_column(Integer(), nullable=True, server_default="45")
    min_hours_before_booking: Mapped[int] = mapped_column(
        Integer(), nullable=False, server_default="3"
    )  # Only slots at least this many *working* hours (08:00–22:00 Minsk) from now are bookable by clients
    group_classes_enabled: Mapped[bool] = mapped_column(
        nullable=False, server_default="false"
    )  # When false, schedule UI/API disallow capacity > 1; opt-in via profile toggle
    # One-time onboarding funnel: first confirmed/completed booking + share-link tip (never repeat after cancel).
    first_booking_milestone_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    share_catalog_tip_sent_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    catalog_listed_invite_push_sent_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    moderation_readiness_notified_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Hub «Не сейчас» on the catalog invite. Server-side because a refusal must survive a
    # different device or a cleared cache — otherwise we keep asking someone who said no.
    catalog_invite_dismissed_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # P1/P2 (PRD): redeem — auto write-off on no-show for pass/cert; skip — do not redeem.
    pass_cert_no_show_policy: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default="redeem"
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    trainer: Mapped["Trainer"] = relationship(back_populates="profile", lazy="raise")


class TrainerEducation(Base):
    """Structured trainer education entries with moderation lifecycle."""
    __tablename__ = "trainer_education"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    trainer_id: Mapped[int] = mapped_column(ForeignKey("trainers.id", ondelete="CASCADE"), nullable=False, index=True)
    education_type: Mapped[str] = mapped_column(
        Enum(*TRAINER_EDUCATION_TYPES, name="trainer_education_type_enum", create_constraint=True),
        nullable=False,
    )
    institution_name: Mapped[str] = mapped_column(String(160), nullable=False)
    program_or_title: Mapped[str] = mapped_column(String(180), nullable=False)
    degree_level: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    country: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    city: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    start_year: Mapped[Optional[int]] = mapped_column(Integer(), nullable=True)
    end_year: Mapped[Optional[int]] = mapped_column(Integer(), nullable=True)
    is_in_progress: Mapped[bool] = mapped_column(nullable=False, server_default="false")
    document_url: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    # Uploaded diploma/certificate photos (list of {"file_key", "file_key_list"} dicts).
    document_photos: Mapped[Optional[dict]] = mapped_column(JSONB(), nullable=True)
    moderation_status: Mapped[str] = mapped_column(
        Enum(*TRAINER_EDU_MOD_STATUSES, name="trainer_education_moderation_status_enum", create_constraint=True),
        nullable=False,
        default=TRAINER_EDU_MOD_PENDING,
        server_default=TRAINER_EDU_MOD_PENDING,
    )
    moderation_comment: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    approved_snapshot: Mapped[bool] = mapped_column(nullable=False, server_default="false")
    approved_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    approved_by_admin_id: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)
    supersedes_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("trainer_education.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class TrainerEducationModerationEvent(Base):
    """Audit trail for moderation decisions over trainer education rows."""
    __tablename__ = "trainer_education_moderation_events"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    trainer_education_id: Mapped[int] = mapped_column(
        ForeignKey("trainer_education.id", ondelete="CASCADE"), nullable=False, index=True
    )
    admin_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    decision: Mapped[str] = mapped_column(String(16), nullable=False)
    reason: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class TrainerCatalogEvent(Base):
    """
    Every change of ``trainers.catalog_state`` — the reason a trainer can never leave the
    public catalog silently (TASK-140, migration 0206).

    Written only from ``src.application.trainer_catalog_state.set_catalog_state``, in the same
    transaction as the column update. ``reason`` is the machine code the UI and tests match on;
    ``reason_detail`` is the sentence shown to the trainer (moderator comment, list of fields
    that went missing). ``from_state`` is NULL only for a trainer's first event.
    """
    __tablename__ = "trainer_catalog_events"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    trainer_id: Mapped[int] = mapped_column(
        ForeignKey("trainers.id", ondelete="CASCADE"), nullable=False
    )
    from_state: Mapped[Optional[str]] = mapped_column(String(24), nullable=True)
    to_state: Mapped[str] = mapped_column(String(24), nullable=False)
    reason: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    reason_detail: Mapped[Optional[str]] = mapped_column(Text(), nullable=True)
    actor_type: Mapped[str] = mapped_column(String(16), nullable=False)
    actor_id: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class TrainerPhoto(Base):
    """Metadata only. Actual files live in S3 (S3_ENDPOINT + S3_BUCKET); file_key = object key in bucket."""
    __tablename__ = "trainer_photos"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    trainer_id: Mapped[int] = mapped_column(ForeignKey("trainers.id", ondelete="CASCADE"), nullable=False)
    file_key: Mapped[str] = mapped_column(String(512), nullable=False)  # S3 object key
    sort_order: Mapped[int] = mapped_column(Integer(), server_default="0", nullable=False)

    trainer: Mapped["Trainer"] = relationship(back_populates="photos", lazy="raise")


class TrainerRating(Base):
    """Client rating 1–5 for a trainer; optional review text. One rating per (trainer_id, client_telegram_id)."""
    __tablename__ = "trainer_ratings"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    trainer_id: Mapped[int] = mapped_column(ForeignKey("trainers.id", ondelete="CASCADE"), nullable=False, index=True)
    client_telegram_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    rating: Mapped[int] = mapped_column(Integer(), nullable=False)  # 1..5
    review_text: Mapped[Optional[str]] = mapped_column(Text(), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    #: None — текста нет; pending → approved / rejected (публично виден только approved).
    review_status: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    reviewed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    reviewed_by: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)


class Service(Base):
    """Catalog of services (e.g. hockey, figure skating). Admin fills; trainer picks."""
    __tablename__ = "services"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    sort_order: Mapped[int] = mapped_column(Integer(), server_default="0", nullable=False)
    #: Plain text for client catalog «Подробнее» modal (what it is, for whom). Editable in DB / admin.
    client_summary: Mapped[Optional[str]] = mapped_column(Text(), nullable=True)
    slug: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    vertical_key: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    effort_profile: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    scenario_tags: Mapped[Optional[dict]] = mapped_column(JSONB(), nullable=True)
    #: Услуга, которую тренер вписал сам, когда наш список не подошёл. Живёт в той же
    #: таблице (переиспользуем trainer_services, фильтры, абонементы), но с is_public=false.
    created_by_trainer_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("trainers.id", ondelete="SET NULL"), nullable=True
    )
    #: false — услуга видна только на карточке автора и в его расписании, но не в общем
    #: фильтре каталога. Админ «поднимает» удачную формулировку в общий список, выставив true.
    is_public: Mapped[bool] = mapped_column(nullable=False, server_default="true")
    #: Направление каталога (публичная услуга справочника), в котором показывается своя услуга.
    #: ``direction_decided_at`` NULL — админ ещё не разбирал; задано при NULL направлении —
    #: «не показывать»; заданы оба — привязана. Автор решения — ``direction_decided_by`` (Telegram id).
    direction_service_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("services.id", ondelete="SET NULL"), nullable=True
    )
    direction_decided_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    direction_decided_by: Mapped[Optional[int]] = mapped_column(BigInteger(), nullable=True)

    trainers: Mapped[list["Trainer"]] = relationship(
        "Trainer", secondary="trainer_services", back_populates="services", lazy="raise"
    )


# --- Client ↔ Trainer edge-state graph ---

class ClientTrainerEdge(Base):
    """
    One row per (client_id, trainer_id) pair — the live state of a client-trainer relationship.

    Design intent: edge-state, not a ledger of relation types.
    Orthogonal flags:
      is_saved    — client explicitly bookmarked this trainer (UX wishlist + intent signal)
      is_primary  — client's "main" trainer for context_type/context_id (overlay, never replaces history)
    Counters:
      completed_count — completed bookings with this trainer (strength signal for ranking/home)
    Timestamps:
      saved_at            — when last saved (recency signal; None if never saved)
      last_booking_at     — latest booking created (any status)
      last_completed_at   — latest completed booking (strongest engagement signal)
      last_interaction_at — latest of any meaningful interaction (union of above)
      created_at          — edge first created

    context_type / context_id: reserved for future scope; unused in APIs (always NULL until used).
    Enforced uniquely on (client_id, trainer_id) — one logical relationship row per pair
    (EPIC1 Slice 5: was (telegram_id, trainer_id) — one row per Telegram account shared across
    every client profile of that account. ``client_id`` is the real per-profile identity now, so a
    guardian/child profile gets its own "мой тренер"/saved/notify state instead of the parent's.
    ``telegram_id`` stays NOT NULL and keeps storing the *account's* Telegram id — still needed to
    address push notifications, since a guardian profile has no Telegram chat of its own).
    """
    __tablename__ = "client_trainer_edges"
    __table_args__ = (
        UniqueConstraint(
            "client_id", "trainer_id",
            name="uq_client_trainer_pair",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    client_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("clients.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    telegram_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("client_sessions.telegram_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    trainer_id: Mapped[int] = mapped_column(
        ForeignKey("trainers.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    # --- flags (orthogonal) ---
    is_saved: Mapped[bool] = mapped_column(nullable=False, server_default="false")
    is_primary: Mapped[bool] = mapped_column(nullable=False, server_default="false")
    # One-shot: cleared after notification is sent
    notify_when_slots: Mapped[bool] = mapped_column(nullable=False, server_default="false")

    # --- strength counters ---
    completed_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")

    # --- recency timestamps ---
    saved_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    notify_when_slots_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    last_booking_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    last_completed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    last_interaction_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    # --- catalog context (align primary service with primary-trainer tier) ---
    last_booking_service_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("services.id", ondelete="SET NULL"), nullable=True
    )
    saved_catalog_service_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("services.id", ondelete="SET NULL"), nullable=True
    )

    # --- contextual primary scope (future-proof, unused in initial UI) ---
    context_type: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    context_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)


ICE_WATCH_KIND_SESSIONS = "sessions"
ICE_WATCH_KIND_SCHEDULE_FRESH = "schedule_fresh"
ICE_WATCH_KIND_SEASON_OPEN = "season_open"
ICE_WATCH_KINDS = (
    ICE_WATCH_KIND_SESSIONS,
    ICE_WATCH_KIND_SCHEDULE_FRESH,
    ICE_WATCH_KIND_SEASON_OPEN,
)


class ClientIceWatch(Base):
    """Client subscription: ice sessions on an arena matching a filter, or schedule refresh."""

    __tablename__ = "client_ice_watches"
    __table_args__ = (
        UniqueConstraint(
            "client_id",
            "arena_id",
            "watch_kind",
            name="uq_client_ice_watch_client_arena_kind",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    client_id: Mapped[int] = mapped_column(ForeignKey("clients.id", ondelete="CASCADE"), nullable=False, index=True)
    telegram_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("client_sessions.telegram_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    arena_id: Mapped[int] = mapped_column(ForeignKey("arenas.id", ondelete="CASCADE"), nullable=False, index=True)
    city_id: Mapped[Optional[int]] = mapped_column(ForeignKey("cities.id", ondelete="SET NULL"), nullable=True)
    watch_kind: Mapped[str] = mapped_column(String(32), nullable=False)
    filter_json: Mapped[dict] = mapped_column(JSONB(), nullable=False, server_default="{}")
    active: Mapped[bool] = mapped_column(nullable=False, server_default="true")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    last_notified_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    # TASK-328: latest future session date at subscription; only sessions past it are «new».
    baseline_horizon_date: Mapped[Optional[date]] = mapped_column(Date(), nullable=True)
    # Сеансы, о которых подписчик уже знает: следующие проходы пишут только про новые и снятые.
    known_sessions: Mapped[Optional[list]] = mapped_column(JSONB(), nullable=True)
    failed_attempts: Mapped[int] = mapped_column(Integer(), nullable=False, server_default="0")
    deactivated_reason: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)


ICE_WATCH_DEACTIVATED_UNREACHABLE = "unreachable"
ICE_WATCH_DEACTIVATED_FAILED = "failed"


class ClientIceWatchDelivery(Base):
    """One send attempt of an ice watch reminder (TASK-328). Ids only — no message text."""

    __tablename__ = "client_ice_watch_deliveries"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    watch_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("client_ice_watches.id", ondelete="CASCADE"), nullable=False
    )
    client_id: Mapped[int] = mapped_column(Integer(), nullable=False)
    arena_id: Mapped[int] = mapped_column(Integer(), nullable=False)
    attempted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    ok: Mapped[bool] = mapped_column(nullable=False)
    error: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)


class ClientMerge(Base):
    """
    Audit trail for ``merge_clients_use_cases.merge_clients``: duplicate client
    ``from_client_id`` absorbed into ``to_client_id`` (e.g. trainer mistyped a client's
    phone, client later self-registered with the correct one under a fresh row).

    ``from_client_id`` is not an FK — that row no longer exists in ``clients`` once the
    merge it records has run. ``snapshot`` holds both rows' pre-merge state and per-table
    moved-row counts, so an incident can be reconstructed without re-querying live data.
    """
    __tablename__ = "client_merges"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    from_client_id: Mapped[int] = mapped_column(nullable=False, index=True)
    to_client_id: Mapped[int] = mapped_column(
        ForeignKey("clients.id", ondelete="CASCADE"), nullable=False, index=True
    )
    merged_by_trainer_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("trainers.id", ondelete="SET NULL"), nullable=True
    )
    snapshot: Mapped[dict] = mapped_column(JSONB(), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


# --- Client bot session (one row per telegram_id); city_id for future cities table ---
CLIENT_STATE_IDLE = "idle"
CLIENT_STATE_TRAINER_SELECTED = "trainer_selected"


class ClientSession(Base):
    """Client bot: current step and choices (city, service, trainer). Extensible via payload."""
    __tablename__ = "client_sessions"

    telegram_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    state: Mapped[str] = mapped_column(String(32), nullable=False, default=CLIENT_STATE_IDLE)
    city_id: Mapped[Optional[int]] = mapped_column(ForeignKey("cities.id", ondelete="SET NULL"), nullable=True)
    selected_service_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("services.id", ondelete="SET NULL"), nullable=True
    )
    selected_trainer_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("trainers.id", ondelete="SET NULL"), nullable=True
    )
    selected_arena_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("arenas.id", ondelete="SET NULL"), nullable=True
    )
    payload: Mapped[Optional[dict]] = mapped_column(JSONB, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Client(Base):
    """
    Client identity: telegram_id (bot user) or vk_user_id (MAX/VK Mini App); a trainer-added
    client has neither until the trainer's personal link binds one. ``phone_normalized`` is a
    contact for lookup, not an identity: one family number may belong to several clients.
    """
    __tablename__ = "clients"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    telegram_id: Mapped[Optional[int]] = mapped_column(BigInteger, unique=True, nullable=True, index=True)
    vk_user_id: Mapped[Optional[int]] = mapped_column(BigInteger, unique=True, nullable=True, index=True)
    telegram_username: Mapped[Optional[str]] = mapped_column(String(64), nullable=True, index=True)
    first_name: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    middle_name: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    last_name: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    phone: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    phone_normalized: Mapped[Optional[str]] = mapped_column(String(32), nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
    problematic: Mapped[bool] = mapped_column(nullable=False, server_default="false")
    # Onboarding demo identity: a sandbox client is excluded from CRM scope, stats, rhythm hints,
    # automated notifications and reminders. Lives only to show the trainer how the system feels.
    is_sandbox: Mapped[bool] = mapped_column(nullable=False, server_default="false")

    bookings: Mapped[list["Booking"]] = relationship(back_populates="client", lazy="raise")
    client_requests: Mapped[list["ClientRequest"]] = relationship(back_populates="client", lazy="raise")


class ClientFamilyAccessMember(Base):
    """Extra Telegram user sharing the primary ``clients`` row (owner stays on ``clients.telegram_id``)."""

    __tablename__ = "client_family_access_members"
    __table_args__ = (
        UniqueConstraint("member_telegram_id", name="uq_cfam_member_telegram"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    primary_client_id: Mapped[int] = mapped_column(
        ForeignKey("clients.id", ondelete="CASCADE"), nullable=False, index=True
    )
    member_telegram_id: Mapped[int] = mapped_column(BigInteger(), nullable=False)
    telegram_username: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    invited_by_telegram_id: Mapped[Optional[int]] = mapped_column(BigInteger(), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


# --- Client profile links: one account can act as several profiles (self + children) ---
# Orthogonal to ClientFamilyAccessMember above: that table is "several Telegram accounts
# share ONE clients row" (e.g. both parents see the same kid's bookings). This table is the
# mirror case — "one Telegram account acts as SEVERAL clients rows" (one parent, several kids,
# each with independent booking history). See docs/adr/004-multi-profile-clients.md.
CLIENT_PROFILE_ROLE_SELF = "self"
CLIENT_PROFILE_ROLE_GUARDIAN = "guardian"


class ClientProfileLink(Base):
    """Which Telegram/VK account (``account_telegram_id``) may act as which client profile."""

    __tablename__ = "client_profile_links"
    __table_args__ = (
        UniqueConstraint(
            "account_telegram_id", "profile_client_id", name="uq_client_profile_links_account_profile"
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    account_telegram_id: Mapped[int] = mapped_column(BigInteger(), nullable=False, index=True)
    profile_client_id: Mapped[int] = mapped_column(
        ForeignKey("clients.id", ondelete="CASCADE"), nullable=False, index=True
    )
    role: Mapped[str] = mapped_column(String(16), nullable=False, server_default=CLIENT_PROFILE_ROLE_GUARDIAN)
    is_default: Mapped[bool] = mapped_column(nullable=False, server_default="false")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


# --- Trainer-private notes about clients ---


class TrainerClientNote(Base):
    """Per-trainer private dossier about a client: profile fields + legacy note."""
    __tablename__ = "trainer_client_notes"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    trainer_id: Mapped[int] = mapped_column(ForeignKey("trainers.id", ondelete="CASCADE"), nullable=False, index=True)
    client_id: Mapped[int] = mapped_column(ForeignKey("clients.id", ondelete="CASCADE"), nullable=False, index=True)
    note: Mapped[Optional[str]] = mapped_column(Text(), nullable=True)
    goals: Mapped[Optional[str]] = mapped_column(Text(), nullable=True)
    limitations: Mapped[Optional[str]] = mapped_column(Text(), nullable=True)
    level: Mapped[Optional[str]] = mapped_column(Text(), nullable=True)
    season_goal: Mapped[Optional[str]] = mapped_column(Text(), nullable=True)
    preferred_booking_daypart: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class TrainerClientEntry(Base):
    """Timeline entry: dated note about a client (e.g. after a session)."""
    __tablename__ = "trainer_client_entries"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    trainer_id: Mapped[int] = mapped_column(ForeignKey("trainers.id", ondelete="CASCADE"), nullable=False)
    client_id: Mapped[int] = mapped_column(ForeignKey("clients.id", ondelete="CASCADE"), nullable=False)
    content: Mapped[str] = mapped_column(Text(), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class TrainerClientTag(Base):
    """Quick-access tag for a client (e.g. 'Травма колена', 'Цель: аксель')."""
    __tablename__ = "trainer_client_tags"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    trainer_id: Mapped[int] = mapped_column(ForeignKey("trainers.id", ondelete="CASCADE"), nullable=False)
    client_id: Mapped[int] = mapped_column(ForeignKey("clients.id", ondelete="CASCADE"), nullable=False)
    tag: Mapped[str] = mapped_column(String(100), nullable=False)
    category: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class TrainerClientRoster(Base):
    """Explicit CRM link: trainer added client in «Мои клиенты» before any booking."""

    __tablename__ = "trainer_client_roster"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    trainer_id: Mapped[int] = mapped_column(ForeignKey("trainers.id", ondelete="CASCADE"), nullable=False, index=True)
    client_id: Mapped[int] = mapped_column(ForeignKey("clients.id", ondelete="CASCADE"), nullable=False, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


RELAY_SESSION_OPEN = "open"
RELAY_SESSION_CLOSED = "closed"
RELAY_SENDER_TRAINER = "trainer"
RELAY_SENDER_CLIENT = "client"


class TrainerClientRelaySession(Base):
    """Bot-mediated chat when trainer↔client cannot use native Telegram DM (e.g. no @username)."""

    __tablename__ = "trainer_client_relay_sessions"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    trainer_id: Mapped[int] = mapped_column(ForeignKey("trainers.id", ondelete="CASCADE"), nullable=False)
    client_id: Mapped[int] = mapped_column(ForeignKey("clients.id", ondelete="CASCADE"), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="open")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    closed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class TrainerClientRelayMessage(Base):
    __tablename__ = "trainer_client_relay_messages"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    session_id: Mapped[int] = mapped_column(
        ForeignKey("trainer_client_relay_sessions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    sender_role: Mapped[str] = mapped_column(String(16), nullable=False)
    body_text: Mapped[str] = mapped_column(Text(), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


# --- Trainer schedule: weekly template → generated slots for booking ---

class TrainerScheduleTemplate(Base):
    """Weekly pattern: e.g. 'every Monday 10:00 for 60 min'. Trainer adds these; we generate concrete slots."""
    __tablename__ = "trainer_schedule_templates"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    trainer_id: Mapped[int] = mapped_column(ForeignKey("trainers.id", ondelete="CASCADE"), nullable=False)
    day_of_week: Mapped[int] = mapped_column(Integer(), nullable=False)  # 0=Monday .. 6=Sunday
    start_time: Mapped[time] = mapped_column(Time(), nullable=False)  # e.g. 10:00
    duration_minutes: Mapped[int] = mapped_column(Integer(), nullable=False, server_default="60")
    capacity: Mapped[int] = mapped_column(Integer(), nullable=False, server_default="1")
    service_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("services.id", ondelete="SET NULL"), nullable=True, index=True
    )  # Required when capacity > 1 (group slot for this service).
    arena_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("arenas.id", ondelete="SET NULL"), nullable=True, index=True
    )  # Group: venue on rows; individual: optional override (NULL → trainer default when generating slots).

    trainer: Mapped["Trainer"] = relationship(back_populates="schedule_templates", lazy="raise")


class TrainingGroup(Base):
    """Long-term cohort: roster, recurring schedule, optional catalog listing for recruitment."""

    __tablename__ = "training_groups"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    trainer_id: Mapped[int] = mapped_column(ForeignKey("trainers.id", ondelete="CASCADE"), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    service_id: Mapped[int] = mapped_column(ForeignKey("services.id", ondelete="RESTRICT"), nullable=False)
    arena_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("arenas.id", ondelete="SET NULL"), nullable=True, index=True
    )
    max_members: Mapped[int] = mapped_column(Integer(), nullable=False, server_default="10")
    status: Mapped[str] = mapped_column(String(20), nullable=False, server_default="draft")
    season_start_date: Mapped[Optional[date]] = mapped_column(Date(), nullable=True)
    catalog_visible: Mapped[bool] = mapped_column(default=False, server_default="false")
    catalog_pitch: Mapped[Optional[str]] = mapped_column(Text(), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class TrainingGroupScheduleRule(Base):
    """One recurring weekday + time within a training group."""

    __tablename__ = "training_group_schedule_rules"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    training_group_id: Mapped[int] = mapped_column(
        ForeignKey("training_groups.id", ondelete="CASCADE"), nullable=False, index=True
    )
    day_of_week: Mapped[int] = mapped_column(Integer(), nullable=False)  # 0=Monday .. 6=Sunday
    start_time: Mapped[time] = mapped_column(Time(), nullable=False)
    duration_minutes: Mapped[int] = mapped_column(Integer(), nullable=False, server_default="60")


class TrainingGroupMember(Base):
    __tablename__ = "training_group_members"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    training_group_id: Mapped[int] = mapped_column(
        ForeignKey("training_groups.id", ondelete="CASCADE"), nullable=False, index=True
    )
    client_id: Mapped[int] = mapped_column(ForeignKey("clients.id", ondelete="CASCADE"), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False, server_default="active")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    __table_args__ = (UniqueConstraint("training_group_id", "client_id", name="uq_training_group_member"),)


class TrainingGroupJoinRequest(Base):
    __tablename__ = "training_group_join_requests"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    training_group_id: Mapped[int] = mapped_column(
        ForeignKey("training_groups.id", ondelete="CASCADE"), nullable=False, index=True
    )
    client_id: Mapped[int] = mapped_column(ForeignKey("clients.id", ondelete="CASCADE"), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False, server_default="pending")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class GroupAttendancePrompt(Base):
    """RSVP: one row per (group slot, member); send_at when to Telegram-prompt attendance."""

    __tablename__ = "group_attendance_prompts"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    slot_id: Mapped[int] = mapped_column(ForeignKey("slots.id", ondelete="CASCADE"), nullable=False, index=True)
    client_id: Mapped[int] = mapped_column(ForeignKey("clients.id", ondelete="CASCADE"), nullable=False, index=True)
    training_group_id: Mapped[int] = mapped_column(
        ForeignKey("training_groups.id", ondelete="CASCADE"), nullable=False, index=True
    )
    send_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="pending")
    response: Mapped[Optional[str]] = mapped_column(String(8), nullable=True)
    responded_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    booking_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("bookings.id", ondelete="SET NULL"), nullable=True
    )
    error: Mapped[Optional[str]] = mapped_column(Text(), nullable=True)
    sent_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (UniqueConstraint("slot_id", "client_id", name="uq_group_attendance_prompt_slot_client"),)


class Slot(Base):
    """Concrete bookable slot: one date + time window. Generated from templates or added manually."""
    __tablename__ = "slots"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    trainer_id: Mapped[int] = mapped_column(ForeignKey("trainers.id", ondelete="CASCADE"), nullable=False)
    slot_date: Mapped[date] = mapped_column(Date(), nullable=False)
    start_time: Mapped[time] = mapped_column(Time(), nullable=False)
    end_time: Mapped[time] = mapped_column(Time(), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="available")  # available | booked | cancelled
    capacity: Mapped[int] = mapped_column(Integer(), nullable=False, server_default="1")
    service_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("services.id", ondelete="SET NULL"), nullable=True, index=True
    )  # Set when capacity > 1: group slot is for this service only.
    arena_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("arenas.id", ondelete="SET NULL"), nullable=True, index=True
    )  # Venue for this slot (group: fixed; individual: default from trainer).
    # Explicit format. NULL arena is not enough: a trainer with no rink yet can still
    # publish in-person slots (is_online false) for non-online services, or online slots.
    is_online: Mapped[bool] = mapped_column(nullable=False, server_default="false")
    training_group_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("training_groups.id", ondelete="SET NULL"), nullable=True, index=True
    )  # Set when slot is generated from a cohort (TrainingGroup).
    # Set only when the recurring auto-booking cycle INSERTed this window itself (not when it
    # reused a trainer's window): detaching the rule may then drop the emptied slot.
    created_for_recurring_client_slot_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("recurring_client_slots.id", ondelete="SET NULL"), nullable=True
    )

    trainer: Mapped["Trainer"] = relationship(back_populates="slots", lazy="raise")


class Booking(Base):
    """Client booking: one slot, client (FK), service (FK), per-booking comment. notified_at when trainer was pushed."""
    __tablename__ = "bookings"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    slot_id: Mapped[int] = mapped_column(ForeignKey("slots.id", ondelete="CASCADE"), nullable=False)
    trainer_id: Mapped[int] = mapped_column(ForeignKey("trainers.id", ondelete="CASCADE"), nullable=False)
    client_id: Mapped[int] = mapped_column(ForeignKey("clients.id", ondelete="CASCADE"), nullable=False, index=True)
    service_id: Mapped[int] = mapped_column(
        ForeignKey("services.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    client_comment: Mapped[Optional[str]] = mapped_column(Text(), nullable=True)
    client_request_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("client_requests.id", ondelete="SET NULL"), nullable=True, index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    notified_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    client_notified_trainer_booked_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    trainer_confirm_reminder_sent_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    client_booking_completed_push_sent_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    client_cancel_comment: Mapped[Optional[str]] = mapped_column(Text(), nullable=True)
    # Resolved venue for this booking (primary when client chose "any arena", or explicit primary filter).
    arena_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("arenas.id", ondelete="SET NULL"), nullable=True, index=True
    )
    service_price_variant_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("trainer_service_price_variants.id", ondelete="SET NULL"), nullable=True, index=True
    )
    booking_price_cents: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    price_tier_kind: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)  # tariff code snapshot
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, server_default="pending"
    )  # pending|confirmed|completed|cancelled|declined|no_show|payment_dispute|trainer_removed
    # Onboarding demo booking: excluded from stats, revenue, rhythm hints, reminders, repeat-gap pings,
    # inactive-client loop. Still claims the first-booking milestone so TTV step 2 mirrors real UX.
    is_sandbox: Mapped[bool] = mapped_column(nullable=False, server_default="false")
    # When status becomes cancelled: trainer / client / bulk system reasons. Stats omit recurring_detach & roster_detach churn.
    cancellation_source: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    # TASK-351: откуда пришёл клиент, записавшийся сам (src/application/booking_source.py).
    # NULL — запись тренера или старая запись. Места — без FK: аналитика не роняет запись.
    source: Mapped[Optional[str]] = mapped_column(String(24), nullable=True)
    source_arena_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    source_city_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    # Set when this booking was created by recurring materialization (trainer CRM «постоянный клиент»).
    recurring_client_slot_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("recurring_client_slots.id", ondelete="SET NULL"), nullable=True, index=True
    )

    client: Mapped["Client"] = relationship(back_populates="bookings", lazy="raise")


class Reminder(Base):
    """Client reminder for a booking: when and what to send to Telegram."""
    __tablename__ = "reminders"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    booking_id: Mapped[int] = mapped_column(ForeignKey("bookings.id", ondelete="CASCADE"), nullable=False, index=True)
    client_telegram_id: Mapped[int] = mapped_column(BigInteger, nullable=False, index=True)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)  # e.g. before_24h, before_2h
    send_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")  # pending | sent | failed | cancelled
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    sent_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    error: Mapped[Optional[str]] = mapped_column(Text(), nullable=True)
    # Extra booking ids (same client, same calendar day) covered by this single push; ordered by slot start.
    merged_booking_ids: Mapped[Optional[list[int]]] = mapped_column(JSONB, nullable=True)


# --- Client "leave request" when no suitable trainer found ---
REQUEST_STATUS_NEW = "new"
REQUEST_STATUS_CONTACTED = "contacted"
REQUEST_STATUS_ARCHIVED = "archived"


class ClientRequest(Base):
    """Client left a request: city + service + optional comment; optional trainer_id for personalized."""
    __tablename__ = "client_requests"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    client_id: Mapped[int] = mapped_column(ForeignKey("clients.id", ondelete="CASCADE"), nullable=False, index=True)
    city_id: Mapped[int] = mapped_column(ForeignKey("cities.id", ondelete="CASCADE"), nullable=False)
    service_id: Mapped[int] = mapped_column(ForeignKey("services.id", ondelete="CASCADE"), nullable=False)
    trainer_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("trainers.id", ondelete="SET NULL"), nullable=True, index=True
    )
    comment: Mapped[Optional[str]] = mapped_column(Text(), nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default=REQUEST_STATUS_NEW)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    no_response_reminder_sent_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    client: Mapped["Client"] = relationship(back_populates="client_requests", lazy="raise")


class ClientRequestResponse(Base):
    """Trainer responded to a client request: can fulfill it (one response per request per trainer)."""
    __tablename__ = "client_request_responses"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    client_request_id: Mapped[int] = mapped_column(
        ForeignKey("client_requests.id", ondelete="CASCADE"), nullable=False, index=True
    )
    trainer_id: Mapped[int] = mapped_column(
        ForeignKey("trainers.id", ondelete="CASCADE"), nullable=False, index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ClientRequestDecline(Base):
    """Trainer declined a request: hidden from their list; client is not notified."""
    __tablename__ = "client_request_declines"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    client_request_id: Mapped[int] = mapped_column(
        ForeignKey("client_requests.id", ondelete="CASCADE"), nullable=False, index=True
    )
    trainer_id: Mapped[int] = mapped_column(
        ForeignKey("trainers.id", ondelete="CASCADE"), nullable=False, index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


# --- Pass products (trainer-defined subscription) and instances (client-owned) ---


class TrainerPassProduct(Base):
    """Trainer-defined pass product: e.g. '5 sessions for 200 BYN'. Clients buy these."""
    __tablename__ = "trainer_pass_products"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    trainer_id: Mapped[int] = mapped_column(
        ForeignKey("trainers.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    sessions_total: Mapped[int] = mapped_column(Integer(), nullable=False)
    price_cents: Mapped[int] = mapped_column(Integer(), nullable=False)
    # NULL = no clock. A set value is whole days from the moment the trainer issues the pass.
    validity_days: Mapped[Optional[int]] = mapped_column(Integer(), nullable=True)
    is_active: Mapped[bool] = mapped_column(nullable=False, server_default="true")
    sort_order: Mapped[int] = mapped_column(Integer(), server_default="0", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class TrainerPassProductService(Base):
    """Pass applies to listed services only; absence of rows for a product means all trainer services."""

    __tablename__ = "trainer_pass_product_services"

    pass_product_id: Mapped[int] = mapped_column(
        ForeignKey("trainer_pass_products.id", ondelete="CASCADE"), primary_key=True
    )
    service_id: Mapped[int] = mapped_column(ForeignKey("services.id", ondelete="CASCADE"), primary_key=True)


class TrainerPassProductTier(Base):
    """Pass applies to listed tier_kinds only; absence of rows means all price tiers are covered."""

    __tablename__ = "trainer_pass_product_tiers"

    pass_product_id: Mapped[int] = mapped_column(
        ForeignKey("trainer_pass_products.id", ondelete="CASCADE"), primary_key=True
    )
    tier_kind: Mapped[str] = mapped_column(String(64), primary_key=True)


# Client-owned pass instance: trainer issued after client paid externally (no platform payment)
PASS_INSTANCE_STATUS_ACTIVE = "active"
PASS_INSTANCE_STATUS_USED_UP = "used_up"
PASS_INSTANCE_STATUS_CANCELLED = "cancelled"


class PassInstance(Base):
    """One pass held by a client. Issued by trainer when client paid externally. Sessions deducted on completed booking."""
    __tablename__ = "pass_instances"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    client_id: Mapped[int] = mapped_column(
        ForeignKey("clients.id", ondelete="CASCADE"), nullable=False, index=True
    )
    pass_product_id: Mapped[int] = mapped_column(
        ForeignKey("trainer_pass_products.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    sessions_remaining: Mapped[int] = mapped_column(Integer(), nullable=False)
    sessions_total: Mapped[int] = mapped_column(Integer(), nullable=False)
    price_cents: Mapped[int] = mapped_column(Integer(), nullable=False)
    source_certificate_instance_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("certificate_instances.id", ondelete="SET NULL"), nullable=True, index=True
    )
    issued_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, server_default=PASS_INSTANCE_STATUS_ACTIVE
    )  # active | used_up | cancelled


class PassRedemption(Base):
    """One pass session redeemed for a completed booking. History/audit."""
    __tablename__ = "pass_redemptions"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    booking_id: Mapped[int] = mapped_column(
        ForeignKey("bookings.id", ondelete="CASCADE"), nullable=False, unique=True, index=True
    )
    pass_instance_id: Mapped[int] = mapped_column(
        ForeignKey("pass_instances.id", ondelete="CASCADE"), nullable=False, index=True
    )
    redeemed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class CertificateBookingCredit(Base):
    """Certificate balance applied to a completed booking (trainer analytics; avoids double revenue)."""

    __tablename__ = "certificate_booking_credits"

    booking_id: Mapped[int] = mapped_column(
        ForeignKey("bookings.id", ondelete="CASCADE"), nullable=False, primary_key=True
    )
    certificate_instance_id: Mapped[int] = mapped_column(
        ForeignKey("certificate_instances.id", ondelete="CASCADE"), nullable=False, index=True
    )
    amount_cents: Mapped[int] = mapped_column(Integer(), nullable=False)


class TrainerCertificateProduct(Base):
    """Trainer-defined certificate: fixed amount (e.g. 100 BYN) or 'any amount'. Info only for clients."""
    __tablename__ = "trainer_certificate_products"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    trainer_id: Mapped[int] = mapped_column(
        ForeignKey("trainers.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(128), nullable=False, default="Подарочный сертификат")
    description: Mapped[Optional[str]] = mapped_column(Text(), nullable=True)
    amount_cents: Mapped[Optional[int]] = mapped_column(Integer(), nullable=True)  # NULL = "любая сумма"
    expires_in_days: Mapped[Optional[int]] = mapped_column(Integer(), nullable=True)
    sort_order: Mapped[int] = mapped_column(Integer(), server_default="0", nullable=False)
    is_active: Mapped[bool] = mapped_column(nullable=False, server_default="true")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


# Issued certificate: trainer gave code to client; client_id nullable (may be issued without account)
CERTIFICATE_INSTANCE_STATUS_ACTIVE = "active"
CERTIFICATE_INSTANCE_STATUS_REDEEMED = "redeemed"
CERTIFICATE_INSTANCE_STATUS_CANCELLED = "cancelled"


class CertificateInstance(Base):
    """One issued certificate: code for client to redeem with trainer."""
    __tablename__ = "certificate_instances"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    trainer_id: Mapped[int] = mapped_column(
        ForeignKey("trainers.id", ondelete="CASCADE"), nullable=False, index=True
    )
    certificate_product_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("trainer_certificate_products.id", ondelete="SET NULL"), nullable=True
    )
    purchased_by_name: Mapped[Optional[str]] = mapped_column(Text(), nullable=True)
    client_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("clients.id", ondelete="SET NULL"), nullable=True, index=True
    )
    activated_client_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("clients.id", ondelete="SET NULL"), nullable=True, index=True
    )
    recipient_name: Mapped[str] = mapped_column(Text(), nullable=False)
    amount_cents: Mapped[int] = mapped_column(Integer(), nullable=False)
    amount_remaining_cents: Mapped[Optional[int]] = mapped_column(Integer(), nullable=True)
    code: Mapped[str] = mapped_column(String(32), nullable=False, unique=True)
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, server_default=CERTIFICATE_INSTANCE_STATUS_ACTIVE
    )  # active | redeemed | cancelled
    issued_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    redeemed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    recipient_email: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    recipient_phone: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    file_url: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    #: pending|ready|failed — PDF/S3/email happen in the background (TASK-142/AC-002),
    #: not inline in POST /trainer/certificate-issue. See certificate_use_cases.process_pending_certificate_files_batch.
    file_status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="pending")
    file_error: Mapped[Optional[str]] = mapped_column(Text(), nullable=True)


# --- Trainer subscription to platform (billing: trial + paid plans) ---

SUBSCRIPTION_STATUS_TRIAL = "trial"
SUBSCRIPTION_STATUS_ACTIVE = "active"
SUBSCRIPTION_STATUS_PAST_DUE = "past_due"
SUBSCRIPTION_STATUS_CANCELLED = "cancelled"

INVOICE_STATUS_DRAFT = "draft"
INVOICE_STATUS_SENT = "sent"
INVOICE_STATUS_PAID = "paid"
INVOICE_STATUS_OVERDUE = "overdue"
INVOICE_STATUS_CANCELLED = "cancelled"

# Subscription tiers: hierarchical access levels (analytics > online > crm)
SUBSCRIPTION_TIER_NONE = "none"  # No active subscription or expired
SUBSCRIPTION_TIER_CRM = "crm"
SUBSCRIPTION_TIER_ONLINE = "online"
SUBSCRIPTION_TIER_ANALYTICS = "analytics"

SUBSCRIPTION_TIERS = (
    SUBSCRIPTION_TIER_CRM,
    SUBSCRIPTION_TIER_ONLINE,
    SUBSCRIPTION_TIER_ANALYTICS,
)

# Tier hierarchy for access checks: higher index = more access
SUBSCRIPTION_TIER_LEVELS = {
    SUBSCRIPTION_TIER_NONE: 0,
    SUBSCRIPTION_TIER_CRM: 1,
    SUBSCRIPTION_TIER_ONLINE: 2,
    SUBSCRIPTION_TIER_ANALYTICS: 3,
}


class SubscriptionPlan(Base):
    """Tariff plan for trainer platform subscription (trial or paid)."""
    __tablename__ = "subscription_plans"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    price_cents: Mapped[int] = mapped_column(Integer(), nullable=False)
    period_days: Mapped[int] = mapped_column(Integer(), nullable=False)
    is_trial: Mapped[bool] = mapped_column(nullable=False, server_default="false")
    sort_order: Mapped[int] = mapped_column(Integer(), server_default="0", nullable=False)


class TrainerSubscription(Base):
    """One subscription period per trainer: trial or paid. Active when expires_at > now() and status in (trial, active)."""
    __tablename__ = "trainer_subscriptions"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    trainer_id: Mapped[int] = mapped_column(
        ForeignKey("trainers.id", ondelete="CASCADE"), nullable=False, index=True
    )
    plan_id: Mapped[int] = mapped_column(
        ForeignKey("subscription_plans.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    tier: Mapped[Optional[str]] = mapped_column(
        Enum(*SUBSCRIPTION_TIERS, name="subscription_tier_enum", create_constraint=False),
        nullable=True,
    )  # Canonical base is crm; legacy values may exist until migrated
    modules: Mapped[dict] = mapped_column(
        JSONB,
        nullable=False,
        server_default='{"online": false, "analytics": false, "groups": false}',
    )  # Independent add-ons; each implies CRM base when true
    # 1 / 3 / 12 — last paid billing period for tier mock checkout (UX: "current" on period tab)
    billing_period_months: Mapped[Optional[int]] = mapped_column(Integer(), nullable=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)  # trial, active, past_due, cancelled
    payment_external_id: Mapped[Optional[str]] = mapped_column(String(256), nullable=True)
    # NULL = welcome trial granted but N-day countdown not started (waits for first real completed).
    trial_clock_started_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    trial_roi_recap_sent_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    reminder_sent_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class TrainerInvoice(Base):
    """Invoice for trainer subscription (one per period). Paid via checkout link or manual bank transfer."""
    __tablename__ = "trainer_invoices"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    trainer_id: Mapped[int] = mapped_column(
        ForeignKey("trainers.id", ondelete="CASCADE"), nullable=False, index=True
    )
    subscription_plan_id: Mapped[int] = mapped_column(
        ForeignKey("subscription_plans.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    amount_cents: Mapped[int] = mapped_column(Integer(), nullable=False)
    period_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    period_end: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    due_date: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)  # draft, sent, paid, overdue, cancelled
    paid_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    payment_external_id: Mapped[Optional[str]] = mapped_column(String(256), nullable=True)
    # When set, paid catalog checkout (tier/constructor): confirm applies modules + billing_period_months to trainer_subscriptions.
    checkout_modules: Mapped[Optional[dict]] = mapped_column(JSONB, nullable=True)
    checkout_billing_period_months: Mapped[Optional[int]] = mapped_column(Integer(), nullable=True)
    checkout_bundle_tier: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    # Referral "wallet": list price before proration; bonus days applied at payment confirm (redeemed from balance).
    referral_bonus_days_applied: Mapped[int] = mapped_column(Integer(), nullable=False, server_default="0")
    amount_cents_before_referral: Mapped[Optional[int]] = mapped_column(Integer(), nullable=True)


class SubscriptionTierPricing(Base):
    """Admin-editable pricing for subscription tiers (crm/online/analytics).

    One row per (tier, price_group) — ``price_group`` (e.g. ``BY_BASE``/``RU_BASE``/
    ``RU_MOSCOW``) lets the same tier have different prices for different city groups,
    resolved via ``src.shared.currency.resolve_price_group``.
    """
    __tablename__ = "subscription_tier_pricing"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    tier: Mapped[str] = mapped_column(
        Enum(*SUBSCRIPTION_TIERS, name="subscription_tier_enum", create_constraint=False),
        nullable=False,
    )
    price_group: Mapped[str] = mapped_column(String(16), server_default="BY_BASE", nullable=False)
    price_cents: Mapped[int] = mapped_column(Integer(), nullable=False)
    currency: Mapped[str] = mapped_column(String(8), server_default="BYN", nullable=False)
    period_days: Mapped[int] = mapped_column(Integer(), nullable=False)
    name_ru: Mapped[str] = mapped_column(String(128), nullable=False)
    short_description_ru: Mapped[Optional[str]] = mapped_column(Text(), nullable=True)
    bullets_json: Mapped[Optional[dict]] = mapped_column(JSONB, nullable=True)
    display_order: Mapped[int] = mapped_column(Integer(), server_default="0", nullable=False)
    is_active: Mapped[bool] = mapped_column(nullable=False, server_default="true")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        UniqueConstraint("tier", "price_group", name="uq_subscription_tier_pricing_tier_group"),
    )


class SubscriptionTierPricingAudit(Base):
    """Audit trail for tier pricing changes by admin."""
    __tablename__ = "subscription_tier_pricing_audit"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    tier_pricing_id: Mapped[int] = mapped_column(
        ForeignKey("subscription_tier_pricing.id", ondelete="CASCADE"), nullable=False, index=True
    )
    admin_telegram_id: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)
    changed_fields: Mapped[dict] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class SubscriptionModulePeriodPricing(Base):
    """Surcharge pricing per module (online, analytics, groups) for 1/3/12 month periods.

    One row per (module, period_months, price_group) — see ``SubscriptionTierPricing``.
    """

    __tablename__ = "subscription_module_period_pricing"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    module: Mapped[str] = mapped_column(String(32), nullable=False)
    period_months: Mapped[int] = mapped_column(Integer(), nullable=False)
    price_group: Mapped[str] = mapped_column(String(16), server_default="BY_BASE", nullable=False)
    price_cents: Mapped[int] = mapped_column(Integer(), nullable=False)
    period_days: Mapped[int] = mapped_column(Integer(), nullable=False)
    currency: Mapped[str] = mapped_column(String(8), server_default="BYN", nullable=False)
    name_ru: Mapped[str] = mapped_column(String(128), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        UniqueConstraint(
            "module", "period_months", "price_group", name="uq_subscription_module_period_group"
        ),
    )


# --- Support: messages from clients/trainers to admins ---

SUPPORT_FROM_CLIENT = "client"
SUPPORT_FROM_TRAINER = "trainer"
SUPPORT_STATUS_NEW = "new"
SUPPORT_STATUS_REPLIED = "replied"
SUPPORT_STATUS_CLOSED = "closed"


class SupportMessage(Base):
    """One support ticket: user writes, admin can reply. from_role = client|trainer for which bot to use when sending reply."""
    __tablename__ = "support_messages"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    from_telegram_id: Mapped[int] = mapped_column(BigInteger, nullable=False, index=True)
    from_role: Mapped[str] = mapped_column(String(16), nullable=False)  # client | trainer
    message_text: Mapped[str] = mapped_column(Text(), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="new")  # new | replied | closed
    admin_reply_text: Mapped[Optional[str]] = mapped_column(Text(), nullable=True)
    admin_replied_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    admin_telegram_id: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)


# --- Legal: documents (e.g. trainer terms) and trainer acceptances ---


class LegalDocument(Base):
    """Legal document stored in bucket (HTML/PDF), versioned in DB by code + version."""
    __tablename__ = "legal_documents"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    code: Mapped[str] = mapped_column(String(64), nullable=False, index=True)  # e.g. 'trainer_terms'
    version: Mapped[int] = mapped_column(Integer(), nullable=False)
    title: Mapped[Optional[str]] = mapped_column(String(256), nullable=True)
    file_key: Mapped[str] = mapped_column(String(512), nullable=False)  # key in bucket, e.g. legal/trainer_terms_v1.html
    is_active: Mapped[bool] = mapped_column(nullable=False, server_default="false")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class TrainerAgreement(Base):
    """Trainer accepted specific version of a legal document (e.g. trainer_terms v1)."""
    __tablename__ = "trainer_agreements"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    trainer_id: Mapped[int] = mapped_column(
        ForeignKey("trainers.id", ondelete="CASCADE"), nullable=False, index=True
    )
    document_id: Mapped[int] = mapped_column(
        ForeignKey("legal_documents.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    accepted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    accepted_version: Mapped[int] = mapped_column(Integer(), nullable=False)


# --- Referral program (B2B: trainer invites trainer) ---

REFERRAL_CREDIT_REASON_ACCRUAL = "referral_accrual"
REFERRAL_CREDIT_REASON_ACCRUAL_ONBOARDING = "referral_accrual_onboarding"
REFERRAL_CREDIT_REASON_ACCRUAL_FIRST_BOOKING = "referral_accrual_first_booking"
REFERRAL_CREDIT_REASON_ACCRUAL_PAYMENT = "referral_accrual_payment"
REFERRAL_CREDIT_REASON_REDEMPTION = "subscription_redemption"
REFERRAL_CREDIT_REASON_ADMIN = "admin_adjustment"
REFERRAL_CREDIT_REASON_EXPIRY = "expiry"

REFERRAL_CREDIT_REASONS = (
    REFERRAL_CREDIT_REASON_ACCRUAL,
    REFERRAL_CREDIT_REASON_ACCRUAL_ONBOARDING,
    REFERRAL_CREDIT_REASON_ACCRUAL_FIRST_BOOKING,
    REFERRAL_CREDIT_REASON_ACCRUAL_PAYMENT,
    REFERRAL_CREDIT_REASON_REDEMPTION,
    REFERRAL_CREDIT_REASON_ADMIN,
    REFERRAL_CREDIT_REASON_EXPIRY,
)

# Positive referral-program accruals (excludes admin/redemption/expiry) — for caps and stats.
REFERRAL_PROGRAM_ACCRUAL_REASONS = (
    REFERRAL_CREDIT_REASON_ACCRUAL,
    REFERRAL_CREDIT_REASON_ACCRUAL_ONBOARDING,
    REFERRAL_CREDIT_REASON_ACCRUAL_FIRST_BOOKING,
    REFERRAL_CREDIT_REASON_ACCRUAL_PAYMENT,
)


class TrainerReferral(Base):
    """Attribution: which trainer referred which new trainer."""
    __tablename__ = "trainer_referrals"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    referrer_id: Mapped[int] = mapped_column(
        ForeignKey("trainers.id", ondelete="CASCADE"), nullable=False, index=True
    )
    referred_id: Mapped[int] = mapped_column(
        ForeignKey("trainers.id", ondelete="CASCADE"), nullable=False, unique=True, index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    attribution_expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    credit_granted_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    onboarding_bonus_granted_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    first_booking_bonus_granted_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class TrainerReferralCredit(Base):
    """Ledger of referral credit movements: accrual, redemption, admin adjustments."""
    __tablename__ = "trainer_referral_credits"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    trainer_id: Mapped[int] = mapped_column(
        ForeignKey("trainers.id", ondelete="CASCADE"), nullable=False, index=True
    )
    amount_days: Mapped[int] = mapped_column(Integer(), nullable=False)
    reason: Mapped[str] = mapped_column(String(64), nullable=False)
    referral_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("trainer_referrals.id", ondelete="SET NULL"), nullable=True
    )
    subscription_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("trainer_subscriptions.id", ondelete="SET NULL"), nullable=True
    )
    note: Mapped[Optional[str]] = mapped_column(Text(), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    created_by_admin_id: Mapped[Optional[int]] = mapped_column(BigInteger(), nullable=True)


# --- Lead Mode: anonymous demand signals (proof of demand for post-trial trainers) ---
# Append-only event log. dedup_hash collapses refresh storms inside 24h windows.
# No user identifiers stored — only hash(ip||ua||trainer_id||day) which is irreversible.

DEMAND_EVENT_PROFILE_VIEW = "profile_view"
DEMAND_EVENT_CONTACT_CLICK = "contact_click"
DEMAND_EVENT_BOOKING_ATTEMPT_BLOCKED = "booking_attempt_blocked"
DEMAND_EVENT_CATALOG_FAVORITE = "catalog_favorite"

# TASK-397: базовая линия карточки. Те же строки, без новой таблицы: kind в БД — строка,
# не CHECK. В пересчёт Lead Mode (profile_view / contact_click / …) эти kind не входят.
DEMAND_EVENT_TRAINER_CARD_VIEW = "trainer_card_view"
DEMAND_EVENT_CARD_CTA_TAP = "card_cta_tap"
DEMAND_EVENT_BOOKING_FORM_OPEN = "booking_form_open"
DEMAND_EVENT_BOOKING_SUBMIT = "booking_submit"
DEMAND_EVENT_BOOKING_CONFIRMED = "booking_confirmed"
DEMAND_EVENT_LINK_REG_FIRST_TAP = "link_reg_first_tap"

DEMAND_EVENT_KINDS = (
    DEMAND_EVENT_PROFILE_VIEW,
    DEMAND_EVENT_CONTACT_CLICK,
    DEMAND_EVENT_BOOKING_ATTEMPT_BLOCKED,
    DEMAND_EVENT_CATALOG_FAVORITE,
    DEMAND_EVENT_TRAINER_CARD_VIEW,
    DEMAND_EVENT_CARD_CTA_TAP,
    DEMAND_EVENT_BOOKING_FORM_OPEN,
    DEMAND_EVENT_BOOKING_SUBMIT,
    DEMAND_EVENT_BOOKING_CONFIRMED,
    DEMAND_EVENT_LINK_REG_FIRST_TAP,
)

DEMAND_SOURCE_CATALOG = "catalog"
DEMAND_SOURCE_DIRECT_LINK = "direct_link"
DEMAND_SOURCE_SEARCH = "search"
DEMAND_SOURCE_BOT = "bot"
DEMAND_SOURCE_CLIENT_APP = "client_app"
# Opened via a shared trainer profile link (client→friend recommendation loop)
DEMAND_SOURCE_CLIENT_SHARE = "client_share"

DEMAND_SOURCES = (
    DEMAND_SOURCE_CATALOG,
    DEMAND_SOURCE_DIRECT_LINK,
    DEMAND_SOURCE_SEARCH,
    DEMAND_SOURCE_BOT,
    DEMAND_SOURCE_CLIENT_APP,
    DEMAND_SOURCE_CLIENT_SHARE,
)


class TrainerDemandEvent(Base):
    """Anonymous proof-of-demand event for a trainer's public presence (Lead Mode)."""
    __tablename__ = "trainer_demand_events"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    trainer_id: Mapped[int] = mapped_column(
        ForeignKey("trainers.id", ondelete="CASCADE"), nullable=False
    )
    kind: Mapped[str] = mapped_column(String(40), nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    source: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)
    # sha256(ip || ua || trainer_id || day) — irreversible, narrow window. Never store IP/UA in cleartext.
    dedup_hash: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    payload: Mapped[dict] = mapped_column(JSONB, nullable=False, server_default="{}")


# ---------------------------------------------------------------------------
# Client share events (TASK-096, gate G-P5) — what a client sent into a chat.
#
# Deliberately not trainer_demand_events: that one is Lead Mode and requires trainer_id,
# while the headline artifact is a city's ice schedule, which has no trainer at all.
# ---------------------------------------------------------------------------

CLIENT_SHARE_KIND_ICE_CITY_DAY = "ice_city_day"
CLIENT_SHARE_KIND_TRAINER = "trainer"
# TASK-146: «Поделиться» с карточки конкретного места (каток, зал, магазин).
CLIENT_SHARE_KIND_PLACE = "place"
# TASK-146: «Поделиться подборкой» — город + тип места + окно времени (/c/{город}).
CLIENT_SHARE_KIND_SELECTION = "selection"

CLIENT_SHARE_KINDS = (
    CLIENT_SHARE_KIND_ICE_CITY_DAY,
    CLIENT_SHARE_KIND_TRAINER,
    CLIENT_SHARE_KIND_PLACE,
    CLIENT_SHARE_KIND_SELECTION,
)


class ClientShareEvent(Base):
    """Append-only: a client opened the Telegram share dialog for one artifact."""
    __tablename__ = "client_share_events"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    share_context: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)
    city_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("cities.id", ondelete="SET NULL"), nullable=True
    )
    arena_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("arenas.id", ondelete="SET NULL"), nullable=True
    )
    trainer_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("trainers.id", ondelete="SET NULL"), nullable=True
    )
    # sha256(telegram_id || kind || day) — irreversible. Counts people, not identities.
    actor_hash: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    payload: Mapped[dict] = mapped_column(JSONB, nullable=False, server_default="{}")


# ---------------------------------------------------------------------------
# «Пойдёшь со мной на каток?» (TASK-231). One card, many answers.
# session_id is SET NULL: parsers delete ice_sessions rows that leave the schedule.
# The card keeps arena_id + kind + the UTC window. Status is read with status_key,
# stored only as sha256. Repeat answers dedupe on sha256(device_token), not actor_hash.
# ---------------------------------------------------------------------------

_INVITE_CODE_CHECK = "code ~ '^[23456789abcdefghjkmnpqrstuvwxyz]{8}$'"
_INVITE_KIND_CHECK = "kind IN ('public_skate', 'open_ice', 'hockey_practice', 'hockey_match')"


class IceInvite(Base):
    """A public invite card pointing at one real catalog session."""

    __tablename__ = "ice_invites"
    __table_args__ = (
        UniqueConstraint("code", name="uq_ice_invites_code"),
        CheckConstraint(_INVITE_CODE_CHECK, name="ck_ice_invites_code"),
        CheckConstraint(_INVITE_KIND_CHECK, name="ck_ice_invites_kind"),
        CheckConstraint("session_id IS NULL OR match_id IS NULL", name="ck_ice_invites_one_target"),
        CheckConstraint(
            "char_length(from_name) BETWEEN 1 AND 20",
            name="ck_ice_invites_from_name",
        ),
        CheckConstraint(
            "to_name IS NULL OR char_length(to_name) BETWEEN 1 AND 20",
            name="ck_ice_invites_to_name",
        ),
        Index("ix_ice_invites_parent_code", "parent_code"),
        Index("ix_ice_invites_created_at", "created_at"),
        Index("ix_ice_invites_session_id", "session_id"),
        Index("ix_ice_invites_match_id", "match_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    code: Mapped[str] = mapped_column(String(8), nullable=False)
    status_key_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    session_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("ice_sessions.id", ondelete="SET NULL"), nullable=True
    )
    # TASK-304: открытка на домашний матч Динамо вместо сеанса льда (одно из двух).
    match_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("hockey_matches.id", ondelete="SET NULL"), nullable=True
    )
    arena_id: Mapped[int] = mapped_column(
        ForeignKey("arenas.id", ondelete="CASCADE"), nullable=False
    )
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    starts_at_utc: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ends_at_utc: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    to_name: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    from_name: Mapped[str] = mapped_column(String(20), nullable=False)
    show_price: Mapped[bool] = mapped_column(nullable=False, server_default=text("false"))
    parent_code: Mapped[Optional[str]] = mapped_column(String(8), nullable=True)
    creator_actor_hash: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    first_opened_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class IceInviteAnswer(Base):
    """One «да» on an invite. Unique per card and device token hash."""

    __tablename__ = "ice_invite_answers"
    __table_args__ = (
        UniqueConstraint(
            "invite_id",
            "responder_key",
            name="uq_ice_invite_answers_invite_responder",
        ),
        CheckConstraint("tries BETWEEN 0 AND 10", name="ck_ice_invite_answers_tries"),
        CheckConstraint("resist_ms BETWEEN 0 AND 600000", name="ck_ice_invite_answers_resist"),
        CheckConstraint("falls BETWEEN 0 AND 5", name="ck_ice_invite_answers_falls"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    invite_id: Mapped[int] = mapped_column(
        ForeignKey("ice_invites.id", ondelete="CASCADE"), nullable=False
    )
    responder_key: Mapped[str] = mapped_column(String(64), nullable=False)
    responder_actor_hash: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    answered_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    tries: Mapped[int] = mapped_column(SmallInteger(), nullable=False)
    resist_ms: Mapped[int] = mapped_column(Integer(), nullable=False)
    falls: Mapped[int] = mapped_column(SmallInteger(), nullable=False)
    tricked: Mapped[bool] = mapped_column(nullable=False)


# ---------------------------------------------------------------------------
# Lead Mode recovery nudges (D+0..D+30 reactivation series — idempotency log).
# ---------------------------------------------------------------------------

RECOVERY_STEP_D0 = "d0"
RECOVERY_STEP_D3 = "d3"
RECOVERY_STEP_D14 = "d14"
RECOVERY_STEP_D30 = "d30"

# Order matters: the loop fires the highest-eligible step at each tick, so steps with smaller
# offsets must come first. Days are anchored to last_subscription_expires_at.
RECOVERY_STEPS_ORDERED: tuple[tuple[str, int], ...] = (
    (RECOVERY_STEP_D0, 0),
    (RECOVERY_STEP_D3, 3),
    (RECOVERY_STEP_D14, 14),
    (RECOVERY_STEP_D30, 30),
)

RECOVERY_STEP_KEYS = tuple(s for s, _ in RECOVERY_STEPS_ORDERED)


# ---------------------------------------------------------------------------
# Care pulse — silence-aware presence check-in (trainers + clients).
# ---------------------------------------------------------------------------

CARE_PULSE_AUDIENCE_TRAINER = "trainer"
CARE_PULSE_AUDIENCE_CLIENT = "client"

CARE_PULSE_KIND_TOMORROW_PLAN = "tomorrow_plan"
CARE_PULSE_KIND_OPEN_SLOTS = "open_slots"
CARE_PULSE_KIND_INVITE_BACK = "invite_back"
CARE_PULSE_KIND_QUIET_CHECKIN = "quiet_checkin"
CARE_PULSE_KIND_CONFIRMED_BOOKING = "confirmed_booking"


class CarePulse(Base):
    """One honest Telegram check-in. Cooldown + unique (audience, recipient, kind, context)."""

    __tablename__ = "care_pulses"
    __table_args__ = (
        UniqueConstraint(
            "audience",
            "recipient_id",
            "kind",
            "context_key",
            name="uq_care_pulses_audience_recipient_kind_ctx",
        ),
        Index(
            "ix_care_pulses_audience_recipient_sent",
            "audience",
            "recipient_id",
            "sent_at",
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    audience: Mapped[str] = mapped_column(String(16), nullable=False)
    recipient_id: Mapped[int] = mapped_column(Integer(), nullable=False)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    context_key: Mapped[str] = mapped_column(String(64), nullable=False)
    sent_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class TrainerRecoveryNudge(Base):
    """Idempotency log for Lead Mode recovery series. One row per (trainer_id, step) — append-only."""
    __tablename__ = "trainer_recovery_nudges"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    trainer_id: Mapped[int] = mapped_column(
        ForeignKey("trainers.id", ondelete="CASCADE"), nullable=False
    )
    step: Mapped[str] = mapped_column(String(8), nullable=False)
    sent_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    expires_at_anchor: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


# ---------------------------------------------------------------------------
# Onboarding reactivation nudges (D+1/D+3/D+7 series for stalled onboarding — idempotency log).
# ---------------------------------------------------------------------------

ONBOARDING_NUDGE_STEP_D1 = "d1"
ONBOARDING_NUDGE_STEP_D3 = "d3"
ONBOARDING_NUDGE_STEP_D7 = "d7"

# Order matters: the loop fires the highest-eligible step at each tick, so steps with smaller
# offsets must come first. Days are anchored to trainers.created_at (≈ Telegram link moment).
ONBOARDING_NUDGE_STEPS_ORDERED: tuple[tuple[str, int], ...] = (
    (ONBOARDING_NUDGE_STEP_D1, 1),
    (ONBOARDING_NUDGE_STEP_D3, 3),
    (ONBOARDING_NUDGE_STEP_D7, 7),
)

# TASK-035: a trainer whose trial burned out before they finished onboarding is otherwise total
# silence (no LEAD_MODE reachable from pending_profile). This step is deliberately NOT part of
# ONBOARDING_NUDGE_STEPS_ORDERED — that list is calendar offsets from created_at, but trial length
# is configurable (see resolve_trial_period_days), so this step is scheduled off the trainer's
# actual trial expiry instead (see get_trial_expired_days_ago).
ONBOARDING_NUDGE_STEP_TRIAL_OVER = "trialend"

ONBOARDING_NUDGE_STEP_KEYS = tuple(s for s, _ in ONBOARDING_NUDGE_STEPS_ORDERED) + (
    ONBOARDING_NUDGE_STEP_TRIAL_OVER,
)


# ---------------------------------------------------------------------------
# Profile enrichment after first real booking (tariffs / «что не входит»).
# ---------------------------------------------------------------------------

PROFILE_NUDGE_STEP_P1 = "p1"
PROFILE_NUDGE_STEP_P8 = "p8"
PROFILE_NUDGE_STEP_P21 = "p21"

# Days since first non-sandbox booking. Largest-unfired, same as onboarding reactivation.
PROFILE_NUDGE_STEPS_ORDERED: tuple[tuple[str, int], ...] = (
    (PROFILE_NUDGE_STEP_P1, 1),
    (PROFILE_NUDGE_STEP_P8, 8),
    (PROFILE_NUDGE_STEP_P21, 21),
)

PROFILE_NUDGE_STEP_KEYS = tuple(s for s, _ in PROFILE_NUDGE_STEPS_ORDERED)


class TrainerProfileNudge(Base):
    """Idempotency log for post-booking profile enrichment series. One row per (trainer_id, step)."""

    __tablename__ = "trainer_profile_nudges"
    __table_args__ = (
        UniqueConstraint("trainer_id", "step", name="ux_profile_nudges_trainer_step"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    trainer_id: Mapped[int] = mapped_column(
        ForeignKey("trainers.id", ondelete="CASCADE"), nullable=False
    )
    step: Mapped[str] = mapped_column(String(8), nullable=False)
    sent_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class TrainerOnboardingNudge(Base):
    """Idempotency log for onboarding reactivation series. One row per (trainer_id, step) — append-only."""
    __tablename__ = "trainer_onboarding_nudges"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    trainer_id: Mapped[int] = mapped_column(
        ForeignKey("trainers.id", ondelete="CASCADE"), nullable=False
    )
    step: Mapped[str] = mapped_column(String(8), nullable=False)
    sent_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    # Stage id (see trainer_onboarding_recovery_use_cases) at the moment this step was sent —
    # lets us audit which nudge copy a trainer actually received.
    stage_anchor: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)


class TrainerFeatureFirstUse(Base):
    """
    Idempotency log for TASK-028 feature-adoption tracking. One row per (trainer_id, feature),
    ever — atomic ``INSERT ... ON CONFLICT DO NOTHING`` claims it exactly once (see
    ``trainer_feature_tracking.record_feature_first_use``). Small table by construction: at
    most ``len(FEATURE_KEYS)`` rows per trainer for the trainer's whole lifetime.
    """

    __tablename__ = "trainer_feature_first_use"
    __table_args__ = (
        UniqueConstraint("trainer_id", "feature", name="ux_feature_first_use_trainer_feature"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    trainer_id: Mapped[int] = mapped_column(
        ForeignKey("trainers.id", ondelete="CASCADE"), nullable=False
    )
    feature: Mapped[str] = mapped_column(String(32), nullable=False)
    first_used_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class TrainerHintDismissal(Base):
    """
    TASK-029: server-side «Не сейчас» for hub rhythm hints. One row per (trainer_id, hint_id)
    — upserted, not append-only (unlike the nudge logs above): ``snooze_until`` moves forward
    each time the trainer dismisses the same hint again after it returned. ``dismissed_at`` is
    the most recent dismissal timestamp, kept for display/audit; the *decision* of whether the
    hint is currently hidden is ``snooze_until > now()``, checked in
    ``trainer_hint_dismissal_use_cases.get_active_snoozes``.
    """

    __tablename__ = "trainer_hint_dismissals"
    __table_args__ = (
        UniqueConstraint("trainer_id", "hint_id", name="ux_hint_dismissals_trainer_hint"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    trainer_id: Mapped[int] = mapped_column(
        ForeignKey("trainers.id", ondelete="CASCADE"), nullable=False
    )
    hint_id: Mapped[str] = mapped_column(String(32), nullable=False)
    dismissed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    snooze_until: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class TrainerClientMatchDismissal(Base):
    """
    Trainer said «разные люди» to «Похоже, это Анна из вашего списка» — the pair
    (``client_id`` who came by themselves, ``other_client_id`` from the trainer's list)
    is never offered again.
    """

    __tablename__ = "trainer_client_match_dismissals"
    __table_args__ = (
        UniqueConstraint(
            "trainer_id", "client_id", "other_client_id", name="ux_client_match_dismissals_pair"
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    trainer_id: Mapped[int] = mapped_column(ForeignKey("trainers.id", ondelete="CASCADE"), nullable=False)
    client_id: Mapped[int] = mapped_column(ForeignKey("clients.id", ondelete="CASCADE"), nullable=False)
    other_client_id: Mapped[int] = mapped_column(ForeignKey("clients.id", ondelete="CASCADE"), nullable=False)
    dismissed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


# «Компания на лёд». Снимок сеанса живёт отдельно от ice_sessions: у сеанса нет version.
class IceCompanyEvent(Base):
    __tablename__ = "ice_company_events"
    __table_args__ = (
        UniqueConstraint("source_ref", name="uq_ice_company_events_source_ref"),
        CheckConstraint(
            "kind IN ('public_skate', 'open_ice', 'hockey_practice', 'hockey_match')",
            name="ck_ice_company_events_kind",
        ),
        CheckConstraint("version >= 1", name="ck_ice_company_events_version"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    source_ref: Mapped[str] = mapped_column(String(64), nullable=False)
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ends_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    venue_ref: Mapped[str] = mapped_column(String(64), nullable=False)
    venue_label: Mapped[str] = mapped_column(String(120), nullable=False)
    city_id: Mapped[int] = mapped_column(ForeignKey("cities.id", ondelete="RESTRICT"), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("1"))
    cancelled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class IceCompany(Base):
    __tablename__ = "ice_companies"
    __table_args__ = (
        UniqueConstraint("public_code", name="uq_ice_companies_public_code"),
        CheckConstraint(
            "public_code ~ '^[23456789abcdefghjkmnpqrstuvwxyz]{8}$'",
            name="ck_ice_companies_public_code",
        ),
        CheckConstraint(
            "status IN ('open', 'cancelled', 'expired')",
            name="ck_ice_companies_status",
        ),
        CheckConstraint("char_length(name) <= 40", name="ck_ice_companies_name"),
        Index("ix_ice_companies_organizer_status", "organizer_ref", "status"),
        Index("ix_ice_companies_event_id", "event_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    public_code: Mapped[str] = mapped_column(String(8), nullable=False)
    name: Mapped[str] = mapped_column(String(40), nullable=False, server_default=text("''"))
    organizer_ref: Mapped[str] = mapped_column(String(80), nullable=False)
    event_id: Mapped[int] = mapped_column(
        ForeignKey("ice_company_events.id", ondelete="CASCADE"), nullable=False
    )
    event_version: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    card_dirty: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    # Организатор получил карточку для чата. Пустое — компания заведена молча, ради ответа «Иду/Не смогу».
    invited_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class IceCompanyResponse(Base):
    __tablename__ = "ice_company_responses"
    __table_args__ = (
        UniqueConstraint("company_id", "participant_key", name="uq_ice_company_responses_participant"),
        CheckConstraint(
            "status IN ('going', 'maybe', 'cant')",
            name="ck_ice_company_responses_status",
        ),
        CheckConstraint(
            "source IN ('tg', 'web', 'viber')",
            name="ck_ice_company_responses_source",
        ),
        CheckConstraint("char_length(display_name) BETWEEN 1 AND 20", name="ck_ice_company_responses_name"),
        Index("ix_ice_company_responses_company", "company_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    company_id: Mapped[int] = mapped_column(
        ForeignKey("ice_companies.id", ondelete="CASCADE"), nullable=False
    )
    participant_key: Mapped[str] = mapped_column(String(80), nullable=False)
    display_name: Mapped[str] = mapped_column(String(20), nullable=False)
    status: Mapped[str] = mapped_column(String(8), nullable=False)
    source: Mapped[str] = mapped_column(String(8), nullable=False)
    avatar_file_key: Mapped[Optional[str]] = mapped_column(String(160), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class IceCompanyMessage(Base):
    __tablename__ = "ice_company_messages"
    __table_args__ = (
        CheckConstraint(
            "inline_message_id IS NOT NULL OR (chat_id IS NOT NULL AND message_id IS NOT NULL)",
            name="ck_ice_company_messages_target",
        ),
        Index("ix_ice_company_messages_company", "company_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    company_id: Mapped[int] = mapped_column(
        ForeignKey("ice_companies.id", ondelete="CASCADE"), nullable=False
    )
    chat_id: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)
    message_id: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)
    inline_message_id: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    last_render_hash: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    is_group: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))



class AdminTrainerContact(Base):
    """Admin marked «написали» for a trainer (journey list). One row per trainer, removed on unmark."""

    __tablename__ = "admin_trainer_contacts"

    trainer_id: Mapped[int] = mapped_column(ForeignKey("trainers.id", ondelete="CASCADE"), primary_key=True)
    contacted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    admin_telegram_id: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)


class ArenaScheduleSource(Base):
    """Admin's record of where an arena's schedule comes from and how we collect it.

    No row = nothing set by hand; the effective mode is derived from ``ice_parser_jobs``
    (see ``admin_ice_sources.effective_fetch_mode``).
    """

    __tablename__ = "arena_schedule_sources"

    arena_id: Mapped[int] = mapped_column(ForeignKey("arenas.id", ondelete="CASCADE"), primary_key=True)
    source_url: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    source_kind: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    fetch_mode: Mapped[str] = mapped_column(String(16), nullable=False)  # server | byip | manual | none
    publish_days: Mapped[list[int]] = mapped_column(ARRAY(SmallInteger()), nullable=False, server_default="{}")
    remind: Mapped[bool] = mapped_column(nullable=False, server_default="false")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_by: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)


class ArenaScheduleInbox(Base):
    """A schedule screenshot from the admin's phone: pending → parsed (Claude) → published | rejected."""

    __tablename__ = "arena_schedule_inbox"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    arena_id: Mapped[int] = mapped_column(ForeignKey("arenas.id", ondelete="CASCADE"), nullable=False)
    file_key: Mapped[str] = mapped_column(String(255), nullable=False)
    content_type: Mapped[str] = mapped_column(String(64), nullable=False)
    uploaded_by: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)
    uploaded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="pending")
    parsed: Mapped[Optional[dict]] = mapped_column(JSONB(), nullable=True)
    parsed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    published_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    published_count: Mapped[Optional[int]] = mapped_column(Integer(), nullable=True)
    note: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)


# --- TASK-343: сезонные (зимние) катки и хоккейные коробки -------------------------
# Точка = ``arenas`` (venue_type='outdoor') + 1:1 ``seasonal_rinks`` + запись на сезон.
# Отметки людей — ``seasonal_rink_marks``; статус считает ``src.shared.winter_status``.
class SeasonalRink(Base):
    __tablename__ = "seasonal_rinks"
    __table_args__ = (
        CheckConstraint("kind IN ('rink', 'hockey_box')", name="ck_seasonal_rinks_kind"),
        CheckConstraint(
            "geocode_precision IN ('osm_exact', 'house', 'street', 'city', 'manual', 'none')",
            name="ck_seasonal_rinks_precision",
        ),
    )

    arena_id: Mapped[int] = mapped_column(ForeignKey("arenas.id", ondelete="CASCADE"), primary_key=True)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    operator: Mapped[Optional[str]] = mapped_column(String(256), nullable=True)
    is_paid: Mapped[Optional[bool]] = mapped_column(Boolean(), nullable=True)
    price_note: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    #: школьная коробка: «часто занята под хоккей и занятия школы»
    often_hockey: Mapped[bool] = mapped_column(Boolean(), nullable=False, server_default=text("false"))
    geocode_precision: Mapped[str] = mapped_column(String(16), nullable=False, server_default="none")
    #: ключ идемпотентного импорта (хэш города + названия + адреса)
    source_key: Mapped[Optional[str]] = mapped_column(String(64), nullable=True, unique=True)
    name_source: Mapped[str] = mapped_column(String(10), nullable=False, server_default="source")
    same_complex_id: Mapped[Optional[int]] = mapped_column(Integer(), nullable=True)
    pin_manual: Mapped[bool] = mapped_column(Boolean(), nullable=False, server_default=text("false"))
    #: сигналы «точки больше нет» считаются только после этого момента (админ вернул точку)
    gone_reset_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class SeasonalRinkSeason(Base):
    __tablename__ = "seasonal_rink_seasons"
    __table_args__ = (
        UniqueConstraint("arena_id", "season", name="uq_seasonal_rink_seasons_arena_season"),
        CheckConstraint(
            "state IN ('waiting', 'flooded', 'stale', 'closed', 'hidden')",
            name="ck_seasonal_rink_seasons_state",
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger(), primary_key=True, autoincrement=True)
    arena_id: Mapped[int] = mapped_column(ForeignKey("arenas.id", ondelete="CASCADE"), nullable=False)
    #: 2026 = сезон 2026/27
    season: Mapped[int] = mapped_column(SmallInteger(), nullable=False)
    state: Mapped[str] = mapped_column(String(12), nullable=False, server_default="waiting")
    state_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    state_source: Mapped[str] = mapped_column(String(12), nullable=False, server_default="import")
    quality: Mapped[Optional[str]] = mapped_column(String(8), nullable=True)
    dispute: Mapped[bool] = mapped_column(Boolean(), nullable=False, server_default=text("false"))
    doubtful: Mapped[bool] = mapped_column(Boolean(), nullable=False, server_default=text("false"))
    admin_confirmed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    #: люди набрали баллы «залит», ждём подтверждения админа; публично остаётся «ждём заливку»
    pending_confirm: Mapped[bool] = mapped_column(Boolean(), nullable=False, server_default=text("false"))
    #: момент последнего решения админа/источника: отметки старше уже учтены
    flood_floor_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    hidden_reason: Mapped[Optional[str]] = mapped_column(String(24), nullable=True)
    hours_text: Mapped[Optional[str]] = mapped_column(String(256), nullable=True)
    opening_hours: Mapped[Optional[dict]] = mapped_column(JSONB(), nullable=True)
    hours_known: Mapped[bool] = mapped_column(Boolean(), nullable=False, server_default=text("false"))
    #: из какой зимы часы и телефон («2025/26» -> подпись «прошлой зимой»)
    hours_season: Mapped[Optional[str]] = mapped_column(String(9), nullable=True)
    season_from: Mapped[Optional[str]] = mapped_column(String(5), nullable=True)
    season_to: Mapped[Optional[str]] = mapped_column(String(8), nullable=True)
    phone: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    source_url: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    source_kind: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    confidence: Mapped[Optional[str]] = mapped_column(String(12), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class SeasonalRinkMark(Base):
    __tablename__ = "seasonal_rink_marks"
    __table_args__ = (
        CheckConstraint("kind IN ('ice', 'crowd', 'hockey')", name="ck_seasonal_rink_marks_kind"),
        CheckConstraint(
            "source IN ('site', 'telegram', 'miniapp', 'photo')", name="ck_seasonal_rink_marks_source"
        ),
        Index("ix_seasonal_rink_marks_arena", "arena_id", "kind", "created_at"),
        Index("ix_seasonal_rink_marks_actor", "actor", "arena_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger(), primary_key=True, autoincrement=True)
    arena_id: Mapped[int] = mapped_column(ForeignKey("arenas.id", ondelete="CASCADE"), nullable=False)
    season: Mapped[int] = mapped_column(SmallInteger(), nullable=False)
    kind: Mapped[str] = mapped_column(String(8), nullable=False)
    value: Mapped[str] = mapped_column(String(16), nullable=False)
    source: Mapped[str] = mapped_column(String(10), nullable=False)
    weight: Mapped[float] = mapped_column(nullable=False)
    #: ``site:<hash>`` для анонима, ``tg:<id>`` для Telegram / Mini App / фото
    actor: Mapped[str] = mapped_column(String(80), nullable=False)
    telegram_id: Mapped[Optional[int]] = mapped_column(BigInteger(), nullable=True)
    photo_id: Mapped[Optional[int]] = mapped_column(BigInteger(), nullable=True)
    idem_key: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class SeasonalRinkPhoto(Base):
    __tablename__ = "seasonal_rink_photos"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'accepted', 'rejected', 'wrong_place')",
            name="ck_seasonal_rink_photos_status",
        ),
        Index("ix_seasonal_rink_photos_arena", "arena_id", "status"),
    )

    id: Mapped[int] = mapped_column(BigInteger(), primary_key=True, autoincrement=True)
    arena_id: Mapped[int] = mapped_column(ForeignKey("arenas.id", ondelete="CASCADE"), nullable=False)
    author_telegram_id: Mapped[int] = mapped_column(BigInteger(), nullable=False, index=True)
    storage_key: Mapped[str] = mapped_column(String(255), nullable=False)
    variants: Mapped[dict] = mapped_column(JSONB(), nullable=False, server_default="{}")
    width: Mapped[Optional[int]] = mapped_column(Integer(), nullable=True)
    height: Mapped[Optional[int]] = mapped_column(Integer(), nullable=True)
    #: «лёд есть?» со слов автора: true/false; NULL — не ответил
    ice_claim: Mapped[Optional[bool]] = mapped_column(Boolean(), nullable=True)
    status: Mapped[str] = mapped_column(String(12), nullable=False, server_default="pending")
    #: показывается на карточке точки (прошло модерацию или автор доверенный)
    published: Mapped[bool] = mapped_column(Boolean(), nullable=False, server_default=text("false"))
    #: лица размыты (хук ``winter_photos.blur_faces``); публикуем только blurred=true
    blurred: Mapped[bool] = mapped_column(Boolean(), nullable=False, server_default=text("false"))
    sha256: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    dhash: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    report_count: Mapped[int] = mapped_column(SmallInteger(), nullable=False, server_default="0")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    decided_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    decided_by: Mapped[Optional[int]] = mapped_column(BigInteger(), nullable=True)


class SeasonalRinkSignal(Base):
    """«Точки больше нет» от человека. 3 разных человека за 7 дней -> автоскрытие."""

    __tablename__ = "seasonal_rink_signals"
    __table_args__ = (Index("ix_seasonal_rink_signals_arena", "arena_id", "created_at"),)

    id: Mapped[int] = mapped_column(BigInteger(), primary_key=True, autoincrement=True)
    arena_id: Mapped[int] = mapped_column(ForeignKey("arenas.id", ondelete="CASCADE"), nullable=False)
    actor: Mapped[str] = mapped_column(String(80), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class SeasonalModerationItem(Base):
    __tablename__ = "seasonal_moderation_items"
    __table_args__ = (
        CheckConstraint(
            "kind IN ('gone', 'dispute', 'photo_first', 'new_point', 'confirm_flood')", name="ck_seasonal_moderation_kind"
        ),
        CheckConstraint("status IN ('open', 'done')", name="ck_seasonal_moderation_status"),
        Index("ix_seasonal_moderation_open", "status", "created_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger(), primary_key=True, autoincrement=True)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    arena_id: Mapped[Optional[int]] = mapped_column(ForeignKey("arenas.id", ondelete="CASCADE"), nullable=True)
    ref_id: Mapped[Optional[int]] = mapped_column(BigInteger(), nullable=True)
    status: Mapped[str] = mapped_column(String(8), nullable=False, server_default="open")
    resolution: Mapped[Optional[str]] = mapped_column(String(24), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    resolved_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    resolved_by: Mapped[Optional[int]] = mapped_column(BigInteger(), nullable=True)


class WinterSubscription(Base):
    """«Лёд рядом со мной» (kind=near: lat/lon + radius_m) или колокольчик на точку (kind=point)."""

    __tablename__ = "winter_subscriptions"
    __table_args__ = (
        CheckConstraint("kind IN ('near', 'point')", name="ck_winter_subscriptions_kind"),
        Index("ix_winter_subscriptions_active", "kind", "active"),
    )

    id: Mapped[int] = mapped_column(BigInteger(), primary_key=True, autoincrement=True)
    telegram_id: Mapped[int] = mapped_column(BigInteger(), nullable=False, index=True)
    kind: Mapped[str] = mapped_column(String(8), nullable=False)
    arena_id: Mapped[Optional[int]] = mapped_column(ForeignKey("arenas.id", ondelete="CASCADE"), nullable=True)
    latitude: Mapped[Optional[float]] = mapped_column(nullable=True)
    longitude: Mapped[Optional[float]] = mapped_column(nullable=True)
    radius_m: Mapped[Optional[int]] = mapped_column(Integer(), nullable=True)
    active: Mapped[bool] = mapped_column(Boolean(), nullable=False, server_default=text("true"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    last_notified_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    deactivated_reason: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)


class WinterPushLog(Base):
    """Лимит «не больше 1 сообщения в день на человека» по теме «Зимой»."""

    __tablename__ = "winter_push_log"
    __table_args__ = (Index("ix_winter_push_log_tg", "telegram_id", "sent_at"),)

    id: Mapped[int] = mapped_column(BigInteger(), primary_key=True, autoincrement=True)
    telegram_id: Mapped[int] = mapped_column(BigInteger(), nullable=False)
    arena_id: Mapped[Optional[int]] = mapped_column(Integer(), nullable=True)
    topic: Mapped[str] = mapped_column(String(16), nullable=False, server_default="flooded")
    sent_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class WinterAsk(Base):
    """«Были? Как лёд?» через сутки после «Маршрут» / «Ждать»."""

    __tablename__ = "winter_asks"
    __table_args__ = (
        CheckConstraint("via IN ('route')", name="ck_winter_asks_via"),
        CheckConstraint(
            "status IN ('pending', 'asked', 'answered', 'dismissed')", name="ck_winter_asks_status"
        ),
        Index("ix_winter_asks_due", "status", "due_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger(), primary_key=True, autoincrement=True)
    telegram_id: Mapped[int] = mapped_column(BigInteger(), nullable=False)
    arena_id: Mapped[int] = mapped_column(ForeignKey("arenas.id", ondelete="CASCADE"), nullable=False)
    via: Mapped[str] = mapped_column(String(8), nullable=False)
    due_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    status: Mapped[str] = mapped_column(String(10), nullable=False, server_default="pending")
    asked_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    answered_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class WinterUserPref(Base):
    __tablename__ = "winter_user_prefs"

    telegram_id: Mapped[int] = mapped_column(BigInteger(), primary_key=True)
    no_ask: Mapped[bool] = mapped_column(Boolean(), nullable=False, server_default=text("false"))
    ignored_streak: Mapped[int] = mapped_column(SmallInteger(), nullable=False, server_default="0")
    paused_until: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    last_ask_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    photo_arena_id: Mapped[Optional[int]] = mapped_column(Integer(), nullable=True)
    photo_until: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    photo_banned: Mapped[bool] = mapped_column(Boolean(), nullable=False, server_default=text("false"))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class SeasonalRinkPhotoReport(Base):
    __tablename__ = "seasonal_rink_photo_reports"

    photo_id: Mapped[int] = mapped_column(
        BigInteger(), ForeignKey("seasonal_rink_photos.id", ondelete="CASCADE"), primary_key=True
    )
    actor: Mapped[str] = mapped_column(String(80), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class WinterFloodEvent(Base):
    """Переход точки в подтверждённое «залит»: разовый повод для рассылки."""

    __tablename__ = "winter_flood_events"
    __table_args__ = (Index("ix_winter_flood_events_arena", "arena_id", "flooded_at"),)

    id: Mapped[int] = mapped_column(BigInteger(), primary_key=True, autoincrement=True)
    arena_id: Mapped[int] = mapped_column(ForeignKey("arenas.id", ondelete="CASCADE"), nullable=False)
    season: Mapped[int] = mapped_column(SmallInteger(), nullable=False)
    flooded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    fanned_out_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class WinterNotifyQueue(Base):
    """Получатель × событие. Сводка уходит одним сообщением, не по сообщению на точку."""

    __tablename__ = "winter_notify_queue"
    __table_args__ = (
        UniqueConstraint("telegram_id", "arena_id", "event_id", name="uq_winter_notify_queue_once"),
        CheckConstraint("reason IN ('point', 'near')", name="ck_winter_notify_queue_reason"),
        Index("ix_winter_notify_queue_pending", "sent_at", "telegram_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger(), primary_key=True, autoincrement=True)
    telegram_id: Mapped[int] = mapped_column(BigInteger(), nullable=False)
    arena_id: Mapped[int] = mapped_column(ForeignKey("arenas.id", ondelete="CASCADE"), nullable=False)
    event_id: Mapped[int] = mapped_column(
        BigInteger(), ForeignKey("winter_flood_events.id", ondelete="CASCADE"), nullable=False
    )
    reason: Mapped[str] = mapped_column(String(8), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    sent_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class WinterAdminBatch(Base):
    """Пачка админских действий над зимними точками (TASK-343): журнал и отмена 10 минут."""

    __tablename__ = "winter_admin_batches"
    __table_args__ = (
        CheckConstraint(
            "action IN ('confirm', 'hide', 'import_changed', 'import_missing', 'merge')",
            name="ck_winter_admin_batches_action",
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger(), primary_key=True, autoincrement=True)
    action: Mapped[str] = mapped_column(String(16), nullable=False)
    season: Mapped[int] = mapped_column(SmallInteger(), nullable=False)
    admin_telegram_id: Mapped[Optional[int]] = mapped_column(BigInteger(), nullable=True)
    selection: Mapped[dict] = mapped_column(JSONB(), nullable=False, server_default="{}")
    item_count: Mapped[int] = mapped_column(Integer(), nullable=False, server_default="0")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    undone_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class WinterAdminBatchItem(Base):
    __tablename__ = "winter_admin_batch_items"

    batch_id: Mapped[int] = mapped_column(
        ForeignKey("winter_admin_batches.id", ondelete="CASCADE"), primary_key=True
    )
    arena_id: Mapped[int] = mapped_column(ForeignKey("arenas.id", ondelete="CASCADE"), primary_key=True)
    before: Mapped[dict] = mapped_column(JSONB(), nullable=False)
    after: Mapped[dict] = mapped_column(JSONB(), nullable=False)
    closed_items: Mapped[list] = mapped_column(JSONB(), nullable=False, server_default="[]")


class WinterImportRun(Base):
    """Сверка с таблицей нового сезона: дифф и исходные строки до подтверждения админом."""

    __tablename__ = "winter_import_runs"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'applied', 'rejected', 'failed')", name="ck_winter_import_runs_status"
        ),
        Index("ix_winter_import_runs_status", "status", "created_at"),
        Index("ix_winter_import_runs_sha", "season", "file_sha256"),
    )

    id: Mapped[int] = mapped_column(BigInteger(), primary_key=True, autoincrement=True)
    season: Mapped[int] = mapped_column(SmallInteger(), nullable=False)
    label: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    file_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(10), nullable=False, server_default="pending")
    error: Mapped[Optional[str]] = mapped_column(String(256), nullable=True)
    diff: Mapped[dict] = mapped_column(JSONB(), nullable=False, server_default="{}")
    rows: Mapped[list] = mapped_column(JSONB(), nullable=False, server_default="[]")
    applied_parts: Mapped[list] = mapped_column(JSONB(), nullable=False, server_default="[]")
    created_by: Mapped[Optional[int]] = mapped_column(BigInteger(), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    closed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class ArenaSlugRedirect(Base):
    """Старый slug точки -> актуальная точка: ``/p/<город>/<старый slug>`` отвечает 301."""

    __tablename__ = "arena_slug_redirects"
    __table_args__ = (
        UniqueConstraint("city_id", "old_slug", name="uq_arena_slug_redirects_city_slug"),
        CheckConstraint("reason IN ('rename', 'merge')", name="ck_arena_slug_redirects_reason"),
        Index("ix_arena_slug_redirects_arena", "arena_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger(), primary_key=True, autoincrement=True)
    city_id: Mapped[int] = mapped_column(ForeignKey("cities.id", ondelete="CASCADE"), nullable=False)
    old_slug: Mapped[str] = mapped_column(String(160), nullable=False)
    arena_id: Mapped[int] = mapped_column(ForeignKey("arenas.id", ondelete="CASCADE"), nullable=False)
    reason: Mapped[str] = mapped_column(String(8), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class GlideGiveawayEntry(Base):
    """Участник конкурса Glide x JUSTSKATE.BY: Instagram-ник и засчитанные шаги."""

    __tablename__ = "glide_giveaway_entries"
    __table_args__ = (
        UniqueConstraint("telegram_id", name="uq_glide_giveaway_entries_telegram"),
        UniqueConstraint("instagram_nick", name="uq_glide_giveaway_entries_instagram"),
        Index("ix_glide_giveaway_entries_registered", "registered_at", "id"),
        Index("ix_glide_giveaway_entries_referred_by", "referred_by_telegram_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger(), primary_key=True, autoincrement=True)
    client_id: Mapped[int] = mapped_column(ForeignKey("clients.id", ondelete="CASCADE"), nullable=False)
    telegram_id: Mapped[int] = mapped_column(BigInteger(), nullable=False)
    instagram_nick: Mapped[str] = mapped_column(String(30), nullable=False)
    registered_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    kk_credited_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    story_confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    story_confirmed_by: Mapped[int | None] = mapped_column(BigInteger(), nullable=True)
    referred_by_telegram_id: Mapped[int | None] = mapped_column(BigInteger(), nullable=True)
    disqualified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class GlideGiveawayIdea(Base):
    """Каждая отправка сохраняется. Пока rejected_at пусто, идея даёт один шанс."""

    __tablename__ = "glide_giveaway_ideas"
    __table_args__ = (
        Index("ix_glide_giveaway_ideas_entry", "entry_id", "id"),
        Index(
            "uq_glide_giveaway_active_idea",
            "entry_id",
            unique=True,
            postgresql_where=text("rejected_at IS NULL"),
        ),
        CheckConstraint("char_length(body) BETWEEN 15 AND 1000", name="ck_glide_giveaway_idea_length"),
        CheckConstraint(
            "(rejected_at IS NULL) = (rejected_by IS NULL)", name="ck_glide_giveaway_idea_rejection"
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger(), primary_key=True, autoincrement=True)
    entry_id: Mapped[int] = mapped_column(ForeignKey("glide_giveaway_entries.id", ondelete="CASCADE"))
    body: Mapped[str] = mapped_column(String(1000))
    submitted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    rejected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    rejected_by: Mapped[int | None] = mapped_column(BigInteger())


class IceRouteVisit(Base):
    __tablename__ = "ice_route_visits"
    __table_args__ = (
        CheckConstraint(
            "(ice_session_id IS NULL) <> (training_date IS NULL) AND "
            "(session_start IS NULL) = (ice_session_id IS NULL) AND "
            "(session_kind IS NULL) = (ice_session_id IS NULL)",
            name="ck_ice_route_visit_kind",
        ),
        UniqueConstraint("account_key", "rink_id", "session_start", "session_kind", name="uq_ice_route_slot"),
        UniqueConstraint("account_key", "ice_session_id", name="uq_ice_route_session"),
        UniqueConstraint("account_key", "rink_id", "training_date", name="uq_ice_route_training_day"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    account_key: Mapped[int] = mapped_column(BigInteger)
    arena_id: Mapped[int] = mapped_column(ForeignKey("arenas.id"))
    visited_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    rink_id: Mapped[int] = mapped_column(SmallInteger)
    session_start: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    session_kind: Mapped[Optional[str]] = mapped_column(String(32))
    # Historical ID only: ice_sessions rows are purged after expiry.
    ice_session_id: Mapped[Optional[int]] = mapped_column(Integer)
    training_date: Mapped[Optional[date]] = mapped_column(Date)


class IceRoutePendingTraining(Base):
    __tablename__ = "ice_route_pending_trainings"

    account_key: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    arena_id: Mapped[int] = mapped_column(ForeignKey("arenas.id"), primary_key=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class IceRouteBadge(Base):
    __tablename__ = "ice_route_badges"
    __table_args__ = (CheckConstraint("threshold IN (1, 3, 5, 10, 20)", name="ck_ice_route_threshold"),)

    account_key: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    arena_id: Mapped[int] = mapped_column(ForeignKey("arenas.id"))
    rink_id: Mapped[int] = mapped_column(SmallInteger, primary_key=True)
    threshold: Mapped[int] = mapped_column(SmallInteger, primary_key=True)
    awarded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
