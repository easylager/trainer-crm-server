"""
Web App API: trainer schedule (Mini App) and client booking (Mini App). Auth via validated initData.
"""
import asyncio
import html
import json
import logging
import os
import uuid
from datetime import date, datetime, time, timedelta, timezone
from itertools import groupby
from collections.abc import Mapping
from typing import Annotated, Any, Literal
from urllib.parse import parse_qsl

logger = logging.getLogger(__name__)

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, Header, HTTPException, Query, Request, UploadFile
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from aiogram import Bot
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import (
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramNetworkError,
    TelegramRetryAfter,
    TelegramServerError,
    TelegramUnauthorizedError,
)
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo

from src.api.client_bootstrap import ensure_acting_client_id
from src.api.deps import get_session
from src.application.arena_visit_info import VisitInfoError, normalize_visit_info
from src.application.client_ui_flags import redesign_s1_enabled, redesign_s2_enabled, redesign_s5_enabled
from src.application.hub_home import now_slot
from src.application.trainer_custom_service_use_cases import MAX_CUSTOM_SERVICES_PER_TRAINER
from src.shared.byr_currency_display import BYR_SIGN
from src.shared.currency import resolve_trainer_currency, resolve_trainer_price_group
from src.shared.price_tier_kind import normalize_price_tier_kind, price_tier_label_ru, sql_order_case_tier_kind
from src.shared.profile_phone import coerce_optional_phone_for_profile, coerce_required_phone
from src.application.booking_problem_notifications import send_booking_problem_telegram_notifications
from src.application.booking_problem_rollout import booking_problem_api_allowed_for_trainer
from src.application.booking_payment_notice import (
    classify_booking_expected_payment_class,
    resolve_pass_instance_for_booking,
)
from src.application.booking_problem_use_cases import (
    get_trainer_booking_problem_options,
    submit_trainer_booking_problem,
)
from src.application.booking_confirm_client_notify import notify_client_booking_confirmed_by_trainer
from src.application.booking_client_no_show_notifications import (
    send_booking_client_no_show_telegram_notifications,
)
from src.application.booking_reschedule_notify import try_send_client_booking_reschedule_push
from src.application.client_trainer_booked_notify import try_send_client_trainer_booked_push
from src.application.booking_no_show_use_cases import (
    get_trainer_booking_client_no_show_options,
    submit_trainer_booking_client_no_show,
)
from src.application.client_booking_abuse_guard import (
    client_booking_attempt_allowed,
    client_booking_quota_error,
)
from src.application.booking_use_cases import (
    ServiceOnlineFormatMismatch,
    ServicePriceVariantRequired,
    active_booking_summaries_by_slot_for_trainer_range,
    cancel_booking,
    cancel_booking_by_client,
    client_ever_booked_primary_candidate,
    client_latest_booking_primary_candidate,
    client_upcoming_booking_primary_candidate,
    client_rebook_trainer_targets,
    confirm_booking,
    confirm_bookings_batch,
    mark_booking_confirmed_notified,
    coerce_service_id_and_name_for_trainer_catalog,
    count_trainer_client_sessions,
    count_trainer_client_upcoming,
    create_booking,
    create_trainer_quick_booking,
    get_trainer_hub_session_summary_counts,
    explain_trainer_booking_failure,
    decline_booking,
    detach_trainer_client_from_roster_miniapp,
    format_trainer_reminder_plan_for_client_day,
    generate_reminders_for_booking,
    get_booking_milestone_display_for_trainer,
    get_trainer_default_city_and_service,
    list_trainer_services_for_welcome_link,
    resolve_service_id_for_generic_welcome_link,
    mark_booking_completed_by_trainer,
    purge_past_booking_from_schedule_history,
    get_booking_with_slot,
    get_trainer_booking_detail_payload,
    load_booking_service_edit_context,
    resolve_booking_service_edit_ui_flags,
    update_trainer_booking_service,
    update_trainer_booking_arena,
    get_trainer_client_next_booking,
    get_trainer_client_for_card,
    get_trainer_client_last_booking_service_defaults,
    get_trainer_client_booking_defaults_from_booking_id,
    get_trainer_client_last_booking_price_variant_for_service,
    get_trainer_client_latest_booking_service_id,
    get_trainer_group_slot_hub,
    resolve_client_catalog_service_for_trainer,
    is_slot_end_in_past_local,
    link_trainer_client_roster,
    list_bookings_for_trainer,
    list_trainer_clients,
    list_trainer_fill_slots_invite_candidates,
    list_trainer_client_history,
    normalize_trainer_client_list_tier_filter,
    patch_trainer_client_identity_for_card,
    resolve_arena_for_client_self_booking,
    ensure_trainer_schedule_arena_link,
    get_trainer_primary_arena_resolved,
    get_trainer_slot_for_mass_client_invite,
    is_slot_start_in_past_local,
    get_first_service_id_for_trainer,
    trainer_client_roster_link_exists,
)
from src.application.client_username_enrich import enrich_booking_dicts_with_client_telegram_usernames
from src.application.family_access_use_cases import (
    MAX_FAMILY_ACCESS_EXTRA_MEMBERS,
    create_family_access_invite_token,
    list_family_access_members_api,
    revoke_family_member,
)
from src.application.client_profile_use_cases import (
    create_guardian_profile,
    find_guardian_profile_by_name,
    list_accessible_profiles,
    resolve_acting_client_id,
    set_default_profile,
)
from src.application.trainer_client_relay_use_cases import (
    RELAY_SENDER_TRAINER,
    assert_trainer_may_use_relay,
    close_relay_session,
    get_open_session_id,
    insert_relay_message,
    open_relay_session,
    sanitize_relay_body,
    trainer_public_display_name,
)
from src.application.trainer_relay_delivery import send_client_relay_from_trainer, sweep_idle_relay_sessions_and_notify
from src.application.trainer_client_registration_notify import (
    notify_trainer_client_registered_from_invite,
)
from src.application.client_stats_use_cases import get_client_activity_snapshot
from src.application.client_use_cases import (
    attach_telegram_id_to_client,
    get_client_by_phone,
    get_client_id_by_telegram_id,
    reset_orphan_client_miniapp_trainer_pointers,
    trainer_id_belongs_to_telegram,
    get_client_phone_for_webapp,
    get_client_profile_basic,
    get_client_telegram_id,
    get_or_create_client,
    get_or_create_client_by_phone,
    get_or_create_sandbox_client_for_trainer,
    normalize_phone,
)
from src.application.client_request_use_cases import (
    add_trainer_pending_request_booking,
    clear_trainer_pending_request_booking,
    create_client_request,
    create_request_decline,
    create_request_response,
    delete_client_request,
    get_client_request_for_booking,
    get_request_client_for_trainer_booking,
    list_my_requests_with_responses,
    count_unanswered_requests_for_trainer,
    list_requests_for_trainer,
    replace_client_request_with_new,
)
from src.application.client_pass_order_use_cases import (
    get_primary_pass_order_catalog,
    split_pass_order_comment,
    submit_pass_product_order_request,
)
from src.application.client_cert_order_use_cases import (
    get_primary_cert_order_catalog,
    split_cert_order_comment,
    submit_certificate_product_order_request,
)
from src.application.client_session_use_cases import (
    clear_pending_referral,
    get_or_create_session as get_client_session,
    get_session as read_client_bot_session,
    ice_tab_when_from_session_row,
    save_catalog_filters,
    save_ice_tab_when_pref,
    set_arena,
    set_city,
    set_selected_trainer,
    set_service,
    sync_session_catalog_after_client_booking,
)
from src.application.client_trainer_edge_use_cases import (
    get_all_edges as get_all_trainer_edges,
    get_edge as get_trainer_edge,
    get_primary_edge as get_primary_trainer_edge,
    get_saved_edges as get_saved_trainer_edges,
    notify_slot_waitlist as uc_notify_slot_waitlist,
    record_booking_edge,
    save_trainer as uc_save_trainer,
    set_primary_trainer as uc_set_primary_trainer,
    subscribe_notify_slots as uc_subscribe_notify_slots,
    trainer_display_hints_by_ids,
    unset_primary_trainer as uc_unset_primary_trainer,
    unsave_trainer as uc_unsave_trainer,
    unsubscribe_notify_slots as uc_unsubscribe_notify_slots,
)
from src.application.catalog_use_cases import list_arenas, list_cities, list_services
from src.application.arena_profile import (
    InvalidAmenitiesError,
    InvalidArenaProfileStatusError,
    apply_admin_arena_profile_patch,
    ensure_arena_profile,
    touch_arena_profile,
)
from src.application.arena_public_use_cases import get_hub_ice_teaser, parse_near
from src.api.middleware.http_limits import client_ip_from_request
from src.shared.catalog_mini_app_place_card import mini_app_server_place_card_enabled
from src.shared.ip_geo import is_ip_in_served_market
from src.application.arena_media import (
    ArenaMediaLimitError,
    InvalidArenaMediaOrderError,
    InvalidMediaLicenseError,
    attach_arena_media_payloads,
    delete_arena_media,
    reorder_arena_media,
    upload_arena_media_from_bytes,
)
from src.application.trainer_schedule_use_cases import this_week_monday, trainer_default_slot_arena_id
from src.application.recurring_use_cases import (
    cancel_recurring_client_slot,
    create_recurring_client_slot,
    get_active_recurring_for_booking,
    has_other_active_recurring,
    list_active_recurring_slots_for_trainer_client,
    list_recurring_booking_suggestions_for_trainer_client,
    list_recurring_schedule_preview_for_trainer_client,
    maintain_recurring_horizon,
)
from src.application.trainer_access_state import (
    TrainerAccessState,
    get_trainer_access_state_from_principal,
)
from src.shared.trainer_status import normalize_trainer_status_value
from src.application.trainer_link import (
    get_trainer_id_for_webapp_trainer_operations_from_principal,
    get_trainer_id_linked_any_status_from_principal,
)
from src.application.welcome_link_use_cases import (
    WELCOME_TOKEN_TYPE_CERT,
    WELCOME_TOKEN_TYPE_CLIENT_BIND,
    WELCOME_TOKEN_TYPE_GENERIC,
    WELCOME_TOKEN_TYPE_PASS,
    create_welcome_link_token,
)
from src.application.stats_use_cases import (
    get_platform_stats,
    get_trainer_hub_revenue_month_to_date,
    get_trainer_revenue_breakdown_for_range,
    get_trainer_stats_dashboard,
)
from src.application.admin_trainer_journey import (
    get_admin_trainer_journey,
    set_trainer_contacted,
    set_trainer_hidden,
)
from src.application.admin_analytics_use_cases import (
    get_admin_clients_stats,
    get_admin_engagement_stats,
    get_admin_growth_stats,
    get_admin_money_stats,
    get_admin_product_analytics,
    get_admin_retention_stats,
    get_admin_trainers_hub_stats,
)
from src.application.platform_audit_use_cases import list_platform_audit_events_for_admin
from src.application.support_use_cases import (
    create_support_message,
    list_support_messages,
    reply_support_message,
)
from src.application.pass_product_use_cases import (
    create_pass_product,
    delete_pass_product,
    enrich_pass_items_with_catalog_reference_prices,
    get_trainer_pass_instance_detail,
    issue_pass_to_client,
    list_client_pass_instances,
    list_pass_instances_for_trainer_client,
    list_pass_products,
    list_pass_redemptions_for_instance,
    list_redeemable_bookings_for_pass_instance,
    manual_redeem_pass_for_booking,
    update_pass_product,
)
from src.application.trainer_issued_use_cases import list_trainer_issued_items
from src.application.certificate_use_cases import (
    AMOUNT_CENTS_UNSET,
    DESCRIPTION_UNSET,
    create_certificate_product,
    delete_certificate_product,
    get_certificate_product,
    get_certificate_file_key,
    get_certificate_file_status,
    get_idempotency_response,
    issue_certificate,
    list_certificate_instances_for_trainer_client,
    list_certificate_products,
    list_client_certificate_instances,
    list_trainer_certificate_instances,
    redeem_certificate,
    activate_certificate_by_code,
    retry_certificate_file_generation,
    set_idempotency_response,
    update_certificate_product,
)
from src.application.subscription_invoice_admin_notify import notify_admins_new_catalog_subscription_invoice
from src.application.subscription_use_cases import (
    confirm_subscription_invoice_after_payment,
    create_catalog_subscription_invoice_for_trainer,
    ensure_trainer_welcome_trial,
)
from src.application.subscription_tier_use_cases import (
    get_subscription_constructor_catalog,
    get_subscription_tier_catalog,
    get_trainer_subscription_status,
    list_subscription_tier_pricing_for_admin,
    normalize_modules_dict,
    single_plan_from_constructor,
    set_subscription_after_mock_payment,
    set_subscription_constructor_after_mock_payment,
    trainer_allows_online_booking,
    trainer_has_analytics_access,
    trainer_has_crm_access,
    update_subscription_tier_pricing,
)
from src.application.lifecycle_use_cases import (
    LifecycleSnapshot,
    LifecycleStage,
    resolve_lifecycle_snapshot,
)
from src.application.demand_signals_use_cases import (
    RECAP_WINDOW_14D,
    SignalsRecap,
    get_signals_recap,
    get_signals_since,
)
from src.infrastructure.db import async_session_factory
from src.infrastructure.db.models import (
    CLIENT_SHARE_KIND_TRAINER,
    SUBSCRIPTION_TIERS,
    TRAINER_STATUS_ACTIVE,
)
from src.shared.webapp_http_messages import (
    TRAINER_WEBAPP_FORBIDDEN_DETAIL,
    WEBAPP_DETAIL_SUBSCRIPTION_ANALYTICS_REQUIRED,
    WEBAPP_DETAIL_SUBSCRIPTION_CRM_REQUIRED,
)
from src.application.arena_schedule_preset import (
    get_schedule_grid_preset_for_trainer,
    get_schedule_grid_preset_for_trainer_arena,
    schedule_grid_preset_to_api,
)
from src.application.trainer_schedule_use_cases import (
    delete_slot as schedule_delete_slot,
    get_slot,
    list_slots,
    list_templates,
    replace_slots_for_day,
    replace_templates_for_day,
    replace_week_with_template,
    trainer_offers_service,
)
from src.application.collective_session_use_cases import (
    assert_no_center_duty_conflict_for_slots,
    build_center_schedule_admin_for_trainer,
    list_center_duties_for_trainer,
)
from src.application.recurring_use_cases import apply_recurring_bookings_for_week
from src.application.welcome_link_use_cases import WELCOME_TOKEN_TYPE_CLIENT_BIND, create_welcome_link_token
from src.application.trainer_invite_links import (
    build_trainer_invite_links,
    build_trainer_share_link,
)
from src.application.client_share_message import (
    compose_client_share_message,
    share_body_for_native_share_dialog,
)
from src.application.catalog_consumer_events import (
    KIND_MINIAPP_CATALOG_ENTRY,
    source_from_start_param,
    is_share_attributed_deeplink_open,
    record_catalog_consumer_event,
    resolve_entry_scope,
    telegram_actor_hash,
    telegram_launch_context,
)
from src.application.client_delight_metrics import record_client_share
from src.application.place_links import is_valid_start_param
from src.application.client_first_success import build_first_booking_success
from src.application.trainer_fill_slots_invite_send import send_trainer_fill_slots_invites
from src.application.client_notes_use_cases import (
    get_trainer_client_note,
    upsert_trainer_client_note,
)
from src.bot.schedule_notifications import run_after_schedule_changed
from src.application.trainer_onboarding_checklist import get_trainer_onboarding_checklist
from src.application.trainer_hub_action_inbox import (
    build_hub_dual_summary,
    build_trainer_hub_action_inbox,
    fetch_hub_pending_booking_ids,
)
from src.application.trainer_use_cases import (
    get_trainer,
    get_trainer_moderation_readiness,
    list_trainer_arena_ids_locked_by_bookings,
    list_trainer_service_ids_format_locked,
    try_submit_trainer_for_moderation_review,
)
from src.bot import messages as msg
from src.bot.share_catalog_tip import send_trainer_share_catalog_tip_to_chat
from src.bot.trainer_cancel_client_notify import send_trainer_cancel_notification_for_booking_now
from src.shared.config import Settings
from src.shared.map_links import build_yandex_by_map_url
from src.shared.notification_hours import NOTIFICATION_TZ, working_hours_between
from src.shared.telegram_webapp import InitDataAuthError, parse_user_json_from_init_data
from src.shared.ttl_cache import get_slots_cached, invalidate_slots_for_trainer, set_slots_cached

from src.api.miniapp_auth import (
    MiniAppPlatform,
    MiniAppPrincipal,
    MiniappCredentialIn,
    client_catalog_telegram_key,
    get_admin_miniapp_principal,
    get_client_miniapp_principal,
    get_trainer_miniapp_principal,
    get_trainer_miniapp_principal_multipart,
    miniapp_credential_http_exception,
    reject_unsupported_miniapp_platform,
    require_miniapp_credential_in,
    trainer_legacy_telegram_id_for_storage,
    verify_vk_miniapp_launch_principal,
)
from src.api.miniapp_auth.telegram import verify_telegram_init_data_principal
from src.api.miniapp_auth.vk_launch_params import vk_launch_display_user_fields
from src.api.routes.webapp_init_data import (
    strip_client_name_field as _strip_client_name_field,
)
from src.application.client_trainer_primary_graph import (
    compute_primary_edge_meta as _compute_primary_edge_meta,
    hub_booking_primary_ids as _hub_booking_primary_ids,
    resolve_primary_catalog_service_id as _resolve_primary_catalog_service_id,
)
from src.api.routes.webapp_client_payloads import (
    CLIENT_DAYS,
    client_booking_history_days_payload as _client_booking_history_days_payload,
    client_booking_trainer_options_payload as _client_booking_trainer_options_payload,
    client_bookings_days_payload as _client_bookings_days_payload,
    client_requests_list_payload as _client_requests_list_payload,
    serialize_client_request as _serialize_client_request,
)

try:
    from zoneinfo import ZoneInfo
except ImportError:
    from backports.zoneinfo import ZoneInfo  # type: ignore[no-redef]

router = APIRouter(prefix="/api/webapp", tags=["webapp"])


def _trainer_bot_notify_telegram_id(principal: MiniAppPrincipal) -> int | None:
    """Trainer-bot Telegram chat id; no push target when Mini App host is not Telegram."""
    if principal.platform == MiniAppPlatform.TELEGRAM:
        return int(principal.user_id)
    return None


def _parse_profile_id_header(x_profile_id: str | None) -> int | None:
    """
    Malformed/stale ``X-Profile-Id`` must never 422 the request — ``resolve_acting_client_id``
    already falls back to the account's own profile for an unknown id, so an unparsable one
    gets the same treatment rather than a validation error.
    """
    if not x_profile_id:
        return None
    try:
        return int(x_profile_id)
    except ValueError:
        return None


async def _ensure_client_for_webapp_miniapp(
    session: AsyncSession,
    principal: MiniAppPrincipal,
    raw_credential: str,
    *,
    phone: str | None = None,
    first_name: str | None = None,
    last_name: str | None = None,
    requested_profile_id: int | None = None,
) -> int:
    """
    Mini App: client row must have first_name (last_name optional).
    If profile already has first_name, only phone is updated when provided.
    Otherwise first_name is taken from body or host user payload (Telegram initData / VK launch).

    ``requested_profile_id``: when it resolves to a profile distinct from the account's own
    row (a guardian/child profile — see resolve_acting_client_id), that row already has a
    name from its creation at ``POST /client/profiles`` — act on it directly rather than
    running the self-registration bootstrap below, which would wrongly touch the parent's row.
    """
    catalog_tid = client_catalog_telegram_key(principal)
    vk_uid = int(principal.user_id) if principal.platform == MiniAppPlatform.MAX else None

    if requested_profile_id is not None:
        own_id = await get_client_id_by_telegram_id(session, catalog_tid)
        resolved = await resolve_acting_client_id(session, catalog_tid, requested_profile_id)
        if resolved is not None and resolved != own_id:
            # Профиль ребёнка, созданный до того, как у родителя был телефон (новый ученик в
            # витрине: «Ребёнок» → POST /client/profiles → запись), — телефон для тренера из этой
            # записи. Только пустой: заполненный номер профиля не перетираем. phone_normalized не
            # трогаем — как create_guardian_profile, у детского профиля его нет.
            # Пишем только нормализованный валидный номер — эту функцию зовёт и запись на сеанс
            # студии (/client/collective-session-booking), где телефон приходит как ввели.
            from src.shared.profile_phone import normalize_phone_input, validate_phone_non_empty

            phone_ok, phone_err = (
                validate_phone_non_empty(normalize_phone_input(str(phone).strip())) if phone else (None, None)
            )
            if phone_ok and not phone_err:
                await session.execute(
                    text(
                        "UPDATE clients SET phone = :phone "
                        "WHERE id = :cid AND COALESCE(TRIM(phone), '') = ''"
                    ),
                    {"phone": str(phone_ok)[:32], "cid": int(resolved)},
                )
            return resolved

    profile = await get_client_profile_basic(session, catalog_tid)
    if principal.platform == MiniAppPlatform.TELEGRAM:
        tg_user = parse_user_json_from_init_data(raw_credential) or {}
    else:
        q = dict(parse_qsl(raw_credential.lstrip("?"), keep_blank_values=True))
        tg_user = vk_launch_display_user_fields(q)
    body_f = _strip_client_name_field(first_name)
    body_l = _strip_client_name_field(last_name)
    _tgf = tg_user.get("first_name")
    _tgl = tg_user.get("last_name")
    tg_first = _strip_client_name_field(str(_tgf).strip() if _tgf is not None else None)
    tg_last = _strip_client_name_field(str(_tgl).strip() if _tgl is not None else None)
    has_saved_name = bool(profile and (profile.get("first_name") or "").strip())

    if has_saved_name:
        return await get_or_create_client(session, catalog_tid, vk_user_id=vk_uid, phone=phone)

    resolved_first = body_f or tg_first
    resolved_last = body_l if body_l is not None else tg_last
    if not resolved_first:
        raise HTTPException(
            status_code=400,
            detail="Укажите имя",
            headers={"X-Error-Code": "CLIENT_NAME_REQUIRED"},
        )
    return await get_or_create_client(
        session,
        catalog_tid,
        vk_user_id=vk_uid,
        phone=phone,
        first_name=resolved_first,
        last_name=resolved_last,
    )


# --- Trainer bookings Mini App (initData validated with trainer bot token) ---

TRAINER_DAYS = ("Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс")
BOOKING_ADD_NOTE_PREFIX = "booking_add_note:"
BOOKING_INVITE_CLIENT_PREFIX = "booking_invite_client:"


def _format_time_hhmm(t) -> str:
    if hasattr(t, "strftime"):
        return t.strftime("%H:%M")
    s = str(t or "").strip()
    return s[:5] if len(s) >= 5 else (s or "—")


async def _notify_client_trainer_booked_after_create(
    session: AsyncSession,
    booking_id: int,
    *,
    is_sandbox: bool,
    slot_date,
    end_time,
) -> None:
    """Immediate client push with pass/cert coverage (backup loop still polls every 30s)."""
    if is_sandbox:
        return
    if is_slot_end_in_past_local(slot_date, end_time):
        return
    settings = Settings()
    client_bot = Bot(
        token=settings.telegram_bot_token_client,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    try:
        await try_send_client_trainer_booked_push(
            session,
            client_bot,
            int(booking_id),
            webapp_base_url=settings.webapp_base_url,
        )
    finally:
        await client_bot.session.close()


async def _send_trainer_post_booking_feedback(
    *,
    session: AsyncSession,
    trainer_id: int,
    trainer_telegram_id: int | None,
    booking_id: int,
    client_id: int,
    slot_date,
    start_time,
    first_booking_milestone: bool = False,
    share_catalog_tip: bool = False,
    is_sandbox: bool = False,
) -> None:
    """Best-effort trainer post-action push after trainer-created booking from Mini App."""
    if trainer_telegram_id is None:
        return
    client_card = await get_trainer_client_for_card(session, trainer_id, client_id)
    first_name = (client_card or {}).get("first_name") or ""
    last_name = (client_card or {}).get("last_name") or ""
    client_name = f"{first_name} {last_name}".strip() or "Клиент"
    client_tg_id_raw = (client_card or {}).get("telegram_id")
    client_tg_id = int(client_tg_id_raw) if client_tg_id_raw else None

    date_str = slot_date.strftime("%d.%m") if slot_date and hasattr(slot_date, "strftime") else "—"
    day_str = TRAINER_DAYS[slot_date.weekday()] if slot_date and hasattr(slot_date, "weekday") else ""
    time_str = _format_time_hhmm(start_time)

    trainer_bot = Bot(
        token=Settings().telegram_bot_token_trainer,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    settings_push = Settings()
    try:
        if first_booking_milestone:
            info_for_card = await get_booking_milestone_display_for_trainer(session, booking_id, trainer_id)
            if info_for_card:
                card_html = msg.format_trainer_first_booking_milestone_from_booking_row(
                    info_for_card,
                    created_by_trainer=True,
                    currency=await resolve_trainer_currency(session, trainer_id),
                )
            else:
                card_html = (
                    "✅ <b>Запись создана.</b>\n\n"
                    + msg.TRAINER_FIRST_BOOKING_MILESTONE_FOOTER_SUBDUED_HTML
                )
            has_crm_push = await trainer_has_crm_access(session, trainer_id)
            milestone_kb = msg.build_trainer_first_booking_milestone_reply_markup(
                webapp_base=settings_push.webapp_base_url or "",
                booking_id=booking_id,
                client_id=client_id,
                client_telegram_id=client_tg_id,
                trainer_has_crm=has_crm_push,
                is_sandbox=is_sandbox,
            )
            await trainer_bot.send_message(
                chat_id=trainer_telegram_id,
                text=card_html,
                reply_markup=milestone_kb,
            )
        else:
            if is_sandbox:
                done_text = msg.TRAINER_CREATE_BOOKING_SANDBOX_DONE.format(
                    client_name=html.escape(client_name),
                    date=date_str,
                    day=day_str,
                    time=time_str,
                )
                reply_markup = msg.build_trainer_sandbox_booking_done_reply_markup(
                    webapp_base=settings_push.webapp_base_url or "",
                )
            else:
                reminder_plan = await format_trainer_reminder_plan_for_client_day(
                    session,
                    client_id=client_id,
                    slot_date=slot_date,
                    client_has_telegram=bool(client_tg_id),
                )
                client_confirmation = "не применимо: у клиента не привязан Telegram"
                if client_tg_id:
                    client_confirmation = msg.TRAINER_CREATE_BOOKING_CLIENT_CONFIRMATION_QUEUED
                keyboard_rows: list[list[InlineKeyboardButton]] = [
                    [
                        InlineKeyboardButton(
                            text=msg.TRAINER_BUTTON_ADD_BOOKING_NOTE,
                            callback_data=f"{BOOKING_ADD_NOTE_PREFIX}{booking_id}",
                        )
                    ]
                ]
                if not client_tg_id:
                    keyboard_rows.append(
                        [
                            InlineKeyboardButton(
                                text=msg.TRAINER_BUTTON_INVITE_CLIENT_TO_BOT,
                                callback_data=f"{BOOKING_INVITE_CLIENT_PREFIX}{booking_id}",
                            )
                        ]
                    )
                done_text = msg.TRAINER_CREATE_BOOKING_DONE.format(
                    client_name=html.escape(client_name),
                    date=date_str,
                    day=day_str,
                    time=time_str,
                    reminder_plan=html.escape(reminder_plan),
                    client_confirmation=html.escape(client_confirmation),
                )
                reply_markup = InlineKeyboardMarkup(inline_keyboard=keyboard_rows)
            await trainer_bot.send_message(
                chat_id=trainer_telegram_id,
                text=done_text,
                reply_markup=reply_markup,
            )
        if share_catalog_tip:
            await send_trainer_share_catalog_tip_to_chat(
                bot=trainer_bot,
                chat_id=trainer_telegram_id,
                trainer_id=trainer_id,
            )
    except Exception as e:
        logger.warning(
            "MiniApp trainer booking: failed trainer post-action push (booking_id=%s trainer_tg_id=%s): %s",
            booking_id,
            trainer_telegram_id,
            e,
        )
    finally:
        await trainer_bot.session.close()


async def _send_trainer_reschedule_feedback(
    *,
    session: AsyncSession,
    trainer_id: int,
    trainer_telegram_id: int | None,
    booking_id: int,
    client_id: int,
    slot_date,
    start_time,
    old_slot_date,
    old_start_time,
) -> None:
    """Best-effort trainer push after a reschedule: one «перенесено» card, not a create-feedback card."""
    if trainer_telegram_id is None:
        return
    client_card = await get_trainer_client_for_card(session, trainer_id, client_id)
    first_name = (client_card or {}).get("first_name") or ""
    last_name = (client_card or {}).get("last_name") or ""
    client_name = f"{first_name} {last_name}".strip() or "Клиент"
    client_tg_id = (client_card or {}).get("telegram_id")

    old_date_str = old_slot_date.strftime("%d.%m") if old_slot_date and hasattr(old_slot_date, "strftime") else "—"
    old_day_str = TRAINER_DAYS[old_slot_date.weekday()] if old_slot_date and hasattr(old_slot_date, "weekday") else ""
    old_time_str = _format_time_hhmm(old_start_time)
    date_str = slot_date.strftime("%d.%m") if slot_date and hasattr(slot_date, "strftime") else "—"
    day_str = TRAINER_DAYS[slot_date.weekday()] if slot_date and hasattr(slot_date, "weekday") else ""
    time_str = _format_time_hhmm(start_time)

    trainer_bot = Bot(
        token=Settings().telegram_bot_token_trainer,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    try:
        reminder_plan = await format_trainer_reminder_plan_for_client_day(
            session,
            client_id=client_id,
            slot_date=slot_date,
            client_has_telegram=bool(client_tg_id),
        )
        client_confirmation = "не применимо: у клиента не привязан Telegram"
        if client_tg_id:
            client_confirmation = msg.TRAINER_RESCHEDULE_CLIENT_CONFIRMATION_QUEUED
        done_text = msg.TRAINER_RESCHEDULE_BOOKING_DONE.format(
            client_name=html.escape(client_name),
            old_date=old_date_str,
            old_day=old_day_str,
            old_time=old_time_str,
            date=date_str,
            day=day_str,
            time=time_str,
            reminder_plan=html.escape(reminder_plan),
            client_confirmation=html.escape(client_confirmation),
        )
        keyboard_rows: list[list[InlineKeyboardButton]] = [
            [
                InlineKeyboardButton(
                    text=msg.TRAINER_BUTTON_ADD_BOOKING_NOTE,
                    callback_data=f"{BOOKING_ADD_NOTE_PREFIX}{booking_id}",
                )
            ]
        ]
        await trainer_bot.send_message(
            chat_id=trainer_telegram_id,
            text=done_text,
            reply_markup=InlineKeyboardMarkup(inline_keyboard=keyboard_rows),
        )
    except Exception as e:
        logger.warning(
            "MiniApp trainer booking: failed trainer reschedule push (booking_id=%s trainer_tg_id=%s): %s",
            booking_id,
            trainer_telegram_id,
            e,
        )
    finally:
        await trainer_bot.session.close()


@router.get("/trainer/access")
async def get_trainer_access_for_webapp(
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """
    Single source of truth for Mini App onboarding: linked trainer may be non-active.
    Use this before feature APIs that require status=active (schedule, requests, CRM, etc.).
    """
    state, trainer = await get_trainer_access_state_from_principal(session, principal)
    tid = int(trainer["id"]) if trainer and trainer.get("id") is not None else None
    if tid is not None:
        await ensure_trainer_welcome_trial(session, tid)
    norm_status = normalize_trainer_status_value(trainer.get("status") if trainer else None)
    # Belt-and-suspenders: state machine + raw status (drivers may have returned non-str before normalize in repo).
    is_active = norm_status == TRAINER_STATUS_ACTIVE
    schedule_unlocked = state == TrainerAccessState.ACTIVE
    settings = Settings()
    return {
        "access_state": state.value,
        "trainer_id": tid,
        "trainer_status": norm_status,
        "is_active": is_active,
        "schedule_unlocked": schedule_unlocked,
        "force_client_chat_relay": bool(settings.trainer_webapp_force_client_chat_relay),
        "collective_enabled": bool(settings.trainer_collective_enabled),
        # Валюта по городу тренера (BY → BYN, RU → RUB): экраны подписывают суммы без догадок.
        "currency": await resolve_trainer_currency(session, tid) if tid is not None else "BYN",
    }


@router.get("/schedule")
async def get_schedule(
    from_date: date | None = Query(None, description="YYYY-MM-DD"),
    to_date: date | None = Query(None, description="YYYY-MM-DD"),
    arena_id: int | None = Query(
        None,
        description="When set, schedule_grid matches this trainer-linked arena (quick book / multi-venue).",
    ),
    view: Literal["list"] | None = Query(
        None,
        description="view=list: slots only (compact JSON for read-only schedule screen; omits schedule_grid).",
    ),
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """
    Return trainer's slots for date range. Requires Telegram Web App initData
    in header X-Telegram-Init-Data or in query param init_data (proxy-safe).
    """
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)

    today = date.today()
    if from_date is None:
        # Monday of current week
        from_date = today - timedelta(days=today.weekday())
    if to_date is None:
        to_date = from_date + timedelta(days=7 * 4 - 1)  # 4 weeks

    slots = await list_slots(session, trainer_id, from_date, to_date)
    summaries = await active_booking_summaries_by_slot_for_trainer_range(
        session, trainer_id, from_date, to_date
    )
    out_slots: list[dict[str, Any]] = []
    for s in slots:
        st = s.get("status") or "available"
        cap = max(1, int(s.get("capacity") or 1))
        occ = int(s.get("active_bookings") or 0)
        spots_left = max(0, cap - occ)
        svc_lbl = (s.get("service_name") or "").strip() or None
        ar_lbl = (s.get("arena_name") or "").strip() or None
        row = {
            "id": s["id"],
            "slot_date": s["slot_date"].isoformat() if hasattr(s["slot_date"], "isoformat") else str(s["slot_date"]),
            "start_time": s["start_time"].strftime("%H:%M") if hasattr(s["start_time"], "strftime") else str(s["start_time"])[:5],
            "end_time": s["end_time"].strftime("%H:%M") if hasattr(s["end_time"], "strftime") else str(s["end_time"])[:5],
            "status": st,
            "capacity": cap,
            "service_id": s.get("service_id"),
            "arena_id": s.get("arena_id"),
            "is_online": bool(s.get("is_online")),
            "service_label": svc_lbl,
            "arena_label": ar_lbl,
            "training_group_id": s.get("training_group_id"),
            "training_group_name": s.get("training_group_name"),
            "active_bookings": occ,
            "spots_left": spots_left,
        }
        bsum = summaries.get(s["id"])
        if bsum:
            row["booking_id"] = bsum["booking_id"]
            row["booking_status"] = bsum["status"]
            row["venue_label"] = bsum["venue_label"]
            row["client_preview"] = bsum["client_preview"]
            if int(bsum.get("booking_count") or 1) > 1:
                row["booking_count"] = int(bsum["booking_count"])
            if bsum.get("bookings") is not None:
                row["bookings"] = bsum["bookings"]
            if bool(bsum.get("has_sandbox_booking")):
                row["has_sandbox_booking"] = True
            cid = bsum.get("client_id")
            if cid is not None:
                row["client_id"] = int(cid)
            ctid = bsum.get("client_telegram_id")
            if ctid is not None:
                row["client_telegram_id"] = int(ctid)
            cun = (bsum.get("client_telegram_username") or "").strip()
            if cun:
                row["client_telegram_username"] = cun
            cph = (bsum.get("client_phone") or "").strip()
            if cph:
                row["client_phone"] = cph
        # Slot row often has no service_name; mini-cards need catalog label from the booking's service.
        if not row.get("service_label") and bsum:
            bsvc = (bsum.get("services_str") or "").strip()
            if bsvc:
                row["service_label"] = bsvc
        # Individual slots often have NULL service on the slot row; accent + labels need the booking's catalog id.
        if row.get("service_id") is None and bsum and bsum.get("booking_service_id") is not None:
            row["service_id"] = int(bsum["booking_service_id"])
        out_slots.append(row)
    # Same as hub bookings list: getChat backfill when DB lacks telegram_username → DM vs relay matches «Ближайшие записи».
    _sched_dm_enrich = [
        r
        for r in out_slots
        if r.get("client_telegram_id") is not None
        and not str(r.get("client_telegram_username") or "").strip()
    ]
    if _sched_dm_enrich:
        await enrich_booking_dicts_with_client_telegram_usernames(session, _sched_dm_enrich)
    if view == "list":
        return {"trainer_id": trainer_id, "slots": out_slots}

    center_duties = await list_center_duties_for_trainer(
        session,
        trainer_id=int(trainer_id),
        from_date=from_date,
        to_date=to_date,
    )
    center_schedule_admin = await build_center_schedule_admin_for_trainer(
        session,
        trainer_id=int(trainer_id),
        from_date=from_date,
        to_date=to_date,
    )

    trainer_row = await get_trainer(session, trainer_id)
    group_classes_enabled = bool(
        (trainer_row.get("profile") or {}).get("group_classes_enabled")
    )
    profile = trainer_row.get("profile") or {}
    session_duration_minutes = profile.get("session_duration_minutes")
    if arena_id is not None:
        try:
            grid_preset = await get_schedule_grid_preset_for_trainer_arena(session, trainer_id, int(arena_id))
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e)) from e
    else:
        grid_preset = await get_schedule_grid_preset_for_trainer(session, trainer_id)
    return {
        "trainer_id": trainer_id,
        "slots": out_slots,
        "center_duties": center_duties,
        "center_schedule_admin": center_schedule_admin,
        "group_classes_enabled": group_classes_enabled,
        "session_duration_minutes": session_duration_minutes,
        "schedule_grid": schedule_grid_preset_to_api(grid_preset),
    }


# --- Schedule editor Mini App (trainer): templates, slots, apply week, delete slot ---

@router.get("/schedule/templates")
async def get_schedule_templates(
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """List weekly template entries (day_of_week, start_time, duration). Auth: trainer initData."""
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    templates = await list_templates(session, trainer_id)
    grid_preset = await get_schedule_grid_preset_for_trainer(session, trainer_id)
    return {
        "templates": [
            {
                "id": t["id"],
                "day_of_week": t["day_of_week"],
                "start_time": t["start_time"].strftime("%H:%M") if hasattr(t["start_time"], "strftime") else str(t["start_time"])[:5],
                "duration_minutes": t["duration_minutes"],
                "capacity": int(t.get("capacity") or 1),
                "service_id": t.get("service_id"),
                "arena_id": t.get("arena_id"),
            }
            for t in templates
        ],
        "schedule_grid": schedule_grid_preset_to_api(grid_preset),
    }


class ScheduleTemplateSlotBody(BaseModel):
    hour: int = Field(..., ge=0, le=23)
    minute: int = Field(default=0, ge=0, le=59)
    capacity: int = Field(default=1, ge=1, le=500)
    service_id: int | None = Field(default=None, description="Required when capacity > 1 (group slot for this service)")
    duration_minutes: int | None = Field(
        default=None,
        ge=15,
        le=480,
        description="Optional per-slot duration; omit to use top-level duration_minutes for this row.",
    )
    arena_id: int | None = Field(
        default=None,
        description="For capacity == 1 only: venue for this template row; omit → default arena when generating slots.",
    )


class ScheduleTemplateDayBody(BaseModel):
    day_of_week: int  # 0=Mon .. 6=Sun
    duration_minutes: int = Field(default=45, ge=15, le=480)
    start_hours: list[int] | None = None  # legacy: all capacity 1, :00 only
    slots: list[ScheduleTemplateSlotBody] | None = None  # preferred: per-slot capacity + minute
    group_arena_id: int | None = Field(
        default=None,
        description="Venue for all group template rows (capacity>1); required when trainer has multiple arenas",
    )

    @model_validator(mode="after")
    def _normalize_slots(self):
        if self.slots is not None:
            return self
        self.slots = [ScheduleTemplateSlotBody(hour=h, minute=0, capacity=1) for h in (self.start_hours or [])]
        return self


@router.put("/schedule/templates/day")
async def put_schedule_templates_day(
    body: ScheduleTemplateDayBody,
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """Set template for one week day: replace template rows for that weekday (per-hour capacity). Auth: trainer."""
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    # Require CRM tier to edit templates
    if not await trainer_has_crm_access(session, trainer_id):
        raise HTTPException(status_code=403, detail=WEBAPP_DETAIL_SUBSCRIPTION_CRM_REQUIRED)
    if body.day_of_week < 0 or body.day_of_week > 6:
        raise HTTPException(status_code=400, detail="day_of_week must be 0-6")
    slots = body.slots or []
    trainer_row = await get_trainer(session, trainer_id) or {}
    group_classes_enabled = bool((trainer_row.get("profile") or {}).get("group_classes_enabled"))
    if any((x.capacity or 1) > 1 for x in slots) and not group_classes_enabled:
        raise HTTPException(
            status_code=400,
            detail="Включите «Групповые занятия» в профиле, чтобы задавать групповые слоты в шаблоне.",
        )
    r_arena_n = await session.execute(
        text("SELECT COUNT(*) FROM trainer_arenas WHERE trainer_id = :tid"),
        {"tid": trainer_id},
    )
    arena_n = int(r_arena_n.scalar() or 0)
    has_group = any((x.capacity or 1) > 1 for x in slots)
    if has_group and arena_n == 0:
        raise HTTPException(
            status_code=400,
            detail="Добавьте хотя бы одну площадку в профиле, чтобы задавать групповые слоты в шаблоне.",
        )
    if has_group and arena_n > 1:
        if body.group_arena_id is None:
            raise HTTPException(
                status_code=400,
                detail="Выберите площадку для групповых слотов в шаблоне.",
            )
        await _require_schedule_arena_link(session, trainer_id, int(body.group_arena_id))

    minute_to_cap: dict[int, int] = {}
    minute_to_service: dict[int, int | None] = {}
    minute_to_duration: dict[int, int] = {}
    minute_to_row_arena: dict[int, int] = {}
    for s in slots:
        sm = s.hour * 60 + s.minute
        if sm in minute_to_cap:
            raise HTTPException(status_code=400, detail="Повторяется время начала слота в шаблоне.")
        minute_to_cap[sm] = s.capacity
        row_dur = int(s.duration_minutes) if s.duration_minutes is not None else int(body.duration_minutes)
        minute_to_duration[sm] = row_dur
        if s.capacity > 1:
            if s.arena_id is not None:
                raise HTTPException(
                    status_code=400,
                    detail="Для групповых слотов в шаблоне указывайте площадку через «Площадка для группы», а не через поле слота.",
                )
            if s.service_id is None:
                raise HTTPException(
                    status_code=400,
                    detail="Укажите услугу для групповых слотов в шаблоне.",
                )
            if not await trainer_offers_service(session, trainer_id, int(s.service_id)):
                raise HTTPException(status_code=400, detail="Услуга не найдена в вашем списке.")
            minute_to_service[sm] = int(s.service_id)
        else:
            minute_to_service[sm] = None
            if s.arena_id is not None:
                aid_cell = int(s.arena_id)
                await _require_schedule_arena_link(session, trainer_id, aid_cell)
                minute_to_row_arena[sm] = aid_cell
    try:
        await replace_templates_for_day(
            session,
            trainer_id,
            body.day_of_week,
            minute_to_cap,
            body.duration_minutes,
            minute_to_service,
            group_arena_id=int(body.group_arena_id) if body.group_arena_id is not None else None,
            minute_to_duration=minute_to_duration,
            minute_to_arena_id=minute_to_row_arena if minute_to_row_arena else None,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    return {"ok": True}


def _hhmm_strings_to_minutes(values: list[str]) -> set[int]:
    """Parse HH:MM strings into minutes from midnight."""
    out: set[int] = set()
    for raw in values:
        s = raw.strip()
        parts = s.split(":")
        if len(parts) != 2:
            raise ValueError("Неверный формат времени (нужно ЧЧ:ММ).")
        h, m = int(parts[0]), int(parts[1])
        if h < 0 or h > 23 or m < 0 or m > 59:
            raise ValueError("Время вне допустимого диапазона.")
        out.add(h * 60 + m)
    return out


class SlotEntryBody(BaseModel):
    """Single slot row: start time + duration; optional venue when capacity=1 (mixed grid + precise)."""

    start_time: str = Field(..., description="HH:MM start of the slot")
    duration_minutes: int = Field(ge=15, le=480)
    arena_id: int | None = Field(
        default=None,
        description="When capacity=1, optional venue for this start; omitted → trainer default slot arena",
    )
    is_online: bool = Field(
        default=False,
        description="Online session (arena_id NULL). Independent of physical venues when online_enabled.",
    )


class ScheduleSlotsDayBody(BaseModel):
    slot_date: str  # YYYY-MM-DD
    start_hours: list[int] | None = None  # legacy: whole hours only
    start_times: list[str] | None = None  # preferred: "HH:MM" starts, uniform duration
    duration_minutes: int = Field(default=45, ge=15, le=480)
    capacity: int = Field(default=1, ge=1, le=500)
    group_service_id: int | None = Field(default=None, description="services.id for group slots (capacity > 1)")
    arena_id: int | None = Field(
        default=None,
        description=(
            "Venue for new group slots (capacity > 1), uniform venue for start_times (individual grid), "
            "or default for slot_entries rows without per-entry arena_id"
        ),
    )
    is_online: bool = Field(
        default=False,
        description=(
            "Create venue-less online slots (arena_id NULL). Requires ≥1 online service "
            "or arena_work_format=online. Mutually exclusive with arena_id on the same request."
        ),
    )
    # Per-slot pairs: each entry carries its own duration and bypasses arena grid alignment check.
    slot_entries: list[SlotEntryBody] | None = Field(default=None)

    @model_validator(mode="after")
    def _one_time_source(self):
        sources = sum([
            self.start_times is not None,
            self.start_hours is not None,
            self.slot_entries is not None,
        ])
        if sources > 1:
            raise ValueError("Укажите только один способ: start_times, start_hours или slot_entries.")
        return self


def _minutes_to_time(minutes: int) -> time:
    return time(minutes // 60, minutes % 60)


def _schedule_slot_intervals(body: ScheduleSlotsDayBody) -> list[tuple[time, time]]:
    """Build (start, end) intervals from schedule POST body for duty overlap checks."""
    if body.slot_entries is not None:
        intervals: list[tuple[time, time]] = []
        for entry in body.slot_entries:
            start_m = next(iter(_hhmm_strings_to_minutes([entry.start_time])))
            end_m = start_m + int(entry.duration_minutes)
            intervals.append((_minutes_to_time(start_m), _minutes_to_time(end_m)))
        return intervals
    if body.start_times is not None:
        minutes_set = _hhmm_strings_to_minutes(body.start_times)
    elif body.start_hours is not None:
        minutes_set = {h * 60 for h in body.start_hours if 0 <= h <= 23}
    else:
        return []
    duration = int(body.duration_minutes)
    return [(_minutes_to_time(m), _minutes_to_time(m + duration)) for m in minutes_set]


_SLOT_RELATED_SNOOZE_HINT_IDS = ("slots_next_week", "open_loop_free_next")


async def _require_schedule_arena_link(session: AsyncSession, trainer_id: int, arena_id: int) -> None:
    """Auto-create a non-public trainer_arenas row, or 400 if the arena is ineligible."""
    err = await ensure_trainer_schedule_arena_link(session, trainer_id, int(arena_id))
    if err:
        raise HTTPException(status_code=400, detail=err)


class TrainerArenaPublicBody(BaseModel):
    is_public: bool


@router.patch("/trainer/arenas/{arena_id:int}/public")
async def patch_trainer_arena_public(
    arena_id: int,
    body: TrainerArenaPublicBody,
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """Toggle whether a linked arena appears on the trainer's catalog card (TASK-057)."""
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    from src.infrastructure.repositories.trainer_repository import TrainerRepository

    repo = TrainerRepository(session)
    ok = await repo.set_trainer_arena_is_public(trainer_id, int(arena_id), bool(body.is_public))
    if not ok:
        raise HTTPException(status_code=404, detail="Площадка не привязана к вашему профилю")
    await session.commit()
    trainer = await get_trainer(session, trainer_id)
    if trainer is not None:
        trainer["arena_ids_locked"] = await list_trainer_arena_ids_locked_by_bookings(
            session, trainer_id
        )
        trainer["service_ids_format_locked"] = await list_trainer_service_ids_format_locked(
            session, trainer_id
        )
    return {
        "ok": True,
        "arena_id": int(arena_id),
        "is_public": bool(body.is_public),
        "trainer": trainer,
    }


async def _clear_slot_related_hint_snoozes(session: AsyncSession, trainer_id: int) -> None:
    """
    TASK-029 S3: saving slots is the server-side mirror of what the client used to do to its
    own localStorage after a schedule save — a stale «не сейчас» on a slots-related hint must
    not survive the change that made the hint relevant again.
    """
    from src.application.trainer_hint_dismissal_use_cases import clear_hint_snoozes

    await clear_hint_snoozes(session, trainer_id, list(_SLOT_RELATED_SNOOZE_HINT_IDS))


@router.post("/schedule/slots")
async def post_schedule_slots(
    body: ScheduleSlotsDayBody,
    background_tasks: BackgroundTasks,
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """Set slots for one calendar day: replace available slots. Auth: trainer."""
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    # Require CRM tier to create/update slots
    if not await trainer_has_crm_access(session, trainer_id):
        raise HTTPException(status_code=403, detail=WEBAPP_DETAIL_SUBSCRIPTION_CRM_REQUIRED)
    if body.capacity > 1:
        trainer_row = await get_trainer(session, trainer_id) or {}
        if not bool((trainer_row.get("profile") or {}).get("group_classes_enabled")):
            raise HTTPException(
                status_code=400,
                detail="Включите «Групповые занятия» в профиле, чтобы создавать групповые слоты в календаре.",
            )
        if body.group_service_id is None:
            raise HTTPException(
                status_code=400,
                detail="Для группового слота укажите услугу.",
            )
        if not await trainer_offers_service(session, trainer_id, int(body.group_service_id)):
            raise HTTPException(status_code=400, detail="Услуга не в вашем списке")
    if body.is_online and body.arena_id is not None:
        raise HTTPException(
            status_code=400,
            detail="Онлайн-слот нельзя привязать к площадке — уберите arena_id или is_online.",
        )
    if body.is_online and body.capacity != 1:
        raise HTTPException(
            status_code=400,
            detail="Онлайн пока только для индивидуальных слотов.",
        )
    if body.arena_id is not None:
        await _require_schedule_arena_link(session, trainer_id, int(body.arena_id))
    try:
        slot_date = date.fromisoformat(body.slot_date)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid slot_date")

    arena_arg = int(body.arena_id) if body.arena_id is not None else None
    batch_online = bool(body.is_online)
    if batch_online or (
        body.slot_entries is not None and any(bool(e.is_online) for e in body.slot_entries)
    ):
        from src.application.trainer_schedule_use_cases import trainer_offers_online_sessions

        if not await trainer_offers_online_sessions(session, trainer_id):
            raise HTTPException(
                status_code=400,
                detail="Отметьте хотя бы одну услугу как онлайн в профиле, чтобы создавать онлайн-слоты.",
            )

    try:
        duty_intervals = _schedule_slot_intervals(body)
        if duty_intervals:
            await assert_no_center_duty_conflict_for_slots(
                session,
                trainer_id=trainer_id,
                slot_date=slot_date,
                intervals=duty_intervals,
            )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e

    if body.slot_entries is not None:
        # Per-slot precise mode: each entry carries its own start + duration, no grid validation.
        per_slot: dict[int, int] = {}
        per_slot_arena: dict[int, int | None] = {}
        for entry in body.slot_entries:
            try:
                m_set = _hhmm_strings_to_minutes([entry.start_time])
            except ValueError as e:
                raise HTTPException(status_code=400, detail=str(e)) from e
            start_m = next(iter(m_set))
            per_slot[start_m] = entry.duration_minutes
            if entry.is_online:
                if entry.arena_id is not None:
                    raise HTTPException(
                        status_code=400,
                        detail="Онлайн-слот не может иметь площадку.",
                    )
                if body.capacity != 1:
                    raise HTTPException(
                        status_code=400,
                        detail="Онлайн пока только для индивидуальных слотов.",
                    )
                per_slot_arena[start_m] = None
            elif entry.arena_id is not None:
                if body.capacity != 1:
                    raise HTTPException(
                        status_code=400,
                        detail="Площадку на уровне одного слота можно задать только для индивидуальных слотов.",
                    )
                aid_ent = int(entry.arena_id)
                await _require_schedule_arena_link(session, trainer_id, aid_ent)
                per_slot_arena[start_m] = aid_ent
        try:
            await replace_slots_for_day(
                session,
                trainer_id,
                slot_date,
                set(per_slot.keys()),
                duration_minutes=45,  # unused — per_slot_duration overrides
                capacity=body.capacity,
                group_service_id=body.group_service_id,
                slot_arena_id=arena_arg,
                per_slot_duration=per_slot,
                per_slot_arena_id=per_slot_arena if per_slot_arena else None,
                force_null_arena=batch_online,
            )
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e)) from e
        if per_slot:
            background_tasks.add_task(_bg_notify_slot_waitlist, trainer_id)
        invalidate_slots_for_trainer(trainer_id)
        await _clear_slot_related_hint_snoozes(session, trainer_id)
        return {"ok": True, "trainer_id": trainer_id}

    if body.start_times is not None:
        try:
            minutes_set = _hhmm_strings_to_minutes(body.start_times)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e)) from e
    elif body.start_hours is not None:
        minutes_set = {h * 60 for h in body.start_hours if 0 <= h <= 23}
    else:
        minutes_set = set()
    try:
        await replace_slots_for_day(
            session,
            trainer_id,
            slot_date,
            minutes_set,
            body.duration_minutes,
            capacity=body.capacity,
            group_service_id=body.group_service_id,
            slot_arena_id=arena_arg,
            force_null_arena=batch_online,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e

    # Notify waitlisted clients in background after slots are committed
    if minutes_set:
        background_tasks.add_task(_bg_notify_slot_waitlist, trainer_id)

    # Mini app: schedule-editor clears hub rhythm dismiss + sets fill-slots boost (per-trainer storage).
    invalidate_slots_for_trainer(trainer_id)
    await _clear_slot_related_hint_snoozes(session, trainer_id)
    return {"ok": True, "trainer_id": trainer_id}


class ScheduleApplyWeekBody(BaseModel):
    week_start: str  # YYYY-MM-DD (Monday)


@router.post("/schedule/apply-week")
async def post_schedule_apply_week(
    body: ScheduleApplyWeekBody,
    background_tasks: BackgroundTasks,
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """Replace one week with template (free slots only); then apply recurring. Auth: trainer."""
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    # Require CRM tier to apply template and recurring bookings
    if not await trainer_has_crm_access(session, trainer_id):
        raise HTTPException(status_code=403, detail=WEBAPP_DETAIL_SUBSCRIPTION_CRM_REQUIRED)
    try:
        week_start = date.fromisoformat(body.week_start)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid week_start")
    count = await replace_week_with_template(session, trainer_id, week_start)
    await apply_recurring_bookings_for_week(session, trainer_id, week_start)
    trainer_bot = Bot(
        token=Settings().telegram_bot_token_trainer,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    asyncio.create_task(run_after_schedule_changed(trainer_id, trainer_bot))
    if count:
        background_tasks.add_task(_bg_notify_slot_waitlist, trainer_id)
    return {"ok": True, "slots_created": count, "trainer_id": trainer_id}


@router.delete("/schedule/slots/{slot_id:int}")
async def delete_schedule_slot(
    slot_id: int,
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """Delete one applied slot (available only). Auth: trainer."""
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    if not await trainer_has_crm_access(session, trainer_id):
        raise HTTPException(status_code=403, detail=WEBAPP_DETAIL_SUBSCRIPTION_CRM_REQUIRED)
    deleted = await schedule_delete_slot(session, trainer_id, slot_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Slot not found or booked")
    return {"ok": True}


def _client_slots_arena_ids_query_param(raw: str | None) -> frozenset[int] | None:
    """Comma-separated positive arena IDs (OR semantics). Blank or invalid tokens ⇒ no filter."""
    if raw is None or not str(raw).strip():
        return None
    out: list[int] = []
    for part in str(raw).replace(" ", "").split(","):
        if not part or not part.isdigit():
            continue
        v = int(part)
        if v > 0:
            out.append(v)
    return frozenset(out) if out else None


def _client_slots_origin_arena_id(sess_row: dict | None) -> int | None:
    if not sess_row:
        return None
    raw = sess_row.get("selected_arena_id")
    if raw is None:
        return None
    try:
        v = int(raw)
    except (TypeError, ValueError):
        return None
    return v if v > 0 else None


def _annotate_client_slots_place_mismatch(
    rows: list[dict], origin_arena_id: int | None
) -> list[dict]:
    """Copy slot rows and flag when the slot place differs from the catalog origin arena."""
    out: list[dict] = []
    for row in rows:
        copied = dict(row)
        aid = copied.get("arena_id")
        if origin_arena_id is None:
            copied["place_mismatch"] = False
        else:
            try:
                copied["place_mismatch"] = aid is None or int(aid) != int(origin_arena_id)
            except (TypeError, ValueError):
                copied["place_mismatch"] = True
        out.append(copied)
    return out


CLIENT_SLOTS_EMPTY_ON_FILTER_HINT = (
    "На этой площадке нет свободных слотов. Оставьте заявку — тренер предложит время, "
    "или посмотрите слоты на других аренах."
)


def _client_slots_filter_empty_extras(
    arena_filter: frozenset[int] | None, unfiltered_count: int, filtered_count: int
) -> dict:
    if not arena_filter or filtered_count > 0 or unfiltered_count <= 0:
        return {}
    return {
        "empty_on_filter": True,
        "empty_on_filter_hint": CLIENT_SLOTS_EMPTY_ON_FILTER_HINT,
    }


def _client_slots_arena_counts(rows: list[dict]) -> dict[str, int]:
    """Сколько слотов на каждой арене — по полному списку, до фильтра арен.

    Карточка тренера по этим числам помечает арены со слотами; отдельного запроса на
    каждую арену нет, а выбранный фильтр цифры не меняет. Онлайн-слоты без арены не считаем.
    """
    counts: dict[str, int] = {}
    for row in rows:
        aid = row.get("arena_id")
        if aid is None:
            continue
        try:
            key = str(int(aid))
        except (TypeError, ValueError):
            continue
        counts[key] = counts.get(key, 0) + 1
    return counts


def _filter_client_slots_payload_by_arenas(rows: list[dict], arena_ids: frozenset[int] | None) -> list[dict]:
    """Post-filter serialized slot rows without burning a cache entry per arena combination."""
    if not arena_ids:
        return rows
    filtered: list[dict] = []
    for row in rows:
        aid = row.get("arena_id")
        if aid is None:
            continue
        try:
            if int(aid) in arena_ids:
                filtered.append(row)
        except (TypeError, ValueError):
            continue
    return filtered


def _filter_client_slots_payload_by_online(
    rows: list[dict], *, want_online: bool | None
) -> list[dict]:
    """When catalog pins a service, keep only slots whose format matches that offering."""
    if want_online is None:
        return rows
    return [row for row in rows if bool(row.get("is_online")) is bool(want_online)]


def _client_catalog_slot_map_link(s: dict) -> str | None:
    """Map link for client booking UI: prefer coordinates, else Yandex search by venue line."""
    name = (s.get("arena_name") or "").strip()
    addr = (s.get("arena_address") or "").strip()
    city = (s.get("arena_city_name") or "").strip()
    parts = [p for p in (name, addr, city) if p]
    text = ", ".join(parts) if parts else None
    return build_yandex_by_map_url(
        {
            "latitude": s.get("arena_latitude"),
            "longitude": s.get("arena_longitude"),
            "address": text,
        }
    )


async def _client_slots_after_self_book_window(
    session: AsyncSession,
    trainer_id: int,
    client_telegram_id: int,
    slots: list[dict],
    requested_profile_id: int | None = None,
) -> tuple[list[dict], str | None]:
    """Per-trainer client daypart filter; applied after shared trainer slots cache."""
    from src.application.client_booking_daypart_use_cases import (
        filter_slot_payloads_by_daypart,
        get_client_booking_daypart,
    )

    cid = await resolve_acting_client_id(session, client_telegram_id, requested_profile_id)
    if cid is None:
        return slots, None
    daypart = await get_client_booking_daypart(session, trainer_id, int(cid))
    if not daypart:
        return slots, None
    return filter_slot_payloads_by_daypart(slots, daypart), daypart


def _client_slots_response_extras(daypart: str | None) -> dict:
    if not daypart:
        return {}
    from src.shared.booking_daypart import BOOKING_DAYPART_LABEL_RU

    return {
        "self_book_window": daypart,
        "self_book_window_label": BOOKING_DAYPART_LABEL_RU.get(daypart, daypart),
    }


@router.get("/client/slots")
async def get_client_slots(
    trainer_id: int = Query(..., description="Trainer to book"),
    min_hours: int | None = Query(None, description="From list/card; skip get_trainer when set"),
    trainer_name: str | None = Query(None, description="From list/card; skip get_trainer when set"),
    service_id: int | None = Query(
        None,
        description="Catalog/service context: show individual slots + group slots for this service only",
    ),
    arena_ids: str | None = Query(
        None,
        description="Comma-separated arena IDs (OR); filters serialized slots",
    ),
    x_profile_id: str | None = Header(None),
    session: AsyncSession = Depends(get_session),
    principal: MiniAppPrincipal = Depends(get_client_miniapp_principal),
):
    """
    Available slots for a trainer (client view). Pass min_hours and trainer_name from
    catalog when opening card to avoid extra get_trainer round-trip.
    Pass service_id from catalog filter so group slots are scoped to that service.
    arena_ids restricts the response to slots on those venues (NULL slot venues resolve
    to the trainer schedule default arena for filtering and JSON).
    Without service_id, only individual (capacity 1) slots are returned — unless the
    client's bot session already pins the same trainer and a service (welcome link,
    book button without query param): then group slots for that service are included.
    """
    client_telegram_id = client_catalog_telegram_key(principal)
    requested_profile_id = _parse_profile_id_header(x_profile_id)
    arena_filter = _client_slots_arena_ids_query_param(arena_ids)

    if not await trainer_allows_online_booking(session, trainer_id):
        trainer_row = await get_trainer(session, trainer_id)
        if not trainer_row or (trainer_row.get("status") or "").strip().lower() != "active":
            raise HTTPException(status_code=404, detail="Trainer not found")
        tn = (trainer_name or "").strip()
        if not tn and trainer_row.get("profile"):
            first = (trainer_row["profile"].get("first_name") or "").strip()
            last = (trainer_row["profile"].get("last_name") or "").strip()
            tn = (first + " " + last).strip() or "Тренер"
        if not tn:
            tn = "Тренер"
        return {"trainer_name": tn, "slots": [], "online_booking_available": False}

    min_hours_val = min_hours if min_hours is not None else 3
    trainer_name_val = (trainer_name or "Тренер").strip() or "Тренер"
    if min_hours is None or trainer_name is None:
        trainer = await get_trainer(session, trainer_id)
        if min_hours is None and trainer and trainer.get("profile"):
            min_hours_val = trainer["profile"].get("min_hours_before_booking", 3) or 3
        if trainer_name is None and trainer and trainer.get("profile"):
            first = (trainer["profile"].get("first_name") or "").strip()
            last = (trainer["profile"].get("last_name") or "").strip()
            trainer_name_val = (first + " " + last).strip() or trainer_name_val

    filter_service_id = int(service_id) if service_id is not None else None
    sess_row = await read_client_bot_session(client_telegram_id, session)
    if filter_service_id is None:
        sess_tid = sess_row.get("selected_trainer_id") if sess_row else None
        sess_sid = sess_row.get("selected_service_id") if sess_row else None
        if (
            sess_tid is not None
            and sess_sid is not None
            and int(sess_tid) == int(trainer_id)
        ):
            filter_service_id = int(sess_sid)

    origin_arena_id = _client_slots_origin_arena_id(sess_row)

    service_want_online: bool | None = None
    if filter_service_id is not None:
        online_row = (
            await session.execute(
                text(
                    """
                    SELECT COALESCE(is_online, false)
                    FROM trainer_services
                    WHERE trainer_id = :tid AND service_id = :sid
                    """
                ),
                {"tid": trainer_id, "sid": int(filter_service_id)},
            )
        ).fetchone()
        if online_row is not None:
            service_want_online = bool(online_row[0])
            # Online offering: venue chips must not hide venue-less slots.
            if service_want_online:
                arena_filter = None

    cached_slots = get_slots_cached(trainer_id, min_hours_val, filter_service_id)
    if cached_slots is not None:
        unfiltered_n = len(cached_slots)
        arena_slots = _filter_client_slots_payload_by_arenas(cached_slots, arena_filter)
        arena_slots = _filter_client_slots_payload_by_online(
            arena_slots, want_online=service_want_online
        )
        filtered_slots, daypart = await _client_slots_after_self_book_window(
            session, trainer_id, client_telegram_id, arena_slots, requested_profile_id
        )
        annotated = _annotate_client_slots_place_mismatch(filtered_slots, origin_arena_id)
        extras = _client_slots_response_extras(daypart)
        extras.update(_client_slots_filter_empty_extras(arena_filter, unfiltered_n, len(annotated)))
        return {
            "trainer_name": trainer_name_val,
            "slots": annotated,
            "online_booking_available": True,
            "arena_slot_counts": _client_slots_arena_counts(cached_slots),
            **extras,
        }

    this_m = _this_week_monday()
    next_m = this_m + timedelta(days=7)
    to_date = next_m + timedelta(days=6)
    slots = await list_slots(session, trainer_id, this_m, to_date)
    available = [s for s in slots if (s.get("status") or "available") == "available"]
    now_minsk = datetime.now(ZoneInfo(NOTIFICATION_TZ))
    available = [
        s for s in available
        if working_hours_between(now_minsk, s["slot_date"], s["start_time"]) >= min_hours_val
    ]
    if filter_service_id is not None:
        # Individual slots (cap 1) are not tied to a service in the UI. Group slots use service_id;
        # capacity>1 with NULL service_id still counts as «open» and must not disappear when link pins a service.
        filtered: list[dict] = []
        for s in available:
            cap = max(1, int(s.get("capacity") or 1))
            sid = s.get("service_id")
            if cap == 1:
                filtered.append(s)
            elif sid is None or int(sid) == filter_service_id:
                filtered.append(s)
        available = filtered
    else:
        available = [s for s in available if max(1, int(s.get("capacity") or 1)) == 1]
    default_arena_for_slot = await trainer_default_slot_arena_id(session, trainer_id)
    serialized_full: list[dict] = []
    for s in available:
        an = (s.get("arena_name") or "").strip() or None
        aa = (s.get("arena_address") or "").strip() or None
        acn = (s.get("arena_city_name") or "").strip() or None
        raw_slot_arena = s.get("arena_id")
        if raw_slot_arena is not None:
            eff_slot_arena: int | None = int(raw_slot_arena)
            is_online_slot = False
        elif bool(s.get("is_online")):
            # Explicit online slot — keep null; do not inherit a rink.
            eff_slot_arena = None
            is_online_slot = True
            if not an:
                an = "Онлайн"
        else:
            # In-person, including a slot saved before any rink is chosen.
            # Legacy null arena still paints the schedule default when one exists.
            eff_slot_arena = default_arena_for_slot
            is_online_slot = False
        serialized_full.append(
            {
                "id": s["id"],
                "slot_date": s["slot_date"].isoformat()
                if hasattr(s["slot_date"], "isoformat")
                else str(s["slot_date"]),
                "start_time": s["start_time"].strftime("%H:%M")
                if hasattr(s["start_time"], "strftime")
                else str(s["start_time"])[:5],
                "end_time": s["end_time"].strftime("%H:%M")
                if hasattr(s["end_time"], "strftime")
                else str(s["end_time"])[:5],
                "capacity": max(1, int(s.get("capacity") or 1)),
                "spots_left": max(
                    0,
                    max(1, int(s.get("capacity") or 1)) - int(s.get("active_bookings") or 0),
                ),
                "service_id": s.get("service_id"),
                "arena_id": eff_slot_arena,
                "arena_name": an,
                "arena_address": aa,
                "arena_city_name": acn,
                "is_online": is_online_slot,
                "map_link": _client_catalog_slot_map_link(s),
            }
        )
    set_slots_cached(trainer_id, min_hours_val, serialized_full, filter_service_id)
    unfiltered_n = len(serialized_full)
    arena_slots = _filter_client_slots_payload_by_arenas(serialized_full, arena_filter)
    arena_slots = _filter_client_slots_payload_by_online(
        arena_slots, want_online=service_want_online
    )
    filtered_slots, daypart = await _client_slots_after_self_book_window(
        session, trainer_id, client_telegram_id, arena_slots, requested_profile_id
    )
    annotated = _annotate_client_slots_place_mismatch(filtered_slots, origin_arena_id)
    extras = _client_slots_response_extras(daypart)
    extras.update(_client_slots_filter_empty_extras(arena_filter, unfiltered_n, len(annotated)))
    return {
        "trainer_name": trainer_name_val,
        "slots": annotated,
        "online_booking_available": True,
        "arena_slot_counts": _client_slots_arena_counts(serialized_full),
        **extras,
    }


async def _slot_in_archived_training_group(session: AsyncSession, slot: dict) -> bool:
    """Слот группы, которую тренер убрал в архив: в списках клиента его нет — по ссылке тоже не записать.

    Архивация отменяет только пустые будущие слоты группы; слоты с записями остаются ``available``.
    """
    group_id = slot.get("training_group_id")
    if group_id is None:
        return False
    status = (
        await session.execute(text("SELECT status FROM training_groups WHERE id = :g"), {"g": int(group_id)})
    ).scalar()
    return (status or "").strip().lower() == "archived"


@router.get("/client/slot/{slot_id:int}")
async def get_client_slot(
    slot_id: int,
    trainer_id: int = Query(..., description="Trainer from the link — slot must belong to them"),
    x_profile_id: str | None = Header(None),
    session: AsyncSession = Depends(get_session),
    principal: MiniAppPrincipal = Depends(get_client_miniapp_principal),
):
    """Одно время по ссылке «записаться на это время» (TASK-357, ``trainer_<id>_s_<slot>``).

    ``/client/slots`` отдаёт только эту и следующую неделю; ссылка с сайта может вести дальше.
    Свободно и доступно для записи — те же правила, что у списка: ``available``, без активной
    записи на одного, не раньше ``min_hours_before_booking`` рабочих часов, онлайн-запись у тренера,
    не слот архивной группы, в окне самозаписи этого клиента у тренера (с учётом ``X-Profile-Id``).
    Иначе ``{"available": false}`` — клиент показывает «Время заняли».
    """
    slot = await get_slot(session, slot_id)
    unavailable = {"available": False, "slot": None}
    if not slot or int(slot["trainer_id"]) != int(trainer_id) or slot.get("status") != "available":
        return unavailable
    if await _slot_in_archived_training_group(session, slot):
        return unavailable
    if not await trainer_allows_online_booking(session, trainer_id):
        return unavailable
    cap = max(1, int(slot.get("capacity") or 1))
    active = int(
        (
            await session.execute(
                text("SELECT COUNT(*) FROM bookings WHERE slot_id = :s AND status IN ('pending', 'confirmed')"),
                {"s": int(slot_id)},
            )
        ).scalar()
        or 0
    )
    if active >= cap:
        return unavailable
    min_hours = (
        await session.execute(
            text("SELECT COALESCE(min_hours_before_booking, 3) FROM trainer_profiles WHERE trainer_id = :t"),
            {"t": int(trainer_id)},
        )
    ).scalar()
    now_minsk = datetime.now(ZoneInfo(NOTIFICATION_TZ))
    if working_hours_between(now_minsk, slot["slot_date"], slot["start_time"]) < int(min_hours if min_hours is not None else 3):
        return unavailable
    arena_id = slot.get("arena_id")
    if arena_id is None and not slot.get("is_online"):
        arena_id = await trainer_default_slot_arena_id(session, trainer_id)
    arena_name = None
    if arena_id is not None:
        arena_name = (
            await session.execute(text("SELECT name FROM arenas WHERE id = :a"), {"a": int(arena_id)})
        ).scalar()
    payload = {
        "id": int(slot["id"]),
        "slot_date": slot["slot_date"].isoformat(),
        "start_time": slot["start_time"].strftime("%H:%M"),
        "end_time": slot["end_time"].strftime("%H:%M") if slot.get("end_time") else "",
        "capacity": cap,
        "spots_left": max(0, cap - active),
        "service_id": slot.get("service_id"),
        "arena_id": arena_id,
        "arena_name": (str(arena_name).strip() or None) if arena_name else ("Онлайн" if slot.get("is_online") else None),
        "is_online": bool(slot.get("is_online")),
    }
    # Окно самозаписи (утро/день/вечер), которое тренер задал этому клиенту, — как в /client/slots.
    in_window, _daypart = await _client_slots_after_self_book_window(
        session,
        int(trainer_id),
        client_catalog_telegram_key(principal),
        [payload],
        _parse_profile_id_header(x_profile_id),
    )
    if not in_window:
        return unavailable
    return {"available": True, "slot": payload}


def _this_week_monday() -> date:
    today = date.today()
    return today - timedelta(days=today.weekday())


class ClientBookingBody(BaseModel):
    slot_id: int
    phone: str
    comment: str | None = None
    request_id: int | None = None  # when booking from "my request" flow, link and archive request
    service_id: int | None = None  # required when no request_id; when request_id set, taken from request
    service_price_variant_id: int | None = None  # required when trainer has multiple tiers for this service
    first_name: str | None = None  # required when client has no saved first_name (unless present in initData user)
    last_name: str | None = None
    # TASK-351: откуда пришёл человек (booking-source.js). Необязательно: старые клиенты шлют без него,
    # неизвестный код не роняет запись — см. booking_source.resolve_booking_source.
    source: str | None = None
    source_arena_id: int | None = None
    source_city_id: int | None = None


class FamilyAccessRevokeBody(BaseModel):
    member_telegram_id: int = Field(..., gt=0)


async def _client_booking_post_create_effects(
    booking_id: int,
    telegram_id: int,
    trainer_id: int,
    service_id: int,
    client_id: int,
) -> None:
    """
    Edge counters + reminder rows after the booking row is committed.
    Runs in BackgroundTasks so the HTTP client gets JSON quickly (reduces false «network error» when
    the connection drops after the DB work but before the response is fully delivered).

    ``client_id`` is the resolved acting profile (self or a guardian child) — edge counters must
    attribute to that profile, not the account, so a child's booking strengthens the child's
    "мой тренер" signal rather than leaking into the parent's. The catalog session sync and push
    notification below stay ``telegram_id``-addressed: both are chat/UI concerns tied to the
    Telegram account, and a guardian profile has no Telegram chat of its own to notify.
    """
    try:
        from src.infrastructure.db.session import async_session_factory

        async with async_session_factory() as s:
            await record_booking_edge(
                client_id,
                telegram_id,
                trainer_id,
                completed=False,
                session=s,
                booking_service_id=service_id,
                mark_saved=True,
                promote_primary=True,
            )
            await sync_session_catalog_after_client_booking(
                telegram_id, trainer_id, service_id, s
            )
            from src.application.booking_confirmation_notifier import (
                get_booking_confirmation_notifier,
            )

            await get_booking_confirmation_notifier().notify_booking_created(
                s,
                booking_id=booking_id,
                telegram_id=telegram_id,
                trainer_id=trainer_id,
                service_id=service_id,
            )
    except Exception:
        logger.exception(
            "client booking post-create effects failed booking_id=%s trainer_id=%s",
            booking_id,
            trainer_id,
        )


@router.post("/client/booking")
async def post_client_booking(
    body: ClientBookingBody,
    background_tasks: BackgroundTasks,
    cred: MiniappCredentialIn = Depends(require_miniapp_credential_in),
    principal: MiniAppPrincipal = Depends(get_client_miniapp_principal),
    session: AsyncSession = Depends(get_session),
    idempotency_key: str | None = Header(None, alias="Idempotency-Key"),
    x_profile_id: str | None = Header(None),
):
    """
    Create booking from client Mini App. Auth: client bot initData.

    Requires trainer to have tier >= 'online' for self-booking.
    Phone required. service_id required (or from request).
    Optional ``Idempotency-Key``: repeat submits within 24h return the same JSON (slot already taken
    is avoided when the first request succeeded but the client did not receive the body).
    """
    telegram_id = client_catalog_telegram_key(principal)
    requested_profile_id = _parse_profile_id_header(x_profile_id)
    raw = cred.raw
    ik = (idempotency_key or "").strip()
    idem_cache_key = (f"bkc{telegram_id}_{ik}"[:64]) if ik else ""
    if idem_cache_key:
        cached = await get_idempotency_response(session, idem_cache_key)
        if isinstance(cached, dict) and cached.get("success") is True:
            return cached

    phone = (body.phone or "").strip()
    from src.shared.profile_phone import normalize_phone_input, validate_phone_non_empty

    phone_e164 = normalize_phone_input(phone)
    phone_ok, phone_err = validate_phone_non_empty(phone_e164)
    if phone_err or not phone_ok:
        raise HTTPException(status_code=400, detail=phone_err or "Некорректный номер телефона.")
    phone = phone_ok

    slot = await get_slot(session, body.slot_id)
    if not slot or slot.get("status") != "available":
        raise HTTPException(status_code=400, detail="Slot not available")
    # Новая запись в архивную группу — как в занятый слот; существующие записи группы не трогаем.
    if await _slot_in_archived_training_group(session, slot):
        raise HTTPException(status_code=400, detail="Slot not available")
    trainer_id = slot["trainer_id"]

    # Check trainer has online booking tier
    if not await trainer_allows_online_booking(session, trainer_id):
        raise HTTPException(
            status_code=403,
            detail="Online booking not available for this trainer",
            headers={"X-Error-Code": "TRAINER_NO_ONLINE_TIER"},
        )

    client_request_id: int | None = None
    service_id: int
    if body.request_id is not None:
        acting_for_request = await resolve_acting_client_id(
            session, telegram_id, requested_profile_id
        )
        req = await get_client_request_for_booking(
            session, body.request_id, telegram_id, acting_client_id=acting_for_request
        )
        if not req or not any(r.get("trainer_id") == trainer_id for r in req.get("responses") or []):
            raise HTTPException(status_code=400, detail="Request not found or trainer did not respond")
        client_request_id = body.request_id
        service_id = req["service_id"]
    else:
        if body.service_id is None:
            raise HTTPException(status_code=400, detail="service_id required when not booking from request")
        service_id = body.service_id

    r_ts_offers = await session.execute(
        text(
            "SELECT COALESCE(is_online, false) FROM trainer_services "
            "WHERE trainer_id = :tid AND service_id = :sid"
        ),
        {"tid": trainer_id, "sid": service_id},
    )
    ts_offer = r_ts_offers.fetchone()
    if not ts_offer:
        raise HTTPException(
            status_code=400,
            detail="Эта услуга недоступна у выбранного тренера. Откройте карточку тренера и выберите услугу снова.",
        )
    service_is_online = bool(ts_offer[0])
    slot_is_online = bool(slot.get("is_online")) and slot.get("arena_id") is None
    if slot_is_online and not service_is_online:
        raise HTTPException(
            status_code=422,
            detail="Это онлайн-слот — выберите онлайн-услугу тренера.",
        )
    if not slot_is_online and service_is_online:
        raise HTTPException(
            status_code=422,
            detail="Эта услуга только онлайн — выберите онлайн-слот.",
        )

    client_id = await _ensure_client_for_webapp_miniapp(
        session,
        principal,
        raw,
        phone=phone,
        first_name=body.first_name,
        last_name=body.last_name,
        requested_profile_id=requested_profile_id,
    )

    if not client_booking_attempt_allowed(telegram_id):
        raise HTTPException(
            status_code=429,
            detail="Слишком много попыток записи. Подождите несколько минут.",
        )
    quota_err = await client_booking_quota_error(session, client_id, trainer_id)
    if quota_err:
        raise HTTPException(status_code=429, detail=quota_err)

    slot_cap = max(1, int(slot.get("capacity") or 1))
    arena_for_booking: int | None = None
    place_mismatch = False
    if client_request_id is None:
        if slot_cap > 1:
            # Group: venue is stored on the slot; catalog/session arena filter does not apply.
            arena_for_booking = None
            place_mismatch = False
        else:
            sess_row = await get_client_session(telegram_id, session)
            sess_arena = sess_row.get("selected_arena_id") if sess_row else None
            origin = int(sess_arena) if sess_arena is not None else None
            slot_arena_raw = slot.get("arena_id")
            slot_arena_int = int(slot_arena_raw) if slot_arena_raw is not None else None
            resolved, err, place_mismatch = await resolve_arena_for_client_self_booking(
                session, trainer_id, slot_arena_int, origin
            )
            if err == "no_venue":
                # Onboarding v2: slots without a venue are valid — personal-link booking must not
                # require a primary arena. Catalog browse still filters by city/arena upstream.
                arena_for_booking = None
                place_mismatch = False
            elif err == "invalid_arena":
                raise HTTPException(status_code=400, detail="Слот привязан к площадке, недоступной для этого тренера.")
            else:
                arena_for_booking = resolved

    from src.application.booking_source import resolve_booking_source
    from src.application.catalog_consumer_events import telegram_launch_context

    booking_source = resolve_booking_source(
        body_source=body.source,
        body_arena_id=body.source_arena_id,
        body_city_id=body.source_city_id,
        signed_start_param=telegram_launch_context(raw).get("start_param"),
    )
    try:
        booking_id, _ = await create_booking(
            session,
            body.slot_id,
            trainer_id,
            client_id,
            service_id=service_id,
            client_comment=body.comment,
            client_request_id=client_request_id,
            created_by_trainer=False,
            arena_id=arena_for_booking,
            service_price_variant_id=body.service_price_variant_id,
            strict_service_price_variant=True,
            source=booking_source,
        )
    except ServicePriceVariantRequired:
        raise HTTPException(
            status_code=400,
            detail="Выберите категорию цены (тариф) для этой услуги.",
        ) from None
    except ServiceOnlineFormatMismatch as e:
        detail = (
            "Это онлайн-слот — выберите онлайн-услугу тренера."
            if e.code == "online_slot_needs_online_service"
            else "Эта услуга только онлайн — выберите онлайн-слот."
        )
        raise HTTPException(status_code=422, detail=detail) from e
    if not booking_id:
        raise HTTPException(status_code=400, detail="Slot not available")
    # TASK-397: форма отправлена. Телефон и имя в событие не кладём.
    try:
        from src.application.trainer_card_measure import record_booking_submit

        await record_booking_submit(
            session,
            trainer_id=int(trainer_id),
            booking_id=int(booking_id),
            source=booking_source,
        )
    except Exception:
        logger.exception("trainer card booking_submit measure failed booking_id=%s", booking_id)
    out: dict[str, object] = {"success": True, "booking_id": booking_id}
    if client_request_id is None and place_mismatch:
        out["place_mismatch"] = True
    # TASK-096 AC-004: момент первого успеха. Считается ДО кэширования идемпотентности —
    # повтор того же запроса обязан вернуть тот же экран, а не «уже не первая».
    out.update(
        await build_first_booking_success(
            session,
            client_id=client_id,
            slot_date=slot.get("slot_date"),
            start_time=slot.get("start_time"),
        )
    )
    if idem_cache_key:
        await set_idempotency_response(session, idem_cache_key, dict(out))
    background_tasks.add_task(
        _client_booking_post_create_effects,
        int(booking_id),
        int(telegram_id),
        int(trainer_id),
        int(service_id),
        int(client_id),
    )
    return out


@router.get("/client/session")
async def get_client_session_state(
    request: Request,
    for_trainer_id: int | None = Query(None, description="When set, suggested_service_id_for_trainer uses this trainer."),
    x_profile_id: str | None = Header(None),
    session: AsyncSession = Depends(get_session),
    principal: MiniAppPrincipal = Depends(get_client_miniapp_principal),
):
    """Return client session with resolved names (city, service, arena, trainer) for catalog UI. Auth: client initData."""
    telegram_id = client_catalog_telegram_key(principal)
    requested_profile_id = _parse_profile_id_header(x_profile_id)
    profile = await get_client_profile_basic(session, telegram_id)
    needs_profile_name = not bool(profile and (profile.get("first_name") or "").strip())
    row = await get_client_session(telegram_id, session)
    ice_when_pref = ice_tab_when_from_session_row(row)
    client_phone = await get_client_phone_for_webapp(session, telegram_id)
    city_id = row.get("city_id")
    service_id = row.get("selected_service_id")
    arena_id = row.get("selected_arena_id")
    trainer_id = row.get("selected_trainer_id")

    city_name = None
    service_name = None
    arena_name = None
    trainer_name = None

    if city_id:
        cities = await list_cities(session)
        for c in cities:
            if c.get("id") == city_id:
                city_name = c.get("name") or ""
                break
    if service_id:
        # Здесь не фильтр, а разрешение id в подпись: если клиент уже выбрал
        # услугу, она должна называться своим именем независимо от is_public.
        services = await list_services(session, include_non_public=True)
        for s in services:
            if s.get("id") == service_id:
                service_name = s.get("name") or ""
                break
    if city_id and arena_id:
        arenas = await list_arenas(session, city_id)
        for a in arenas:
            if a.get("id") == arena_id:
                arena_name = a.get("name") or ""
                break
    if trainer_id:
        trainer = await get_trainer(session, trainer_id)
        if trainer and trainer.get("profile"):
            p = trainer["profile"]
            first = (p.get("first_name") or "").strip()
            last = (p.get("last_name") or "").strip()
            trainer_name = (first + " " + last).strip() or "Тренер"
            # Catalog UI: session row may lack city while service/trainer were saved — infer from trainer profile.
            if not city_id:
                profile_city = p.get("city_id")
                if profile_city is not None:
                    city_id = int(profile_city)
                    for c in await list_cities(session):
                        if c.get("id") == city_id:
                            city_name = c.get("name") or ""
                            break

    cfn = (profile.get("first_name") or "").strip() if profile else ""
    cln = (profile.get("last_name") or "").strip() if profile else ""
    suggested_sid: int | None = None
    tid_for_suggest = for_trainer_id if for_trainer_id is not None else trainer_id
    tid_for_suggest_int: int | None = int(tid_for_suggest) if tid_for_suggest else None
    client_row_id: int | None = None
    if tid_for_suggest_int is not None:
        client_row_id = await resolve_acting_client_id(session, telegram_id, requested_profile_id)
        if client_row_id is not None:
            suggested_sid = await get_trainer_client_latest_booking_service_id(
                session, tid_for_suggest_int, client_row_id
            )
    book_ctx_sid: int | None = None
    book_ctx_nm: str | None = None
    if for_trainer_id is not None:
        hint_ids: list[int | None] = []
        edge = (
            await get_trainer_edge(client_row_id, int(for_trainer_id), session)
            if client_row_id is not None
            else None
        )
        if edge:
            hint_ids.append(edge.get("saved_catalog_service_id"))
            hint_ids.append(edge.get("last_booking_service_id"))
        hint_ids.append(suggested_sid)
        book_ctx_sid, book_ctx_nm = await resolve_client_catalog_service_for_trainer(
            session, int(for_trainer_id), row, *hint_ids
        )
    book_ctx_vid: int | None = None
    if (
        for_trainer_id is not None
        and book_ctx_sid is not None
        and client_row_id is not None
    ):
        book_ctx_vid = await get_trainer_client_last_booking_price_variant_for_service(
            session, int(for_trainer_id), client_row_id, int(book_ctx_sid)
        )
    # Repeat-booking UX: last row by created_at (same as trainer booking-defaults), independent of catalog hint merge.
    last_created_sid: int | None = None
    last_created_vid: int | None = None
    if tid_for_suggest_int is not None and client_row_id is not None:
        lc_sid, lc_vid, _, _ = await get_trainer_client_last_booking_service_defaults(
            session, tid_for_suggest_int, client_row_id
        )
        last_created_sid = lc_sid
        last_created_vid = lc_vid
    # IP-country first, GPS only as a refinement (src/shared/ip_geo.py): a client with no
    # city at all yet (not even inferred from a trainer profile above) who is confidently
    # outside every served market shouldn't be asked for geolocation permission just so the
    # cold-open auto-detect (catalog-geo-model.js) can learn the same thing more slowly.
    ip_country_served = None
    if city_id is None:
        ip_country_served = is_ip_in_served_market(client_ip_from_request(request))
    payload = {
        "city_id": city_id,
        "ip_country_served": ip_country_served,
        "city_name": city_name,
        "service_id": service_id,
        "service_name": service_name,
        "arena_id": arena_id,
        "arena_name": arena_name or (None if arena_id is None else "—"),
        "trainer_id": trainer_id,
        "trainer_name": trainer_name,
        # Client must only apply suggested_service_id when viewing this trainer (avoids primary-trainer hint on another card).
        "suggested_service_for_trainer_id": tid_for_suggest_int,
        "suggested_service_id_for_trainer": suggested_sid,
        # Per-trainer booking/catalog choice when for_trainer_id was passed (see resolve_client_catalog_service_for_trainer).
        "booking_context_service_id": book_ctx_sid,
        "booking_context_service_name": book_ctx_nm,
        "booking_context_service_price_variant_id": book_ctx_vid,
        "last_created_booking_service_id": last_created_sid,
        "last_created_booking_service_price_variant_id": last_created_vid,
        "client_phone": client_phone,
        "needs_profile_name": needs_profile_name,
        "client_first_name": cfn or None,
        "client_last_name": cln or None,
        "pending_referral": await _pending_referral_payload(telegram_id, session),
        "ice_when": ice_when_pref.get("when") if ice_when_pref else None,
        "ice_when_day": ice_when_pref.get("when_day") if ice_when_pref else None,
        "mini_app_server_place_card": mini_app_server_place_card_enabled(telegram_id),
    }
    return JSONResponse(
        content=payload,
        headers={"Cache-Control": "no-store, no-cache, must-revalidate"},
    )


class ClientSessionBody(BaseModel):
    """Catalog selection: set all at once when user selects a trainer in Mini App."""
    city_id: int
    service_id: int
    arena_id: int | None = None
    trainer_id: int


@router.post("/client/session")
async def post_client_session(
    body: ClientSessionBody,
    session: AsyncSession = Depends(get_session),
    principal: MiniAppPrincipal = Depends(get_client_miniapp_principal),
):
    """Save catalog choice (city, service, arena, trainer) so bot can show 'Выбран: X'. Auth: client initData."""
    telegram_id = client_catalog_telegram_key(principal)

    await save_catalog_filters(
        telegram_id,
        session,
        city_id=body.city_id,
        service_id=body.service_id,
        arena_id=body.arena_id,
        trainer_id=body.trainer_id,
    )
    return {"success": True}


class ClientCatalogFiltersBody(BaseModel):
    """Partial catalog filter persistence from summary screen (trainer optional)."""

    city_id: int | None = None
    service_id: int | None = None
    arena_id: int | None = None
    trainer_id: int | None = None
    ice_when: str | None = None
    ice_when_day: str | None = None


@router.patch("/client/session/catalog-filters")
async def patch_client_catalog_filters(
    body: ClientCatalogFiltersBody,
    session: AsyncSession = Depends(get_session),
    principal: MiniAppPrincipal = Depends(get_client_miniapp_principal),
):
    """Save city/service/arena (and optionally trainer) without requiring a trainer card open."""
    telegram_id = client_catalog_telegram_key(principal)
    if (
        body.city_id is None
        and body.service_id is None
        and body.arena_id is None
        and body.trainer_id is None
        and body.ice_when is None
        and body.ice_when_day is None
    ):
        return {"success": True}
    if body.ice_when is not None or body.ice_when_day is not None:
        await save_ice_tab_when_pref(
            telegram_id,
            session,
            when=body.ice_when or "any",
            when_day=body.ice_when_day or "",
        )
    if (
        body.city_id is not None
        or body.service_id is not None
        or body.arena_id is not None
        or body.trainer_id is not None
    ):
        await save_catalog_filters(
            telegram_id,
            session,
            city_id=body.city_id,
            service_id=body.service_id,
            arena_id=body.arena_id,
            trainer_id=body.trainer_id,
        )
    return {"success": True}


# ── Client ↔ trainer edges API: see webapp_client_trainer_edges.py (notify waitlist after slot create) ──

async def _bg_notify_slot_waitlist(trainer_id: int) -> None:
    """
    Background task: dispatch slot-availability notifications to subscribed clients.
    Creates its own DB session so the slot-creation transaction is already committed.
    """
    from aiogram import Bot
    from aiogram.client.default import DefaultBotProperties
    from aiogram.enums import ParseMode

    from src.infrastructure.db.session import async_session_factory

    settings = Settings()
    try:
        async with async_session_factory() as session:
            # Fetch trainer display name for the message
            r = await session.execute(
                text("""
                    SELECT COALESCE(NULLIF(TRIM(COALESCE(tp.first_name, '') || ' ' || COALESCE(tp.last_name, '')), ''), 'Тренер')
                    FROM trainers t
                    LEFT JOIN trainer_profiles tp ON tp.trainer_id = t.id
                    WHERE t.id = :tid
                """),
                {"tid": trainer_id},
            )
            row = r.fetchone()
            display_name = row[0].strip() if row else "Тренер"

            client_bot = Bot(
                token=settings.telegram_bot_token_client,
                default=DefaultBotProperties(parse_mode=ParseMode.HTML),
            )
            online = await trainer_allows_online_booking(session, trainer_id)
            kb = msg.build_client_fill_slots_invite_keyboard(
                webapp_base_url=settings.webapp_base_url,
                trainer_id=trainer_id,
                online_booking=online,
                slot_id=None,
            )
            try:
                async def _send(tg_id: int, txt: str, markup=None) -> None:
                    await client_bot.send_message(chat_id=tg_id, text=txt, reply_markup=markup)

                await uc_notify_slot_waitlist(trainer_id, display_name, session, _send, kb)
            finally:
                await client_bot.session.close()
    except Exception:
        # Non-critical — slot creation already succeeded
        pass


class ClientRequestCreateBody(BaseModel):
    """Create request from catalog Mini App: city, service, optional comment and trainer_id.

    ``city_id`` можно не слать, если указан ``trainer_id``: заявка конкретному тренеру — его город
    (новый родитель по личной ссылке ещё не выбирал город).
    """
    city_id: int | None = None
    service_id: int
    comment: str | None = None
    trainer_id: int | None = None
    first_name: str | None = None
    last_name: str | None = None
    #: Телефон для тренера из шторки заявки (TASK-357); пусто — как раньше, без телефона.
    phone: str | None = None


@router.post("/client/request")
async def post_client_request(
    body: ClientRequestCreateBody,
    cred: MiniappCredentialIn = Depends(require_miniapp_credential_in),
    principal: MiniAppPrincipal = Depends(get_client_miniapp_principal),
    session: AsyncSession = Depends(get_session),
    x_profile_id: str | None = Header(None),
):
    """Create a client request (from catalog Mini App). Auth: client initData. Returns request_id so UI can show success before closing."""
    telegram_id = client_catalog_telegram_key(principal)
    city_id = body.city_id
    if city_id is None and body.trainer_id is not None:
        city_id = (
            await session.execute(
                text("SELECT city_id FROM trainer_profiles WHERE trainer_id = :t"), {"t": int(body.trainer_id)}
            )
        ).scalar()
    if city_id is None:
        raise HTTPException(
            status_code=422, detail="Не удалось определить город или услугу. Напишите тренеру напрямую."
        )
    phone: str | None = None
    if (body.phone or "").strip():
        from src.shared.profile_phone import normalize_phone_input, validate_phone_non_empty

        phone_ok, phone_err = validate_phone_non_empty(normalize_phone_input(body.phone.strip()))
        if phone_err or not phone_ok:
            raise HTTPException(status_code=400, detail=phone_err or "Некорректный номер телефона.")
        phone = phone_ok
    client_id = await _ensure_client_for_webapp_miniapp(
        session,
        principal,
        cred.raw,
        phone=phone,
        first_name=body.first_name,
        last_name=body.last_name,
        requested_profile_id=_parse_profile_id_header(x_profile_id),
    )
    comment = (body.comment or "").strip() or None
    request_id = await create_client_request(
        session, client_id, int(city_id), body.service_id, comment=comment, trainer_id=body.trainer_id
    )
    # Trainer DM: only notification_service request loop (claim-before-send). No API immediate path.
    return {"success": True, "request_id": request_id}


@router.get("/client/requests")
async def get_client_requests(
    x_profile_id: str | None = Header(None),
    session: AsyncSession = Depends(get_session),
    principal: MiniAppPrincipal = Depends(get_client_miniapp_principal),
):
    """List my requests with responses. Auth: client bot initData."""
    telegram_id = client_catalog_telegram_key(principal)
    acting_client_id = await resolve_acting_client_id(
        session, telegram_id, _parse_profile_id_header(x_profile_id)
    )
    payload = await _client_requests_list_payload(
        session, telegram_id, acting_client_id=acting_client_id
    )
    payload["pending_referral"] = await _pending_referral_payload(telegram_id, session)
    return payload


# --- Client pass products (buy) and my passes ---


@router.get("/client/pass-products")
async def get_client_pass_products(
    trainer_id: int = Query(..., description="Trainer whose products to list"),
    session: AsyncSession = Depends(get_session),
    _principal: MiniAppPrincipal = Depends(get_client_miniapp_principal),
):
    """List active pass products for a trainer (for purchase). Enriched with savings using covered service prices."""
    # Only trainers with online tier expose pass products in catalog (clients can book)
    if not await trainer_allows_online_booking(session, trainer_id):
        raise HTTPException(status_code=404, detail="Trainer not found")
    items = await list_pass_products(session, trainer_id, active_only=True)

    r = await session.execute(
        text("SELECT service_id, price_cents FROM trainer_services WHERE trainer_id = :tid"),
        {"tid": trainer_id},
    )
    price_by_service = {row[0]: row[1] for row in r.fetchall() if row[1] is not None}
    default_single = min(price_by_service.values()) if price_by_service else None
    if default_single is None and items:
        pass_rates = [
            p["price_cents"] // p["sessions_total"]
            for p in items
            if p.get("sessions_total") and p.get("price_cents")
        ]
        if pass_rates:
            default_single = max(pass_rates)
    # Тарифные цены (детский/взрослый/…): по ним сравнивается абонемент своего тарифа.
    r_var = await session.execute(
        text(
            "SELECT service_id, tier_kind, price_cents FROM trainer_service_price_variants "
            "WHERE trainer_id = :tid AND price_cents IS NOT NULL AND tier_kind IS NOT NULL"
        ),
        {"tid": trainer_id},
    )
    price_by_service_tier = {
        (row[0], str(row[1])): row[2] for row in r_var.fetchall()
    }
    enrich_pass_items_with_catalog_reference_prices(
        items,
        price_by_service=price_by_service,
        default_single_reference=default_single,
        price_by_service_tier=price_by_service_tier,
    )
    return {
        "items": items,
        "currency": await resolve_trainer_currency(session, trainer_id),
    }


class ClientPassOrderRequestBody(BaseModel):
    pass_product_id: int = Field(..., ge=1)
    trainer_id: int | None = Field(
        None,
        ge=1,
        description="Trainer on the catalog card. Omitted: the client's primary trainer.",
    )


@router.get("/client/pass-order/catalog")
async def get_client_pass_order_catalog_endpoint(
    x_profile_id: str | None = Header(None),
    principal: MiniAppPrincipal = Depends(get_client_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """Active pass products for the client's derived primary trainer (order-via-request UX)."""
    telegram_id = client_catalog_telegram_key(principal)
    client_id = await resolve_acting_client_id(session, telegram_id, _parse_profile_id_header(x_profile_id))
    return await get_primary_pass_order_catalog(session, telegram_id, client_id)


@router.post("/client/pass-order/request")
async def post_client_pass_order_request(
    body: ClientPassOrderRequestBody,
    cred: MiniappCredentialIn = Depends(require_miniapp_credential_in),
    principal: MiniAppPrincipal = Depends(get_client_miniapp_principal),
    session: AsyncSession = Depends(get_session),
    idempotency_key: str | None = Header(None, alias="Idempotency-Key"),
    x_profile_id: str | None = Header(None),
):
    """Create a «purchase pass» client_request. Body trainer_id = catalog card; else primary trainer."""
    telegram_id = client_catalog_telegram_key(principal)
    ik = (idempotency_key or "").strip()
    idem_cache_key = (f"pop{telegram_id}_{ik}"[:64]) if ik else ""
    if idem_cache_key:
        cached = await get_idempotency_response(session, idem_cache_key)
        if isinstance(cached, dict) and cached.get("success") is True:
            return cached

    client_id = await _ensure_client_for_webapp_miniapp(
        session,
        principal,
        cred.raw,
        phone=None,
        first_name=None,
        last_name=None,
        requested_profile_id=_parse_profile_id_header(x_profile_id),
    )
    result = await submit_pass_product_order_request(
        session,
        client_id=client_id,
        telegram_id=telegram_id,
        pass_product_id=body.pass_product_id,
        trainer_id=body.trainer_id,
    )
    if result.get("ok"):
        out: dict[str, object] = {"success": True, "request_id": result["request_id"]}
        if idem_cache_key:
            await set_idempotency_response(session, idem_cache_key, dict(out))
        return out
    err = str(result.get("error") or "unknown")
    mapping: dict[str, tuple[int, str]] = {
        "no_primary_trainer": (
            400,
            "Нет основного тренера — запишитесь к тренеру или добавьте его в избранное.",
        ),
        "product_not_found": (404, "Этот абонемент недоступен."),
        "trainer_city_missing": (
            422,
            "У тренера не заполнен город в профиле. Напишите ему в Telegram.",
        ),
        "trainer_service_missing": (
            422,
            "У тренера не настроены услуги. Напишите ему напрямую.",
        ),
        "duplicate_pending": (
            409,
            "Заявка на этот абонемент уже отправлена. Дождитесь ответа тренера.",
        ),
        "daily_limit": (
            429,
            "Заявка уже отправлена ранее.",
        ),
        "client_mismatch": (403, "Не удалось подтвердить аккаунт."),
        "trainer_not_found": (404, "Этот тренер сейчас не принимает заявки."),
    }
    status_code, detail = mapping.get(err, (400, "Не удалось отправить заявку."))
    raise HTTPException(status_code=status_code, detail=detail)


class ClientCertOrderRequestBody(BaseModel):
    certificate_product_id: int = Field(..., ge=1)
    recipient_email: str = Field(..., min_length=3, max_length=320)
    recipient_name: str = Field("", max_length=200)  # optional (TASK-142/AC-004)
    nominal_byn: float | None = Field(
        None,
        gt=0,
        description="BYN face value when the certificate product has no fixed amount (any-amount product).",
    )
    trainer_id: int | None = Field(
        None,
        ge=1,
        description="Trainer on the catalog card. Omitted: the client's primary trainer.",
    )


@router.get("/client/cert-order/catalog")
async def get_client_cert_order_catalog_endpoint(
    x_profile_id: str | None = Header(None),
    principal: MiniAppPrincipal = Depends(get_client_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """Active certificate products for the client's derived primary trainer (order-via-request UX)."""
    telegram_id = client_catalog_telegram_key(principal)
    client_id = await resolve_acting_client_id(session, telegram_id, _parse_profile_id_header(x_profile_id))
    return await get_primary_cert_order_catalog(session, telegram_id, client_id)


@router.post("/client/cert-order/request")
async def post_client_cert_order_request(
    body: ClientCertOrderRequestBody,
    cred: MiniappCredentialIn = Depends(require_miniapp_credential_in),
    principal: MiniAppPrincipal = Depends(get_client_miniapp_principal),
    session: AsyncSession = Depends(get_session),
    idempotency_key: str | None = Header(None, alias="Idempotency-Key"),
    x_profile_id: str | None = Header(None),
):
    """Create an «order certificate» client_request. Body trainer_id = catalog card; else primary."""
    telegram_id = client_catalog_telegram_key(principal)
    ik = (idempotency_key or "").strip()
    idem_cache_key = (f"coc{telegram_id}_{ik}"[:64]) if ik else ""
    if idem_cache_key:
        cached = await get_idempotency_response(session, idem_cache_key)
        if isinstance(cached, dict) and cached.get("success") is True:
            return cached

    client_id = await _ensure_client_for_webapp_miniapp(
        session,
        principal,
        cred.raw,
        phone=None,
        first_name=None,
        last_name=None,
        requested_profile_id=_parse_profile_id_header(x_profile_id),
    )
    result = await submit_certificate_product_order_request(
        session,
        client_id=client_id,
        telegram_id=telegram_id,
        certificate_product_id=body.certificate_product_id,
        recipient_email=body.recipient_email,
        recipient_name=body.recipient_name,
        nominal_byn=body.nominal_byn,
        trainer_id=body.trainer_id,
    )
    if result.get("ok"):
        out: dict[str, object] = {"success": True, "request_id": result["request_id"]}
        if idem_cache_key:
            await set_idempotency_response(session, idem_cache_key, dict(out))
        return out
    err = str(result.get("error") or "unknown")
    mapping: dict[str, tuple[int, str]] = {
        "no_primary_trainer": (
            400,
            "Нет основного тренера — запишитесь к тренеру или добавьте его в избранное.",
        ),
        "product_not_found": (404, "Этот сертификат недоступен."),
        "trainer_city_missing": (
            422,
            "У тренера не заполнен город в профиле. Напишите ему в Telegram.",
        ),
        "trainer_service_missing": (
            422,
            "У тренера не настроены услуги. Напишите ему напрямую.",
        ),
        "duplicate_pending": (
            409,
            "Заявка на этот сертификат уже отправлена. Дождитесь ответа тренера.",
        ),
        "daily_limit": (
            429,
            "Заявка уже отправлена ранее.",
        ),
        "client_mismatch": (403, "Не удалось подтвердить аккаунт."),
        "trainer_not_found": (404, "Этот тренер сейчас не принимает заявки."),
        "invalid_email": (422, "Укажите корректный email."),
        "nominal_required": (422, "Укажите сумму сертификата (номинал, " + BYR_SIGN + ")."),
        "nominal_invalid": (422, "Некорректная сумма. Укажите разумный номинал, " + BYR_SIGN + "."),
    }
    status_code, detail = mapping.get(err, (400, "Не удалось отправить заявку."))
    raise HTTPException(status_code=status_code, detail=detail)


@router.get("/client/bookings")
async def get_client_bookings(
    x_profile_id: str | None = Header(None),
    session: AsyncSession = Depends(get_session),
    principal: MiniAppPrincipal = Depends(get_client_miniapp_principal),
):
    """List client's upcoming bookings grouped by day. Arena + address + map_link. Auth: client initData."""
    telegram_id = client_catalog_telegram_key(principal)
    acting_client_id = await resolve_acting_client_id(
        session, telegram_id, _parse_profile_id_header(x_profile_id)
    )
    payload = await _client_bookings_days_payload(
        session, telegram_id, acting_client_id=acting_client_id
    )
    payload["trainer_options"] = await _client_booking_trainer_options_payload(
        session, telegram_id, acting_client_id=acting_client_id
    )
    payload["pending_referral"] = await _pending_referral_payload(telegram_id, session)
    return payload


@router.get("/client/bookings/history")
async def get_client_bookings_history(
    offset: int = Query(0, ge=0),
    limit: int = Query(20, ge=1, le=100),
    trainer_id: int | None = Query(None),
    x_profile_id: str | None = Header(None),
    session: AsyncSession = Depends(get_session),
    principal: MiniAppPrincipal = Depends(get_client_miniapp_principal),
):
    """List client's past/terminal bookings grouped by day, newest first. Auth: client initData."""
    telegram_id = client_catalog_telegram_key(principal)
    acting_client_id = await resolve_acting_client_id(
        session, telegram_id, _parse_profile_id_header(x_profile_id)
    )
    return await _client_booking_history_days_payload(
        session,
        telegram_id,
        offset=offset,
        limit=limit,
        trainer_id=trainer_id,
        acting_client_id=acting_client_id,
    )


@router.get("/client/family-access")
async def get_client_family_access(
    session: AsyncSession = Depends(get_session),
    principal: MiniAppPrincipal = Depends(get_client_miniapp_principal),
):
    """Household Telegram members sharing one client card (bookings/passes). Owner manages invites."""
    telegram_id = client_catalog_telegram_key(principal)
    data = await list_family_access_members_api(session, viewer_telegram_id=telegram_id)
    if data is None:
        # Пользователь каталога: семьи ещё нет, он будущий владелец. Приглашение честно скажет,
        # что сначала нужна связь с тренером (roster_required), — без «завершите регистрацию».
        return {
            "primary_client_id": None,
            "viewer_telegram_id": int(telegram_id),
            "max_extra_members": MAX_FAMILY_ACCESS_EXTRA_MEMBERS,
            "extra_members_count": 0,
            "can_manage": True,
            "members": [],
        }
    return data


FAMILY_INVITE_ROSTER_REQUIRED = (
    "Сначала запишитесь к тренеру или добавьтесь в клиенты — нужна связь с тренером для ссылки."
)


@router.post("/client/family-access/invite")
async def post_client_family_access_invite(
    session: AsyncSession = Depends(get_session),
    principal: MiniAppPrincipal = Depends(get_client_miniapp_principal),
):
    """
    Primary Telegram holder creates a one-time invite link (t.me client bot welcome_t_*).

    Deliberately not X-Profile-Id-aware: household sharing is a property of the account's
    own row, not of whichever child profile happens to be selected in the switcher.
    """
    telegram_id = client_catalog_telegram_key(principal)
    cid = await get_client_id_by_telegram_id(session, telegram_id)
    if cid is None:
        raise HTTPException(status_code=400, detail=FAMILY_INVITE_ROSTER_REQUIRED)
    url, err = await create_family_access_invite_token(
        session,
        primary_client_id=int(cid),
        inviter_telegram_id=int(telegram_id),
    )
    if err == "owner_only":
        raise HTTPException(status_code=403, detail="Приглашать может только основной аккаунт семьи.")
    if err == "limit_reached":
        raise HTTPException(status_code=409, detail="Достигнут лимит приглашённых для семейного доступа.")
    if err == "roster_required":
        raise HTTPException(status_code=400, detail=FAMILY_INVITE_ROSTER_REQUIRED)
    if err == "no_bot":
        raise HTTPException(status_code=503, detail="Сервис приглашений временно недоступен.")
    if not url:
        raise HTTPException(status_code=400, detail="Не удалось создать приглашение.")
    return {"invite_url": url}


@router.post("/client/family-access/revoke")
async def post_client_family_access_revoke(
    body: FamilyAccessRevokeBody,
    session: AsyncSession = Depends(get_session),
    principal: MiniAppPrincipal = Depends(get_client_miniapp_principal),
):
    """Owner revokes an extra Telegram member from the shared client card."""
    telegram_id = client_catalog_telegram_key(principal)
    cid = await get_client_id_by_telegram_id(session, telegram_id)
    if cid is None:
        raise HTTPException(status_code=404, detail="Клиент не найден.")
    ok = await revoke_family_member(
        session,
        primary_client_id=int(cid),
        owner_telegram_id=int(telegram_id),
        member_telegram_id=int(body.member_telegram_id),
    )
    if not ok:
        raise HTTPException(status_code=400, detail="Не удалось отозвать доступ. Проверьте права и id участника.")
    await session.commit()
    return {"ok": True}


class ClientProfileCreateBody(BaseModel):
    first_name: str = Field(..., min_length=1, max_length=64)
    last_name: str | None = Field(None, max_length=64)


@router.get("/client/profiles")
async def get_client_profiles(
    session: AsyncSession = Depends(get_session),
    principal: MiniAppPrincipal = Depends(get_client_miniapp_principal),
):
    """
    Profiles this account can act as (self + any children added via «Добавить ребёнка»),
    plus the family-shared profile from /client/family-access if the account was invited
    that way. See docs/epics/client-multi-profile.md.
    """
    telegram_id = client_catalog_telegram_key(principal)
    items = await list_accessible_profiles(session, telegram_id)
    default_profile_id = next((p["client_id"] for p in items if p["is_default"]), None)
    return {"items": items, "default_profile_id": default_profile_id}


@router.post("/client/profiles")
async def post_client_profiles(
    body: ClientProfileCreateBody,
    session: AsyncSession = Depends(get_session),
    principal: MiniAppPrincipal = Depends(get_client_miniapp_principal),
):
    """Add an independent profile (e.g. a second child) under this account.

    Ребёнок с тем же именем у этого аккаунта уже есть — возвращается он, второй профиль не создаётся.
    """
    telegram_id = client_catalog_telegram_key(principal)
    existing_id = await find_guardian_profile_by_name(
        session, telegram_id, first_name=body.first_name, last_name=body.last_name
    )
    if existing_id is not None:
        return {"client_id": existing_id}
    phone = await get_client_phone_for_webapp(session, telegram_id)
    try:
        new_client_id = await create_guardian_profile(
            session,
            telegram_id,
            first_name=body.first_name,
            last_name=body.last_name,
            phone=phone,
        )
    except ValueError as exc:
        if str(exc) == "guardian_profile_limit_reached":
            raise HTTPException(status_code=409, detail="Достигнут лимит добавленных профилей.") from None
        raise HTTPException(status_code=400, detail="Укажите имя.") from None
    await session.commit()
    return {"client_id": new_client_id}


@router.patch("/client/profiles/{profile_client_id:int}/default")
async def patch_client_profile_default(
    profile_client_id: int,
    session: AsyncSession = Depends(get_session),
    principal: MiniAppPrincipal = Depends(get_client_miniapp_principal),
):
    """Mark one of the account's accessible profiles as the one opened by default."""
    telegram_id = client_catalog_telegram_key(principal)
    ok = await set_default_profile(session, telegram_id, profile_client_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Профиль недоступен для этого аккаунта.")
    await session.commit()
    return {"ok": True}


@router.get("/client/activity-stats")
async def get_client_activity_stats(
    x_profile_id: str | None = Header(None),
    session: AsyncSession = Depends(get_session),
    principal: MiniAppPrincipal = Depends(get_client_miniapp_principal),
) -> dict:
    """
    Client motivation dashboard: completed session totals, approximate time on mats,
    rolling 30-day rhythm vs prior window, upcoming count, next numeric milestone.
    """
    telegram_id = client_catalog_telegram_key(principal)
    client_id = await resolve_acting_client_id(session, telegram_id, _parse_profile_id_header(x_profile_id))
    return await get_client_activity_snapshot(session, client_id=client_id)


async def _pending_referral_payload(
    telegram_id: int, session: AsyncSession
) -> dict[str, Any] | None:
    """
    Trainer from an unresolved welcome_ref invite (client never finished the registration
    form). Read by the client hub to gate access back to the form instead of silently
    showing the generic hub as if nothing happened. Fail-open: a bug here must never lock
    a real client out of their own hub, so any error is swallowed as "no pending referral".
    """
    try:
        from src.application.client_invite_use_cases import pending_referral_for_hub

        trainer_id = await pending_referral_for_hub(session, telegram_id)
        if trainer_id is None:
            return None
        hints = await trainer_display_hints_by_ids(session, [trainer_id])
        name = (hints.get(trainer_id) or {}).get("trainer_display_name") or "тренер"
        return {"trainer_id": trainer_id, "trainer_name": name}
    except Exception:
        logger.exception("pending referral lookup failed telegram_id=%s", telegram_id)
        return None


@router.get("/client/hub/bootstrap")
async def get_client_hub_bootstrap(
    request: Request,
    response: Response,
    x_profile_id: str | None = Header(None),
    principal: MiniAppPrincipal = Depends(get_client_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """
    Single round-trip for client home: bookings by day + requests + session edges + activity snippet.
    ``activity`` holds ``streak_weeks`` and ``completed_total`` for a small streak ribbon on the hub.
    ``ice_teaser`` is the soonest future public_skate/open_ice slot in the session city, or null.

    ``certificates`` lists only balances the client can actually pay with (activated, non-zero
    remainder) and never carries the certificate code.

    ``bookings`` / ``requests`` / ``activity`` / ``passes`` / ``certificates`` resolve through the selected profile
    (``X-Profile-Id``). ``_hub_session`` edges/saved trainers and rebook/primary hints use the
    same acting profile.
    """
    from time import monotonic

    t0 = monotonic()
    telegram_id = client_catalog_telegram_key(principal)
    requested_profile_id = _parse_profile_id_header(x_profile_id)
    # TASK-445: новая главная v2 — доп. ключи в ``home`` только под флагом;
    # для остальных форма ответа как раньше (ключей просто нет).
    redesign = redesign_s1_enabled(telegram_id, Settings())
    redesign_s2 = redesign_s2_enabled(telegram_id, Settings())
    redesign_s5 = redesign_s5_enabled(telegram_id, Settings())
    # Personalized, and it decides whether the invite gate covers the hub.
    # A cached copy would keep «Вас пригласил тренер» after registration.
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"

    async def _bookings() -> dict:
        async with async_session_factory() as s:
            acting = await resolve_acting_client_id(s, telegram_id, requested_profile_id)
            return await _client_bookings_days_payload(
                s, telegram_id, acting_client_id=acting
            )

    async def _requests() -> dict:
        async with async_session_factory() as s:
            acting = await resolve_acting_client_id(s, telegram_id, requested_profile_id)
            return await _client_requests_list_payload(
                s, telegram_id, acting_client_id=acting
            )

    async def _hub_session() -> dict[str, Any]:
        """
        Legacy: selected_trainer_id + edge graph fields + saved_trainers preview for home strip.

        ``edges``/``explicit_primary`` resolve through the selected profile (EPIC1 Slice 5).
        ``book_*`` / ``upcoming_*`` / ``rebook_raw`` use the same acting profile so hub
        «Записаться снова» and primary-trainer hints match «Мои записи» for that person.
        """
        async with async_session_factory() as s:
            await reset_orphan_client_miniapp_trainer_pointers(s, telegram_id)
            row = await read_client_bot_session(telegram_id, s)
            tid = (row or {}).get("selected_trainer_id")
            hub_session_client_id = await resolve_acting_client_id(s, telegram_id, requested_profile_id)
            edges = await get_all_trainer_edges(hub_session_client_id, s) if hub_session_client_id else []
            session_tid = int(tid) if tid is not None else None
            if session_tid is not None and await trainer_id_belongs_to_telegram(
                s, session_tid, telegram_id
            ):
                session_tid = None
            book_tid, book_svc = await client_latest_booking_primary_candidate(
                s, telegram_id, acting_client_id=hub_session_client_id
            )
            upcoming_tid, upcoming_svc = await client_upcoming_booking_primary_candidate(
                s, telegram_id, acting_client_id=hub_session_client_id
            )
            # Durable floor for «Мой тренер»: запись, чей слот тренер удалил или снял из
            # расписания, выпадает из тиров выше — хаб не имеет права из-за этого забыть тренера.
            ever_tid, ever_svc = await client_ever_booked_primary_candidate(
                s, telegram_id, acting_client_id=hub_session_client_id
            )
            rebook_raw = await client_rebook_trainer_targets(
                s, telegram_id, limit=3, acting_client_id=hub_session_client_id
            )
            bp_tid, bp_svc = _hub_booking_primary_ids(
                upcoming_tid, upcoming_svc, book_tid, book_svc
            )
            explicit_primary = (
                await get_primary_trainer_edge(hub_session_client_id, s) if hub_session_client_id else None
            )
            primary_edge, primary_src = _compute_primary_edge_meta(
                edges,
                session_tid,
                booking_primary_trainer_id=bp_tid,
                booking_primary_service_id=bp_svc,
                explicit_primary_edge=explicit_primary,
                ever_booked_trainer_id=ever_tid,
                ever_booked_service_id=ever_svc,
            )
            pid = int(primary_edge["trainer_id"]) if primary_edge else None
            hint_ids = sorted(
                {int(e["trainer_id"]) for e in edges}
                | ({pid} if pid else set())
                | {int(t[0]) for t in rebook_raw}
            )
            hints = await trainer_display_hints_by_ids(s, hint_ids)
            saved_edges = [e for e in edges if e.get("is_saved")]
            p_hint = hints.get(pid) if pid else None
            sess_svc = (row or {}).get("selected_service_id")
            raw_primary_svc = _resolve_primary_catalog_service_id(primary_edge, primary_src, sess_svc)
            primary_catalog_service_id: int | None = None
            primary_catalog_service_name: str | None = None
            if pid is not None:
                primary_catalog_service_id, primary_catalog_service_name = (
                    await coerce_service_id_and_name_for_trainer_catalog(s, pid, raw_primary_svc)
                )
            primary_can_book = await trainer_allows_online_booking(s, pid) if pid is not None else False
            saved_preview = [
                {
                    "trainer_id": int(e["trainer_id"]),
                    "trainer_display_name": (hints.get(int(e["trainer_id"])) or {}).get(
                        "trainer_display_name", "Тренер"
                    ),
                    "trainer_list_photo_key": (hints.get(int(e["trainer_id"])) or {}).get(
                        "trainer_list_photo_key"
                    ),
                }
                for e in saved_edges
            ]
            # TASK-160: карточке возврата нужно лицо и «последний раз …», иначе самое
            # ценное состояние (не сгоревший абонемент) выглядит безликой строкой.
            # Фото уже лежит в `hints`, а история — в тех же `edges`, из которых
            # собирается `primary_history`: новых запросов не нужно.
            edge_by_trainer = {int(e.get("trainer_id") or 0): e for e in edges}
            rebook_targets: list[dict[str, Any]] = []
            for rt_tid, rt_svc in rebook_raw:
                h = hints.get(int(rt_tid)) or {}
                rt_name = ((h.get("trainer_display_name") or "Тренер").strip() or "Тренер")
                rt_edge = edge_by_trainer.get(int(rt_tid)) or {}
                rt_last = rt_edge.get("last_completed_at")
                rebook_targets.append(
                    {
                        "trainer_id": int(rt_tid),
                        "service_id": int(rt_svc) if rt_svc is not None else None,
                        "trainer_display_name": rt_name,
                        "trainer_list_photo_key": h.get("trainer_list_photo_key"),
                        "completed_count": int(rt_edge.get("completed_count") or 0),
                        "last_completed_at": (
                            rt_last.isoformat()
                            if rt_last is not None and hasattr(rt_last, "isoformat")
                            else (str(rt_last) if rt_last is not None else None)
                        ),
                    }
                )
            primary_history: dict[str, Any] | None = None
            if pid is not None:
                primary_edge_row = next(
                    (e for e in edges if int(e.get("trainer_id") or 0) == int(pid)),
                    None,
                )
                if primary_edge_row is not None:
                    cc = int(primary_edge_row.get("completed_count") or 0)
                    if cc > 0:
                        lca = primary_edge_row.get("last_completed_at")
                        primary_history = {
                            "completed_count": cc,
                            "last_completed_at": (
                                lca.isoformat()
                                if lca is not None and hasattr(lca, "isoformat")
                                else (str(lca) if lca is not None else None)
                            ),
                        }
            city_raw = (row or {}).get("city_id")
            return {
                "selected_trainer_id": int(tid) if tid is not None else None,
                # TASK-146: карусель «Каталог» на Главной показывает места города клиента.
                "city_id": int(city_raw) if city_raw is not None else None,
                "primary_trainer_id": pid,
                "primary_trainer_name": (
                    (p_hint or {}).get("trainer_display_name") if pid else None
                ),
                "primary_trainer_list_photo_key": (p_hint or {}).get("trainer_list_photo_key") if pid else None,
                "primary_trainer_telegram_id": (p_hint or {}).get("trainer_telegram_id") if pid else None,
                "primary_trainer_telegram_username": (p_hint or {}).get("trainer_telegram_username") if pid else None,
                "primary_trainer_can_book": primary_can_book,
                "primary_catalog_service_id": primary_catalog_service_id,
                "primary_catalog_service_name": primary_catalog_service_name,
                "primary_history": primary_history,
                "saved_trainer_ids": [e["trainer_id"] for e in saved_edges],
                "saved_trainers": saved_preview,
                "has_past_sessions": (
                    any(e.get("completed_count", 0) > 0 for e in edges) or ever_tid is not None
                ),
                "last_booking_trainer_id": book_tid,
                "last_booking_service_id": book_svc,
                "rebook_targets": rebook_targets,
            }

    async def _activity() -> dict[str, Any]:
        """Light motivation snippet for hub ribbon (week streak + total completed)."""
        async with async_session_factory() as s:
            cid = await resolve_acting_client_id(s, telegram_id, requested_profile_id)
            snap = await get_client_activity_snapshot(s, client_id=cid)
            return {
                "streak_weeks": int(snap.get("streak_weeks") or 0),
                "completed_total": int(snap.get("completed_total") or 0),
            }

    async def _passes() -> list[dict]:
        """Active pass instances — included in bootstrap to avoid a separate round-trip from the hub."""
        async with async_session_factory() as s:
            cid = await resolve_acting_client_id(s, telegram_id, requested_profile_id)
            if not cid:
                return []
            return await list_client_pass_instances(s, cid)

    async def _certificates() -> list[dict]:
        """Certificate balances the client can pay with — bundled here to avoid a round-trip."""
        try:
            async with async_session_factory() as s:
                cid = await resolve_acting_client_id(s, telegram_id, requested_profile_id)
                if not cid:
                    return []
                rows = await list_client_certificate_instances(s, cid)
            # Показываем только то, чем реально можно заплатить: 'issued' значит, что
            # сертификат выдан, но этот клиент его ещё не активировал — это пока не его
            # баланс; нулевой остаток уже израсходован. Код сертификата хабу не нужен,
            # а это секрет — наружу его не отдаём.
            #
            # Проекция живёт ВНУТРИ try вместе с чтением: иначе неожиданная форма строки
            # убивала бы весь bootstrap, то есть ровно то, от чего этот except и защищает.
            return [
                {
                    "id": row["id"],
                    "trainer_id": row["trainer_id"],
                    "trainer_name": row["trainer_name"],
                    "amount_remaining_cents": int(row.get("amount_remaining_cents") or 0),
                    "amount_cents": row.get("amount_cents"),
                    "status": row.get("status"),
                }
                for row in rows
                if row.get("status") == "activated"
                and int(row.get("amount_remaining_cents") or 0) > 0
            ]
        except Exception:
            # Сертификаты — полка на Главной, а не её каркас: сбой их чтения обязан
            # стоить клиенту только этой полки, а не всего хаба.
            logger.exception("client hub certificates failed")
            return []

    async def _home_city() -> dict[str, Any] | None:
        """TASK-303: шапка, «Ближайший лёд» и «Что нужно» — тот же вид, что у страницы города.

        Под флагом redesign_s1 (TASK-445) блок дополняется ``name_in``, ``ice_rail``
        (сеансы по окнам сегодня/завтра/выходные, сгруппированные по катку) и
        ``place_photos`` (фото катков города — билету нужен каток записи).
        """
        from src.application.catalog_home_page import _USER_UPCOMING_SQL
        from src.application.city_hub_page import _WINDOW_KEYS, load_city_hub_view
        from src.application.hub_home import _ice_href, _photo, city_block, ice_rail_window
        from src.application.ice_session_use_cases import STATUS_ACTIVE
        from src.application.ice_time_windows import resolve_hub_window
        from src.application.place_links import place_start_param, public_telegram_entry_link
        from src.shared.ice_discovery_scope import public_scope_params

        try:
            async with async_session_factory() as s:
                row = await read_client_bot_session(telegram_id, s)
                city_id = (row or {}).get("city_id")
                if city_id is None:
                    return None
                city = (
                    (await s.execute(text("SELECT * FROM cities WHERE id = :id"), {"id": int(city_id)}))
                    .mappings()
                    .first()
                )
                if city is None:
                    return None
                settings = Settings()

                def invite(arena_id: int, session_id: int | None) -> str | None:
                    # «Позвать» уходит друзьям без чата с ботом — публичный вход.
                    return public_telegram_entry_link(settings, start_param=place_start_param(arena_id, session_id))

                view = await load_city_hub_view(s, city=city)
                block = city_block(view, invite_link=invite)
                if not redesign:
                    return {"city": block}

                from src.shared.city_locative import city_locative

                block["name_in"] = city_locative(str(city["name"]))
                city_int = int(city_id)
                rinks = [
                    p for p in view.get("places") or []
                    if str(p.get("venue_type") or "ice") in ("ice", "outdoor")
                ]
                place_photos = {
                    str(int(p["id"])): {"thumb": _photo(p)["thumb"], "card": _photo(p)["card"]}
                    for p in rinks
                    if p.get("id") is not None
                }
                now = datetime.now(timezone.utc)
                scope = public_scope_params()
                rail_labels = {"today": "Сегодня", "tomorrow": "Завтра", "weekend": "Выходные"}
                windows: list[dict[str, Any]] = []
                for key in _WINDOW_KEYS:
                    tw = resolve_hub_window(key, now)
                    if tw is None:
                        continue
                    rail_rows = (
                        (
                            await s.execute(
                                _USER_UPCOMING_SQL,
                                {
                                    "user_city_id": city_int,
                                    "starts_at": max(now, tw.starts_at),
                                    "ends_at": tw.ends_at,
                                    "now": now,
                                    "st": STATUS_ACTIVE,
                                    "lim": 60,
                                    **scope,
                                },
                            )
                        )
                        .mappings()
                        .all()
                    )
                    windows.append(
                        {
                            "key": key,
                            "label": rail_labels[key],
                            "count": int((view.get("skate_counts") or {}).get(key) or 0),
                            "href": _ice_href(city_int, intent="skate", when=key),
                            "arenas": ice_rail_window(
                                rail_rows, view.get("places") or [], now=now, invite_link=invite
                            ),
                        }
                    )
                out = {"city": block, "ice_rail": {"windows": windows}, "place_photos": place_photos}
                if redesign_s2:
                    # TASK-447: правила города (один каток/маленький), «На неделе»,
                    # «следующий лёд», соседние катки — по тому же view.
                    from src.application.home_s2 import load_home_s2

                    out["s2"] = await load_home_s2(
                        s, view=view, city_id=city_int, now=now, invite_link=invite
                    )
                return out
        except Exception:
            logger.exception("client hub city block failed")
            return None

    async def _home_city_pick() -> list[dict[str, Any]] | None:
        """TASK-445: города для выбора, когда у сессии города ещё нет (макет «без города»).

        Те же города и порядок, что у ``/api/public/ice/cities``, до 6 штук, плюс за один
        запрос — сегодняшние сеансы (день Europe/Minsk) и лучшее фото катка, как у hero
        ``city_block``: крытый каток с самым крупным кадром.
        """
        from src.application.arena_public_use_cases import (
            _CURRENT_SESSION_SQL,
            list_ice_discovery_cities,
        )
        from src.application.hub_home import _photo
        from src.application.ice_session_use_cases import STATUS_ACTIVE
        from src.shared.ice_discovery_scope import (
            PUBLIC_ARENA_VISIBLE_SQL,
            public_scope_params,
        )

        if not redesign:
            return None
        try:
            async with async_session_factory() as s:
                row = await read_client_bot_session(telegram_id, s)
                if (row or {}).get("city_id") is not None:
                    return None
                now = datetime.now(timezone.utc)
                cities = (await list_ice_discovery_cities(s))[:6]
                if not cities:
                    return []
                ids = [int(c["id"]) for c in cities]
                stats_rows = (
                    (
                        await s.execute(
                            text(
                                f"""
                                SELECT c.id AS city_id,
                                       (
                                           SELECT COUNT(*)::int
                                           FROM ice_sessions s
                                           JOIN arenas sa ON sa.id = s.arena_id
                                           WHERE sa.city_id = c.id
                                             AND s.local_date = (CAST(:now AS timestamptz) AT TIME ZONE 'Europe/Minsk')::date
                                             AND {_CURRENT_SESSION_SQL}
                                       ) AS today_sessions,
                                       p.arena_id AS photo_arena_id,
                                       COALESCE(p.vt, 'ice') AS photo_vt,
                                       p.photo_width,
                                       p.variants
                                FROM cities c
                                LEFT JOIN LATERAL (
                                    SELECT a.id AS arena_id, a.venue_type AS vt,
                                           m.width AS photo_width, m.variants
                                    FROM arenas a
                                    LEFT JOIN arena_profiles p ON p.arena_id = a.id
                                    LEFT JOIN LATERAL (
                                        SELECT m2.width, m2.variants
                                        FROM media m2
                                        WHERE m2.owner_type = 'arena' AND m2.owner_id = a.id
                                          AND m2.status = 'published'
                                        ORDER BY m2.sort_order, m2.id
                                        LIMIT 1
                                    ) m ON true
                                    WHERE a.city_id = c.id
                                      AND COALESCE(a.venue_type, 'ice') IN ('ice', 'outdoor')
                                      AND {PUBLIC_ARENA_VISIBLE_SQL}
                                    ORDER BY (COALESCE(a.venue_type, 'ice') <> 'ice'),
                                             m.width DESC NULLS LAST, a.id
                                    LIMIT 8
                                ) p ON true
                                WHERE c.id = ANY(:ids)
                                """
                            ),
                            {
                                "ids": ids,
                                "now": now,
                                "st": STATUS_ACTIVE,
                                **public_scope_params(),
                            },
                        )
                    )
                    .mappings()
                    .all()
                )
        except Exception:
            logger.exception("client hub city pick failed")
            return None

        sessions_by_city: dict[int, int] = {}
        photos_by_city: dict[int, list[dict[str, Any]]] = {}
        for r in stats_rows:
            cid = int(r["city_id"])
            sessions_by_city[cid] = int(r.get("today_sessions") or 0)
            if r.get("variants") is not None:
                photos_by_city.setdefault(cid, []).append(
                    {
                        "vt": str(r.get("photo_vt") or "ice"),
                        "w": int(r.get("photo_width") or 0),
                        "variants": r.get("variants"),
                    }
                )

        out: list[dict[str, Any]] = []
        for c in cities:
            cid = int(c["id"])
            cands = photos_by_city.get(cid) or []
            cands.sort(key=lambda x: (x["vt"] != "ice", -x["w"]))
            photo = None
            if cands:
                variants = cands[0]["variants"]
                if isinstance(variants, str):
                    variants = json.loads(variants)
                photo = _photo({"photo_variants": variants if isinstance(variants, Mapping) else {}})
            out.append(
                {
                    "id": cid,
                    "name": c["name"],
                    "today_sessions": sessions_by_city.get(cid, 0),
                    "trainer_count": int(c.get("trainer_count") or 0),
                    "photo": photo,
                }
            )
        return out

    async def _home_hockey() -> dict[str, Any] | None:
        """TASK-303: «Кто кого» в слоте «сейчас». Сбой игры не трогает главную."""
        from src.application.hockey_hub import hub_card

        try:
            async with async_session_factory() as s:
                return await hub_card(s, telegram_id, now=datetime.now(timezone.utc))
        except Exception:
            logger.exception("client hub hockey card failed")
            return None

    async def _home_extraliga() -> dict[str, Any] | None:
        """TASK-340: лента матчей Экстралиги города. Сбой ленты не трогает главную."""
        from src.application.extraliga_home import home_feed

        try:
            async with async_session_factory() as s:
                row = await read_client_bot_session(telegram_id, s)
                city_id = (row or {}).get("city_id")
                if city_id is None:
                    return None
                city = (
                    await s.execute(text("SELECT name, region FROM cities WHERE id = :id"), {"id": int(city_id)})
                ).first()
                if city is None:
                    return None
                return await home_feed(
                    s, city_name=city.name, city_region=city.region, now=datetime.now(timezone.utc)
                )
        except Exception:
            logger.exception("client hub extraliga feed failed")
            return None

    async def _home_on_ice() -> dict[str, Any] | None:
        """TASK-446: карточка «Ты на катке?» — лучший идущий сеанс человека (s5)."""
        if not redesign_s5_enabled(telegram_id, Settings()):
            return None
        from src.application import ice_checkins as ic
        from src.application.hub_home import _photo

        try:
            async with async_session_factory() as s:
                now = datetime.now(timezone.utc)
                pid = None
                if requested_profile_id is not None:
                    acting = await resolve_acting_client_id(s, telegram_id, requested_profile_id)
                    from src.application.client_use_cases import get_client_id_by_telegram_id

                    own = await get_client_id_by_telegram_id(s, telegram_id)
                    if acting is not None and acting != own:
                        pid = int(acting)
                row = await ic.on_ice_for(s, telegram_id, pid, now)
                if row is None:
                    return None
                today = now.astimezone(ic.MINSK).date()
                stats = await ic.me_stats(s, telegram_id, pid, today)
                from src.application import ice_badges as ib

                badges_list = await ib.badges_payload(s, telegram_id, pid, today)
                next_badge = next(
                    (
                        {"name": b["name"], "name_gen": b.get("name_gen") or b["name"],
                         "remaining": int(b["progress"]["total"]) - int(b["progress"]["done"])}
                        for b in badges_list
                        if b["family"] == "streak" and not b["earned"]
                    ),
                    None,
                )
                variants = (
                    await s.execute(
                        text(
                            """
                            SELECT m.variants FROM media m
                            WHERE m.owner_type = 'arena' AND m.owner_id = :a
                              AND m.status = 'published'
                            ORDER BY m.sort_order, m.id LIMIT 1
                            """
                        ),
                        {"a": row["arena_id"]},
                    )
                ).scalar()
                photo = _photo({"photo_variants": variants if isinstance(variants, Mapping) else {}})
                from src.application.place_links import place_start_param, public_telegram_entry_link

                settings = Settings()
                return {
                    "session_id": row["session_id"],
                    "arena_id": row["arena_id"],
                    "arena_name": row["arena_name"],
                    "photo": photo,
                    "invite_url": public_telegram_entry_link(
                        settings,
                        start_param=place_start_param(row["arena_id"], row["session_id"]),
                    ),
                    "starts_local": row["starts_local"],
                    "ends_local": row["ends_local"],
                    "minutes_left": row["minutes_left"],
                    "live": row["live"],
                    "checked_in": row["checked_in"],
                    "checkin_id": row["checkin_id"],
                    "load_level": row["load_level"],
                    "season_days": stats["season_days"],
                    "streak_weeks": stats["streak_weeks"],
                    "has_this_week": stats["has_this_week"],
                    "next_badge": next_badge,
                }
        except Exception:
            logger.exception("client hub on-ice card failed")
            return None

    async def _home_profile_s2() -> dict[str, Any] | None:
        """TASK-447: действующий профиль и игрок «Кто кого» — только под redesign_s2."""
        if not redesign_s2:
            return None
        try:
            async with async_session_factory() as s:
                from src.application.home_s2 import load_profile_s2

                return await load_profile_s2(
                    s, telegram_id=telegram_id, requested_profile_id=requested_profile_id
                )
        except Exception:
            logger.exception("client hub s2 profile failed")
            return None

    async def _home_companies() -> list[dict] | None:
        """TASK-450 (5.3): мои открытые компании для карточки «Компания собирается» — только под s5."""
        if not redesign_s5:
            return None
        try:
            async with async_session_factory() as s:
                from src.application.ice_company.flag import city_enabled
                from src.application.ice_company.mine import my_open_companies

                sess_row = await read_client_bot_session(telegram_id, s)
                city_id = (sess_row or {}).get("city_id")
                return {
                    "list": await my_open_companies(s, telegram_id, datetime.now(timezone.utc), limit=3),
                    "enabled": bool(city_id and city_enabled(int(city_id))),
                }
        except Exception:
            logger.exception("client hub companies failed")
            return None

    async def _home_pending_badges() -> list[dict] | None:
        """TASK-451 (5.4): вручённые, но не показанные значки — лист при открытии (s5)."""
        if not redesign_s5:
            return None
        try:
            async with async_session_factory() as s:
                from src.application import ice_badges as ib
                from src.application.client_use_cases import get_client_id_by_telegram_id

                pid = None
                if requested_profile_id is not None:
                    acting = await resolve_acting_client_id(s, telegram_id, requested_profile_id)
                    own = await get_client_id_by_telegram_id(s, telegram_id)
                    if acting is not None and acting != own:
                        pid = int(acting)
                return await ib.pending_badges(
                    s, telegram_id, pid, datetime.now(timezone.utc).astimezone(ib.ic.MINSK).date()
                )
        except Exception:
            logger.exception("client hub pending badges failed")
            return None

    (
        bookings, requests, client_session, activity, passes, certificates, home_city, home_hockey, home_extraliga, home_city_pick, home_on_ice, home_profile_s2, home_companies, home_badges
    ) = await asyncio.gather(
        _bookings(), _requests(), _hub_session(), _activity(), _passes(), _certificates(), _home_city(),
        _home_hockey(), _home_extraliga(), _home_city_pick(), _home_on_ice(), _home_profile_s2(), _home_companies(),
        _home_pending_badges(),
    )
    ice_teaser = None
    try:
        sess_row = await read_client_bot_session(telegram_id, session)
        city_id = (sess_row or {}).get("city_id")
        # TASK-091 AC-005: у нового клиента города ещё нет, но первый экран всё
        # равно обязан показать лёд. Без city_id берём ближайший сеанс по стране.
        resolved_city_id = int(city_id) if city_id is not None else None
        # IP-country first, GPS only as a refinement (see src/shared/ip_geo.py): if we
        # already know from the visitor's IP that they're outside every served market,
        # show the honest "not in your city" card immediately — no reason to also ask
        # the browser for geolocation permission just to learn the same thing slower.
        force_far = False
        if resolved_city_id is None:
            served = is_ip_in_served_market(client_ip_from_request(request))
            force_far = served is False
        ice_teaser = await get_hub_ice_teaser(
            session, city_id=resolved_city_id, force_far=force_far
        )
    except Exception:
        logger.exception("client hub ice teaser failed")
    # TASK-448: дешёвый замер серверного времени — для всех, без флага.
    response.headers["Server-Timing"] = f"app;dur={(monotonic() - t0) * 1000:.0f}"
    return {
        "bookings": bookings,
        "requests": requests,
        "client_session": client_session,
        "activity": activity,
        "passes": passes,
        "certificates": certificates,
        "ice_teaser": ice_teaser,
        "mini_app_server_place_card": mini_app_server_place_card_enabled(telegram_id),
        "pending_referral": await _pending_referral_payload(telegram_id, session),
        "home": {
            "city": (home_city or {}).get("city") if isinstance(home_city, Mapping) else None,
            # TASK-445: лента матчей города для блока «Матчи» новой главной — те же
            # данные, что now_slot уже собрал (home_extraliga), без лишнего запроса.
            "matches": home_extraliga,
            "now": now_slot(
                bookings=bookings,
                hockey=home_hockey,
                upcoming=(((home_city or {}).get("city") or {}) if isinstance(home_city, Mapping) else {}).get("upcoming") or [],
                now=datetime.now(timezone.utc),
                has_city=isinstance(home_city, Mapping) and home_city.get("city") is not None,
                extraliga=home_extraliga,
            ),
            **(
                home_city.get("s2") or {}
                if redesign_s2 and isinstance(home_city, Mapping)
                else {}
            ),
            **(
                home_profile_s2
                if redesign_s2 and isinstance(home_profile_s2, Mapping)
                else {}
            ),
            **(
                {
                    "ice_rail": home_city.get("ice_rail"),
                    "place_photos": home_city.get("place_photos"),
                }
                if redesign and isinstance(home_city, Mapping)
                else {}
            ),
            **(
                {"city_pick": home_city_pick}
                if redesign and home_city_pick is not None
                else {}
            ),
            **(
                {"on_ice": home_on_ice}
                if home_on_ice is not None
                else {}
            ),
            **(
                {
                    "companies": (home_companies or {}).get("list") or [],
                    "company_share": bool((home_companies or {}).get("enabled")),
                }
                if redesign_s5 and home_companies
                else {}
            ),
            **(
                {"pending_badges": home_badges}
                if redesign_s5 and home_badges
                else {}
            ),
        },
        "platform": {
            "vertical_key": "ice",
            "ui": {
                "streak_template": "{count} тренировок подряд",
                "venue_label": "Арена",
            },
        },
    }


@router.get("/client/hub/ice-teaser")
async def get_client_hub_ice_teaser_refined(
    near: str | None = Query(None, description="lat,lon — client geolocation, best-effort"),
    principal: MiniAppPrincipal = Depends(get_client_miniapp_principal),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Silent follow-up to the hub bootstrap's ice_teaser once geolocation resolves.

    The bootstrap call is synchronous on hub load and has no coordinates yet — this endpoint
    lets the frontend re-ask a moment later, once ``navigator.geolocation`` (if the client
    allows it) returns a position, so a client with no city can get an honest distance
    instead of the bootstrap's country-wide "closest upcoming session, however far" card
    (see get_hub_ice_teaser docstring). A client who already has a city ignores ``near``
    entirely and gets the same teaser bootstrap would have given — this only refines the
    cityless case.
    """
    telegram_id = client_catalog_telegram_key(principal)
    near_pt = None
    if near:
        try:
            near_pt = parse_near(near)
        except Exception:
            near_pt = None
    sess_row = await read_client_bot_session(telegram_id, session)
    city_id = (sess_row or {}).get("city_id")
    ice_teaser = None
    try:
        ice_teaser = await get_hub_ice_teaser(
            session,
            city_id=int(city_id) if city_id is not None else None,
            near=near_pt,
        )
    except Exception:
        logger.exception("client hub ice teaser refine failed")
    return {"ice_teaser": ice_teaser}


@router.get("/client/share-trainer/{trainer_id}")
async def get_client_share_trainer(
    trainer_id: int,
    share_context: str | None = Query(
        None,
        description=(
            "Где нажали «Поделиться»: my_trainer (основной на главной), catalog (карточка в каталоге), "
            "booking_success (после записи), next_booking (ближайшая тренировка на главной)."
        ),
    ),
    session: AsyncSession = Depends(get_session),
    principal: MiniAppPrincipal = Depends(get_client_miniapp_principal),
) -> dict:
    """
    Готовое сообщение-рекомендация + deep link (в `share_text` ссылка первой строкой;
    для нативного «Поделиться» отдельно отдаём `share_url` + `share_body` без дубля URL).

    Текст шаринга одинаковый для любого share_context (хаб, каталог, после записи и т.д.).
    Структура в share_text: deep link первой строкой; затем opener, имя, услуги, локация.
    """
    hints = await trainer_display_hints_by_ids(session, [trainer_id])
    hint = hints.get(trainer_id)
    if not hint:
        raise HTTPException(status_code=404, detail="Trainer not found")

    settings = Settings()
    share_link, err = build_trainer_share_link(
        webapp_base_url=settings.webapp_base_url,
        client_bot_username=settings.client_bot_username,
        trainer_id=trainer_id,
    )
    if err or share_link is None:
        raise HTTPException(status_code=503, detail=f"Share link unavailable: {err}")

    deep_link = share_link.bot_deep_link.strip()
    # TASK-350: наружу — страница тренера на сайте; её кнопка ведёт через тот же share_ref.
    from src.application.site_trainer_page import RECOMMEND_VIA, site_share_link

    site_link = await site_share_link(session, int(trainer_id), via=RECOMMEND_VIA)
    if site_link:
        deep_link = site_link

    city_row = await session.execute(
        text(
            """
            SELECT c.name FROM trainer_profiles tp
            LEFT JOIN cities c ON c.id = tp.city_id
            WHERE tp.trainer_id = :tid
            LIMIT 1
            """
        ),
        {"tid": trainer_id},
    )
    crow = city_row.fetchone()
    city_name = (str(crow[0]).strip() if crow and crow[0] is not None else "") or None

    name = hint.get("trainer_display_name") or "Тренер"
    services: list[str] = list(hint.get("services") or [])
    venue: str | None = hint.get("primary_arena_name")

    raw_ctx = (share_context or "").strip() if share_context else None
    share_text = compose_client_share_message(
        share_context=raw_ctx or "",
        trainer_display_name=str(name),
        service_names=services,
        city_name=city_name,
        primary_arena_name=venue,
        deep_link=deep_link,
    )

    service_line = services[0] if services else None

    share_body = share_body_for_native_share_dialog(share_text, deep_link)

    # TASK-096 (G-P5): until now share_context was accepted and thrown away, so the share rate
    # was unknowable rather than low. This endpoint is only called from a «Поделиться» click
    # handler, so one row here == one intent to share. It is *not* "a message was sent" —
    # Telegram never tells us that, and the column must not be read as if it did.
    await record_client_share(
        session,
        kind=CLIENT_SHARE_KIND_TRAINER,
        share_context=raw_ctx or "catalog",
        trainer_id=trainer_id,
        telegram_id=client_catalog_telegram_key(principal),
        payload={"city": city_name} if city_name else None,
    )

    return {
        "share_url": deep_link,
        "share_body": share_body,
        "share_text": share_text,
        "trainer_name": name,
        "trainer_service": service_line,
        "trainer_venue": venue,
        "trainer_city": city_name,
        "share_context": raw_ctx or "catalog",
    }


_MINIAPP_CATALOG_SURFACES = frozenset({"miniapp_ice", "miniapp_arena", "miniapp_shell"})


class CatalogPresenceBody(BaseModel):
    surface: str = Field(..., max_length=40)
    start_param: str | None = Field(None, max_length=64)
    city_id: int | None = None
    arena_id: int | None = None


@router.post("/client/catalog/presence")
async def post_client_catalog_presence(
    body: CatalogPresenceBody,
    response: Response,
    session: AsyncSession = Depends(get_session),
    principal: MiniAppPrincipal = Depends(get_client_miniapp_principal),
    cred: MiniappCredentialIn = Depends(require_miniapp_credential_in),
) -> dict:
    """
    Успешный вход в мини-апп каталога (вкладка Поиск, карточка места, startapp после шаринга).
    Одна строка на актёра × город × арену × сутки (Минск) — дедуп на сервере (TASK-189):
    shell и карточка арены одного входа по диплинку дают одну строку.
    """
    response.headers["Cache-Control"] = "no-store"
    surface = (body.surface or "").strip().lower()
    if surface not in _MINIAPP_CATALOG_SURFACES:
        raise HTTPException(status_code=400, detail="Unknown catalog surface")
    launch = telegram_launch_context(cred.raw) if principal.platform == MiniAppPlatform.TELEGRAM else {}
    # Подписанный start_param из initData важнее присланного телом.
    sp = (launch.get("start_param") or body.start_param or "").strip() or None
    if sp and not is_valid_start_param(sp):
        sp = None
    city_id, arena_id = await resolve_entry_scope(
        session, start_param=sp, city_id=body.city_id, arena_id=body.arena_id
    )
    chat_type = launch.get("chat_type")
    inserted = await record_catalog_consumer_event(
        session,
        kind=KIND_MINIAPP_CATALOG_ENTRY,
        surface=surface,
        actor_hash=telegram_actor_hash(client_catalog_telegram_key(principal)),
        city_id=city_id,
        arena_id=arena_id,
        start_param=sp,
        payload={
            "ingress": "miniapp",
            "platform": principal.platform.value,
            "chat_type": chat_type,
            "share_deeplink": is_share_attributed_deeplink_open(sp, chat_type=chat_type),
            # TASK-428: метка платной ссылки (startapp=src_<метка>); без неё ключа нет.
            **({"source": label} if (label := source_from_start_param(sp)) else {}),
        },
    )
    return {"ok": True, "recorded": inserted}


@router.get("/client/passes")
async def get_client_passes(
    x_profile_id: str | None = Header(None),
    session: AsyncSession = Depends(get_session),
    principal: MiniAppPrincipal = Depends(get_client_miniapp_principal),
) -> dict:
    """List current client's pass instances (my passes). Auth: client initData. One query with JOINs."""
    telegram_id = client_catalog_telegram_key(principal)
    client_id = await resolve_acting_client_id(session, telegram_id, _parse_profile_id_header(x_profile_id))
    if not client_id:
        return {"items": []}
    items = await list_client_pass_instances(session, client_id)
    return {"items": items}


@router.get("/client/certificates")
async def get_client_certificates(
    x_profile_id: str | None = Header(None),
    session: AsyncSession = Depends(get_session),
    principal: MiniAppPrincipal = Depends(get_client_miniapp_principal),
) -> dict:
    """List current client's certificate instances (my certificates). Auth: client initData."""
    telegram_id = client_catalog_telegram_key(principal)
    client_id = await resolve_acting_client_id(session, telegram_id, _parse_profile_id_header(x_profile_id))
    if not client_id:
        return {"items": []}
    items = await list_client_certificate_instances(session, client_id)
    return {"items": items}


@router.get("/client/certificates/sample-pdf")
async def get_client_certificate_sample_pdf(
    _principal: MiniAppPrincipal = Depends(get_client_miniapp_principal),
) -> Response:
    """
    PDF preview with synthetic data (same layout as email attachment).
    Validates client Mini App credentials; CRM client profile is optional.
    """
    from src.application.certificate_pdf import build_certificate_pdf

    issued = date.today()
    expires_at = issued + timedelta(days=365)
    _s = Settings()
    bot_username = (_s.client_bot_username or "").strip().lstrip("@")
    activation_url = f"https://t.me/{bot_username}?start=cert_PREVIEW-DEMO" if bot_username else None
    client_bot_display = f"@{bot_username}" if bot_username else None
    pdf = build_certificate_pdf(
        trainer_name="Анна Примерова",
        product_name="Подарочный сертификат",
        amount_cents=10000,
        code="CERT-SAMPLE-PREVIEW",
        recipient_name="Имя получателя (пример)",
        purchased_by_name="Покупатель (пример)",
        issued_at=issued,
        expires_at=expires_at,
        activation_url=activation_url,
        client_bot_display_name=client_bot_display,
    )
    return Response(
        content=pdf,
        media_type="application/pdf",
        headers={
            "Content-Disposition": 'inline; filename="certificate-sample.pdf"',
            "Cache-Control": "private, max-age=300",
        },
    )


class ClientCertificateActivateBody(BaseModel):
    code: str


@router.post("/client/certificates/activate")
async def post_client_certificate_activate(
    body: ClientCertificateActivateBody,
    x_profile_id: str | None = Header(None),
    session: AsyncSession = Depends(get_session),
    principal: MiniAppPrincipal = Depends(get_client_miniapp_principal),
    cred: MiniappCredentialIn = Depends(require_miniapp_credential_in),
):
    """
    Client activates a certificate by code.
    - Binds certificate to this client (activated_client_id) and marks status=activated.
    - Returns basic info (trainer_id, amount_cents, product_id, expires_at).
    Auth: client initData.
    """
    client_tid = client_catalog_telegram_key(principal)
    # Получатель подарка обычно ещё не клиент: строку заводим здесь, а не отвечаем 403.
    client_id = await ensure_acting_client_id(session, principal, cred.raw, _parse_profile_id_header(x_profile_id))
    code = (body.code or "").strip()
    if not code:
        raise HTTPException(status_code=400, detail="Code is required")
    result = await activate_certificate_by_code(session, client_id, code)
    if not result:
        raise HTTPException(status_code=404, detail="Certificate not found or cannot be activated")
    # Prefill client session so catalog opens with this trainer and city selected
    trainer_id = result.get("trainer_id")
    if trainer_id:
        city_id, service_id = await get_trainer_default_city_and_service(session, trainer_id)
        if city_id is not None:
            result["city_id"] = city_id
        if service_id is not None:
            result["service_id"] = service_id
    return result


class ClientCancelBookingBody(BaseModel):
    reason: str | None = None


@router.post("/client/bookings/{booking_id:int}/cancel")
async def post_client_booking_cancel(
    booking_id: int,
    body: ClientCancelBookingBody,
    session: AsyncSession = Depends(get_session),
    principal: MiniAppPrincipal = Depends(get_client_miniapp_principal),
    x_profile_id: str | None = Header(None),
):
    """Cancel own booking with optional reason. Auth: client initData. Notifies trainer immediately."""
    from src.application.booking_party_notifications import (
        KIND_CLIENT_CANCEL_CONFIRM,
        KIND_CLIENT_CANCEL_TRAINER,
        booking_party_outbox_available,
        delivery_status_label,
    )
    from src.bot.booking_party_notify import (
        deliver_client_cancel_notifications_immediate,
        try_deliver_booking_party_notifications_for_booking,
    )
    from src.shared.audit import ACTOR_API, audit_log

    telegram_id = client_catalog_telegram_key(principal)
    # Trainer Telegram notify always; client self-confirm only when cancel is from Telegram Mini App
    # (MAX clients use a synthetic catalog key — no Telegram chat to confirm into).
    send_client_confirm = principal.platform == MiniAppPlatform.TELEGRAM
    acting_client_id = await resolve_acting_client_id(
        session, telegram_id, _parse_profile_id_header(x_profile_id)
    )
    payload = await cancel_booking_by_client(
        session,
        booking_id,
        telegram_id,
        reason=body.reason,
        notify_client_confirm=send_client_confirm,
        acting_client_id=acting_client_id,
    )
    if not payload:
        raise HTTPException(status_code=400, detail="Booking not found or already cancelled")

    audit_log(
        "booking.cancelled_by_client",
        ACTOR_API,
        telegram_id,
        {
            "booking_id": int(booking_id),
            "trainer_id": payload.get("trainer_id"),
            "already_cancelled": bool(payload.get("already_cancelled")),
            "has_reason": bool((payload.get("reason") or "").strip()),
        },
    )

    notifications: dict[str, str] = {}
    settings = Settings()
    trainer_bot = Bot(
        token=settings.telegram_bot_token_trainer,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    client_bot = Bot(
        token=settings.telegram_bot_token_client,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    try:
        outbox_ok = await booking_party_outbox_available(session)
        if outbox_ok:
            if payload.get("trainer_telegram_id"):
                notifications["trainer"] = delivery_status_label(skipped=False, sent=False, queued=True)
            else:
                notifications["trainer"] = delivery_status_label(skipped=True, sent=False, queued=False)
            if send_client_confirm:
                notifications["client"] = delivery_status_label(skipped=False, sent=False, queued=True)
            else:
                notifications["client"] = delivery_status_label(skipped=True, sent=False, queued=False)

            deliver_kinds = {KIND_CLIENT_CANCEL_TRAINER}
            if send_client_confirm:
                deliver_kinds.add(KIND_CLIENT_CANCEL_CONFIRM)
            delivered = await try_deliver_booking_party_notifications_for_booking(
                session,
                int(booking_id),
                trainer_bot=trainer_bot,
                client_bot=client_bot if send_client_confirm else None,
                kinds=deliver_kinds,
            )
            if KIND_CLIENT_CANCEL_TRAINER in delivered:
                notifications["trainer"] = delivered[KIND_CLIENT_CANCEL_TRAINER]
            if send_client_confirm and KIND_CLIENT_CANCEL_CONFIRM in delivered:
                notifications["client"] = delivered[KIND_CLIENT_CANCEL_CONFIRM]
        else:
            notifications = await deliver_client_cancel_notifications_immediate(
                session,
                int(booking_id),
                payload,
                trainer_bot=trainer_bot,
                client_bot=client_bot,
                client_telegram_id=int(telegram_id),
                send_client_confirm=send_client_confirm,
            )
    finally:
        await trainer_bot.session.close()
        await client_bot.session.close()

    logger.info(
        "client booking cancel committed booking_id=%s client_telegram_id=%s already_cancelled=%s notifications=%s",
        booking_id,
        telegram_id,
        bool(payload.get("already_cancelled")),
        notifications,
    )
    return {
        "success": True,
        "booking_id": int(booking_id),
        "already_cancelled": bool(payload.get("already_cancelled")),
        "notifications": notifications,
    }


class ClientRequestPatchBody(BaseModel):
    comment: str | None = None


@router.patch("/client/requests/{request_id}")
async def patch_client_request(
    request_id: int,
    body: ClientRequestPatchBody,
    x_profile_id: str | None = Header(None),
    session: AsyncSession = Depends(get_session),
    principal: MiniAppPrincipal = Depends(get_client_miniapp_principal),
):
    """Replace request with new comment (re-create so trainers get new notification). Auth: client initData."""
    from src.application.client_request_comment_display import client_request_comment_editable

    telegram_id = client_catalog_telegram_key(principal)
    cid = await resolve_acting_client_id(session, telegram_id, _parse_profile_id_header(x_profile_id))
    if cid is None:
        raise HTTPException(status_code=403, detail="Client not found")
    r = await session.execute(
        text(
            "SELECT comment FROM client_requests WHERE id = :rid AND client_id = :cid"
        ),
        {"rid": request_id, "cid": int(cid)},
    )
    row = r.fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Request not found")
    if not client_request_comment_editable(row[0]):
        raise HTTPException(
            status_code=400,
            detail="Заявки на абонемент и сертификат пока нельзя редактировать. Удалите заявку и оформите новую.",
        )
    new_id = await replace_client_request_with_new(
        session, request_id, telegram_id, body.comment, acting_client_id=int(cid)
    )
    if new_id is None:
        raise HTTPException(status_code=404, detail="Request not found")
    items = await list_my_requests_with_responses(session, telegram_id, acting_client_id=int(cid))
    req = next((r for r in items if r["id"] == new_id), None)
    if not req:
        return {"success": True, "request": None}
    return {"success": True, "request": _serialize_client_request(req)}


@router.delete("/client/requests/{request_id}")
async def delete_client_request_route(
    request_id: int,
    session: AsyncSession = Depends(get_session),
    principal: MiniAppPrincipal = Depends(get_client_miniapp_principal),
):
    """Delete my request. Auth: client initData."""
    telegram_id = client_catalog_telegram_key(principal)
    ok = await delete_client_request(session, request_id, telegram_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Request not found")
    return {"success": True}


# --- Trainer bookings Mini App (initData validated with trainer bot token) ---

TRAINER_DAYS = ("Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс")


def _serialize_booking(b: dict, *, problem_flow_enabled: bool | None = None) -> dict:
    """Booking dict to JSON-safe (date/time as string)."""
    slot_date = b.get("slot_date")
    start_time = b.get("start_time")
    end_time = b.get("end_time")
    out = {
        "id": b["id"],
        "slot_id": b.get("slot_id"),
        "client_id": b.get("client_id"),
        "client_telegram_id": b.get("client_telegram_id"),
        "client_telegram_username": (b.get("client_telegram_username") or "").strip() or None,
        "client_has_telegram": b.get("client_telegram_id") is not None,
        "client_phone": (b.get("client_phone") or "").strip(),
        "client_first_name": b.get("client_first_name"),
        "client_last_name": b.get("client_last_name"),
        "client_comment": (b.get("client_comment") or "").strip() or None,
        "slot_date": slot_date.isoformat() if hasattr(slot_date, "isoformat") else str(slot_date),
        "start_time": start_time.strftime("%H:%M") if hasattr(start_time, "strftime") else str(start_time)[:5],
        "end_time": end_time.strftime("%H:%M") if hasattr(end_time, "strftime") else str(end_time)[:5],
        "session_num": b.get("session_num") or 1,
        "services_str": b.get("services_str"),
        "arenas_str": b.get("arenas_str"),
        "service_id": b.get("service_id"),
        "service_price_variant_id": b.get("service_price_variant_id"),
        "arena_id": b.get("arena_id"),
        "status": (b.get("status") or "confirmed").strip(),
        "slot_capacity": max(1, int(b.get("slot_capacity") or 1)),
        "slot_active_bookings": max(0, int(b.get("slot_active_bookings") or 0)),
        "hub_in_session": bool(b.get("hub_in_session")),
        "problem_reported": bool(b.get("problem_reported")),
        "client_no_show_recorded": bool(b.get("client_no_show_recorded")),
        "first_client_online_pending": bool(b.get("first_client_online_pending")),
        "is_sandbox": bool(b.get("is_sandbox")),
    }
    bpc = b.get("booking_price_cents")
    out["booking_price_cents"] = int(bpc) if bpc is not None else None
    ptl = b.get("price_tier_label")
    out["price_tier_label"] = (str(ptl).strip() if ptl else "") or None
    if problem_flow_enabled is not None:
        out["problem_flow_enabled"] = bool(problem_flow_enabled)
    ppc = b.get("problem_payment_class") or b.get("expected_payment_class")
    out["problem_payment_class"] = (str(ppc).strip() if ppc else "") or None
    return out


async def _trainer_bookings_grouped_days_payload(
    session: AsyncSession,
    trainer_id: int,
    *,
    limit: int,
) -> dict[str, Any]:
    """GET /trainer/bookings shape: ``days``, ``today_sessions``, ``week_sessions`` (hub-aligned SQL counts)."""
    flow_ok = booking_problem_api_allowed_for_trainer(trainer_id)
    lim = max(1, min(100, limit))
    summary_counts = await get_trainer_hub_session_summary_counts(session, trainer_id)
    hub_summary = {
        "today_sessions": {
            "total": summary_counts["today_total"],
            "remaining": summary_counts["today_remaining"],
        },
        "week_sessions": {
            "total": summary_counts["week_total"],
            "remaining": summary_counts["week_remaining"],
        },
    }
    bookings = await list_bookings_for_trainer(session, trainer_id, limit=lim)
    if not bookings:
        return {"days": [], **hub_summary}
    from src.application.booking_payment_notice import enrich_booking_dicts_with_expected_payment_class

    for b in bookings:
        b["trainer_id"] = trainer_id
    await enrich_booking_dicts_with_expected_payment_class(
        session,
        bookings,
        target_key="problem_payment_class",
    )
    await enrich_booking_dicts_with_client_telegram_usernames(session, bookings)
    days_list: list[dict[str, Any]] = []
    for slot_date, group in groupby(bookings, key=lambda b: b["slot_date"]):
        day_bookings = list(group)
        date_str = slot_date.isoformat() if hasattr(slot_date, "isoformat") else str(slot_date)
        dow = slot_date.weekday() if hasattr(slot_date, "weekday") else 0
        day_label = TRAINER_DAYS[dow] if dow < len(TRAINER_DAYS) else ""
        days_list.append(
            {
                "date": date_str,
                "day_label": day_label,
                "bookings": [_serialize_booking(b, problem_flow_enabled=flow_ok) for b in day_bookings],
            }
        )
    return {"days": days_list, **hub_summary}


def _serialize_trainer_dashboard(data: dict) -> dict:
    """JSON-serializable dashboard: dates to ISO strings."""
    out = {**data}
    for key in ("week_start", "week_end", "month_start", "month_end", "busiest_date"):
        if key in out and hasattr(out[key], "isoformat"):
            out[key] = out[key].isoformat()
    return out


@router.get("/trainer/stats")
async def get_trainer_stats_api(
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """Full stats dashboard for trainer Mini App: KPIs, trends, by-day, insights. Auth: trainer initData."""
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    if not await trainer_has_analytics_access(session, trainer_id):
        raise HTTPException(status_code=403, detail=WEBAPP_DETAIL_SUBSCRIPTION_ANALYTICS_REQUIRED)
    from src.application.trainer_feature_tracking import FEATURE_STATS_OPENED, record_feature_first_use

    await record_feature_first_use(session, trainer_id, FEATURE_STATS_OPENED)
    await session.commit()
    data = await get_trainer_stats_dashboard(session, trainer_id)
    return _serialize_trainer_dashboard(data)


@router.get("/trainer/stats/revenue-range")
async def get_trainer_revenue_range_api(
    period_from: date = Query(..., alias="from"),
    period_to: date = Query(..., alias="to"),
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """Accrual revenue breakdown for an arbitrary inclusive date range (Mini App «Бухгалтерия»)."""
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    if not await trainer_has_analytics_access(session, trainer_id):
        raise HTTPException(status_code=403, detail=WEBAPP_DETAIL_SUBSCRIPTION_ANALYTICS_REQUIRED)
    try:
        return await get_trainer_revenue_breakdown_for_range(session, trainer_id, period_from, period_to)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e


async def build_trainer_lifecycle_payload(
    session: AsyncSession,
    trainer_id: int,
) -> dict[str, Any]:
    """Lifecycle snapshot + demand recap for trainer-home Lead Mode banner / recap card.

    For Lead Mode trainers the recap window starts at last_subscription_expires_at so the loss
    framing ("23 views since trial ended") is grounded in real numbers. For other stages the
    recap falls back to the standard 14-day window — still useful as a presence proof for ACTIVE
    trainers without exposing Lead Mode mechanics.
    """
    snap: LifecycleSnapshot = await resolve_lifecycle_snapshot(session, trainer_id)
    now = datetime.now(timezone.utc)

    if snap.is_lead_mode and snap.last_subscription_expires_at is not None:
        # Anchor the recap to the exact moment Lead Mode started so loss framing matches reality.
        anchored_since = max(snap.last_subscription_expires_at, now - timedelta(days=90))
        recap: SignalsRecap = await get_signals_since(
            session, trainer_id=trainer_id, since=anchored_since, now=now
        )
        recap_dict = recap.as_dict()
        recap_dict["window"] = "since_lead_mode"
    else:
        recap = await get_signals_recap(
            session, trainer_id=trainer_id, window_days=RECAP_WINDOW_14D, now=now
        )
        recap_dict = recap.as_dict()
        recap_dict["window"] = f"{RECAP_WINDOW_14D}d"

    days_in_lead_mode: int | None = None
    if snap.is_lead_mode and snap.last_subscription_expires_at is not None:
        delta = now - snap.last_subscription_expires_at
        days_in_lead_mode = max(0, int(delta.total_seconds() // 86400))

    payload: dict[str, Any] = snap.as_dict()
    payload["lead_mode_since"] = (
        snap.last_subscription_expires_at.isoformat()
        if snap.is_lead_mode and snap.last_subscription_expires_at is not None
        else None
    )
    payload["days_in_lead_mode"] = days_in_lead_mode
    payload["signals_recap"] = recap_dict
    return payload


@router.get("/trainer/lifecycle")
async def get_trainer_lifecycle(
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """
    Trainer lifecycle snapshot + demand signals recap. Drives Lead Mode banner / recap card on
    trainer-home. Safe to poll: read-only, no side effects beyond the demand signal recap query.
    """
    trainer_id = await get_trainer_id_linked_any_status_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail="Trainer not linked")
    return await build_trainer_lifecycle_payload(session, trainer_id)


@router.get("/trainer/hub/revenue-mtd")
async def get_trainer_hub_revenue_mtd(
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """Hub KPI: accrual revenue from the 1st of the current month through today (Europe/Minsk). No analytics module gate."""
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    return await get_trainer_hub_revenue_month_to_date(session, trainer_id)


def _hub_bootstrap_use_parallel_sessions() -> bool:
    """
    Production: fan-out reads on independent async_session_factory connections.
    Pytest conftest binds the factory to one asyncpg connection (savepoint shim) — concurrent
    child sessions raise loop/connection errors; use the request session sequentially instead.
    """
    return "PYTEST_CURRENT_TEST" not in os.environ


async def _hub_bootstrap_gather_reads(
    request_session: AsyncSession,
    *read_fns: Any,
) -> tuple[Any, ...]:
    """Each read_fn: async (AsyncSession) -> result. Mirrors asyncio.gather(..., return_exceptions=True)."""

    async def _with_fresh_session(fn: Any) -> Any:
        async with async_session_factory() as s:
            return await fn(s)

    if _hub_bootstrap_use_parallel_sessions():
        return tuple(
            await asyncio.gather(
                *[_with_fresh_session(fn) for fn in read_fns],
                return_exceptions=True,
            )
        )
    out: list[Any] = []
    for fn in read_fns:
        try:
            out.append(await fn(request_session))
        except BaseException as exc:
            out.append(exc)
    return tuple(out)


@router.get("/trainer/hub/bootstrap")
async def get_trainer_hub_bootstrap(
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    bookings_limit: int = Query(32, ge=1, le=100),
    collective_slug: str | None = Query(None, max_length=64),
    session: AsyncSession = Depends(get_session),
):
    """
    Single round-trip for trainer hub home: access + profile + onboarding + requests + revenue + bookings + subscription.
    Profile is a minimal slice (hub gates), not the full GET /trainer/profile aggregate.
    Returns null for sections that do not apply (e.g. active-only APIs when account not active).
    ``partial_errors`` lists non-fatal failures so the client can fall back to legacy GETs.
    """
    from src.api.routes.webapp_trainer_profile import build_trainer_hub_profile_bootstrap_payload

    partial_errors: dict[str, str] = {}

    state, trainer_row = await get_trainer_access_state_from_principal(session, principal)
    if trainer_row and trainer_row.get("id") is not None:
        await ensure_trainer_welcome_trial(session, int(trainer_row["id"]))
    tid = int(trainer_row["id"]) if trainer_row and trainer_row.get("id") is not None else None
    norm_status = normalize_trainer_status_value(trainer_row.get("status") if trainer_row else None)
    # ``is_active`` = listed in the public catalog (moderation passed). It no longer gates the
    # trainer's own tools — see get_trainer_id_for_webapp_trainer_operations.
    is_active = norm_status == TRAINER_STATUS_ACTIVE
    schedule_unlocked = state == TrainerAccessState.ACTIVE
    access: dict[str, Any] = {
        "access_state": state.value,
        "trainer_id": tid,
        "trainer_status": norm_status,
        "is_active": is_active,
        "schedule_unlocked": schedule_unlocked,
        "force_client_chat_relay": bool(Settings().trainer_webapp_force_client_chat_relay),
        # Как в GET /trainer/access: главная кладёт этот объект в кэш доступа для вкладок.
        "collective_enabled": bool(Settings().trainer_collective_enabled),
    }

    # Two scopes, deliberately different:
    #   trainer_id_ops    — may run own operations (schedule, bookings, revenue, subscription)
    #   trainer_id_active — listed in the catalog, so catalog-fed leads («заявки») apply
    trainer_id_linked = tid
    trainer_id_ops = tid if state == TrainerAccessState.ACTIVE else None
    trainer_id_active = tid if norm_status == TRAINER_STATUS_ACTIVE else None

    profile: dict[str, Any] | None = None
    onboarding_checklist: dict[str, Any] | None = None
    requests_summary: dict[str, Any] | None = None
    revenue_mtd: dict[str, Any] | None = None
    bookings: dict[str, Any] | None = None
    subscription_status: dict[str, Any] | None = None
    lifecycle: dict[str, Any] | None = None

    if trainer_id_linked:
        tid_l = trainer_id_linked

        async def _read_profile(s: AsyncSession) -> dict[str, Any]:
            return await build_trainer_hub_profile_bootstrap_payload(s, tid_l)

        async def _read_onboarding(s: AsyncSession) -> dict[str, Any] | None:
            od = await get_trainer_onboarding_checklist(s, tid_l)
            return od if od else None

        async def _read_lifecycle(s: AsyncSession) -> dict[str, Any]:
            return await build_trainer_lifecycle_payload(s, tid_l)

        if trainer_id_ops:
            tid_act = trainer_id_ops
            tid_cat = trainer_id_active

            async def _read_req_count(s: AsyncSession) -> int:
                # Catalog leads only exist for a listed trainer.
                return await count_unanswered_requests_for_trainer(s, tid_cat) if tid_cat else 0

            async def _read_revenue(s: AsyncSession) -> dict[str, Any]:
                return await get_trainer_hub_revenue_month_to_date(s, tid_act)

            async def _read_bookings(s: AsyncSession) -> dict[str, Any]:
                return await _trainer_bookings_grouped_days_payload(s, tid_act, limit=bookings_limit)

            async def _read_subscription(s: AsyncSession) -> dict[str, Any]:
                return await get_trainer_subscription_status(s, tid_act)

            p_res, o_res, r_req, r_rev, r_book, r_sub, r_life = await _hub_bootstrap_gather_reads(
                session,
                _read_profile,
                _read_onboarding,
                _read_req_count,
                _read_revenue,
                _read_bookings,
                _read_subscription,
                _read_lifecycle,
            )
            if isinstance(p_res, BaseException):
                if isinstance(p_res, HTTPException):
                    det = p_res.detail
                    partial_errors["profile"] = det if isinstance(det, str) else str(det)
                else:
                    raise p_res
            else:
                profile = p_res
            if isinstance(o_res, BaseException):
                partial_errors["onboarding_checklist"] = str(o_res)
            else:
                onboarding_checklist = o_res
            if isinstance(r_req, BaseException):
                partial_errors["requests_summary"] = str(r_req)
            else:
                requests_summary = {"unanswered_count": r_req}
            if isinstance(r_rev, BaseException):
                partial_errors["revenue_mtd"] = str(r_rev)
            else:
                revenue_mtd = r_rev
            if isinstance(r_book, BaseException):
                partial_errors["bookings"] = str(r_book)
            else:
                bookings = r_book
                bookings["force_client_chat_relay"] = bool(Settings().trainer_webapp_force_client_chat_relay)
            if isinstance(r_sub, BaseException):
                partial_errors["subscription_status"] = str(r_sub)
            else:
                subscription_status = r_sub
            if isinstance(r_life, BaseException):
                partial_errors["lifecycle"] = str(r_life)
            else:
                lifecycle = r_life
        else:
            p_res, o_res, r_life = await _hub_bootstrap_gather_reads(
                session,
                _read_profile,
                _read_onboarding,
                _read_lifecycle,
            )
            if isinstance(p_res, BaseException):
                if isinstance(p_res, HTTPException):
                    det = p_res.detail
                    partial_errors["profile"] = det if isinstance(det, str) else str(det)
                else:
                    raise p_res
            else:
                profile = p_res
            if isinstance(o_res, BaseException):
                partial_errors["onboarding_checklist"] = str(o_res)
            else:
                onboarding_checklist = o_res
            if isinstance(r_life, BaseException):
                partial_errors["lifecycle"] = str(r_life)
            else:
                lifecycle = r_life

    collective_payload: dict[str, Any] | None = None
    suspended_collective: dict[str, Any] | None = None
    collective_feature_enabled = bool(Settings().trainer_collective_enabled)
    if trainer_id_linked and collective_feature_enabled:
        try:
            from src.application.collective_use_cases import (
                build_trainer_collective_bootstrap_payload,
                get_collective_entitlements_for_member,
                get_trainer_suspended_collective_notice,
                list_active_collective_memberships,
                resolve_collective_membership,
            )
            from src.application.subscription_tier_use_cases import unlocked_capability_codes

            memberships = await list_active_collective_memberships(session, trainer_id_linked)
            membership = await resolve_collective_membership(
                session,
                trainer_id_linked,
                collective_slug=collective_slug,
            )
            subscription_covers: list[str] = []
            studio_access_mode = await get_effective_studio_access_mode(session, trainer_id_linked)
            if membership is not None:
                coll_ent = await get_collective_entitlements_for_member(session, trainer_id_linked)
                if coll_ent is not None:
                    subscription_covers = unlocked_capability_codes(coll_ent)
            collective_payload = build_trainer_collective_bootstrap_payload(
                membership,
                subscription_covers=subscription_covers,
                memberships=memberships,
                studio_access_mode=studio_access_mode,
            )
            if collective_payload is not None:
                collective_payload["studio_access_mode"] = studio_access_mode
            suspended_collective = await get_trainer_suspended_collective_notice(
                session, trainer_id_linked
            )
        except Exception as exc:
            partial_errors["collective"] = str(exc)

    action_inbox: dict[str, Any] | None = None
    dual_summary: dict[str, Any] | None = None
    center_inbox_pending = 0
    show_center_inbox = False
    center_hub_summary: dict[str, Any] | None = None
    if trainer_id_linked:
        req_n = 0
        if requests_summary and isinstance(requests_summary.get("unanswered_count"), int):
            req_n = int(requests_summary["unanswered_count"])
        pending_booking_ids: list[int] | None = None
        if schedule_unlocked:
            try:
                pending_booking_ids = await fetch_hub_pending_booking_ids(session, trainer_id_linked)
            except Exception as exc:
                partial_errors["action_inbox_pending_ids"] = str(exc)
        if collective_payload and isinstance(collective_payload.get("capabilities"), dict):
            caps = collective_payload["capabilities"]
            show_center_inbox = bool(caps.get("show_center_grid"))
            if show_center_inbox and collective_payload.get("collective_id") is not None:
                from src.application.collective_session_use_cases import (
                    count_pending_collective_session_bookings_for_admin,
                )

                try:
                    cnt = await count_pending_collective_session_bookings_for_admin(
                        session,
                        collective_id=int(collective_payload["collective_id"]),
                        admin_trainer_id=trainer_id_linked,
                    )
                    if not cnt.get("error"):
                        center_inbox_pending = int(cnt.get("count") or 0)
                except Exception as exc:
                    partial_errors["center_inbox_pending"] = str(exc)
                try:
                    from src.application.collective_session_use_cases import build_center_hub_summary

                    center_hub_summary = await build_center_hub_summary(
                        session,
                        collective_id=int(collective_payload["collective_id"]),
                        admin_trainer_id=trainer_id_linked,
                    )
                except Exception as exc:
                    partial_errors["center_hub_summary"] = str(exc)
            if bool(caps.get("show_personal_crm")) and bool(caps.get("show_center_grid")):
                dual_summary = build_hub_dual_summary(
                    bookings=bookings,
                    center_inbox_pending=center_inbox_pending,
                    collective_slug=str(collective_payload.get("slug") or ""),
                    collective_label=str(
                        caps.get("collective_screen_title")
                        or collective_payload.get("display_name")
                        or "Центр"
                    ),
                )
        from src.application.trainer_hint_dismissal_use_cases import get_active_snoozes

        active_hint_snoozes = await get_active_snoozes(session, trainer_id_linked)
        feature_moment_facts = None
        if schedule_unlocked and (onboarding_checklist or {}).get("has_crm_subscription_access") is not False:
            from src.application.trainer_feature_moments import fetch_trainer_feature_moment_facts

            try:
                feature_moment_facts = await fetch_trainer_feature_moment_facts(session, trainer_id_linked)
            except Exception as exc:
                partial_errors["feature_moment_facts"] = str(exc)
        from src.application.trainer_client_matches import list_client_matches

        client_matches: list[dict] = []
        try:
            client_matches = await list_client_matches(session, trainer_id_linked)
        except Exception as exc:
            partial_errors["client_matches"] = str(exc)
        action_inbox = build_trainer_hub_action_inbox(
            onboarding=onboarding_checklist or {},
            requests_count=req_n,
            bookings=bookings,
            schedule_unlocked=schedule_unlocked,
            pending_booking_ids=pending_booking_ids,
            center_inbox_pending=center_inbox_pending,
            show_center_inbox=show_center_inbox,
            active_hint_snoozes=active_hint_snoozes,
            feature_moment_facts=feature_moment_facts,
            client_matches=client_matches,
        )
        if onboarding_checklist is not None:
            onboarding_checklist["active_hint_snoozes"] = list(active_hint_snoozes.keys())

    # Карточки «следующий шаг» здесь больше нет: её четыре состояния (профиль, первая ссылка,
    # пустое расписание, правки модератора) стали обычными строками инбокса подсказок — см.
    # trainer_hub_action_inbox.py. Второй блок на главном экране говорил то же самое, что и
    # подсказки сверху, только громче.
    return {
        "access": access,
        "profile": profile,
        "onboarding_checklist": onboarding_checklist,
        "requests_summary": requests_summary,
        "revenue_mtd": revenue_mtd,
        "bookings": bookings,
        "subscription_status": subscription_status,
        "lifecycle": lifecycle,
        "action_inbox": action_inbox,
        "dual_summary": dual_summary,
        "collective": collective_payload,
        "center_hub_summary": center_hub_summary,
        "suspended_collective": suspended_collective,
        "partial_errors": partial_errors or None,
        "features": {"collective_enabled": collective_feature_enabled},
    }


@router.get("/trainer/hub/inbox-count")
async def get_trainer_hub_inbox_count(
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """Lightweight inbox badge sync for tab bar without full bootstrap."""
    state, trainer_row = await get_trainer_access_state_from_principal(session, principal)
    tid = int(trainer_row["id"]) if trainer_row and trainer_row.get("id") is not None else None
    if not tid:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    norm_status = normalize_trainer_status_value(trainer_row.get("status") if trainer_row else None)
    is_active = norm_status == TRAINER_STATUS_ACTIVE
    schedule_unlocked = state == TrainerAccessState.ACTIVE
    onboarding = await get_trainer_onboarding_checklist(session, tid)
    requests_count = 0
    if is_active:
        requests_count = await count_unanswered_requests_for_trainer(session, tid)
    from src.application.trainer_hint_dismissal_use_cases import get_active_snoozes

    active_hint_snoozes = await get_active_snoozes(session, tid)
    feature_moment_facts = None
    if schedule_unlocked and (onboarding or {}).get("has_crm_subscription_access") is not False:
        from src.application.trainer_feature_moments import fetch_trainer_feature_moment_facts

        feature_moment_facts = await fetch_trainer_feature_moment_facts(session, tid)
    from src.application.trainer_client_matches import list_client_matches

    inbox = build_trainer_hub_action_inbox(
        onboarding=onboarding,
        requests_count=requests_count,
        bookings=None,
        schedule_unlocked=schedule_unlocked,
        active_hint_snoozes=active_hint_snoozes,
        feature_moment_facts=feature_moment_facts,
        client_matches=await list_client_matches(session, tid),
    )
    return {
        "total_actionable": inbox["total_actionable"],
        "badges": inbox["badges"],
    }


class TrainerHubInboxEventBody(BaseModel):
    event: str = Field(..., min_length=1, max_length=64)
    surface: str | None = Field(None, max_length=32)
    item_id: str | None = Field(None, max_length=64)
    kind: str | None = Field(None, max_length=32)
    count: int | None = Field(None, ge=0, le=9999)
    confirmed_count: int | None = Field(None, ge=0, le=9999)
    requested_count: int | None = Field(None, ge=0, le=9999)


@router.post("/trainer/hub/inbox-event")
async def post_trainer_hub_inbox_event(
    body: TrainerHubInboxEventBody,
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """Fire-and-forget product analytics for unified trainer inbox (Wave C)."""
    from src.shared.audit import ACTOR_API, audit_log

    trainer_id = await get_trainer_id_linked_any_status_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    allowed = {
        "inbox_item_shown",
        "batch_confirm_success",
        "hint_clicked",
        "hint_dismissed",
        "next_step_shown",
        "next_step_clicked",
        "next_step_dismissed",
    }
    if body.event not in allowed:
        raise HTTPException(status_code=400, detail="Unsupported inbox event")
    audit_log(
        f"trainer.hub.{body.event}",
        ACTOR_API,
        int(trainer_id),
        {
            "trainer_id": int(trainer_id),
            "surface": (body.surface or "").strip() or None,
            "item_id": (body.item_id or "").strip() or None,
            "kind": (body.kind or "").strip() or None,
            "count": body.count,
            "confirmed_count": body.confirmed_count,
            "requested_count": body.requested_count,
        },
    )
    return {"ok": True}


@router.get("/trainer/hub/fill-slots-invites")
async def get_trainer_hub_fill_slots_invites(
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
    limit: int = Query(3, ge=1, le=250),
    include_with_upcoming: bool = Query(
        True,
        description="When true (default), all CRM-scoped clients linked to Telegram; ranked with «no upcoming» first. "
        "Set false for legacy focused list (only without a future session).",
    ),
    slot_id: int | None = Query(None, description="When set, validate freed slot for «offer this window» copy."),
    exclude_client_id: int | None = Query(
        None, description="Omit this CRM client from the list (e.g. who just cancelled)."
    ),
):
    """
    Ranked clients for «free slots next week» rhythm hint: pre-invite workflow in the hub.
    Auth: trainer initData (same as /trainer/clients).
    """
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    clients = await list_trainer_fill_slots_invite_candidates(
        session,
        trainer_id,
        limit=limit,
        include_with_upcoming=include_with_upcoming,
    )
    if exclude_client_id is not None:
        ex = int(exclude_client_id)
        clients = [c for c in clients if int(c.get("id") or 0) != ex]
    slot_payload: dict | None = None
    if slot_id is not None:
        slot = await get_trainer_slot_for_mass_client_invite(session, trainer_id, int(slot_id))
        if not slot:
            raise HTTPException(
                status_code=404,
                detail="Слот не найден, уже занят или прошёл.",
            )
        sd = slot["slot_date"]
        st = slot["start_time"]
        en = slot["end_time"]
        date_str = sd.strftime("%d.%m") if hasattr(sd, "strftime") else str(sd)[:10]
        dow_i = int(sd.weekday()) if hasattr(sd, "weekday") else 0
        dlabel = (
            CLIENT_DAYS[dow_i] if 0 <= dow_i < len(CLIENT_DAYS) else ""
        )
        t1 = st.strftime("%H:%M") if hasattr(st, "strftime") else str(st)[:5]
        t2 = en.strftime("%H:%M") if hasattr(en, "strftime") else str(en)[:5]
        label = f"{date_str} ({dlabel}) · {t1}–{t2}"
        sn = (slot.get("service_name") or "").strip()
        an = (slot.get("arena_name") or "").strip()
        if sn and an:
            label += f" · {sn} · {an}"
        elif sn:
            label += f" · {sn}"
        elif an:
            label += f" · {an}"
        slot_payload = {"id": int(slot["id"]), "label": label}
    return {"clients": clients, "slot": slot_payload}


class TrainerFillSlotsInviteSendBody(BaseModel):
    client_ids: list[int] = Field(
        ...,
        min_length=1,
        max_length=250,
        description="Clients to notify via client bot (must be in trainer CRM and linked to Telegram).",
    )
    slot_id: int | None = Field(
        None, description="When set, message and book button target this concrete slot."
    )
    exclude_client_id: int | None = Field(
        None, description="Optional: never message this client (e.g. who freed the slot)."
    )


@router.post("/trainer/hub/fill-slots-invites/send")
async def post_trainer_hub_fill_slots_invites_send(
    body: TrainerFillSlotsInviteSendBody,
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """
    Trainer hub: send ranked-slot-invite pushes from the **client** bot with a «Записаться» WebApp button.
    """
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    out = await send_trainer_fill_slots_invites(
        session,
        trainer_id,
        body.client_ids,
        slot_id=body.slot_id,
        exclude_client_id=body.exclude_client_id,
    )
    err = out.get("error")
    if err == "slot_unavailable":
        raise HTTPException(status_code=400, detail=out.get("detail") or "Slot unavailable")
    if err == "no_recipients":
        raise HTTPException(status_code=400, detail=out.get("detail") or "No recipients")
    return out


# --- Support: client/trainer send message; admin list and reply ---

class SupportCreateBody(BaseModel):
    message: str
    role: str = "client"  # client | trainer


class SupportReplyBody(BaseModel):
    reply_text: str


@router.post("/support")
async def post_support(
    body: SupportCreateBody,
    cred: MiniappCredentialIn = Depends(require_miniapp_credential_in),
    session: AsyncSession = Depends(get_session),
):
    """Create support ticket from client or trainer Mini App. Auth: client or trainer initData; role in body."""
    reject_unsupported_miniapp_platform(cred.platform)
    role = (body.role or "client").strip().lower()
    if cred.platform == MiniAppPlatform.MAX.value:
        secret = (Settings().vk_mini_app_protected_key or "").strip()
        if not secret:
            raise HTTPException(status_code=503, detail="VK Mini App not configured")
        try:
            principal = verify_vk_miniapp_launch_principal(cred.raw, secret)
        except InitDataAuthError:
            raise miniapp_credential_http_exception() from None
        if role == "trainer":
            telegram_id = trainer_legacy_telegram_id_for_storage(principal)
        else:
            role = "client"
            telegram_id = client_catalog_telegram_key(principal)
    else:
        if role == "trainer":
            token = Settings().telegram_bot_token_trainer
            if not token:
                raise HTTPException(status_code=503, detail="Trainer Mini App not configured")
        else:
            token = Settings().telegram_bot_token_client
            if not token:
                raise HTTPException(status_code=503, detail="Client Mini App not configured")
            role = "client"
        try:
            telegram_id = verify_telegram_init_data_principal(cred.raw, token).user_id
        except InitDataAuthError:
            raise miniapp_credential_http_exception() from None
    from src.infrastructure.db.models import SUPPORT_FROM_CLIENT, SUPPORT_FROM_TRAINER
    from_role = SUPPORT_FROM_TRAINER if role == "trainer" else SUPPORT_FROM_CLIENT
    if from_role == SUPPORT_FROM_TRAINER:
        admin_tag = (
            "хаб тренера (MAX)" if cred.platform == MiniAppPlatform.MAX.value else "хаб тренера (Mini App)"
        )
    else:
        admin_tag = (
            "клиентское приложение (MAX)"
            if cred.platform == MiniAppPlatform.MAX.value
            else "клиентское приложение (Mini App)"
        )
    result = await create_support_message(
        session,
        telegram_id,
        from_role,
        body.message or "",
        admin_notify_source_tag=admin_tag,
    )
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail="Empty message")
    return result


@router.get("/admin/stats")
async def get_admin_stats(
    principal: MiniAppPrincipal = Depends(get_admin_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """Platform stats + alerts for admin Mini App. Auth: admin bot initData."""
    data = await get_platform_stats(session)
    # Serialize dates for JSON
    return {
        **data,
        "week_start": data["week_start"].isoformat() if hasattr(data["week_start"], "isoformat") else str(data["week_start"]),
        "week_end": data["week_end"].isoformat() if hasattr(data["week_end"], "isoformat") else str(data["week_end"]),
        "today": data["today"].isoformat() if hasattr(data["today"], "isoformat") else str(data["today"]),
        "prev_week_start": data["prev_week_start"].isoformat()
        if hasattr(data["prev_week_start"], "isoformat")
        else str(data["prev_week_start"]),
        "prev_week_end": data["prev_week_end"].isoformat()
        if hasattr(data["prev_week_end"], "isoformat")
        else str(data["prev_week_end"]),
    }


@router.get("/admin/stats/money")
async def get_admin_stats_money(
    principal: MiniAppPrincipal = Depends(get_admin_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """Money tab: MRR/ARR, GMV trend, revenue, top paying trainers, pending invoices, subscription mix."""
    return await get_admin_money_stats(session)


@router.get("/admin/stats/trainers")
async def get_admin_stats_trainers(
    principal: MiniAppPrincipal = Depends(get_admin_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """Trainers hub: paying vs trial vs sleeping vs onboarding, top by bookings."""
    return await get_admin_trainers_hub_stats(session)


class AdminTrainerContactedBody(BaseModel):
    contacted: bool


@router.get("/admin/trainer-journey")
async def get_admin_trainer_journey_api(
    principal: MiniAppPrincipal = Depends(get_admin_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """Trainer journey list: newest first, milestones reached, where each one stopped."""
    return await get_admin_trainer_journey(
        session, exclude_telegram_ids=list(Settings().admin_telegram_ids or [])
    )


@router.post("/admin/trainer-journey/{trainer_id}/contacted")
async def set_admin_trainer_contacted_api(
    trainer_id: int,
    body: AdminTrainerContactedBody,
    principal: MiniAppPrincipal = Depends(get_admin_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """Admin marks «написали» (or clears it) so nobody gets messaged twice."""
    ok = await set_trainer_contacted(
        session,
        trainer_id=trainer_id,
        contacted=body.contacted,
        admin_telegram_id=int(principal.user_id),
    )
    if not ok:
        raise HTTPException(status_code=404, detail="Trainer not found")
    return {"ok": True, "contacted": body.contacted}


class AdminTrainerHiddenBody(BaseModel):
    hidden: bool


@router.post("/admin/trainer-journey/{trainer_id}/hidden")
async def set_admin_trainer_hidden_api(
    trainer_id: int,
    body: AdminTrainerHiddenBody,
    principal: MiniAppPrincipal = Depends(get_admin_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """Admin removes a trainer from the journey list (or brings them back); the trainer is not changed."""
    ok = await set_trainer_hidden(
        session,
        trainer_id=trainer_id,
        hidden=body.hidden,
        admin_telegram_id=int(principal.user_id),
    )
    if not ok:
        raise HTTPException(status_code=404, detail="Trainer not found")
    return {"ok": True, "hidden": body.hidden}


@router.get("/admin/stats/growth")
async def get_admin_stats_growth(
    principal: MiniAppPrincipal = Depends(get_admin_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """Growth tab: new trainer cohorts, trial→paid conversion, time-to-first-paid, referral program."""
    return await get_admin_growth_stats(session)


@router.get("/admin/stats/retention")
async def get_admin_stats_retention(
    principal: MiniAppPrincipal = Depends(get_admin_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """Retention tab: churn rate, expiring subs, sleeping trainers, revival, retention curve by cohort."""
    return await get_admin_retention_stats(session)


@router.get("/admin/stats/engagement")
async def get_admin_stats_engagement(
    principal: MiniAppPrincipal = Depends(get_admin_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """Engagement tab: DAU/WAU/MAU, feature adoption, top active trainers, day-of-week heat."""
    return await get_admin_engagement_stats(session)


@router.get("/admin/stats/clients")
async def get_admin_stats_clients(
    principal: MiniAppPrincipal = Depends(get_admin_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """Clients tab: funnel, repeat rate, top cities/trainers, recent client requests."""
    return await get_admin_clients_stats(session)


@router.get("/admin/stats/product")
async def get_admin_stats_product(
    principal: MiniAppPrincipal = Depends(get_admin_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """Product analytics: activation funnel, proof-of-value, marketplace, monetization, correlation."""
    return await get_admin_product_analytics(session)


@router.get("/admin/activity")
async def get_admin_activity(
    limit: int = Query(50, ge=1, le=100),
    before_id: int | None = Query(None, description="Pagination cursor (exclusive)"),
    event_type: str | None = Query(None),
    trainer_id: int | None = Query(None),
    principal: MiniAppPrincipal = Depends(get_admin_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """Chronological audit log for admin «История»."""
    return await list_platform_audit_events_for_admin(
        session,
        limit=limit,
        before_id=before_id,
        event_type=event_type,
        trainer_id=trainer_id,
    )


@router.get("/admin/support")
async def get_admin_support(
    status: str | None = Query(None, description="Filter: new, replied, closed"),
    principal: MiniAppPrincipal = Depends(get_admin_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """List support tickets for admin. Auth: admin initData."""
    items = await list_support_messages(session, limit=50, status=status)
    return {"items": items}


@router.post("/admin/support/{support_id:int}/reply")
async def post_admin_support_reply(
    support_id: int,
    body: SupportReplyBody,
    principal: MiniAppPrincipal = Depends(get_admin_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """Admin replies to support ticket. Auth: admin initData."""
    admin_tid = principal.user_id
    ok = await reply_support_message(session, support_id, admin_tid, body.reply_text or "")
    if not ok:
        raise HTTPException(status_code=404, detail="Ticket not found or already replied")
    return {"ok": True}


class SubscriptionStubConfirmBody(BaseModel):
    invoice_id: int


@router.post("/trainer/subscription-stub-confirm")
async def post_trainer_subscription_stub_confirm(
    body: SubscriptionStubConfirmBody,
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """
    In sandbox/stub mode: gateway returns to front with payment_stub=1&tracking_id=inv_XXX
    and does not send webhook. Front calls this to confirm the subscription invoice.

    When not in sandbox: allows confirming invoices with amount_cents == 0 that are fully
    covered by referral bonus days (no card payment).
    """
    settings = Settings()
    # Linked Telegram enough: API-created trainers stay pending_profile until moderation;
    # zero-amount referral invoices must still be confirmable in production.
    trainer_id = await get_trainer_id_linked_any_status_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    from sqlalchemy import text

    r = await session.execute(
        text("""
            SELECT trainer_id, amount_cents, COALESCE(referral_bonus_days_applied, 0)
            FROM trainer_invoices WHERE id = :iid
        """),
        {"iid": body.invoice_id},
    )
    row = r.fetchone()
    if not row or row[0] != trainer_id:
        raise HTTPException(status_code=403, detail="Invoice not found or not yours")
    if not settings.payment_sandbox:
        if int(row[1] or 0) != 0 or int(row[2] or 0) <= 0:
            raise HTTPException(status_code=404, detail="Not available when payment_sandbox is false")
    payment_external_id = f"stub-inv-{body.invoice_id}-{uuid.uuid4().hex[:12]}"
    ok = await confirm_subscription_invoice_after_payment(
        session, body.invoice_id, payment_external_id
    )
    if not ok:
        raise HTTPException(status_code=400, detail="Invoice already paid or invalid")
    return {"success": True}


# --- Trainer subscription tiers (three-level access model) ---


@router.get("/trainer/subscription/catalog")
async def get_trainer_subscription_tier_catalog(
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """
    List subscription tiers with pricing for catalog display.
    
    Returns CRM, Online, Analytics tiers with prices, periods, and descriptions.
    Auth: trainer initData.
    """
    trainer_id = await get_trainer_id_linked_any_status_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    await ensure_trainer_welcome_trial(session, trainer_id)
    
    price_group = await resolve_trainer_price_group(session, trainer_id)
    tiers = await get_subscription_tier_catalog(session, price_group)
    constructor = await get_subscription_constructor_catalog(session, price_group)
    # Same flag as stub-confirm: no free activation when real payments are enforced.
    settings_cat = Settings()
    mock_enabled = settings_cat.payment_sandbox
    checkout_mode = settings_cat.resolved_trainer_subscription_checkout_mode()
    return {
        "tiers": tiers,
        "constructor": constructor,
        # PDEC-025: экран оплаты показывает одну подписку; tiers/constructor — для старых клиентов.
        "single_plan": single_plan_from_constructor(constructor),
        "mock_checkout_enabled": mock_enabled,
        "checkout_mode": checkout_mode,
    }


@router.get("/trainer/subscription/status")
async def get_trainer_subscription_tier_status(
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """
    Get trainer's current subscription status.
    
    Returns effective tier, expiration date, and unlocked features.
    Auth: trainer initData.
    """
    trainer_id = await get_trainer_id_linked_any_status_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    await ensure_trainer_welcome_trial(session, trainer_id)

    status = await get_trainer_subscription_status(session, trainer_id)
    return status


class SubscriptionConstructorCheckoutBody(BaseModel):
    """Either legacy `tier` bundle or independent `modules` (crm base is always included)."""

    period_months: Literal[1, 3, 12]
    tier: str | None = None
    modules: dict | None = None


@router.post("/trainer/subscription/invoice-request")
async def post_trainer_subscription_invoice_request(
    body: SubscriptionConstructorCheckoutBody,
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """
    ERIP / manual: create unpaid catalog invoice (tier or constructor) and notify admins.
    Mini App calls this when checkout_mode=invoice (not the sandbox demo).
    """
    settings = Settings()
    if settings.resolved_trainer_subscription_checkout_mode() != "invoice":
        raise HTTPException(
            status_code=400,
            detail="Запрос счёта доступен только в режиме «счёт / ЕРИП» (invoice).",
        )
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)

    if body.tier is not None and body.modules is not None:
        raise HTTPException(status_code=400, detail="Send either tier or modules, not both")
    if body.tier is None and body.modules is None:
        raise HTTPException(status_code=400, detail="Specify tier or modules")

    inv = await create_catalog_subscription_invoice_for_trainer(
        session,
        trainer_id,
        tier=body.tier,
        modules=body.modules,
        period_months=int(body.period_months),
    )
    if not inv:
        raise HTTPException(status_code=400, detail="Could not create invoice for this selection")

    invoice_id = int(inv["invoice_id"])
    try:
        await notify_admins_new_catalog_subscription_invoice(invoice_id)
    except Exception:
        logger.exception("subscription invoice-request: admin notify failed invoice_id=%s", invoice_id)

    return {
        "ok": True,
        "invoice_id": invoice_id,
        "amount_cents": int(inv["amount_cents"]),
        "plan_name": str(inv.get("plan_name") or "Подписка"),
        "referral_bonus_days_applied": int(inv.get("referral_bonus_days_applied") or 0),
        "amount_cents_before_referral": inv.get("amount_cents_before_referral"),
        "referral_fully_covered": bool(int(inv["amount_cents"]) <= 0 and int(inv.get("referral_bonus_days_applied") or 0) > 0),
        "currency": inv.get("currency") or "BYN",
    }


@router.post("/trainer/subscription/mock-checkout")
async def post_trainer_subscription_mock_checkout(
    body: SubscriptionConstructorCheckoutBody,
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """
    Mock checkout: legacy tier bundle OR CRM + module constructor.

    Disabled when payment_sandbox is false (production real payments); use the invoice flow instead.
    Auth: trainer initData.
    """
    if not Settings().payment_sandbox:
        raise HTTPException(
            status_code=404,
            detail="Mock checkout is not available when payment_sandbox is disabled",
        )
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)

    if body.tier is not None and body.modules is not None:
        raise HTTPException(status_code=400, detail="Send either tier or modules, not both")

    if body.tier is not None:
        if body.tier not in SUBSCRIPTION_TIERS:
            raise HTTPException(
                status_code=400,
                detail=f"Invalid tier. Must be one of: {', '.join(SUBSCRIPTION_TIERS)}",
            )
        result = await set_subscription_after_mock_payment(
            session, trainer_id, body.tier, body.period_months
        )
    elif body.modules is not None:
        result = await set_subscription_constructor_after_mock_payment(
            session, trainer_id, normalize_modules_dict(body.modules), body.period_months
        )
    else:
        raise HTTPException(status_code=400, detail="Specify tier or modules")

    if not result:
        raise HTTPException(status_code=400, detail="Could not activate tier subscription")

    out: dict = {
        "ok": True,
        "tier": result["tier"],
        "expires_at": result["expires_at"],
        "price_cents": result["price_cents"],
        "currency": result["currency"],
        "period_days": result["period_days"],
        "period_months": result["period_months"],
    }
    if "modules" in result:
        out["modules"] = result["modules"]
    return out


# --- Trainer pass products (subscription products for sale) ---


@router.get("/trainer/pass-products")
async def get_trainer_pass_products(
    active_only: bool = Query(False, description="If true, return only is_active=true"),
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """List trainer's pass products. Auth: trainer initData."""
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    if not await trainer_has_crm_access(session, trainer_id):
        raise HTTPException(status_code=403, detail=WEBAPP_DETAIL_SUBSCRIPTION_CRM_REQUIRED)
    items = await list_pass_products(session, trainer_id, active_only=active_only)
    return {"items": items}


class PassProductCreateBody(BaseModel):
    name: str
    sessions_total: int
    price_cents: int
    service_ids: list[int] = Field(default_factory=list)
    tier_kinds: list[str] = Field(default_factory=list)
    validity_days: int | None = Field(None, ge=1, le=3650)
    sort_order: int = 0


@router.post("/trainer/pass-products")
async def post_trainer_pass_product(
    body: PassProductCreateBody,
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """Create a pass product. Auth: trainer initData."""
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    if not await trainer_has_crm_access(session, trainer_id):
        raise HTTPException(status_code=403, detail=WEBAPP_DETAIL_SUBSCRIPTION_CRM_REQUIRED)
    try:
        product_id = await create_pass_product(
            session,
            trainer_id,
            name=body.name,
            sessions_total=body.sessions_total,
            price_cents=body.price_cents,
            service_ids=list(body.service_ids or []),
            tier_kinds=list(body.tier_kinds or []),
            validity_days=body.validity_days,
            sort_order=body.sort_order,
        )
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    return {"success": True, "id": product_id}


class PassProductPatchBody(BaseModel):
    name: str | None = None
    sessions_total: int | None = None
    price_cents: int | None = None
    service_ids: list[int] | None = None
    tier_kinds: list[str] | None = None
    validity_days: int | None = Field(None, ge=1, le=3650)
    is_active: bool | None = None
    sort_order: int | None = None


@router.patch("/trainer/pass-products/{product_id:int}")
async def patch_trainer_pass_product(
    product_id: int,
    body: PassProductPatchBody,
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """Update pass product. Auth: trainer initData."""
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    if not await trainer_has_crm_access(session, trainer_id):
        raise HTTPException(status_code=403, detail=WEBAPP_DETAIL_SUBSCRIPTION_CRM_REQUIRED)
    patch = body.model_dump(exclude_unset=True)
    try:
        ok = await update_pass_product(session, product_id, trainer_id, **patch)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    if not ok:
        raise HTTPException(status_code=404, detail="Product not found")
    return {"success": True}


@router.delete("/trainer/pass-products/{product_id:int}")
async def delete_trainer_pass_product(
    product_id: int,
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """Delete pass product only if no purchases. Auth: trainer initData."""
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    if not await trainer_has_crm_access(session, trainer_id):
        raise HTTPException(status_code=403, detail=WEBAPP_DETAIL_SUBSCRIPTION_CRM_REQUIRED)
    try:
        ok = await delete_pass_product(session, product_id, trainer_id)
    except IntegrityError:
        await session.rollback()
        raise HTTPException(
            status_code=400,
            detail="Нельзя удалить абонемент: по нему уже выдали занятия. Снимите галочку «Активен», чтобы скрыть из каталога.",
        )
    if not ok:
        raise HTTPException(status_code=404, detail="Product not found")
    return {"success": True}


# --- Admin: cities and arenas management for catalog (Mini App) ---


class AdminCityCreateBody(BaseModel):
    name: str
    sort_order: int | None = None


class AdminCityPatchBody(BaseModel):
    name: str | None = None
    sort_order: int | None = None
    is_active: bool | None = None


@router.get("/admin/cities")
async def get_admin_cities(
    q: str | None = Query(None, description="Search by city name"),
    include_inactive: bool = Query(False, description="Include inactive cities"),
    principal: MiniAppPrincipal = Depends(get_admin_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """List cities for admin: id, name, sort_order, arenas_count, is_active, currency_code."""
    from sqlalchemy import text

    from src.shared.currency import currency_for_country

    # Only q_like param (no :q) so asyncpg never gets NULL / ambiguous type.
    q_like = f"%{(q or '').strip()}%" if (q or "").strip() else "%"
    sql = """
        SELECT c.id, c.name, c.sort_order, c.is_active, c.country,
               COUNT(a.id) FILTER (WHERE a.is_active) AS arenas_count
        FROM cities c
        LEFT JOIN arenas a ON a.city_id = c.id
        WHERE (c.is_active = :active_ok OR :include_inactive)
        AND c.name ILIKE :q_like
        GROUP BY c.id, c.name, c.sort_order, c.is_active, c.country
        ORDER BY c.sort_order, c.id
    """
    params: dict[str, Any] = {
        "active_ok": True,
        "include_inactive": include_inactive,
        "q_like": q_like,
    }
    r = await session.execute(text(sql), params)
    rows = r.fetchall()
    return {
        "items": [
            {
                "id": row[0],
                "name": row[1],
                "sort_order": row[2],
                "is_active": row[3],
                "currency_code": currency_for_country(row[4]),
                "arenas_count": row[5],
            }
            for row in rows
        ]
    }


@router.post("/admin/cities")
async def post_admin_city(
    body: AdminCityCreateBody,
    principal: MiniAppPrincipal = Depends(get_admin_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """Create city (for catalog). Admin only."""
    from sqlalchemy import text

    name = (body.name or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="Name is required")
    sort_order = body.sort_order if body.sort_order is not None else 0
    r = await session.execute(
        text(
            """
            INSERT INTO cities (name, sort_order)
            VALUES (:name, :sort_order)
            RETURNING id, name, sort_order
            """
        ),
        {"name": name, "sort_order": sort_order},
    )
    row = r.fetchone()
    await session.commit()
    from src.application.ice_city_day import invalidate_public_city_cache

    invalidate_public_city_cache()
    return {"id": row[0], "name": row[1], "sort_order": row[2]}


@router.patch("/admin/cities/{city_id:int}")
async def patch_admin_city(
    city_id: int,
    body: AdminCityPatchBody,
    principal: MiniAppPrincipal = Depends(get_admin_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """Update city name/sort_order. Admin only."""
    from sqlalchemy import text

    updates = []
    params = {"id": city_id}
    if body.name is not None:
        name = body.name.strip()
        if not name:
            raise HTTPException(status_code=400, detail="Name cannot be empty")
        updates.append("name = :name")
        params["name"] = name
    if body.sort_order is not None:
        updates.append("sort_order = :sort_order")
        params["sort_order"] = body.sort_order
    if body.is_active is not None:
        updates.append("is_active = :is_active")
        params["is_active"] = body.is_active
    if not updates:
        return {"ok": True}
    q = "UPDATE cities SET " + ", ".join(updates) + " WHERE id = :id"
    r = await session.execute(text(q), params)
    if r.rowcount == 0:
        raise HTTPException(status_code=404, detail="City not found")
    await session.commit()
    from src.application.ice_city_day import invalidate_public_city_cache

    invalidate_public_city_cache()
    return {"ok": True}


class AdminArenaCreateBody(BaseModel):
    city_id: int
    name: str
    address: str | None = None
    latitude: float | None = None
    longitude: float | None = None
    sort_order: int | None = None
    #: ice|gym|choreo|pool|outdoor|other|shop. Магазин заводит только админ (TASK-146).
    venue_type: str | None = None


def _admin_venue_type(raw: str | None) -> str | None:
    """Строгая проверка на входе админки: опечатка не должна молча превратиться в «лёд»."""
    if raw is None:
        return None
    from src.shared.venue_types import VENUE_TYPE_KEYS

    key = raw.strip().lower()
    if key not in VENUE_TYPE_KEYS:
        raise HTTPException(
            status_code=400, detail="venue_type must be one of: " + ", ".join(VENUE_TYPE_KEYS)
        )
    return key


def _reject_arena_markup(*, name: str | None, address: str | None) -> None:
    """Название и адрес площадки — только текст: ``<``/``>`` в них — заготовка инъекции (TASK-181)."""
    from src.shared.validation import has_markup_chars

    if has_markup_chars(name):
        raise HTTPException(status_code=400, detail="Name must not contain < or >")
    if has_markup_chars(address):
        raise HTTPException(status_code=400, detail="Address must not contain < or >")


class AdminArenaPatchBody(BaseModel):
    city_id: int | None = None
    name: str | None = None
    address: str | None = None
    latitude: float | None = None
    longitude: float | None = None
    sort_order: int | None = None
    is_active: bool | None = None
    venue_type: str | None = None
    phone: str | None = None
    website_url: str | None = None
    tickets_url: str | None = None
    short_description: str | None = None
    district: str | None = None
    timezone: str | None = None
    social_urls: dict[str, Any] | None = None
    opening_hours: dict[str, Any] | None = None
    season_start_month: int | None = None
    season_end_month: int | None = None
    schedule_mode: str | None = None
    reopen_date: date | None = None
    schedule_mode_note: str | None = None
    amenities: dict[str, bool] | None = None
    visit_info: dict[str, Any] | None = None
    status: str | None = None


@router.get("/admin/arenas")
async def get_admin_arenas(
    city_id: int = Query(..., description="City id"),
    q: str | None = Query(None, description="Search by name or address"),
    include_inactive: bool = Query(False, description="Include inactive arenas"),
    principal: MiniAppPrincipal = Depends(get_admin_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """List arenas for a city: dictionary fields plus catalog profile (TASK-048)."""
    from sqlalchemy import text

    q_like = f"%{(q or '').strip()}%" if (q or "").strip() else "%"
    sql = """
        SELECT a.id, a.name, a.address, a.latitude, a.longitude, a.sort_order, a.is_active,
               p.slug, p.district, p.timezone, p.short_description, p.phone, p.website_url,
               p.tickets_url,                p.social_urls, p.opening_hours, p.season_start_month, p.season_end_month,
               p.schedule_mode, p.reopen_date, p.schedule_mode_note,
               p.amenities, p.status, a.venue_type, p.visit_info
        FROM arenas a
        LEFT JOIN arena_profiles p ON p.arena_id = a.id
        WHERE a.city_id = :cid
        AND (a.is_active = :active_ok OR :include_inactive)
        AND (a.name ILIKE :q_like OR (a.address IS NOT NULL AND a.address ILIKE :q_like))
        ORDER BY a.sort_order, a.id
    """
    params: dict[str, Any] = {
        "cid": city_id,
        "active_ok": True,
        "include_inactive": include_inactive,
        "q_like": q_like,
    }
    r = await session.execute(text(sql), params)
    rows = r.fetchall()
    items = [
        {
            "id": row[0],
            "name": row[1],
            "address": row[2],
            "latitude": row[3],
            "longitude": row[4],
            "sort_order": row[5],
            "is_active": row[6],
            "slug": row[7],
            "district": row[8],
            "timezone": row[9],
            "short_description": row[10],
            "phone": row[11],
            "website_url": row[12],
            "tickets_url": row[13],
            "social_urls": row[14] or {},
            "opening_hours": row[15],
            "season_start_month": row[16],
            "season_end_month": row[17],
            "schedule_mode": row[18] or "auto",
            "reopen_date": row[19].isoformat() if row[19] else None,
            "schedule_mode_note": row[20],
            "amenities": row[21] or {},
            "status": row[22] or "published",
            "venue_type": row[23] or "ice",
            "visit_info": row[24] or {},
        }
        for row in rows
    ]
    await attach_arena_media_payloads(session, items)
    from src.shared.venue_types import venue_type_options

    return {"items": items, "venue_types": venue_type_options(include_shop=True)}


@router.post("/admin/arenas")
async def post_admin_arena(
    body: AdminArenaCreateBody,
    principal: MiniAppPrincipal = Depends(get_admin_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """Create arena in a city. Admin only."""
    from sqlalchemy import text

    name = (body.name or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="Name is required")
    _reject_arena_markup(name=name, address=body.address)
    # Ensure city exists
    r_chk = await session.execute(text("SELECT 1 FROM cities WHERE id = :cid"), {"cid": body.city_id})
    if not r_chk.fetchone():
        raise HTTPException(status_code=400, detail="City not found")
    sort_order = body.sort_order if body.sort_order is not None else 0
    venue_type = _admin_venue_type(body.venue_type) or "ice"
    r = await session.execute(
        text(
            """
            INSERT INTO arenas (city_id, name, address, latitude, longitude, sort_order, is_active,
                                venue_type)
            VALUES (:city_id, :name, :address, :lat, :lon, :sort_order, true, :venue_type)
            RETURNING id, name, address, latitude, longitude, sort_order, is_active, venue_type
            """
        ),
        {
            "venue_type": venue_type,
            "city_id": body.city_id,
            "name": name,
            "address": (body.address or "").strip() or None,
            "lat": body.latitude,
            "lon": body.longitude,
            "sort_order": sort_order,
        },
    )
    row = r.fetchone()
    await ensure_arena_profile(session, int(row[0]), city_id=body.city_id, name=name)
    await session.commit()
    return {
        "id": row[0],
        "name": row[1],
        "address": row[2],
        "latitude": row[3],
        "longitude": row[4],
        "sort_order": row[5],
        "is_active": row[6],
        "venue_type": row[7],
    }


@router.patch("/admin/arenas/{arena_id:int}")
async def patch_admin_arena(
    arena_id: int,
    body: AdminArenaPatchBody,
    principal: MiniAppPrincipal = Depends(get_admin_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """Update arena fields. Admin only."""
    from sqlalchemy import text

    _reject_arena_markup(name=body.name, address=body.address)
    updates = []
    params: dict[str, Any] = {"id": arena_id}
    if body.city_id is not None:
        # Ensure city exists
        r_chk = await session.execute(text("SELECT 1 FROM cities WHERE id = :cid"), {"cid": body.city_id})
        if not r_chk.fetchone():
            raise HTTPException(status_code=400, detail="City not found")
        updates.append("city_id = :city_id")
        params["city_id"] = body.city_id
    if body.name is not None:
        name = body.name.strip()
        if not name:
            raise HTTPException(status_code=400, detail="Name cannot be empty")
        updates.append("name = :name")
        params["name"] = name
    if body.address is not None:
        addr = body.address.strip()
        updates.append("address = :address")
        params["address"] = addr or None
    if body.latitude is not None:
        updates.append("latitude = :lat")
        params["lat"] = body.latitude
    if body.longitude is not None:
        updates.append("longitude = :lon")
        params["lon"] = body.longitude
    if body.sort_order is not None:
        updates.append("sort_order = :sort_order")
        params["sort_order"] = body.sort_order
    if body.is_active is not None:
        updates.append("is_active = :is_active")
        params["is_active"] = body.is_active
    venue_type = _admin_venue_type(body.venue_type)
    if venue_type is not None:
        # Пишется до профиля: удобства ниже сверяются уже с новым типом.
        updates.append("venue_type = :venue_type")
        params["venue_type"] = venue_type
    profile_fields = body.model_dump(
        exclude_unset=True,
        exclude={
            "city_id",
            "name",
            "address",
            "latitude",
            "longitude",
            "sort_order",
            "is_active",
            "venue_type",
        },
    )
    if body.city_id is not None:
        profile_fields["city_id"] = body.city_id
    if "visit_info" in profile_fields:
        try:
            profile_fields["visit_info"] = normalize_visit_info(profile_fields["visit_info"])
        except VisitInfoError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
    if not updates and not profile_fields:
        return {"ok": True}
    if updates:
        q = "UPDATE arenas SET " + ", ".join(updates) + " WHERE id = :id"
        r = await session.execute(text(q), params)
        if r.rowcount == 0:
            raise HTTPException(status_code=404, detail="Arena not found")
        await touch_arena_profile(session, arena_id)
    else:
        exists = await session.execute(text("SELECT 1 FROM arenas WHERE id = :id"), {"id": arena_id})
        if not exists.fetchone():
            raise HTTPException(status_code=404, detail="Arena not found")
    if profile_fields:
        try:
            await apply_admin_arena_profile_patch(session, arena_id, profile_fields)
        except LookupError:
            raise HTTPException(status_code=404, detail="Arena not found") from None
        except (InvalidAmenitiesError, InvalidArenaProfileStatusError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    await session.commit()
    return {"ok": True}


class AdminArenaMediaReorderBody(BaseModel):
    ids: list[int] = Field(default_factory=list)


@router.post("/admin/arenas/{arena_id:int}/photos")
async def post_admin_arena_photo(
    arena_id: int,
    file: UploadFile = File(...),
    license: str | None = Form(None),
    source_url: str | None = Form(None),
    attribution: str | None = Form(None),
    principal: MiniAppPrincipal = Depends(get_admin_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """Upload one arena photo (max 6). License required; do not scrape search images."""
    body_bytes = await file.read()
    try:
        item = await upload_arena_media_from_bytes(
            session,
            arena_id,
            body_bytes,
            file.content_type or "image/jpeg",
            license_key=license,
            source_url=source_url,
            attribution=attribution,
        )
    except LookupError:
        raise HTTPException(status_code=404, detail="Arena not found") from None
    except InvalidMediaLicenseError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ArenaMediaLimitError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ValueError as exc:
        code = str(exc)
        if code == "too_large":
            raise HTTPException(status_code=413, detail="File too large") from exc
        if code == "not_image":
            raise HTTPException(status_code=400, detail="Not a valid image") from exc
        raise HTTPException(status_code=400, detail=code) from exc
    except Exception:
        logger.exception("arena photo upload failed arena_id=%s", arena_id)
        raise HTTPException(status_code=503, detail="Storage temporarily unavailable") from None
    await session.commit()
    return item


@router.patch("/admin/arenas/{arena_id:int}/photos")
async def patch_admin_arena_photos(
    arena_id: int,
    body: AdminArenaMediaReorderBody,
    principal: MiniAppPrincipal = Depends(get_admin_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """Set gallery order. First published photo is the hero."""
    exists = await session.execute(text("SELECT 1 FROM arenas WHERE id = :id"), {"id": arena_id})
    if not exists.fetchone():
        raise HTTPException(status_code=404, detail="Arena not found")
    try:
        await reorder_arena_media(session, arena_id, body.ids)
    except InvalidArenaMediaOrderError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    await session.commit()
    return {"ok": True}


@router.delete("/admin/arenas/{arena_id:int}/photos/{media_id:int}")
async def delete_admin_arena_photo(
    arena_id: int,
    media_id: int,
    principal: MiniAppPrincipal = Depends(get_admin_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """Remove a gallery row. Object storage is left in place."""
    try:
        await delete_arena_media(session, arena_id, media_id)
    except LookupError:
        raise HTTPException(status_code=404, detail="Photo not found") from None
    await session.commit()
    return {"ok": True}


@router.get("/admin/geocode")
async def get_admin_geocode(
    address: str = Query(..., min_length=3, description="Address or place name to geocode"),
    principal: MiniAppPrincipal = Depends(get_admin_miniapp_principal),
):
    """Resolve address to coordinates (Nominatim/OSM). Admin only. For Belarus/global addresses."""
    import aiohttp
    addr = address.strip()
    url = "https://nominatim.openstreetmap.org/search"
    params = {"q": addr, "format": "json", "limit": 1}
    headers = {"User-Agent": "TrainerCRM-Belarus-Admin/1.0"}
    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(url, params=params, headers=headers) as resp:
                if resp.status != 200:
                    raise HTTPException(status_code=502, detail="Geocoder unavailable")
                data = await resp.json()
    except aiohttp.ClientError as e:
        logger.warning("geocode request failed: %s", e)
        raise HTTPException(status_code=502, detail="Geocoder request failed")
    if not data or not isinstance(data, list):
        raise HTTPException(status_code=404, detail="Address not found")
    first = data[0]
    lat = first.get("lat")
    lon = first.get("lon")
    if lat is None or lon is None:
        raise HTTPException(status_code=404, detail="No coordinates in result")
    try:
        return {"latitude": float(lat), "longitude": float(lon)}
    except (TypeError, ValueError):
        raise HTTPException(status_code=404, detail="Invalid coordinates")


# --- Admin: subscription tier pricing management ---


@router.get("/admin/subscription-tiers")
async def get_admin_subscription_tiers(
    principal: MiniAppPrincipal = Depends(get_admin_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """
    List all subscription tier pricing records for admin editing.
    
    Returns CRM, Online, Analytics tiers with prices, descriptions, active status.
    Auth: admin initData.
    """
    
    tiers = await list_subscription_tier_pricing_for_admin(session)
    return {"tiers": tiers}


class SubscriptionTierPatchBody(BaseModel):
    """Metadata on subscription_tier_pricing; matrix prices in period_prices (cents, keys 1 / 3 / 12)."""

    period_prices: dict[str, int] | None = None
    name_ru: str | None = None
    short_description_ru: str | None = None
    bullets: list[str] | None = None
    display_order: int | None = None
    is_active: bool | None = None


@router.patch("/admin/subscription-tiers/{tier}")
async def patch_admin_subscription_tier(
    tier: str,
    body: SubscriptionTierPatchBody,
    principal: MiniAppPrincipal = Depends(get_admin_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """
    Update subscription tier pricing. Changes are logged to audit table.
    
    Auth: admin initData. Tier must be one of: crm, online, analytics.
    """
    admin_tid = principal.user_id
    
    if tier not in SUBSCRIPTION_TIERS:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid tier. Must be one of: {', '.join(SUBSCRIPTION_TIERS)}",
        )
    
    if body.period_prices:
        allowed = {"1", "3", "12"}
        for k, v in body.period_prices.items():
            if str(k) not in allowed:
                raise HTTPException(
                    status_code=400,
                    detail="period_prices keys must be 1, 3, or 12 (months)",
                )
            if v < 0:
                raise HTTPException(status_code=400, detail="period_prices values must be >= 0")

    result = await update_subscription_tier_pricing(
        session,
        tier,
        admin_tid,
        period_prices=body.period_prices,
        name_ru=body.name_ru,
        short_description_ru=body.short_description_ru,
        bullets=body.bullets,
        display_order=body.display_order,
        is_active=body.is_active,
    )
    
    if not result:
        raise HTTPException(status_code=404, detail="Tier not found")
    
    return {"ok": True, "tier": result}


# --- Trainer certificate products (fixed amount or "any amount") ---


@router.get("/trainer/certificate-products")
async def get_trainer_certificate_products(
    active_only: bool = Query(False, description="If true, return only is_active=true"),
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """List trainer's certificate products. Auth: trainer initData."""
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    items = await list_certificate_products(session, trainer_id, active_only=active_only)
    return {"items": items}


class CertificateProductCreateBody(BaseModel):
    name: str | None = None  # optional display title; server picks default from amount if omitted
    description: str | None = None
    amount_cents: int = Field(..., gt=0)  # required — "любая сумма" removed (TASK-142/AC-001)
    expires_in_days: int | None = None
    sort_order: int = 0


@router.post("/trainer/certificate-products")
async def post_trainer_certificate_product(
    body: CertificateProductCreateBody,
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """Create certificate product with a fixed positive amount. Auth: trainer initData."""
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    try:
        product_id = await create_certificate_product(
            session,
            trainer_id,
            name=body.name,
            description=body.description,
            amount_cents=body.amount_cents,
            sort_order=body.sort_order,
            expires_in_days=body.expires_in_days,
        )
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    return {"success": True, "id": product_id}


class CertificateProductPatchBody(BaseModel):
    name: str | None = None
    description: str | None = None  # null or "" clears; omit = do not change
    amount_cents: int | None = None  # omit = do not change; must be a positive int if sent
    expires_in_days: int | None = None
    is_active: bool | None = None
    sort_order: int | None = None


@router.patch("/trainer/certificate-products/{product_id:int}")
async def patch_trainer_certificate_product(
    product_id: int,
    body: CertificateProductPatchBody,
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """Update certificate product. Auth: trainer initData. Use model_dump(exclude_unset=True) to only send changed fields."""
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    payload = body.model_dump(exclude_unset=True)
    name = payload.get("name") if "name" in payload else None
    description = (
        payload.get("description") if "description" in payload else DESCRIPTION_UNSET
    )
    amount_cents = payload.get("amount_cents") if "amount_cents" in payload else AMOUNT_CENTS_UNSET
    expires_in_days = payload.get("expires_in_days") if "expires_in_days" in payload else None
    is_active = payload.get("is_active") if "is_active" in payload else None
    sort_order = payload.get("sort_order") if "sort_order" in payload else None
    try:
        ok = await update_certificate_product(
            session,
            product_id,
            trainer_id,
            name=name,
            description=description,
            amount_cents=amount_cents,
            expires_in_days=expires_in_days,
            is_active=is_active,
            sort_order=sort_order,
        )
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    if not ok:
        raise HTTPException(status_code=404, detail="Product not found")
    return {"success": True}


@router.delete("/trainer/certificate-products/{product_id:int}")
async def delete_trainer_certificate_product(
    product_id: int,
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """Delete certificate product. Auth: trainer initData."""
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    ok = await delete_certificate_product(session, product_id, trainer_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Product not found")
    return {"success": True}


@router.get("/trainer/certificates")
async def get_trainer_certificates(
    active_only: bool = Query(True, description="If true, return only active (for redeem list)"),
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """List certificate instances issued by this trainer. Auth: trainer initData."""
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    items = await list_trainer_certificate_instances(session, trainer_id, active_only=active_only)
    return {"items": items}


@router.get("/trainer/issued-items")
async def get_trainer_issued_items(
    kind: str = Query("all", description="all | pass | certificate"),
    status: str = Query("all", description="all | active | closed"),
    q: str | None = Query(None, description="Search client, product, code"),
    limit: int = Query(20, ge=1, le=50),
    offset: int = Query(0, ge=0),
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """Issued passes and certificates timeline for trainer «Выданы» tab."""
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    return await list_trainer_issued_items(
        session,
        trainer_id,
        kind=kind,
        status=status,
        search=q,
        limit=limit,
        offset=offset,
    )


@router.get("/trainer/pass-instances/{pass_instance_id:int}")
async def get_trainer_pass_instance(
    pass_instance_id: int,
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Pass instance detail for trainer manual redemption screen."""
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    detail = await get_trainer_pass_instance_detail(session, trainer_id, pass_instance_id)
    if detail is None:
        raise HTTPException(status_code=404, detail="Абонемент не найден")
    redemptions = await list_pass_redemptions_for_instance(session, trainer_id, pass_instance_id)
    redeemable = await list_redeemable_bookings_for_pass_instance(session, trainer_id, pass_instance_id)
    return {
        "pass": detail,
        "redemptions": redemptions,
        "redeemable_bookings": redeemable.get("items") or [],
    }


class TrainerPassRedeemBody(BaseModel):
    booking_id: int


@router.post("/trainer/pass-instances/{pass_instance_id:int}/redeem")
async def post_trainer_pass_instance_redeem(
    pass_instance_id: int,
    body: TrainerPassRedeemBody,
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Retroactively debit one session from pass for a completed past booking."""
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    try:
        result = await manual_redeem_pass_for_booking(
            session,
            trainer_id,
            pass_instance_id,
            body.booking_id,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    redemptions = await list_pass_redemptions_for_instance(session, trainer_id, pass_instance_id)
    redeemable = await list_redeemable_bookings_for_pass_instance(session, trainer_id, pass_instance_id)
    return {
        **result,
        "redemptions": redemptions,
        "redeemable_bookings": redeemable.get("items") or [],
    }


class CertificateIssueBody(BaseModel):
    certificate_product_id: int
    purchased_by_name: str | None = None
    recipient_name: str = ""
    recipient_email: str | None = None
    recipient_phone: str | None = None
    client_id: int | None = None


@router.post("/trainer/certificate-issue")
async def post_trainer_certificate_issue(
    body: CertificateIssueBody,
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    idempotency_key: str | None = Header(None, alias="Idempotency-Key"),
    session: AsyncSession = Depends(get_session),
):
    """
    Issue a certificate: create instance and return immediately (TASK-142/AC-002).
    PDF render, S3 upload, and email are done in the background by
    run_certificate_file_generation_loop — the caller polls
    GET /trainer/certificates/{id}/status for file_status pending -> ready|failed.
    Idempotent by Idempotency-Key. Auth: trainer initData.
    """
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    if idempotency_key:
        cached = await get_idempotency_response(session, idempotency_key)
        if cached is not None:
            return cached
    try:
        instance = await issue_certificate(
            session,
            trainer_id,
            body.certificate_product_id,
            purchased_by_name=body.purchased_by_name,
            recipient_name=body.recipient_name or "—",
            recipient_email=body.recipient_email,
            recipient_phone=body.recipient_phone,
            requester_client_id=body.client_id,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    instance["file_status"] = "pending"
    instance["file_url"] = None
    if idempotency_key:
        await set_idempotency_response(session, idempotency_key, instance)
    return instance


@router.get("/trainer/certificates/{certificate_id:int}/status")
async def get_trainer_certificate_status(
    certificate_id: int,
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """Poll target for the issue screen (TASK-142/AC-002): {file_status, file_url, file_error}."""
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    status = await get_certificate_file_status(session, certificate_id, trainer_id)
    if status is None:
        raise HTTPException(status_code=404, detail="Certificate not found")
    return status


@router.post("/trainer/certificates/{certificate_id:int}/retry-generation")
async def post_trainer_certificate_retry_generation(
    certificate_id: int,
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """«Повторить» (TASK-142/Q-003/EDGE-002): requeue a failed background generation."""
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    ok = await retry_certificate_file_generation(session, certificate_id, trainer_id)
    if not ok:
        raise HTTPException(status_code=409, detail="Certificate is not in a failed state")
    return {"success": True, "file_status": "pending"}


@router.get("/trainer/certificates/{certificate_id:int}/file")
async def get_trainer_certificate_file(
    certificate_id: int,
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """Download certificate PDF. Auth: trainer initData; certificate must belong to trainer."""
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    file_key = await get_certificate_file_key(session, certificate_id, trainer_id)
    if not file_key:
        raise HTTPException(status_code=404, detail="Certificate not found or file not ready")
    from src.infrastructure.s3 import get_file
    result = get_file(file_key, allowed_prefixes=("certificates/",))
    if not result:
        raise HTTPException(status_code=404, detail="File not found")
    body, content_type = result
    return Response(
        content=body,
        media_type=content_type,
        headers={"Content-Disposition": 'attachment; filename="certificate.pdf"'},
    )

@router.get("/trainer/welcome-link/eligibility")
async def get_trainer_welcome_link_eligibility(
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """Services list and whether trainer must pick one for generic welcome link."""
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    services = await list_trainer_services_for_welcome_link(session, trainer_id)
    return {
        "require_service_choice": len(services) > 1,
        "services": services,
    }


@router.get("/trainer/public-booking-link/eligibility")
async def get_trainer_public_booking_link_eligibility(
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """Services list for reusable public booking link. Auth: trainer initData."""
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    if not await trainer_allows_online_booking(session, trainer_id):
        raise HTTPException(
            status_code=403,
            detail="Публичная ссылка доступна только на тарифе с онлайн-записью.",
        )
    services = await list_trainer_services_for_welcome_link(session, trainer_id)
    city_id, _ = await get_trainer_default_city_and_service(session, trainer_id)
    return {
        "require_service_choice": len(services) > 1,
        "services": services,
        "city_configured": city_id is not None,
    }


@router.get("/trainer/public-booking-link")
async def get_trainer_public_booking_link(
    service_id: int | None = Query(
        None, description="Required when trainer has multiple services; pins booking to service"
    ),
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """
    Reusable public link for Instagram/social posts.
    Deep-link payload matches client bot /start client_{city}_{service_or_0}_{trainer}.
    When service_id is omitted, client first chooses service in the booking flow.
    """
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    if not await trainer_allows_online_booking(session, trainer_id):
        raise HTTPException(
            status_code=403,
            detail="Публичная ссылка доступна только на тарифе с онлайн-записью.",
        )
    services = await list_trainer_services_for_welcome_link(session, trainer_id)
    service_ids = {int(s["id"]) for s in services if s.get("id") is not None}
    if not service_ids:
        raise HTTPException(
            status_code=400,
            detail="В профиле нет услуг — добавьте услугу в профиле.",
        )
    if service_id is not None and int(service_id) not in service_ids:
        raise HTTPException(status_code=400, detail="Неверная услуга.")
    resolved_service_id = int(service_id) if service_id is not None else None
    city_id, _ = await get_trainer_default_city_and_service(session, trainer_id)
    if city_id is None:
        raise HTTPException(
            status_code=400,
            detail="Укажите город в профиле, чтобы сформировать публичную ссылку.",
        )
    settings = Settings()
    links, build_err = build_trainer_invite_links(
        webapp_base_url=settings.webapp_base_url,
        client_bot_username=settings.client_bot_username,
        city_id=city_id,
        service_id=resolved_service_id,
        trainer_id=trainer_id,
    )
    if build_err == "missing_username":
        return {"booking_link": None}
    if build_err == "missing_city_or_service":
        raise HTTPException(
            status_code=400,
            detail="Укажите город и услугу в профиле, чтобы сформировать публичную ссылку.",
        )
    assert links is not None
    return {
        "booking_link": links.client_bot_deep_link,
        "service_id": resolved_service_id,
    }


@router.get("/trainer/welcome-link")
async def get_trainer_welcome_link(
    service_id: int | None = Query(
        None,
        description="Optional; pins catalog prefill. If omitted with several services, first catalog service is used.",
    ),
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """Generic one-time invite link. Auth: trainer initData."""
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    resolved_service_id, err = await resolve_service_id_for_generic_welcome_link(
        session, trainer_id, service_id
    )
    if err == "no_services":
        raise HTTPException(
            status_code=400,
            detail="В профиле нет услуг — добавьте услугу в профиле.",
        )
    if err == "invalid_service":
        raise HTTPException(status_code=400, detail="Неверная услуга.")
    assert resolved_service_id is not None
    settings = Settings()
    if not settings.client_bot_username:
        return {"welcome_link": None}
    token_id = await create_welcome_link_token(
        session,
        WELCOME_TOKEN_TYPE_GENERIC,
        trainer_id,
        service_id=resolved_service_id,
    )
    link = (
        f"https://t.me/{settings.client_bot_username.lstrip('@')}?start=welcome_t_{token_id}"
    )
    return {"welcome_link": link}


@router.post("/trainer/welcome-link/first-copy")
async def post_trainer_welcome_link_first_copy(
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """
    Idempotent: record first time trainer copied a client-facing link (welcome, bind, public booking, pass).
    Fire-and-forget from Mini App after successful clipboard write.
    """
    from src.application.trainer_client_invite_tracking import record_trainer_client_invite_link_first_copy

    trainer_id = await get_trainer_id_linked_any_status_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    ts = await record_trainer_client_invite_link_first_copy(session, trainer_id)
    return {"first_copied_at": ts.isoformat() if ts else None}


@router.get("/trainer/clients/{client_id:int}/welcome-link")
async def get_trainer_client_welcome_link(
    client_id: int,
    service_id: int | None = Query(
        None,
        description="Optional; pins catalog prefill. If omitted with several services, first catalog service is used.",
    ),
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """
    One-time welcome link that binds the opening Telegram account to this existing client row
    (trainer-created client without telegram_id). Same service_id rules as generic welcome link.
    """
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    client = await get_trainer_client_for_card(session, trainer_id, client_id)
    if not client:
        raise HTTPException(status_code=404, detail="Клиент не найден или нет доступа")
    if client.get("telegram_id") is not None:
        raise HTTPException(
            status_code=400,
            detail="Клиент уже подключён к Telegram — персональная ссылка не нужна.",
        )
    resolved_service_id, err = await resolve_service_id_for_generic_welcome_link(
        session, trainer_id, service_id
    )
    if err == "no_services":
        raise HTTPException(
            status_code=400,
            detail="В профиле нет услуг — добавьте услугу в профиле.",
        )
    if err == "invalid_service":
        raise HTTPException(status_code=400, detail="Неверная услуга.")
    assert resolved_service_id is not None
    settings = Settings()
    if not settings.client_bot_username:
        return {"welcome_link": None}
    token_id = await create_welcome_link_token(
        session,
        WELCOME_TOKEN_TYPE_CLIENT_BIND,
        trainer_id,
        service_id=resolved_service_id,
        client_id=client_id,
    )
    link = (
        f"https://t.me/{settings.client_bot_username.lstrip('@')}?start=welcome_t_{token_id}"
    )
    return {"welcome_link": link}


@router.get("/trainer/hub/universal-invite-link")
async def get_trainer_hub_universal_invite_link(
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """
    Permanent universal invite link for trainer's hub share button.
    Returns welcome_ref_{trainer_id} deep link — works for all clients regardless of subscription tier.
    Unknown clients are routed to the self-registration Mini App form.

    Auth: any linked trainer row (same as hub lifecycle / onboarding), not catalog ``active`` —
    trainers waiting moderation must still share invite links from the hub.
    """
    trainer_id = await get_trainer_id_linked_any_status_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    settings = Settings()
    if not settings.client_bot_username:
        return {"link": None}
    from src.application.site_trainer_page import trainer_invite_link

    link, err = await trainer_invite_link(session, int(trainer_id))
    if err or not link:
        return {"link": None, "share_text": None}
    from src.application.trainer_client_invite_tracking import record_trainer_client_invite_link_first_copy
    from src.shared.audit import ACTOR_API, audit_log

    share_text = msg.TRAINER_INVITE_PLAIN_CLIENT_NO_CATALOG.format(deep_link=link)
    share_body = share_body_for_native_share_dialog(share_text, link)
    await record_trainer_client_invite_link_first_copy(session, int(trainer_id))
    audit_log("trainer.invite_link_copied", ACTOR_API, int(trainer_id), {"trainer_id": int(trainer_id)})
    return {"link": link, "share_text": share_text, "share_body": share_body}


class ClientSelfRegisterBody(BaseModel):
    """Self-registration payload from the client-register Mini App."""

    trainer_id: int
    phone: str
    first_name: str
    last_name: str | None = None


@router.post("/client/self-register")
async def post_client_self_register(
    body: ClientSelfRegisterBody,
    principal: MiniAppPrincipal = Depends(get_client_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """
    Client self-registration via the trainer's universal invite link.
    Looks up by phone: links Telegram ID to existing trainer-created client,
    or creates a new client row and adds them to the trainer's roster.
    """
    telegram_id = client_catalog_telegram_key(principal)

    from src.shared.profile_phone import normalize_phone_input, validate_phone_non_empty

    phone_e164 = normalize_phone_input(body.phone)
    phone_ok, phone_err = validate_phone_non_empty(phone_e164)
    if phone_err or not phone_ok:
        raise HTTPException(status_code=422, detail=phone_err or "Некорректный номер телефона.")
    phone_norm = normalize_phone(phone_ok)

    first_name = (body.first_name or "").strip()[:64]
    if not first_name:
        raise HTTPException(status_code=422, detail="Укажите имя.")

    trainer = await get_trainer(session, body.trainer_id)
    if not trainer:
        raise HTTPException(status_code=404, detail="Тренер не найден.")

    existing_by_phone = await get_client_by_phone(session, body.phone)
    if (
        existing_by_phone
        and existing_by_phone.get("telegram_id") is not None
        and int(existing_by_phone["telegram_id"]) != telegram_id
    ):
        raise HTTPException(
            status_code=409,
            detail="Этот номер уже используется другим аккаунтом Telegram.",
        )

    existing_phone_client_id = int(existing_by_phone["id"]) if existing_by_phone else None
    had_roster_before = (
        await trainer_client_roster_link_exists(session, body.trainer_id, existing_phone_client_id)
        if existing_phone_client_id is not None
        else False
    )
    prior_tid_client_id = await get_client_id_by_telegram_id(session, telegram_id)
    last_name = (body.last_name or "").strip()[:64] or None
    client_id = await get_or_create_client(
        session,
        telegram_id,
        phone=body.phone,
        first_name=first_name,
        last_name=last_name,
    )
    roster_link_created = await link_trainer_client_roster(session, body.trainer_id, client_id)
    city_id, service_id = await get_trainer_default_city_and_service(session, body.trainer_id)
    await save_catalog_filters(
        telegram_id,
        session,
        city_id=city_id,
        service_id=service_id,
        trainer_id=int(body.trainer_id),
    )
    await uc_set_primary_trainer(int(client_id), telegram_id, int(body.trainer_id), session)
    await session.commit()
    await clear_pending_referral(telegram_id, session)

    notify_event = None
    if roster_link_created:
        notify_event = "new_client"
    elif (
        existing_by_phone
        and existing_phone_client_id == client_id
        and existing_by_phone.get("telegram_id") is None
        and had_roster_before
    ):
        notify_event = "telegram_linked"


    if notify_event is not None:
        await notify_trainer_client_registered_from_invite(
            session=session,
            trainer_id=body.trainer_id,
            client_id=client_id,
            event=notify_event,
        )

    if existing_by_phone and int(existing_by_phone["id"]) == client_id:
        if existing_by_phone.get("telegram_id") is None:
            status = "linked"
        else:
            status = "already_registered"
    elif prior_tid_client_id is None and existing_by_phone is None:
        status = "created"
    else:
        status = "already_registered"


    logger.info(
        "client self-register done status=%s telegram_id=%s client_id=%s trainer_id=%s notify_event=%s",
        status,
        telegram_id,
        client_id,
        body.trainer_id,
        notify_event,
    )
    return {"status": status, "client_id": client_id}


@router.get("/client/register/trainer-info/{trainer_id}")
async def get_client_register_trainer_info(
    trainer_id: int,
    principal: MiniAppPrincipal = Depends(get_client_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """
    Public trainer info for the self-registration form (name + photo).
    Auth: client initData (unregistered users are allowed — no client row required).
    """
    hints = await trainer_display_hints_by_ids(session, [trainer_id])
    hint = hints.get(trainer_id)
    if not hint:
        raise HTTPException(status_code=404, detail="Тренер не найден.")
    name = hint.get("trainer_display_name") or "Тренер"
    return {"id": trainer_id, "name": name}


class ClientRegisterEventBody(BaseModel):
    """Lightweight client-side telemetry from the self-registration Mini App."""

    event: str
    trainer_id: int | None = None
    detail: str | None = None


@router.post("/client/register-event")
async def post_client_register_event(
    body: ClientRegisterEventBody,
    principal: MiniAppPrincipal = Depends(get_client_miniapp_principal),
):
    """
    Best-effort telemetry beacon from client-register-main.js. This is the only visibility
    into drop-off between opening the registration form and a successful
    POST /client/self-register — client-side validation failures and the phone-widget
    script failing to load never reach the server otherwise.
    """
    telegram_id = client_catalog_telegram_key(principal)
    logger.info(
        "client register-event event=%s telegram_id=%s trainer_id=%s detail=%s",
        (body.event or "unknown")[:64],
        telegram_id,
        body.trainer_id,
        (body.detail or "")[:200],
    )
    return {"ok": True}


class TrainerCardEventBody(BaseModel):
    """Событие карточки из Mini App. Лишние поля (телефон, имя, init_data) игнорируются."""

    event: str = Field(..., min_length=1, max_length=40)
    trainer_id: int
    action: str | None = Field(None, max_length=16)
    target: str | None = Field(None, max_length=16)
    via: str | None = Field(None, max_length=24)


@router.post("/client/trainer-card-event")
async def post_client_trainer_card_event(
    body: TrainerCardEventBody,
    cred: MiniappCredentialIn = Depends(require_miniapp_credential_in),
    principal: MiniAppPrincipal = Depends(get_client_miniapp_principal),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Просмотр карточки, нажатие кнопки, открытие формы, первое касание после регистрации.

    Источник берётся из подписанного ``start_param``, если он есть. В строку не попадают
    телефон, имя и init_data.
    """
    from src.application.catalog_consumer_events import telegram_actor_hash, telegram_launch_context
    from src.application.trainer_card_measure import (
        CLIENT_MEASURE_KINDS,
        CTA_ACTIONS,
        DEMAND_EVENT_CARD_CTA_TAP,
        DEMAND_EVENT_LINK_REG_FIRST_TAP,
        FIRST_TAP_TARGETS,
        record_miniapp_trainer_event,
        via_from_start_param,
    )

    kind = (body.event or "").strip()
    if kind not in CLIENT_MEASURE_KINDS:
        raise HTTPException(status_code=400, detail="Unsupported trainer card event")
    action = (body.action or "").strip().lower() or None
    target = (body.target or "").strip().lower() or None
    if kind == DEMAND_EVENT_CARD_CTA_TAP and action not in CTA_ACTIONS:
        raise HTTPException(status_code=400, detail="Unsupported trainer card action")
    if kind == DEMAND_EVENT_LINK_REG_FIRST_TAP and target not in FIRST_TAP_TARGETS:
        raise HTTPException(status_code=400, detail="Unsupported trainer card target")
    launch = telegram_launch_context(cred.raw) if principal.platform == MiniAppPlatform.TELEGRAM else {}
    start_param = (launch.get("start_param") or "").strip() or None
    via = via_from_start_param(start_param) or (body.via or "")
    recorded = await record_miniapp_trainer_event(
        session,
        trainer_id=body.trainer_id,
        kind=kind,
        actor_hash=telegram_actor_hash(client_catalog_telegram_key(principal)),
        via=via or None,
        action=action,
        target=target,
        start_param=start_param,
    )
    return {"ok": True, "recorded": recorded}


@router.post("/public/trainer-card-view")
async def post_public_trainer_card_view(
    request: Request,
    trainer_id: int = Query(..., ge=1),
    via: str | None = Query(None, max_length=24),
    session: AsyncSession = Depends(get_session),
) -> Response:
    """Просмотр страницы ``/t/<id>``. Маяк со страницы; ботов отсекает срез по ``ua_class``."""
    from fastapi.responses import Response as FastResponse

    from src.api.middleware.http_limits import client_ip_from_request
    from src.application.catalog_consumer_events import is_prefetch_navigation_request
    from src.application.trainer_card_measure import record_site_trainer_card_view

    if is_prefetch_navigation_request(request):
        return FastResponse(status_code=204)
    await record_site_trainer_card_view(
        session,
        trainer_id=trainer_id,
        via=via,
        user_agent=request.headers.get("user-agent"),
        client_ip=client_ip_from_request(request),
    )
    return FastResponse(status_code=204)


@router.get("/trainer/welcome-link/pass")
async def get_trainer_welcome_link_pass(
    pass_product_id: int = Query(..., description="Pass product id (must belong to trainer)"),
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """One-time pass invite link. Auth: trainer initData."""
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    from src.application.pass_product_use_cases import get_pass_product
    product = await get_pass_product(session, pass_product_id, trainer_id)
    if not product:
        raise HTTPException(status_code=404, detail="Pass product not found or not yours")
    settings = Settings()
    if not settings.client_bot_username:
        return {"welcome_link": None}
    token_id = await create_welcome_link_token(
        session, WELCOME_TOKEN_TYPE_PASS, trainer_id, pass_product_id=pass_product_id
    )
    link = (
        f"https://t.me/{settings.client_bot_username.lstrip('@')}?start=welcome_t_{token_id}"
    )
    return {"welcome_link": link, "product_name": product.get("name") or ""}


class WelcomeLinkCertBody(BaseModel):
    certificate_product_id: int


@router.post("/trainer/welcome-link/cert")
async def post_trainer_welcome_link_cert(
    body: WelcomeLinkCertBody,
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """One-time cert welcome link: issue cert (no recipient name/phone), create token, return link. Auth: trainer initData."""
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    try:
        instance = await issue_certificate(
            session,
            trainer_id,
            body.certificate_product_id,
            purchased_by_name=None,
            recipient_name="—",
            recipient_email=None,
            recipient_phone=None,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    code = (instance.get("code") or "").strip()
    if not code:
        raise HTTPException(status_code=500, detail="Certificate issue did not return code")
    token_id = await create_welcome_link_token(
        session, WELCOME_TOKEN_TYPE_CERT, trainer_id, cert_code=code
    )
    settings = Settings()
    if not settings.client_bot_username:
        return {"welcome_link": None, "code": code}
    link = (
        f"https://t.me/{settings.client_bot_username.lstrip('@')}?start=welcome_t_{token_id}"
    )
    return {"welcome_link": link, "code": code}


class CertificateRedeemByCodeBody(BaseModel):
    code: str


@router.post("/trainer/certificates/redeem")
async def post_trainer_certificates_redeem_by_code(
    body: CertificateRedeemByCodeBody,
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """Redeem certificate by code. Auth: trainer initData."""
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    try:
        result = await redeem_certificate(session, trainer_id, code=(body.code or "").strip())
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if not result:
        raise HTTPException(status_code=404, detail="Certificate not found or already redeemed")
    return result


@router.post("/trainer/certificates/{certificate_id:int}/redeem")
async def post_trainer_certificate_redeem_by_id(
    certificate_id: int,
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """Redeem certificate by instance id. Auth: trainer initData."""
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    result = await redeem_certificate(session, trainer_id, certificate_instance_id=certificate_id)
    if not result:
        raise HTTPException(status_code=404, detail="Certificate not found or already redeemed")
    return result


@router.get("/client/certificate-products")
async def get_client_certificate_products(
    trainer_id: int = Query(..., description="Trainer whose certificate products to list"),
    session: AsyncSession = Depends(get_session),
    _principal: MiniAppPrincipal = Depends(get_client_miniapp_principal),
):
    """List active certificate products for a trainer (info only for client). Auth: client initData."""
    items = await list_certificate_products(session, trainer_id, active_only=True)
    return {
        "items": items,
        "currency": await resolve_trainer_currency(session, trainer_id),
    }


@router.get("/trainer/bookings")
async def get_trainer_bookings(
    limit: int = Query(100, ge=1, le=500),
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """List trainer's upcoming bookings grouped by day. Auth: trainer initData."""
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)

    payload = await _trainer_bookings_grouped_days_payload(session, trainer_id, limit=limit)
    payload["force_client_chat_relay"] = bool(Settings().trainer_webapp_force_client_chat_relay)
    return payload


@router.get("/trainer/slots/{slot_id:int}/group-hub")
async def get_trainer_group_slot_hub_api(
    slot_id: int,
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """Group slot summary + booking rows (trainer hub modal). Auth: trainer initData."""
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    hub = await get_trainer_group_slot_hub(session, trainer_id, slot_id)
    if not hub:
        raise HTTPException(status_code=404, detail="Slot not found or not a group slot")
    return hub


@router.get("/trainer/bookings/{booking_id:int}")
async def get_trainer_booking_detail(
    booking_id: int,
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """One booking detail with recurring info. Auth: trainer initData."""
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)

    b = await get_trainer_booking_detail_payload(session, booking_id, trainer_id)
    if not b:
        raise HTTPException(status_code=404, detail="Booking not found")
    await enrich_booking_dicts_with_client_telegram_usernames(session, [b])
    flow_ok = booking_problem_api_allowed_for_trainer(trainer_id)
    detail = _serialize_booking(b, problem_flow_enabled=flow_ok)
    slot_date = b.get("slot_date")
    if hasattr(slot_date, "weekday"):
        detail["day_label"] = TRAINER_DAYS[slot_date.weekday()]
    else:
        detail["day_label"] = ""
    booking = await get_booking_with_slot(session, booking_id, trainer_id)
    if booking:
        detail["client_id"] = booking["client_id"]
    recurring = None
    if booking:
        recurring = await get_active_recurring_for_booking(
            session, trainer_id, booking["client_id"],
            b["slot_date"].weekday(), b["start_time"],
        )
    detail["recurring_id"] = recurring["id"] if recurring else None
    ppc = await classify_booking_expected_payment_class(session, booking_id, trainer_id)
    detail["problem_payment_class"] = ppc
    if ppc == "PASS":
        detail["pass_cert_instrument_hint"] = "абонемент"
    elif ppc == "CERT":
        detail["pass_cert_instrument_hint"] = "сертификат"
    else:
        detail["pass_cert_instrument_hint"] = None

    pass_instance = None
    if ppc == "PASS" and booking:
        pass_instance = await resolve_pass_instance_for_booking(
            session, booking_id, booking["client_id"], trainer_id
        )
    detail["pass_instance_id"] = pass_instance["pass_instance_id"] if pass_instance else None
    detail["pass_sessions_remaining"] = pass_instance["sessions_remaining"] if pass_instance else None
    detail["pass_sessions_total"] = pass_instance["sessions_total"] if pass_instance else None
    detail["pass_product_name"] = pass_instance["product_name"] if pass_instance else None

    edit_ctx = await load_booking_service_edit_context(session, booking_id, trainer_id)
    detail["service_edit"] = (
        await resolve_booking_service_edit_ui_flags(session, trainer_id, edit_ctx)
        if edit_ctx
        else {
            "allowed": False,
            "reason": None,
            "service_locked": False,
            "can_edit_service": False,
            "can_edit_tier": False,
            "can_edit_arena": False,
        }
    )

    return detail


class TrainerBookingServicePatchBody(BaseModel):
    service_id: int
    service_price_variant_id: int | None = None


_PATCH_BOOKING_SERVICE_HTTP: dict[str, tuple[int, str]] = {
    "not_found": (404, "Запись не найдена"),
    "not_editable": (400, "Для этой записи услугу, тариф или площадку изменить нельзя"),
    "group_service_locked": (400, "У группового слота услуга зафиксирована"),
    "invalid_service": (400, "Услуга не найдена в вашем профиле"),
    "invalid_tier": (400, "Тариф не подходит к выбранной услуге"),
    "tier_required": (400, "Выберите тариф"),
}


@router.patch("/trainer/bookings/{booking_id:int}/service")
async def patch_trainer_booking_service(
    booking_id: int,
    body: TrainerBookingServicePatchBody,
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """
    Update service and price tier snapshot on a pending/confirmed individual booking.

    Does not notify the client; standard reminders pick up the new service/price when they fire.
    """
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)

    detail, err = await update_trainer_booking_service(
        session,
        booking_id,
        trainer_id,
        int(body.service_id),
        body.service_price_variant_id,
    )
    if err:
        status, msg = _PATCH_BOOKING_SERVICE_HTTP.get(err, (400, "Не удалось обновить запись"))
        edit_ctx = await load_booking_service_edit_context(session, booking_id, trainer_id)
        if edit_ctx and err == "not_editable":
            policy = await resolve_booking_service_edit_ui_flags(session, trainer_id, edit_ctx)
            if policy.get("reason"):
                msg = policy["reason"]
        raise HTTPException(status_code=status, detail=msg)
    if not detail:
        raise HTTPException(status_code=404, detail="Запись не найдена")

    await enrich_booking_dicts_with_client_telegram_usernames(session, [detail])
    flow_ok = booking_problem_api_allowed_for_trainer(trainer_id)
    out = _serialize_booking(detail, problem_flow_enabled=flow_ok)
    slot_date = detail.get("slot_date")
    if hasattr(slot_date, "weekday"):
        out["day_label"] = TRAINER_DAYS[slot_date.weekday()]
    else:
        out["day_label"] = ""
    out["recurring_id"] = None
    booking = await get_booking_with_slot(session, booking_id, trainer_id)
    if booking:
        out["client_id"] = booking["client_id"]
        slot_date = detail.get("slot_date")
        start_time = detail.get("start_time")
        recurring = await get_active_recurring_for_booking(
            session,
            trainer_id,
            booking["client_id"],
            slot_date.weekday() if hasattr(slot_date, "weekday") else 0,
            start_time,
        )
        out["recurring_id"] = recurring["id"] if recurring else None
    ppc = await classify_booking_expected_payment_class(session, booking_id, trainer_id)
    out["problem_payment_class"] = ppc
    if ppc == "PASS":
        out["pass_cert_instrument_hint"] = "абонемент"
    elif ppc == "CERT":
        out["pass_cert_instrument_hint"] = "сертификат"
    else:
        out["pass_cert_instrument_hint"] = None
    edit_ctx = await load_booking_service_edit_context(session, booking_id, trainer_id)
    out["service_edit"] = (
        await resolve_booking_service_edit_ui_flags(session, trainer_id, edit_ctx)
        if edit_ctx
        else {
            "allowed": False,
            "reason": None,
            "service_locked": False,
            "can_edit_service": False,
            "can_edit_tier": False,
            "can_edit_arena": False,
        }
    )
    return out


class TrainerBookingArenaPatchBody(BaseModel):
    arena_id: int


_PATCH_BOOKING_ARENA_HTTP: dict[str, tuple[int, str]] = {
    "not_found": (404, "Запись не найдена"),
    "not_editable": (400, "Для этой записи услугу, тариф или площадку изменить нельзя"),
    "group_service_locked": (400, "У группового слота площадку менять нельзя"),
    "invalid_arena": (400, "Площадка не привязана к вашему профилю"),
}


@router.patch("/trainer/bookings/{booking_id:int}/arena")
async def patch_trainer_booking_arena(
    booking_id: int,
    body: TrainerBookingArenaPatchBody,
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """
    Update venue on a pending/confirmed individual booking.

    Does not notify the client; standard reminders pick up the new arena when they fire.
    """
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)

    detail, err = await update_trainer_booking_arena(
        session,
        booking_id,
        trainer_id,
        int(body.arena_id),
    )
    if err:
        status, msg = _PATCH_BOOKING_ARENA_HTTP.get(err, (400, "Не удалось обновить запись"))
        edit_ctx = await load_booking_service_edit_context(session, booking_id, trainer_id)
        if edit_ctx and err == "not_editable":
            policy = await resolve_booking_service_edit_ui_flags(session, trainer_id, edit_ctx)
            if policy.get("reason"):
                msg = policy["reason"]
        raise HTTPException(status_code=status, detail=msg)
    if not detail:
        raise HTTPException(status_code=404, detail="Запись не найдена")

    await enrich_booking_dicts_with_client_telegram_usernames(session, [detail])
    flow_ok = booking_problem_api_allowed_for_trainer(trainer_id)
    out = _serialize_booking(detail, problem_flow_enabled=flow_ok)
    slot_date = detail.get("slot_date")
    if hasattr(slot_date, "weekday"):
        out["day_label"] = TRAINER_DAYS[slot_date.weekday()]
    else:
        out["day_label"] = ""
    out["recurring_id"] = None
    booking = await get_booking_with_slot(session, booking_id, trainer_id)
    if booking:
        out["client_id"] = booking["client_id"]
        slot_date = detail.get("slot_date")
        start_time = detail.get("start_time")
        recurring = await get_active_recurring_for_booking(
            session,
            trainer_id,
            booking["client_id"],
            slot_date.weekday() if hasattr(slot_date, "weekday") else 0,
            start_time,
        )
        out["recurring_id"] = recurring["id"] if recurring else None
    ppc = await classify_booking_expected_payment_class(session, booking_id, trainer_id)
    out["problem_payment_class"] = ppc
    if ppc == "PASS":
        out["pass_cert_instrument_hint"] = "абонемент"
    elif ppc == "CERT":
        out["pass_cert_instrument_hint"] = "сертификат"
    else:
        out["pass_cert_instrument_hint"] = None
    edit_ctx = await load_booking_service_edit_context(session, booking_id, trainer_id)
    out["service_edit"] = (
        await resolve_booking_service_edit_ui_flags(session, trainer_id, edit_ctx)
        if edit_ctx
        else {
            "allowed": False,
            "reason": None,
            "service_locked": False,
            "can_edit_service": False,
            "can_edit_tier": False,
            "can_edit_arena": False,
        }
    )
    return out


@router.get("/trainer/bookings/{booking_id:int}/client-no-show-options")
async def get_trainer_booking_client_no_show_options_route(
    booking_id: int,
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """PASS/CERT: copy for «Клиент не пришёл» modal (no booking_problem_reports)."""
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    if not booking_problem_api_allowed_for_trainer(trainer_id):
        raise HTTPException(status_code=403, detail="booking_problem_rollout")
    data = await get_trainer_booking_client_no_show_options(session, booking_id, trainer_id)
    if not data:
        raise HTTPException(status_code=404, detail="Not found")
    return data


class TrainerClientNoShowBody(BaseModel):
    choice: str = Field(..., min_length=8, max_length=32)
    source: str | None = Field(None, max_length=32)


@router.post("/trainer/bookings/{booking_id:int}/client-no-show")
async def post_trainer_booking_client_no_show_route(
    booking_id: int,
    body: TrainerClientNoShowBody,
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    if not booking_problem_api_allowed_for_trainer(trainer_id):
        raise HTTPException(status_code=403, detail="booking_problem_rollout")
    err, msg = await submit_trainer_booking_client_no_show(
        session,
        booking_id,
        trainer_id,
        body.choice,
        source=body.source or "mini_app",
    )
    if err == "not_found":
        raise HTTPException(status_code=404, detail=msg or "Not found")
    if err == "bad_state":
        raise HTTPException(status_code=400, detail=msg or "Invalid state")
    if err == "conflict":
        raise HTTPException(status_code=409, detail=msg or "Conflict")
    if err == "bad_request":
        raise HTTPException(status_code=400, detail=msg or "Bad request")
    await send_booking_client_no_show_telegram_notifications(session, booking_id)
    return {"success": True}


class TrainerBookingProblemBody(BaseModel):
    preset_id: str = Field(..., min_length=1, max_length=32)
    note: str | None = Field(None, max_length=4000)
    source: str | None = Field(None, max_length=32)
    # PASS/CERT + B1: explicit redeem|skip from Mini App (overrides trainer default when sent).
    pass_cert_no_show_choice: str | None = Field(None, max_length=16)
    # Preset A1 only: attention | blacklist | absence_only (how to reflect no-show on the client).
    client_action: str | None = Field(None, max_length=24)


@router.get("/trainer/bookings/{booking_id:int}/problem-options")
async def get_trainer_booking_problem_options_route(
    booking_id: int,
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """Presets + payment class + pass/cert no-show policy (PRD E3); copy for trainer consent (E2)."""
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    if not booking_problem_api_allowed_for_trainer(trainer_id):
        raise HTTPException(status_code=403, detail="booking_problem_rollout")
    data = await get_trainer_booking_problem_options(session, booking_id, trainer_id)
    if not data:
        raise HTTPException(status_code=404, detail="Booking not found")
    return data


@router.post("/trainer/bookings/{booking_id:int}/problem")
async def post_trainer_booking_problem_route(
    booking_id: int,
    body: TrainerBookingProblemBody,
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    if not booking_problem_api_allowed_for_trainer(trainer_id):
        raise HTTPException(status_code=403, detail="booking_problem_rollout")
    err, msg = await submit_trainer_booking_problem(
        session,
        booking_id,
        trainer_id,
        body.preset_id,
        body.note,
        body.source or "mini_app",
        pass_cert_no_show_choice=body.pass_cert_no_show_choice,
        client_action=body.client_action,
    )
    if err == "not_found":
        raise HTTPException(status_code=404, detail=msg or "Not found")
    if err == "bad_state":
        raise HTTPException(status_code=400, detail=msg or "Invalid state")
    if err == "conflict":
        raise HTTPException(status_code=409, detail=msg or "Already reported")
    if err == "bad_preset":
        raise HTTPException(status_code=400, detail=msg or "Invalid preset")
    if err == "bad_request":
        raise HTTPException(status_code=400, detail=msg or "Bad request")
    await send_booking_problem_telegram_notifications(session, booking_id)
    return {"success": True}


class DeclineBody(BaseModel):
    comment: str | None = None


@router.post("/trainer/bookings/{booking_id:int}/confirm")
async def post_trainer_booking_confirm(
    booking_id: int,
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    info = await confirm_booking(session, booking_id, trainer_id)
    if not info:
        raise HTTPException(status_code=400, detail="Booking not found or not pending")
    try:
        if await notify_client_booking_confirmed_by_trainer(session, trainer_id, booking_id, info):
            await mark_booking_confirmed_notified(session, booking_id)
    except Exception:
        # Booking is already confirmed regardless — don't 500 the trainer over a push hiccup.
        # run_booking_confirmed_notifier_loop retries delivery to the client.
        logger.exception("Confirm notify failed for booking_id=%s", booking_id)
    return {
        "success": True,
        "first_booking_milestone": bool(info.get("first_booking_milestone")),
        "share_catalog_tip": bool(info.get("share_catalog_tip")),
    }


class TrainerBookingsConfirmBatchBody(BaseModel):
    booking_ids: list[int] = Field(
        ...,
        min_length=1,
        max_length=20,
        description="Pending booking ids to confirm in one action (max 20).",
    )


@router.post("/trainer/bookings/confirm-batch")
async def post_trainer_bookings_confirm_batch(
    body: TrainerBookingsConfirmBatchBody,
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    batch = await confirm_bookings_batch(session, trainer_id, body.booking_ids)
    for bid, info in zip(batch["confirmed"], batch["confirmed_infos"], strict=False):
        # One booking's push must never abort the rest of the batch — each id already
        # committed as confirmed; run_booking_confirmed_notifier_loop retries any miss here.
        try:
            if await notify_client_booking_confirmed_by_trainer(session, trainer_id, int(bid), info):
                await mark_booking_confirmed_notified(session, int(bid))
        except Exception:
            logger.exception("Confirm-batch notify failed for booking_id=%s", bid)
    return {
        "success": batch["confirmed_count"] > 0,
        "confirmed": batch["confirmed"],
        "failed": batch["failed"],
        "confirmed_count": batch["confirmed_count"],
        "failed_count": batch["failed_count"],
        "first_booking_milestone": batch["first_booking_milestone"],
        "share_catalog_tip": batch["share_catalog_tip"],
    }


@router.post("/trainer/bookings/{booking_id:int}/decline")
async def post_trainer_booking_decline(
    booking_id: int,
    body: DeclineBody,
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    comment = (body.comment or "").strip()
    info = await decline_booking(session, booking_id, trainer_id)
    if not info:
        raise HTTPException(status_code=400, detail="Booking not found or not pending")
    from src.application.booking_party_notifications import (
        KIND_TRAINER_DECLINE_CLIENT,
        enqueue_trainer_decline_client_notification,
    )
    from src.bot.booking_party_notify import try_deliver_booking_party_notifications_for_booking
    from src.shared.audit import ACTOR_API, audit_log

    audit_log(
        "booking.declined",
        ACTOR_API,
        principal.user_id,
        {
            "booking_id": int(booking_id),
            "trainer_id": int(trainer_id),
            "has_comment": bool(comment),
        },
    )
    client_tid = info.get("client_telegram_id")
    notifications: dict[str, str] = {}
    if client_tid:
        d = info["slot_date"]
        date_str = d.strftime("%d.%m") if hasattr(d, "strftime") else str(d)
        dow = TRAINER_DAYS[d.weekday()] if hasattr(d, "weekday") else ""
        time_str = (
            info["start_time"].strftime("%H:%M")
            if hasattr(info["start_time"], "strftime")
            else str(info["start_time"])[:5]
        )
        await enqueue_trainer_decline_client_notification(
            session,
            booking_id=int(booking_id),
            client_telegram_id=int(client_tid),
            date_str=date_str,
            day_label=dow,
            time_str=time_str,
            reason=comment or None,
        )
        await session.commit()
        settings = Settings()
        client_bot = Bot(
            token=settings.telegram_bot_token_client,
            default=DefaultBotProperties(parse_mode=ParseMode.HTML),
        )
        try:
            delivered = await try_deliver_booking_party_notifications_for_booking(
                session,
                int(booking_id),
                client_bot=client_bot,
            )
            notifications["client"] = delivered.get(
                KIND_TRAINER_DECLINE_CLIENT, "queued"
            )
        finally:
            await client_bot.session.close()
    else:
        notifications["client"] = "skipped"
    return {"success": True, "notifications": notifications}


@router.post("/trainer/bookings/{booking_id:int}/cancel")
async def post_trainer_booking_cancel(
    booking_id: int,
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    ok = await cancel_booking(session, booking_id, trainer_id)
    if not ok:
        raise HTTPException(status_code=400, detail="Cancel failed")
    settings = Settings()
    client_bot = Bot(
        token=settings.telegram_bot_token_client,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    try:
        await send_trainer_cancel_notification_for_booking_now(
            client_bot, session, booking_id
        )
    finally:
        await client_bot.session.close()
    return {"success": True}


@router.delete("/trainer/bookings/{booking_id:int}/schedule-history")
async def delete_trainer_booking_schedule_history(
    booking_id: int,
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """
    Remove a past booking from schedule and trainer-facing aggregates (soft status).
    Only allowed after slot end (Europe/Minsk). Restores pass/cert ledger when applicable.
    """
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    ok, code = await purge_past_booking_from_schedule_history(session, trainer_id, booking_id)
    if ok:
        return {"success": True}
    if code == "not_found":
        raise HTTPException(status_code=404, detail="Запись не найдена")
    raise HTTPException(
        status_code=400,
        detail="Можно убрать только прошедшие записи (время слота уже должно закончиться).",
    )


@router.post("/trainer/bookings/{booking_id:int}/complete")
async def post_trainer_booking_complete(
    booking_id: int,
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """Mark booking as conducted (completed). Redeems one pass session if client has a matching pass. Auth: trainer initData."""
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    result = await mark_booking_completed_by_trainer(session, booking_id, trainer_id)
    if not result:
        raise HTTPException(status_code=400, detail="Booking not found or not confirmed")
    return result


class TrainerCreateBookingBody(BaseModel):
    """Create booking from schedule: trainer picks slot + client + service; optional venue (non-primary)."""
    slot_id: int
    client_id: int
    service_id: int
    arena_id: int | None = None
    service_price_variant_id: int | None = None  # individual slot: optional tier; ignored for group slots (capacity>1)
    allow_overbook: bool = False  # trainer-only: group slot (capacity>1) may exceed nominal capacity
    target_trainer_id: int | None = Field(None, gt=0, description="Studio admin delegate booking")
    collective_slug: str | None = Field(None, max_length=64, description="Studio context for delegate")


class TrainerQuickBookingBody(BaseModel):
    """Trainer quick book: slot_date + start_time creates individual slot if missing, then books client."""
    slot_date: str  # YYYY-MM-DD
    start_time: str | None = Field(default=None, description="HH:MM (15 min grid; preferred)")
    start_hour: int | None = Field(default=None, ge=0, le=23, description="legacy: same as HH:00")
    duration_minutes: int = Field(default=45, ge=15, le=24 * 60)
    client_id: int
    service_id: int
    arena_id: int | None = None
    service_price_variant_id: int | None = None
    #: Onboarding «пример»: excluded from stats/milestones; no reminders / post-booking bot nudge.
    is_sandbox: bool = False
    #: Set when this create is the «new slot» half of a reschedule (see startRescheduleFromBooking
    #: in schedule-editor-main.js). Server cancels this booking and sends ONE combined reschedule
    #: push instead of a separate cancellation push + a fresh booking push.
    reschedule_source_booking_id: int | None = None


class TrainerCreateClientBody(BaseModel):
    """Create or update client by phone (no telegram_id); link to trainer CRM roster."""

    phone: str
    first_name: str = Field(min_length=1, max_length=64)
    last_name: str = Field(default="", max_length=64)
    middle_name: str = Field(default="", max_length=64)
    #: Sandbox client (onboarding demo): server overrides phone with deterministic per-trainer phantom,
    #: and sets ``clients.is_sandbox=true`` so the row is excluded from CRM scope, stats and rhythm hints.
    is_sandbox: bool = False

    @field_validator("phone", mode="before")
    @classmethod
    def _phone_belarus_by(cls, v: object) -> str:
        return coerce_required_phone(v)

    @field_validator("first_name", "last_name", "middle_name", mode="before")
    @classmethod
    def _strip_names(cls, v: object) -> str:
        if v is None:
            return ""
        return str(v).strip()


class TrainerBookingInviteClientBody(BaseModel):
    booking_id: int


@router.get("/trainer/my-services")
async def get_trainer_my_services(
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """List services offered by this trainer (for booking: choose service). Auth: trainer initData."""
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    # TASK-196: тренер видит свои цены в валюте своего города (BY → BYN, RU → RUB).
    trainer_currency = await resolve_trainer_currency(session, trainer_id)
    r = await session.execute(
        text("""
            SELECT s.id, s.name, ts.description, ts.ui_accent, COALESCE(ts.is_online, false)
            FROM trainer_services ts
            JOIN services s ON s.id = ts.service_id
            WHERE ts.trainer_id = :tid
            ORDER BY s.sort_order, s.id
        """),
        {"tid": trainer_id},
    )
    rows = r.fetchall()
    service_ids = [row[0] for row in rows]
    tiers_by_sid: dict[int, list[dict]] = {}
    if service_ids:
        rv = await session.execute(
            text(
                f"""
                SELECT service_id, id, label, price_cents, sort_order, tier_kind
                FROM trainer_service_price_variants
                WHERE trainer_id = :tid
                ORDER BY service_id,
                  {sql_order_case_tier_kind("tier_kind")},
                  sort_order
                """
            ),
            {"tid": trainer_id},
        )
        for vrow in rv.fetchall():
            sid_v, vid, lab, pc, so = int(vrow[0]), int(vrow[1]), vrow[2], int(vrow[3]), int(vrow[4])
            tk = normalize_price_tier_kind(vrow[5]) or "adult"
            tiers_by_sid.setdefault(sid_v, []).append(
                {
                    "id": vid,
                    "tier_kind": tk,
                    "label": price_tier_label_ru(tk) or ((lab or "").strip() or "—"),
                    "price_byn": round(pc / 100, 2),
                    "currency_code": trainer_currency,
                    "sort_order": so,
                }
            )
    def _service_row_description(row: tuple[Any, ...]) -> str | None:
        if len(row) < 3 or row[2] is None:
            return None
        s = str(row[2]).strip()
        return s if s else None

    def _service_row_ui_accent(row: tuple[Any, ...]) -> str | None:
        if len(row) < 4 or row[3] is None:
            return None
        u = str(row[3]).strip().lower()
        return u if u else None

    from src.shared.service_ui_accent import with_default_service_ui_accents

    accent_by_sid = with_default_service_ui_accents({int(row[0]): _service_row_ui_accent(row) for row in rows})
    services = [
        {
            "id": row[0],
            "name": (row[1] or "").strip() or "—",
            "description": _service_row_description(row),
            "ui_accent": _service_row_ui_accent(row),
            # Цвет карточек записей: выбранный или по умолчанию (см. with_default_service_ui_accents).
            "ui_accent_effective": accent_by_sid.get(int(row[0])),
            "is_online": bool(row[4]) if len(row) > 4 else False,
            "currency_code": trainer_currency,
            "price_tiers": tiers_by_sid.get(int(row[0]), []),
        }
        for row in rows
    ]

    primary_aid = await get_trainer_primary_arena_resolved(session, trainer_id)
    r2 = await session.execute(
        text(
            """
            SELECT a.id, a.name
            FROM trainer_arenas ta
            JOIN arenas a ON a.id = ta.arena_id
            WHERE ta.trainer_id = :tid
            ORDER BY
              CASE WHEN a.id = :primary_id THEN 0 ELSE 1 END,
              a.name
            """
        ),
        {"tid": trainer_id, "primary_id": primary_aid if primary_aid is not None else -1},
    )
    arena_rows = r2.fetchall()
    arenas = [
        {
            "id": row[0],
            "name": (row[1] or "").strip() or "—",
            "is_primary": primary_aid is not None and row[0] == primary_aid,
        }
        for row in arena_rows
    ]
    from src.application.trainer_schedule_use_cases import trainer_offers_online_sessions

    online_enabled = await trainer_offers_online_sessions(session, trainer_id)
    return {
        "services": services,
        "arenas": arenas,
        "online_enabled": online_enabled,
    }


@router.get("/trainer/clients")
async def get_trainer_clients(
    q: str | None = Query(None, description="Search by name or phone (optional)"),
    recurring_only: bool = Query(False, description="Only clients with at least one active recurring weekly slot"),
    in_bot: bool | None = Query(None, description="True = linked to Telegram bot; false = not in bot"),
    min_bookings: int | None = Query(None, ge=1, description="Minimum non-cancelled bookings with this trainer"),
    has_pass: bool | None = Query(None, description="True = active pass with remaining sessions"),
    tier: str | None = Query(None, description="Last booking tier: child | adult | pair"),
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """List clients linked to this trainer (bookings or manual roster). Optional search and segment filters. Auth: trainer initData."""
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    tier_filter = normalize_trainer_client_list_tier_filter(tier)
    if tier is not None and str(tier).strip() and tier_filter is None:
        raise HTTPException(status_code=422, detail="tier must be child, adult, or pair")
    clients = await list_trainer_clients(
        session,
        trainer_id,
        limit=100,
        recurring_only=recurring_only,
        in_bot=in_bot,
        min_bookings=min_bookings,
        has_active_pass=has_pass,
        tier=tier_filter,
    )
    if q and (q := (q or "").strip()):
        q_lower = q.lower()
        digits = "".join(c for c in q if c.isdigit())
        phone_digits_only = lambda s: "".join(c for c in (s or "") if c.isdigit())
        clients = [
            c for c in clients
            if q_lower in ((c.get("first_name") or "") + " " + (c.get("last_name") or "")).strip().lower()
            or q_lower in (c.get("phone") or "").lower()
            or (digits and digits in phone_digits_only(c.get("phone")))
        ]
    urows: list[dict[str, Any]] = []
    owners: list[dict] = []
    for c in clients:
        if c.get("telegram_id") is None:
            continue
        if (c.get("telegram_username") or "").strip():
            continue
        urows.append(
            {
                "client_telegram_id": c.get("telegram_id"),
                "client_telegram_username": None,
            }
        )
        owners.append(c)
    if urows:
        await enrich_booking_dicts_with_client_telegram_usernames(session, urows)
        for i, c_own in enumerate(owners):
            u_val = urows[i].get("client_telegram_username")
            if u_val:
                c_own["telegram_username"] = u_val
    return {"clients": clients}


async def _trainer_miniapp_client_card_enriched_payload(session: AsyncSession, client: dict) -> dict:
    """Attach freshest telegram username when possible (same as bare card row)."""
    u_row = {
        "client_telegram_id": client.get("telegram_id"),
        "client_telegram_username": (client.get("telegram_username") or "").strip() or None,
    }
    if u_row.get("client_telegram_id") is not None:
        await enrich_booking_dicts_with_client_telegram_usernames(session, [u_row])
        if u_row.get("client_telegram_username"):
            client["telegram_username"] = u_row["client_telegram_username"]
    return {"client": client}


class TrainerClientIdentityPatchBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    first_name: str | None = Field(default=None, max_length=64)
    last_name: str | None = Field(default=None, max_length=64)
    middle_name: str | None = Field(default=None, max_length=64)


@router.get("/trainer/clients/{client_id:int}/card")
async def get_trainer_client_card(
    client_id: int,
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Single client summary for card UI (booking roster or active/trial training group member)."""
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    client = await get_trainer_client_for_card(session, trainer_id, client_id)
    if not client:
        raise HTTPException(status_code=404, detail="Клиент не найден или нет доступа")
    return await _trainer_miniapp_client_card_enriched_payload(session, client)


def _parse_trainer_miniapp_hhmm(raw: str) -> time:
    s = (raw or "").strip()
    parts = s.replace(".", ":").split(":")
    if len(parts) < 2:
        raise ValueError("Ожидается время в формате ЧЧ:ММ")
    h, m = int(parts[0]), int(parts[1])
    if not (0 <= h <= 23 and 0 <= m <= 59):
        raise ValueError("Некорректное время")
    return time(h, m, 0)


async def _require_trainer_service_for_recurring_materialization(
    session: AsyncSession,
    trainer_id: int,
) -> None:
    """Recurring auto-bookings need a catalog service row to attach prices."""
    if not await get_first_service_id_for_trainer(session, trainer_id):
        raise HTTPException(
            status_code=400,
            detail="Добавьте хотя бы одну услугу в профиль — автозаписи создаются с привязкой к услуге.",
        )


async def _rollback_recurring_unless_full_materialization(
    session: AsyncSession,
    trainer_id: int,
    recurring_id: int,
    *,
    materialized: int,
    horizon_weeks: int,
) -> None:
    """
    Trainer-facing create flows: keep the rule if at least one auto-booking landed in the window.
    (Partial windows are normal — past weekdays / skips / one conflict week.)
    Roll back only when nothing could be placed at all.
    """
    if int(materialized) > 0:
        return
    hw = max(1, int(horizon_weeks))
    # The client was never told about this rule — no «постоянное время снято».
    await cancel_recurring_client_slot(session, trainer_id, recurring_id, notify_client=False)
    raise HTTPException(
        status_code=409,
        detail=(
            f"Не удалось создать автозаписи на ближайшие {hw} "
            f"{'неделю' if hw == 1 else 'недели' if 2 <= hw <= 4 else 'недель'}: "
            "время занято или пересекается с другим слотом. "
            "Закрепление не сохранено — освободите интервалы и попробуйте снова."
        ),
    )


class TrainerClientRecurringCreateBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    day_of_week: int = Field(..., ge=0, le=6, description="0=Monday .. 6=Sunday")
    start_time: str = Field(..., max_length=8, description="HH:MM")
    end_time: str = Field(..., max_length=8, description="HH:MM")


@router.get("/trainer/clients/{client_id:int}/recurring")
async def get_trainer_client_recurring(
    client_id: int,
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Active weekly recurring slots + upcoming auto-bookings for this client (trainer CRM)."""
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    client = await get_trainer_client_for_card(session, trainer_id, client_id)
    if not client:
        raise HTTPException(status_code=404, detail="Клиент не найден или нет доступа")
    try:
        from zoneinfo import ZoneInfo
    except ImportError:  # pragma: no cover
        from backports.zoneinfo import ZoneInfo  # type: ignore[no-redef]
    today = datetime.now(ZoneInfo(NOTIFICATION_TZ)).date()
    slots = await list_active_recurring_slots_for_trainer_client(session, trainer_id, client_id)
    settings = Settings()
    hw = int(settings.recurring_materialization_horizon_weeks)
    preview_w = int(settings.recurring_virtual_preview_weeks)
    upcoming = await list_recurring_schedule_preview_for_trainer_client(
        session,
        trainer_id,
        client_id,
        from_date=today,
        horizon_weeks=hw,
        preview_weeks=preview_w,
    )
    booking_suggestions = await list_recurring_booking_suggestions_for_trainer_client(
        session, trainer_id, client_id, limit=10
    )
    return {
        "slots": slots,
        "upcoming_bookings": upcoming,
        "booking_suggestions": booking_suggestions,
        "materialization_horizon_weeks": hw,
        "virtual_preview_weeks": preview_w,
    }


@router.post("/trainer/clients/{client_id:int}/recurring")
async def post_trainer_client_recurring(
    client_id: int,
    body: TrainerClientRecurringCreateBody,
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Add weekly recurring slot; materializes forward bookings like «Сделать постоянным» from a booking."""
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    client = await get_trainer_client_for_card(session, trainer_id, client_id)
    if not client:
        raise HTTPException(status_code=404, detail="Клиент не найден или нет доступа")
    if bool(client.get("is_sandbox")):
        raise HTTPException(status_code=400, detail="Недоступно для демо-клиента")
    try:
        st = _parse_trainer_miniapp_hhmm(body.start_time)
        et = _parse_trainer_miniapp_hhmm(body.end_time)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    if st >= et:
        raise HTTPException(status_code=400, detail="Время окончания должно быть позже начала")
    if await has_other_active_recurring(
        session, trainer_id, body.day_of_week, st, exclude_client_id=client_id
    ):
        raise HTTPException(
            status_code=409,
            detail="На это время уже закреплён другой постоянный клиент.",
        )
    await _require_trainer_service_for_recurring_materialization(session, trainer_id)
    recurring_id = await create_recurring_client_slot(
        session, trainer_id, client_id, body.day_of_week, st, et
    )
    if not recurring_id:
        raise HTTPException(status_code=409, detail="Этот слот уже закреплён для клиента.")
    settings = Settings()
    hw = int(settings.recurring_materialization_horizon_weeks)
    maintained = await maintain_recurring_horizon(
        session,
        trainer_id,
        horizon_weeks=hw,
        recurring_ids=[recurring_id],
    )
    materialized = int(maintained.get("created") or 0)
    await _rollback_recurring_unless_full_materialization(
        session,
        trainer_id,
        recurring_id,
        materialized=materialized,
        horizon_weeks=hw,
    )
    return {
        "success": True,
        "recurring_id": recurring_id,
        "materialized_bookings": materialized,
    }


class TrainerClientRecurringFromBookingBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    booking_id: int = Field(..., ge=1)
    first_week: Literal["this_week", "next_week"] | None = Field(
        default=None,
        description="When the same-week slot is still ahead, trainer chooses where to start the horizon.",
    )


@router.post("/trainer/clients/{client_id:int}/recurring/from-booking")
async def post_trainer_client_recurring_from_booking(
    client_id: int,
    body: TrainerClientRecurringFromBookingBody,
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Create weekly recurring rule from an existing booking's weekday and time (trainer CRM mini-app)."""
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    client = await get_trainer_client_for_card(session, trainer_id, client_id)
    if not client:
        raise HTTPException(status_code=404, detail="Клиент не найден или нет доступа")
    if bool(client.get("is_sandbox")):
        raise HTTPException(status_code=400, detail="Недоступно для демо-клиента")
    booking = await get_booking_with_slot(session, int(body.booking_id), trainer_id)
    if not booking or int(booking["client_id"]) != int(client_id):
        raise HTTPException(status_code=404, detail="Запись не найдена")
    st = booking["start_time"]
    et = booking["end_time"]
    day_of_week = int(booking["slot_date"].weekday())
    if await has_other_active_recurring(
        session, trainer_id, day_of_week, st, exclude_client_id=client_id
    ):
        raise HTTPException(
            status_code=409,
            detail="На это время уже закреплён другой постоянный клиент.",
        )
    await _require_trainer_service_for_recurring_materialization(session, trainer_id)
    recurring_id = await create_recurring_client_slot(
        session, trainer_id, client_id, day_of_week, st, et
    )
    if not recurring_id:
        raise HTTPException(status_code=409, detail="Этот слот уже закреплён для клиента.")
    mono = this_week_monday()
    slot_this_iso = mono + timedelta(days=day_of_week)
    needs_first_week_choice = not is_slot_start_in_past_local(slot_this_iso, st)
    if needs_first_week_choice:
        if body.first_week not in ("this_week", "next_week"):
            raise HTTPException(
                status_code=400,
                detail="Выберите: автозаписи с этой недели или со следующей.",
            )
        min_week_index = 0 if body.first_week == "this_week" else 1
    else:
        min_week_index = 0

    settings = Settings()
    hw = int(settings.recurring_materialization_horizon_weeks)
    maintained = await maintain_recurring_horizon(
        session,
        trainer_id,
        horizon_weeks=hw,
        recurring_ids=[recurring_id],
        min_week_index=min_week_index,
    )
    materialized = int(maintained.get("created") or 0)
    await _rollback_recurring_unless_full_materialization(
        session,
        trainer_id,
        recurring_id,
        materialized=materialized,
        horizon_weeks=hw,
    )

    def _wall_hhmm(t: object) -> str:
        if hasattr(t, "strftime"):
            return t.strftime("%H:%M")  # type: ignore[union-attr]
        s = str(t)
        return s[:5] if len(s) >= 5 else s

    time_range = f"{_wall_hhmm(st)}–{_wall_hhmm(et)}"
    day_short = TRAINER_DAYS[day_of_week] if 0 <= day_of_week < len(TRAINER_DAYS) else "—"

    detail_row = await get_trainer_booking_detail_payload(session, int(body.booking_id), trainer_id)
    client_tid: int | None = None
    if detail_row and detail_row.get("client_telegram_id") is not None:
        client_tid = int(detail_row["client_telegram_id"])
    elif booking.get("client_telegram_id") is not None:
        client_tid = int(booking["client_telegram_id"])

    if client_tid:
        trainer_obj = await get_trainer(session, trainer_id) or {}
        profile = (trainer_obj.get("profile") or {})
        trainer_name = ((profile.get("first_name") or "") + " " + (profile.get("last_name") or "")).strip() or "Тренер"
        trainer_tid_raw = trainer_obj.get("telegram_id")
        trainer_tid = int(trainer_tid_raw) if trainer_tid_raw is not None else None

        svc = (detail_row.get("services_str") if detail_row else None) or booking.get("service_name")
        arena_disp = (detail_row.get("arenas_str") if detail_row else None) or None
        tier = (detail_row.get("price_tier_label") if detail_row else None) or None
        bpc = (detail_row.get("booking_price_cents") if detail_row else None) or None

        expected_payment_class = None
        if detail_row and detail_row.get("id") is not None:
            expected_payment_class = await classify_booking_expected_payment_class(
                session, int(detail_row["id"]), trainer_id
            )
        from src.application.booking_arena_tickets import fetch_booking_tickets_url

        tickets_url = await fetch_booking_tickets_url(session, int(body.booking_id))
        text_client = msg.format_client_recurring_set_by_trainer_notification_html(
            trainer_name=trainer_name,
            weekday_short=day_short,
            time_range=time_range,
            service_name=svc,
            booking_price_cents=bpc,
            price_tier_label=tier,
            arena_display=arena_disp,
            materialized_count=int(materialized),
            expected_payment_class=expected_payment_class,
            arena_tickets_url=tickets_url,
            currency=await resolve_trainer_currency(session, trainer_id),
        )
        reply_markup = msg.build_client_recurring_set_inline_keyboard(
            trainer_telegram_id=trainer_tid,
            webapp_base_url=settings.webapp_base_url,
            arena_tickets_url=tickets_url,
            arena_name=arena_disp,
        )
        client_bot = Bot(
            token=settings.telegram_bot_token_client,
            default=DefaultBotProperties(parse_mode=ParseMode.HTML),
        )
        try:
            await client_bot.send_message(
                chat_id=client_tid,
                text=text_client,
                reply_markup=reply_markup,
            )
        except Exception as e:
            logger.warning(
                "recurring from-booking: client notify failed booking_id=%s client_id=%s: %s",
                body.booking_id,
                client_id,
                e,
            )
        finally:
            await client_bot.session.close()

    return {
        "success": True,
        "recurring_id": recurring_id,
        "materialized_bookings": materialized,
    }


@router.patch("/trainer/clients/{client_id:int}/identity")
async def patch_trainer_client_identity(
    client_id: int,
    body: TrainerClientIdentityPatchBody,
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Trainer-editable CRM identity (имя / фамилия / отчество). Booking forms stay unchanged elsewhere."""
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    payload = body.model_dump(exclude_unset=True)
    if not payload:
        raise HTTPException(status_code=400, detail="Укажите хотя бы одно поле")
    try:
        client = await patch_trainer_client_identity_for_card(session, trainer_id, client_id, updates=payload)
    except ValueError:
        raise HTTPException(status_code=400, detail="Некорректные данные")
    if not client:
        raise HTTPException(status_code=404, detail="Клиент не найден или нет доступа")
    return await _trainer_miniapp_client_card_enriched_payload(session, client)


@router.post("/trainer/clients/{client_id:int}/detach")
async def post_trainer_client_detach_from_roster(
    client_id: int,
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """
    Remove manual roster link + cancel trainer's upcoming bookings with this client.
    Refused while the client is active/trial in a group operated by this trainer.
    """
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    try:
        result = await detach_trainer_client_from_roster_miniapp(session, trainer_id, client_id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    if result is None:
        raise HTTPException(status_code=404, detail="Клиент не найден или нет доступа")
    return {"success": True, **result}


@router.get("/trainer/clients/{client_id:int}/booking-defaults")
async def get_trainer_client_booking_defaults(
    client_id: int,
    from_booking_id: int | None = Query(
        None,
        ge=1,
        description="When set (e.g. post-session «Записать снова»), presets from this booking row instead of latest by created_at.",
    ),
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Defaults for quick book: last booking by created_at, or a specific booking when from_booking_id is set."""
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    client = await get_trainer_client_for_card(session, trainer_id, client_id)
    if not client:
        raise HTTPException(status_code=404, detail="Клиент не найден или нет доступа")
    if from_booking_id is not None:
        preset = await get_trainer_client_booking_defaults_from_booking_id(
            session, trainer_id, client_id, int(from_booking_id)
        )
        if preset is None:
            raise HTTPException(
                status_code=404,
                detail="Запись не найдена или недоступна для пресетов",
            )
        sid, vid, arena_id, tier_kind = preset
    else:
        sid, vid, arena_id, tier_kind = await get_trainer_client_last_booking_service_defaults(
            session, trainer_id, client_id
        )
    return {
        "service_id": sid,
        "service_price_variant_id": vid,
        "arena_id": arena_id,
        "price_tier_kind": tier_kind,
        "client_first_name": (client.get("first_name") or "").strip() or None,
        "client_last_name": (client.get("last_name") or "").strip() or None,
    }


@router.get("/trainer/clients/{client_id:int}/history")
async def get_trainer_client_history(
    client_id: int,
    limit: int = Query(20, ge=1, le=100),
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Last bookings for this client with this trainer. Auth: trainer initData."""
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    items = await list_trainer_client_history(session, trainer_id, client_id, limit=limit)
    total = await count_trainer_client_sessions(session, trainer_id, client_id)
    return {"items": items, "total": total}


@router.get("/trainer/clients/{client_id:int}/next-booking")
async def get_trainer_client_next_booking_route(
    client_id: int,
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Next upcoming booking for this client with this trainer, or null. Auth: trainer initData."""
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    next_booking = await get_trainer_client_next_booking(session, trainer_id, client_id)
    upcoming_count = await count_trainer_client_upcoming(session, trainer_id, client_id)
    return {"next_booking": next_booking, "upcoming_count": upcoming_count}


@router.get("/trainer/clients/{client_id:int}/passes")
async def get_trainer_client_passes(
    client_id: int,
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """List pass instances for this client (issued by this trainer). Auth: trainer initData."""
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    items = await list_pass_instances_for_trainer_client(session, trainer_id, client_id)
    return {"items": items}


@router.get("/trainer/clients/{client_id:int}/certificates")
async def get_trainer_client_certificates(
    client_id: int,
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """List certificate instances for this client (issued by this trainer). Auth: trainer initData."""
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    items = await list_certificate_instances_for_trainer_client(session, trainer_id, client_id)
    return {"items": items}


class TrainerPassIssueBody(BaseModel):
    pass_product_id: int


@router.post("/trainer/clients/{client_id:int}/pass-issue")
async def post_trainer_client_pass_issue(
    client_id: int,
    body: TrainerPassIssueBody,
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Issue a pass to this client (trainer recorded external payment). Auth: trainer initData."""
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    try:
        instance = await issue_pass_to_client(
            session, trainer_id, client_id, body.pass_product_id
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    # Notify client about issued pass (best-effort; do not fail API on send error)
    client_telegram_id = await get_client_telegram_id(session, client_id)
    if client_telegram_id:
        try:
            trainer_obj = await get_trainer(session, trainer_id)
            profile = (trainer_obj or {}).get("profile") or {}
            trainer_name = (
                ((profile.get("first_name") or "") + " " + (profile.get("last_name") or "")).strip()
                or "Тренер"
            )
            text = msg.format_client_pass_issued_html(
                product_name=instance["product_name"],
                sessions_total=instance["sessions_total"],
                sessions_remaining=instance["sessions_remaining"],
                trainer_name=trainer_name,
                service_names=instance.get("service_names"),
            )
            base_url = (Settings().api_base_url or "").rstrip("/")
            kb = InlineKeyboardMarkup(
                inline_keyboard=[
                    [
                        InlineKeyboardButton(
                            text=msg.CLIENT_BUTTON_MY_PASSES_AND_CERTIFICATES,
                            web_app=WebAppInfo(url=f"{base_url}/webapp/client-passes-certificates"),
                        )
                    ]
                ]
            )
            settings = Settings()
            client_bot = Bot(
                token=settings.telegram_bot_token_client,
                default=DefaultBotProperties(parse_mode=ParseMode.HTML),
            )
            try:
                await client_bot.send_message(
                    chat_id=client_telegram_id,
                    text=text,
                    reply_markup=kb,
                )
            finally:
                await client_bot.session.close()
        except Exception as e:  # noqa: BLE001
            logger.warning("Failed to send pass-issued notification to client %s: %s", client_id, e)
    return instance


class TrainerRelayMessageBody(BaseModel):
    text: str = Field(..., min_length=1, max_length=4000)


@router.post("/trainer/clients/{client_id:int}/relay-messages")
async def trainer_post_client_relay_message_route(
    client_id: int,
    body: TrainerRelayMessageBody,
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """Send a relay message from trainer to client's bot chat (fallback when Telegram DM lacks @username)."""
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    c_row, err = await assert_trainer_may_use_relay(session, trainer_id=trainer_id, client_id=client_id)
    if err == "not_found":
        raise HTTPException(status_code=404, detail="Клиент не найден")
    if err == "forbidden":
        raise HTTPException(status_code=403, detail="Нет доступа к клиенту")
    if err == "sandbox":
        raise HTTPException(status_code=400, detail="Для примера-клиента переписка не используется")
    if err == "no_telegram":
        raise HTTPException(status_code=400, detail="У клиента не привязан Telegram")
    assert c_row is not None
    body_text = sanitize_relay_body(body.text)
    if body_text is None:
        raise HTTPException(status_code=400, detail="Введите текст сообщения")

    await sweep_idle_relay_sessions_and_notify()

    display = await trainer_public_display_name(session, trainer_id=trainer_id)
    c_tg = int(c_row["telegram_id"])
    sess_id: int | None = None
    try:
        sess_id = await open_relay_session(session, trainer_id=trainer_id, client_id=int(client_id))
        await insert_relay_message(session, session_id=sess_id, sender_role=RELAY_SENDER_TRAINER, body_text=body_text)
        await session.flush()
        await send_client_relay_from_trainer(
            client_telegram_id=c_tg,
            trainer_display_name=display,
            body_text=body_text,
            session_id=int(sess_id),
        )
        await session.commit()
    except TelegramForbiddenError as e:
        await session.rollback()
        logger.warning(
            "trainer relay outbound forbidden trainer_id=%s client_id=%s client_tg=%s: %s",
            trainer_id,
            client_id,
            c_tg,
            e,
        )
        raise HTTPException(
            status_code=400,
            detail=(
                "Не удалось доставить сообщение: клиент не открывал бота записи или заблокировал его. "
                "Попросите клиента зайти в этого бота и нажать «Главная» или отправить /start, затем повторите."
            ),
        ) from None
    except TelegramBadRequest as e:
        await session.rollback()
        em = str(e).lower()
        logger.warning(
            "trainer relay outbound bad_request trainer_id=%s client_id=%s client_tg=%s: %s",
            trainer_id,
            client_id,
            c_tg,
            e,
        )
        if any(
            x in em
            for x in (
                "chat not found",
                "chat_id is empty",
                "peer_id",
                "user not found",
                "have no access",
            )
        ):
            detail = "Не найден чат клиента в Telegram. Проверьте, что клиент пользуется тем же аккаунтом в боте записи."
        elif "message is too long" in em:
            detail = "Сообщение слишком длинное для Telegram."
        elif "parse entities" in em or "can't parse" in em:
            detail = "Текст содержит символы, которые Telegram не принял. Упростите сообщение."
        else:
            detail = "Telegram отклонил сообщение. Попробуйте позже или упростите текст."
        raise HTTPException(status_code=400, detail=detail) from None
    except TelegramUnauthorizedError as e:
        await session.rollback()
        logger.error("trainer relay client bot TELEGRAM_BOT_TOKEN_CLIENT rejected: %s", e)
        raise HTTPException(
            status_code=503,
            detail="Сервер не может обратиться к боту записи. Проверьте конфигурацию токена бота клиента.",
        ) from None
    except TelegramNetworkError as e:
        await session.rollback()
        logger.warning("trainer relay telegram network trainer_id=%s client_id=%s: %s", trainer_id, client_id, e)
        raise HTTPException(
            status_code=503,
            detail="Не удаётся связаться с Telegram с сервера. Повторите через минуту.",
        ) from None
    except TelegramRetryAfter:
        await session.rollback()
        logger.warning(
            "trainer relay telegram retry_after trainer_id=%s client_id=%s",
            trainer_id,
            client_id,
        )
        raise HTTPException(
            status_code=429,
            detail="Telegram просит подождать перед следующей отправкой. Попробуйте через минуту.",
        ) from None
    except TelegramServerError as e:
        await session.rollback()
        logger.warning("trainer relay telegram server_error: %s", e)
        raise HTTPException(
            status_code=503,
            detail="Telegram временно недоступен. Попробуйте через минуту.",
        ) from None
    except IntegrityError as e:
        await session.rollback()
        logger.exception(
            "trainer relay db integrity trainer_id=%s client_id=%s (migrations?): %s",
            trainer_id,
            client_id,
            e,
        )
        raise HTTPException(
            status_code=503,
            detail="Ошибка сохранения переписки на сервере. Проверьте обновление БД и повторите.",
        ) from None
    except Exception:
        await session.rollback()
        logger.exception("trainer relay outbound failed trainer_id=%s client_id=%s", trainer_id, client_id)
        raise HTTPException(status_code=502, detail="Не удалось отправить сообщение в бот клиента. Попробуйте позже.")
    assert sess_id is not None
    return {"ok": True, "session_id": int(sess_id)}


@router.post("/trainer/clients/{client_id:int}/relay/close")
async def trainer_close_client_relay_route(
    client_id: int,
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    sid = await get_open_session_id(session, trainer_id=trainer_id, client_id=int(client_id))
    if sid is None:
        return {"closed": False}
    await close_relay_session(session, session_id=int(sid), trainer_id=int(trainer_id))
    await session.commit()
    return {"closed": True}


class TrainerClientNoteBody(BaseModel):
    note: str


@router.get("/trainer/clients/{client_id:int}/note")
async def get_trainer_client_note_route(
    client_id: int,
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Get trainer's private note about this client. Auth: trainer initData."""
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    note = await get_trainer_client_note(session, trainer_id, client_id)
    return {"note": (note or {}).get("note", "")}


@router.post("/trainer/clients/{client_id:int}/note")
async def post_trainer_client_note_route(
    client_id: int,
    body: TrainerClientNoteBody,
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Create or update trainer's private note about this client. Auth: trainer initData."""
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    result = await upsert_trainer_client_note(session, trainer_id, client_id, body.note)
    return {"note": result.get("note", "")}


# --- Client Dossier (structured notes) ---

from src.application.client_booking_daypart_use_cases import set_client_booking_daypart
from src.application.client_dossier_use_cases import (
    get_full_client_dossier,
    upsert_client_dossier_profile,
    list_client_entries,
    add_client_entry,
    delete_client_entry,
    list_client_tags,
    add_client_tag,
    remove_client_tag,
    SUGGESTED_TAGS,
)
from src.application.booking_use_cases import trainer_has_access_to_client
from src.shared.booking_daypart import normalize_booking_daypart


class DossierProfileBody(BaseModel):
    note: str | None = None
    goals: str | None = None
    limitations: str | None = None
    level: str | None = None
    season_goal: str | None = None


class DossierEntryBody(BaseModel):
    content: str


class DossierTagBody(BaseModel):
    tag: str
    category: str | None = None


class ClientSelfBookWindowBody(BaseModel):
    """morning | afternoon | evening | null — which slots the client may book online."""

    daypart: str | None = None


@router.patch("/trainer/clients/{client_id:int}/self-book-window")
async def patch_trainer_client_self_book_window(
    client_id: int,
    body: ClientSelfBookWindowBody,
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Set per-client self-booking time window for this trainer. Auth: trainer initData."""
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    if not await trainer_has_access_to_client(session, trainer_id, client_id):
        raise HTTPException(status_code=404, detail="Клиент не найден или нет доступа")
    try:
        payload = await set_client_booking_daypart(
            session,
            trainer_id,
            client_id,
            normalize_booking_daypart(body.daypart) if body.daypart is not None else None,
        )
    except ValueError:
        raise HTTPException(status_code=400, detail="Некорректное окно для самозаписи")
    return {"self_book_window": payload}


@router.get("/trainer/clients/{client_id:int}/dossier")
async def get_client_dossier_route(
    client_id: int,
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Get full client dossier: profile, tags, entries. Auth: trainer initData."""
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    return await get_full_client_dossier(session, trainer_id, client_id)


@router.post("/trainer/clients/{client_id:int}/dossier/profile")
async def update_client_dossier_profile_route(
    client_id: int,
    body: DossierProfileBody,
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Update client profile fields. Auth: trainer initData."""
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    return await upsert_client_dossier_profile(
        session, trainer_id, client_id,
        note=body.note,
        goals=body.goals,
        limitations=body.limitations,
        level=body.level,
        season_goal=body.season_goal,
    )


@router.get("/trainer/clients/{client_id:int}/dossier/entries")
async def list_client_entries_route(
    client_id: int,
    limit: int = Query(50, ge=1, le=100),
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """List timeline entries for a client. Auth: trainer initData."""
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    entries = await list_client_entries(session, trainer_id, client_id, limit=limit)
    return {"entries": entries}


@router.post("/trainer/clients/{client_id:int}/dossier/entries")
async def add_client_entry_route(
    client_id: int,
    body: DossierEntryBody,
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Add a timeline entry. Auth: trainer initData."""
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    try:
        entry = await add_client_entry(session, trainer_id, client_id, body.content)
        return {"entry": entry}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.delete("/trainer/clients/{client_id:int}/dossier/entries/{entry_id:int}")
async def delete_client_entry_route(
    client_id: int,
    entry_id: int,
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Delete a timeline entry. Auth: trainer initData."""
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    deleted = await delete_client_entry(session, trainer_id, entry_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Entry not found")
    return {"success": True}


@router.get("/trainer/clients/{client_id:int}/dossier/tags")
async def list_client_tags_route(
    client_id: int,
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """List tags for a client. Auth: trainer initData."""
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    tags = await list_client_tags(session, trainer_id, client_id)
    return {"tags": tags, "suggested": SUGGESTED_TAGS}


@router.post("/trainer/clients/{client_id:int}/dossier/tags")
async def add_client_tag_route(
    client_id: int,
    body: DossierTagBody,
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Add a tag to a client. Auth: trainer initData."""
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    try:
        tag = await add_client_tag(session, trainer_id, client_id, body.tag, body.category)
        if tag is None:
            raise HTTPException(status_code=409, detail="Tag already exists")
        return {"tag": tag}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.delete("/trainer/clients/{client_id:int}/dossier/tags/{tag_id:int}")
async def remove_client_tag_route(
    client_id: int,
    tag_id: int,
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Remove a tag from a client. Auth: trainer initData."""
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    deleted = await remove_client_tag(session, trainer_id, tag_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Tag not found")
    return {"success": True}


@router.post("/trainer/clients")
async def post_trainer_clients(
    body: TrainerCreateClientBody,
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """Create or get client by phone (no telegram_id) and attach to trainer CRM. Auth: trainer initData."""
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    try:
        if body.is_sandbox:
            # Sandbox path: ignore the user-supplied phone — we use a deterministic per-trainer
            # phantom so two trainers' demos never collide and a sandbox identity can never silently
            # become a real client (see ``sandbox_phone_for_trainer``).
            client_id = await get_or_create_sandbox_client_for_trainer(
                session,
                trainer_id,
                first_name=body.first_name or None,
                last_name=body.last_name or None,
            )
        else:
            client_id = await get_or_create_client_by_phone(
                session,
                body.phone,
                first_name=body.first_name,
                last_name=body.last_name or None,
                middle_name=body.middle_name or None,
                trainer_id=int(trainer_id),
            )
        await link_trainer_client_roster(session, trainer_id, client_id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    await session.commit()
    return {"client_id": client_id, "is_sandbox": bool(body.is_sandbox)}


@router.delete("/trainer/clients/{client_id}/sandbox")
async def delete_trainer_sandbox_client(
    client_id: int,
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """Hard-delete a sandbox client + every booking/slot it touched (FK cascade).

    Only works on rows where ``clients.is_sandbox = true`` AND every booking is sandbox — this
    guarantees the endpoint can never wipe a real CRM client even if a caller passes the wrong id.
    """
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    r = await session.execute(
        text("SELECT is_sandbox FROM clients WHERE id = :cid"),
        {"cid": int(client_id)},
    )
    row = r.fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Клиент не найден")
    if not bool(row[0]):
        raise HTTPException(status_code=403, detail="Удалить можно только тестового клиента")
    # Defence in depth: refuse if any non-sandbox booking touches this client (paranoid guard).
    r_real = await session.execute(
        text(
            "SELECT EXISTS(SELECT 1 FROM bookings WHERE client_id = :cid AND NOT is_sandbox)"
        ),
        {"cid": int(client_id)},
    )
    if bool(r_real.scalar()):
        raise HTTPException(status_code=409, detail="У клиента есть реальные записи — удаление запрещено")
    from src.application.client_trainer_edge_use_cases import (
        purge_client_trainer_hub_signals_on_roster_detach,
    )

    await purge_client_trainer_hub_signals_on_roster_detach(
        session, int(trainer_id), int(client_id)
    )
    # Free up slots that the sandbox bookings occupied (status='booked' → 'available') before delete.
    await session.execute(
        text(
            """
            UPDATE slots SET status = 'available'
            WHERE id IN (
                SELECT slot_id FROM bookings
                WHERE client_id = :cid AND is_sandbox AND slot_id IS NOT NULL
            )
            AND status = 'booked'
            """
        ),
        {"cid": int(client_id)},
    )
    await session.execute(
        text("DELETE FROM bookings WHERE client_id = :cid AND is_sandbox"),
        {"cid": int(client_id)},
    )
    await session.execute(
        text("DELETE FROM trainer_client_roster WHERE client_id = :cid AND trainer_id = :tid"),
        {"cid": int(client_id), "tid": trainer_id},
    )
    await session.execute(
        text("DELETE FROM clients WHERE id = :cid AND is_sandbox"),
        {"cid": int(client_id)},
    )
    await session.commit()
    return {"deleted": True}


@router.post("/trainer/booking")
async def post_trainer_booking(
    body: TrainerCreateBookingBody,
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """Create booking: trainer assigns client to slot (from schedule). Auth: trainer initData."""
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    if not await trainer_has_crm_access(session, trainer_id):
        raise HTTPException(status_code=403, detail=WEBAPP_DETAIL_SUBSCRIPTION_CRM_REQUIRED)
    notify_tid = _trainer_bot_notify_telegram_id(principal)
    slot = await get_slot(session, body.slot_id)
    booking_trainer_id = trainer_id
    if body.target_trainer_id is not None and int(body.target_trainer_id) != int(trainer_id):
        delegate_err = await assert_delegate_personal_slot_booking(
            session,
            actor_trainer_id=trainer_id,
            target_trainer_id=int(body.target_trainer_id),
            slot_id=body.slot_id,
            collective_slug=body.collective_slug,
        )
        if delegate_err == "not_delegate_admin":
            raise HTTPException(status_code=403, detail="Delegate booking requires studio admin")
        if delegate_err:
            raise HTTPException(status_code=400, detail=delegate_err)
        booking_trainer_id = int(body.target_trainer_id)
    if not slot or slot.get("trainer_id") != booking_trainer_id:
        raise HTTPException(status_code=400, detail="Slot not found or not available")
    st_raw = (slot.get("status") or "").strip().lower()
    cap_slot = max(1, int(slot.get("capacity") or 1))
    allow_ob = bool(body.allow_overbook) and cap_slot > 1
    if st_raw == "cancelled":
        raise HTTPException(status_code=400, detail="Slot not found or not available")
    # Group slots: status may be 'booked' while seats remain (sync semantics); allow both until create_booking checks capacity.
    if cap_slot > 1:
        if st_raw not in ("available", "booked"):
            raise HTTPException(status_code=400, detail="Slot not found or not available")
    elif st_raw != "available":
        if not (allow_ob and st_raw == "booked"):
            raise HTTPException(status_code=400, detail="Slot not found or not available")
    arena_id: int | None = body.arena_id
    if arena_id is not None:
        await _require_schedule_arena_link(session, booking_trainer_id, arena_id)
    try:
        booking_id, (first_booking_milestone, share_catalog_tip) = await create_booking(
            session,
            slot_id=body.slot_id,
            trainer_id=booking_trainer_id,
            client_id=body.client_id,
            service_id=body.service_id,
            client_comment=None,
            client_request_id=None,
            created_by_trainer=True,
            arena_id=arena_id,
            service_price_variant_id=body.service_price_variant_id,
            strict_service_price_variant=False,
            allow_overbook=allow_ob,
        )
    except ServiceOnlineFormatMismatch as e:
        detail = (
            "Онлайн-слот — только с онлайн-услугой."
            if e.code == "online_slot_needs_online_service"
            else "Онлайн-услуга — только с онлайн-слотом."
        )
        raise HTTPException(status_code=422, detail=detail) from e
    if not booking_id:
        detail_ru = await explain_trainer_booking_failure(
            session, booking_trainer_id, body.slot_id, body.service_id
        )
        raise HTTPException(status_code=400, detail=detail_ru)
    if not is_slot_end_in_past_local(slot.get("slot_date"), slot.get("end_time")):
        await generate_reminders_for_booking(session, booking_id)
    await _notify_client_trainer_booked_after_create(
        session,
        int(booking_id),
        is_sandbox=False,
        slot_date=slot.get("slot_date"),
        end_time=slot.get("end_time"),
    )
    await _send_trainer_post_booking_feedback(
        session=session,
        trainer_id=trainer_id,
        trainer_telegram_id=notify_tid,
        booking_id=int(booking_id),
        client_id=int(body.client_id),
        slot_date=(slot or {}).get("slot_date"),
        start_time=(slot or {}).get("start_time"),
        first_booking_milestone=first_booking_milestone,
        share_catalog_tip=share_catalog_tip,
    )
    return {
        "success": True,
        "booking_id": booking_id,
        "first_booking_milestone": first_booking_milestone,
        "share_catalog_tip": share_catalog_tip,
    }


class TrainerFirstStudentBody(BaseModel):
    """«Первые три ученика» (TASK-310): ученик + ближайшее окно одним запросом."""

    model_config = ConfigDict(extra="forbid")

    first_name: str = Field(min_length=1, max_length=64)
    last_name: str = Field(default="", max_length=64)
    #: По желанию: без номера клиент живёт только у этого тренера, бот привяжет личная ссылка.
    phone: str | None = None
    slot_id: int | None = Field(default=None, ge=1)
    #: Что за занятие. Не задано — услуга окна, иначе первая очная услуга тренера.
    service_id: int | None = Field(default=None, ge=1)
    weekly: bool = False

    @field_validator("phone", mode="before")
    @classmethod
    def _optional_phone(cls, v: object) -> str | None:
        return coerce_optional_phone_for_profile(v)

    @field_validator("first_name", "last_name", mode="before")
    @classmethod
    def _strip_names(cls, v: object) -> str:
        return "" if v is None else str(v).strip()


@router.get("/trainer/first-students")
async def get_trainer_first_students(
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """Карточка хаба «Добавьте учеников»: кто уже есть и какие окна предложить."""
    from src.application.trainer_first_students import first_students_state

    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    return await first_students_state(session, int(trainer_id))


class TrainerClientMatchBody(BaseModel):
    client_id: int
    other_client_id: int
    decision: str


@router.get("/trainer/client-matches")
async def get_trainer_client_matches(
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """«Похоже, это Анна из вашего списка»: open pairs with the same phone."""
    from src.application.trainer_client_matches import list_client_matches

    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    return {"matches": await list_client_matches(session, int(trainer_id))}


@router.post("/trainer/client-matches")
async def post_trainer_client_match(
    body: TrainerClientMatchBody,
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """Trainer's answer: ``same`` (merge), ``parent`` (child profile for the account), ``different``."""
    from src.application.trainer_client_matches import resolve_client_match

    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    try:
        result = await resolve_client_match(
            session, int(trainer_id), body.client_id, body.other_client_id, body.decision
        )
    except LookupError as e:
        raise HTTPException(status_code=404, detail="Уже решено — обновите главную.") from e
    except ValueError as e:
        if str(e) == "guardian_profile_limit_reached":
            raise HTTPException(
                status_code=409, detail="У этого аккаунта уже максимум профилей детей."
            ) from e
        raise HTTPException(status_code=422, detail="Неизвестный ответ.") from e
    await session.commit()
    return result


@router.post("/trainer/first-students")
async def post_trainer_first_student(
    body: TrainerFirstStudentBody,
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """Добавить своего ученика и сразу поставить его в окно своей недели.

    Клиент сохраняется первым и отдельно: если окно успели занять, ученик всё равно остаётся
    в CRM, а ответ говорит, что не получилось. Запись и «каждую неделю» — те же маршруты,
    что у расписания: напоминания, уведомления и откат закрепления у них уже свои.
    """
    from src.application.trainer_first_students import (
        create_client_without_phone,
        first_students_state,
        list_trainer_services,
    )

    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    if body.service_id is not None:
        own = {s["service_id"] for s in await list_trainer_services(session, int(trainer_id))}
        if int(body.service_id) not in own:
            raise HTTPException(status_code=400, detail="Такой услуги нет в вашем профиле.")
    try:
        if body.phone:
            client_id = await get_or_create_client_by_phone(
                session,
                body.phone,
                first_name=body.first_name,
                last_name=body.last_name or None,
                trainer_id=int(trainer_id),
            )
        else:
            client_id = await create_client_without_phone(
                session, first_name=body.first_name, last_name=body.last_name or None
            )
        await link_trainer_client_roster(session, trainer_id, client_id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    await session.commit()

    booking_id: int | None = None
    booked_label: str | None = None
    weekly_set = False
    warning: str | None = None
    if body.slot_id is not None:
        slot = await get_slot(session, int(body.slot_id))
        service_id = body.service_id or (slot or {}).get("service_id")
        if service_id is None:
            r_svc = await session.execute(
                text(
                    """
                    SELECT ts.service_id FROM trainer_services ts
                    JOIN services s ON s.id = ts.service_id
                    WHERE ts.trainer_id = :tid
                    ORDER BY COALESCE(ts.is_online, false), s.sort_order, s.id
                    LIMIT 1
                    """
                ),
                {"tid": trainer_id},
            )
            service_id = r_svc.scalar()
        if service_id is None:
            warning = "Ученик добавлен. Чтобы записать его, добавьте услугу в профиле."
        else:
            try:
                booked = await post_trainer_booking(
                    TrainerCreateBookingBody(
                        slot_id=int(body.slot_id), client_id=int(client_id), service_id=int(service_id)
                    ),
                    principal=principal,
                    session=session,
                )
                booking_id = int(booked["booking_id"])
            except HTTPException as e:
                await session.rollback()
                warning = f"Ученик добавлен, но записать не получилось: {e.detail}"
        if booking_id is not None and slot:
            from src.application.trainer_first_students import local_today, slot_label

            booked_label = slot_label(slot["slot_date"], slot["start_time"], today=local_today())
            if body.weekly:
                in_this_week = slot["slot_date"] < this_week_monday() + timedelta(days=7)
                try:
                    await post_trainer_client_recurring_from_booking(
                        int(client_id),
                        TrainerClientRecurringFromBookingBody(
                            booking_id=booking_id,
                            first_week="this_week" if in_this_week else "next_week",
                        ),
                        principal=principal,
                        session=session,
                    )
                    weekly_set = True
                except HTTPException as e:
                    await session.rollback()
                    warning = f"Записали на {booked_label}, но «каждую неделю» не сохранилось: {e.detail}"
    state = await first_students_state(session, int(trainer_id))
    return {
        "client_id": int(client_id),
        "booking_id": booking_id,
        "booked_label": booked_label,
        "weekly": weekly_set,
        "warning": warning,
        "state": state,
    }


@router.post("/trainer/booking/quick")
async def post_trainer_booking_quick(
    body: TrainerQuickBookingBody,
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """Create individual slot at date/hour if needed, then booking. Requires CRM (same as creating slots)."""
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    if not await trainer_has_crm_access(session, trainer_id):
        raise HTTPException(status_code=403, detail=WEBAPP_DETAIL_SUBSCRIPTION_CRM_REQUIRED)
    notify_tid = _trainer_bot_notify_telegram_id(principal)
    try:
        slot_date = date.fromisoformat(body.slot_date)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid slot_date") from None
    if body.start_time is not None and str(body.start_time).strip():
        try:
            start_minutes = next(iter(_hhmm_strings_to_minutes([body.start_time.strip()])))
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e)) from e
    elif body.start_hour is not None:
        start_minutes = int(body.start_hour) * 60
    else:
        raise HTTPException(status_code=400, detail="Укажите время начала (start_time или start_hour).")

    # Sandbox identity invariant: a sandbox booking can only target a sandbox client and vice versa.
    # Without this guard a real client could end up with a sandbox booking (or a sandbox client with a
    # real booking) — both cases would leak the demo identity into rhythm hints, stats, and reminders.
    r_sb = await session.execute(
        text("SELECT is_sandbox FROM clients WHERE id = :cid"),
        {"cid": int(body.client_id)},
    )
    row_sb = r_sb.fetchone()
    if not row_sb:
        raise HTTPException(status_code=400, detail="Клиент не найден")
    client_is_sandbox = bool(row_sb[0])
    if client_is_sandbox != bool(body.is_sandbox):
        raise HTTPException(
            status_code=400,
            detail="Sandbox-запись возможна только на тестового клиента",
        )

    # Reschedule: resolve the old slot's date/time up front (for "было → стало" copy) and
    # confirm the source booking is still ours to cancel, before creating the new one.
    reschedule_source_id: int | None = None
    old_slot_date = None
    old_start_time = None
    if body.reschedule_source_booking_id is not None:
        r_old = await session.execute(
            text(
                """
                SELECT s.slot_date, s.start_time
                FROM bookings b
                JOIN slots s ON s.id = b.slot_id
                WHERE b.id = :bid AND b.trainer_id = :tid AND b.status IN ('pending', 'confirmed')
                """
            ),
            {"bid": int(body.reschedule_source_booking_id), "tid": trainer_id},
        )
        row_old = r_old.fetchone()
        if not row_old:
            raise HTTPException(
                status_code=400,
                detail="Исходная запись для переноса не найдена — возможно, она уже отменена.",
            )
        reschedule_source_id = int(body.reschedule_source_booking_id)
        old_slot_date, old_start_time = row_old[0], row_old[1]

    try:
        result = await create_trainer_quick_booking(
            session,
            trainer_id=trainer_id,
            slot_date=slot_date,
            start_minutes=start_minutes,
            duration_minutes=body.duration_minutes,
            client_id=body.client_id,
            service_id=body.service_id,
            arena_id=body.arena_id,
            service_price_variant_id=body.service_price_variant_id,
            is_sandbox=bool(body.is_sandbox),
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except ServicePriceVariantRequired:
        await session.rollback()
        raise HTTPException(
            status_code=400,
            detail="Выберите категорию цены (тариф) для этой услуги.",
        ) from None
    except ServiceOnlineFormatMismatch as e:
        await session.rollback()
        detail = (
            "Онлайн-слот — только с онлайн-услугой."
            if e.code == "online_slot_needs_online_service"
            else "Онлайн-услуга — только с онлайн-слотом."
        )
        raise HTTPException(status_code=422, detail=detail) from e
    if result is None:
        raise HTTPException(status_code=400, detail="Не удалось создать запись")
    booking_id, slot_id, first_booking_milestone, share_catalog_tip = result
    slot = await get_slot(session, slot_id)
    if not body.is_sandbox:
        if slot and not is_slot_end_in_past_local(slot.get("slot_date"), slot.get("end_time")):
            await generate_reminders_for_booking(session, booking_id)

    if reschedule_source_id is not None:
        # notify_client=False: the old booking's cancellation is folded into the single
        # reschedule push below, so the generic «Запись отменена тренером» push never queues.
        await cancel_booking(session, reschedule_source_id, trainer_id, notify_client=False)
        settings_resched = Settings()
        client_bot_resched = Bot(
            token=settings_resched.telegram_bot_token_client,
            default=DefaultBotProperties(parse_mode=ParseMode.HTML),
        )
        try:
            await try_send_client_booking_reschedule_push(
                session,
                client_bot_resched,
                int(booking_id),
                old_slot_date=old_slot_date,
                old_start_time=old_start_time,
                webapp_base_url=settings_resched.webapp_base_url,
            )
        finally:
            await client_bot_resched.session.close()
        await _send_trainer_reschedule_feedback(
            session=session,
            trainer_id=trainer_id,
            trainer_telegram_id=notify_tid,
            booking_id=int(booking_id),
            client_id=int(body.client_id),
            slot_date=(slot or {}).get("slot_date"),
            start_time=(slot or {}).get("start_time"),
            old_slot_date=old_slot_date,
            old_start_time=old_start_time,
        )
    else:
        await _notify_client_trainer_booked_after_create(
            session,
            int(booking_id),
            is_sandbox=bool(body.is_sandbox),
            slot_date=(slot or {}).get("slot_date"),
            end_time=(slot or {}).get("end_time"),
        )
        # Sandbox: no client reminders; trainer still gets the same first-booking celebration when applicable.
        await _send_trainer_post_booking_feedback(
            session=session,
            trainer_id=trainer_id,
            trainer_telegram_id=notify_tid,
            booking_id=int(booking_id),
            client_id=int(body.client_id),
            slot_date=(slot or {}).get("slot_date"),
            start_time=(slot or {}).get("start_time"),
            first_booking_milestone=first_booking_milestone,
            share_catalog_tip=share_catalog_tip,
            is_sandbox=bool(body.is_sandbox),
        )
    return {
        "success": True,
        "booking_id": booking_id,
        "slot_id": slot_id,
        "first_booking_milestone": first_booking_milestone,
        "share_catalog_tip": share_catalog_tip,
    }


@router.post("/trainer/bookings/{booking_id:int}/make_regular")
async def post_trainer_booking_make_regular(
    booking_id: int,
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    booking = await get_booking_with_slot(session, booking_id, trainer_id)
    if not booking:
        raise HTTPException(status_code=404, detail="Booking not found")
    await _require_trainer_service_for_recurring_materialization(session, trainer_id)
    recurring_id = await create_recurring_client_slot(
        session, trainer_id, booking["client_id"],
        booking["slot_date"].weekday(), booking["start_time"], booking["end_time"],
    )
    materialized = 0
    settings = Settings()
    hw = int(settings.recurring_materialization_horizon_weeks)
    if recurring_id:
        maintained = await maintain_recurring_horizon(
            session,
            trainer_id,
            horizon_weeks=hw,
            recurring_ids=[recurring_id],
        )
        materialized = int(maintained.get("created") or 0)
        await _rollback_recurring_unless_full_materialization(
            session,
            trainer_id,
            recurring_id,
            materialized=materialized,
            horizon_weeks=hw,
        )
    return {"success": True, "recurring_id": recurring_id, "materialized_bookings": materialized}


@router.post("/trainer/recurring/{recurring_id:int}/remove")
async def post_trainer_recurring_remove(
    recurring_id: int,
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    ok, removed_fwd = await cancel_recurring_client_slot(session, trainer_id, recurring_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Recurring not found")
    return {"success": True, "removed_forward_bookings": removed_fwd}


# --- Trainer client requests Mini App (list, respond, decline, remind, book client) ---


def _format_certificate_amount_label_ru(amount_cents: int | None) -> str:
    """Short label for trainer UI: fixed nominal vs «any amount» certificate products."""
    if amount_cents is None:
        return "Любая сумма"
    v = int(amount_cents) / 100
    s = f"{v:.2f}".rstrip("0").rstrip(".")
    return f"{s} {BYR_SIGN}"


async def _enrich_trainer_request_certificate_products(
    session: AsyncSession, trainer_id: int, items: list[dict],
) -> None:
    """Fill certificate_product_name + certificate_amount_label for certificate order requests."""
    cache: dict[int, dict | None] = {}

    async def _prod(pid: int) -> dict | None:
        if pid not in cache:
            cache[pid] = await get_certificate_product(session, pid, trainer_id)
        return cache[pid]

    for it in items:
        if it.get("request_subtype") != "certificate_product_order":
            continue
        raw_pid = it.get("certificate_product_id")
        if raw_pid is None:
            continue
        try:
            pid = int(raw_pid)
        except (TypeError, ValueError):
            continue
        product = await _prod(pid)
        if product:
            name = (product.get("name") or "").strip()
            it["certificate_product_name"] = name or "Подарочный сертификат"
            fixed = product.get("amount_cents")
            req_cents = it.get("cert_requested_nominal_cents")
            if fixed is None and req_cents is not None:
                it["certificate_amount_label"] = _format_certificate_amount_label_ru(int(req_cents))
            elif fixed is None:
                it["certificate_amount_label"] = "Любая сумма (клиент не указал — старая заявка)"
            else:
                it["certificate_amount_label"] = _format_certificate_amount_label_ru(fixed)
        else:
            it["certificate_product_name"] = "Сертификат (продукт недоступен)"
            it["certificate_amount_label"] = "—"


async def _enrich_trainer_pass_order_active_pass(
    session: AsyncSession, trainer_id: int, items: list[dict],
) -> None:
    """Tell the trainer a pass order arrived while the client already has an active pass."""
    from src.application.pass_product_use_cases import client_ids_with_active_pass

    client_ids = [
        int(it["client_id"])
        for it in items
        if it.get("request_subtype") == "pass_product_order" and it.get("client_id")
    ]
    if not client_ids:
        return
    active = await client_ids_with_active_pass(session, trainer_id, client_ids)
    for it in items:
        if it.get("request_subtype") != "pass_product_order":
            continue
        cid = it.get("client_id")
        it["client_has_active_pass"] = cid is not None and int(cid) in active


def _serialize_trainer_request(req: dict) -> dict:
    """Request dict to JSON-safe for trainer requests list/detail."""
    created_at = req.get("created_at")
    if hasattr(created_at, "isoformat"):
        created_at = created_at.isoformat()
    elif created_at is not None:
        created_at = str(created_at)
    comment_raw = req.get("comment")
    _cpid_marked, comment_body_collective = split_collective_pass_order_comment(comment_raw)
    if _cpid_marked is not None:
        return {
            "id": req["id"],
            "city_id": req["city_id"],
            "service_id": req["service_id"],
            "comment": comment_raw,
            "comment_body": comment_body_collective,
            "created_at": created_at,
            "city_name": req.get("city_name"),
            "service_name": req.get("service_name"),
            "is_personalized": bool(req.get("is_personalized")),
            "has_responded": bool(req.get("has_responded")),
            "remind_slots_pending": bool(req.get("remind_slots_pending")),
            "client_id": req.get("client_id"),
            "client_telegram_id": req.get("client_telegram_id"),
            "client_telegram_username": (req.get("client_telegram_username") or "").strip() or None,
            "client_first_name": req.get("client_first_name"),
            "client_last_name": req.get("client_last_name"),
            "request_subtype": "collective_pass_product_order",
            "pass_product_id": None,
            "collective_pass_product_id": _cpid_marked,
            "certificate_product_id": None,
            "cert_recipient_email": None,
            "cert_recipient_name": None,
            "cert_purchased_by_name": None,
        }
    _pid_marked, comment_body_pass = split_pass_order_comment(comment_raw)
    if _pid_marked is not None:
        return {
            "id": req["id"],
            "city_id": req["city_id"],
            "service_id": req["service_id"],
            "comment": comment_raw,
            "comment_body": comment_body_pass,
            "created_at": created_at,
            "city_name": req.get("city_name"),
            "service_name": req.get("service_name"),
            "is_personalized": bool(req.get("is_personalized")),
            "has_responded": bool(req.get("has_responded")),
            "remind_slots_pending": bool(req.get("remind_slots_pending")),
            "client_id": req.get("client_id"),
            "client_telegram_id": req.get("client_telegram_id"),
            "client_telegram_username": (req.get("client_telegram_username") or "").strip() or None,
            "client_first_name": req.get("client_first_name"),
            "client_last_name": req.get("client_last_name"),
            "request_subtype": "pass_product_order",
            "pass_product_id": _pid_marked,
            "collective_pass_product_id": None,
            "certificate_product_id": None,
            "cert_recipient_email": None,
            "cert_recipient_name": None,
            "cert_purchased_by_name": None,
        }
    _cid_marked, cert_meta, comment_body_cert = split_cert_order_comment(comment_raw)
    if _cid_marked is not None:
        _req_nom = cert_meta.get("requested_nominal_cents")
        _req_nom_int: int | None
        try:
            _req_nom_int = int(_req_nom) if _req_nom is not None else None
        except (TypeError, ValueError):
            _req_nom_int = None
        return {
            "id": req["id"],
            "city_id": req["city_id"],
            "service_id": req["service_id"],
            "comment": comment_raw,
            "comment_body": comment_body_cert,
            "created_at": created_at,
            "city_name": req.get("city_name"),
            "service_name": req.get("service_name"),
            "is_personalized": bool(req.get("is_personalized")),
            "has_responded": bool(req.get("has_responded")),
            "remind_slots_pending": bool(req.get("remind_slots_pending")),
            "client_id": req.get("client_id"),
            "client_telegram_id": req.get("client_telegram_id"),
            "client_telegram_username": (req.get("client_telegram_username") or "").strip() or None,
            "client_first_name": req.get("client_first_name"),
            "client_last_name": req.get("client_last_name"),
            "request_subtype": "certificate_product_order",
            "pass_product_id": None,
            "collective_pass_product_id": None,
            "certificate_product_id": _cid_marked,
            "cert_recipient_email": cert_meta.get("recipient_email"),
            "cert_recipient_name": cert_meta.get("recipient_name"),
            "cert_purchased_by_name": cert_meta.get("purchased_by_name"),
            "cert_requested_nominal_cents": _req_nom_int,
        }
    return {
        "id": req["id"],
        "city_id": req["city_id"],
        "service_id": req["service_id"],
        "comment": comment_raw,
        "comment_body": (comment_raw or "").strip() or None,
        "created_at": created_at,
        "city_name": req.get("city_name"),
        "service_name": req.get("service_name"),
        "is_personalized": bool(req.get("is_personalized")),
        "has_responded": bool(req.get("has_responded")),
        "remind_slots_pending": bool(req.get("remind_slots_pending")),
        "client_id": req.get("client_id"),
        "client_telegram_id": req.get("client_telegram_id"),
        "client_telegram_username": (req.get("client_telegram_username") or "").strip() or None,
        "client_first_name": req.get("client_first_name"),
        "client_last_name": req.get("client_last_name"),
        "request_subtype": None,
        "pass_product_id": None,
        "collective_pass_product_id": None,
        "certificate_product_id": None,
        "cert_recipient_email": None,
        "cert_recipient_name": None,
        "cert_purchased_by_name": None,
    }


def _quick_setup_specialist_roles(profile: dict[str, Any] | None) -> list[str]:
    from src.shared.specialist_roles import specialist_roles_from_storage

    if not profile:
        return []
    return specialist_roles_from_storage(
        profile.get("specialist_roles"),
        profile.get("specialist_role"),
    )


@router.get("/trainer/onboarding/quick-setup")
async def get_trainer_onboarding_quick_setup(
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """
    Everything the first-run screen needs, in one call: who the trainer is, the sports they can
    pick, and a pre-filled week to confirm.

    Returns ``already_done`` when the trainer already has a weekly template, so re-opening the
    link lands on the share step instead of re-asking a question they answered.
    """
    from src.application.site_trainers import trainer_photo_url
    from src.application.trainer_quick_setup_use_cases import (
        DEFAULT_SESSION_DURATION_MINUTES,
        suggested_week,
    )
    from src.shared.specialist_roles import SUGGESTED_ROLES
    from src.shared.venue_types import (
        TRAINER_VENUE_TYPE_KEYS,
        normalize_venue_type,
        venue_type_chip,
        venue_type_options,
    )

    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    await ensure_trainer_welcome_trial(session, trainer_id)

    # Свои услуги тренера видны только ему: is_public=false держит их вне общего
    # фильтра каталога, но в его собственной анкете они обязаны быть — иначе он не
    # увидит того, что сам же добавил, и добавит второй раз.
    r_svc = await session.execute(
        text(
            """
            SELECT id, name, is_public, created_by_trainer_id
            FROM services
            WHERE is_public OR created_by_trainer_id = :tid
            ORDER BY sort_order, name
            """
        ),
        {"tid": trainer_id},
    )
    services = [
        {
            "id": int(row[0]),
            "name": row[1],
            "is_custom": not bool(row[2]),
            "allows_online": row[3] is not None,
        }
        for row in r_svc.fetchall()
    ]

    r_mine = await session.execute(
        text(
            "SELECT service_id, COALESCE(is_online, false) "
            "FROM trainer_services WHERE trainer_id = :tid"
        ),
        {"tid": trainer_id},
    )
    selected_rows = r_mine.fetchall()
    selected = [int(row[0]) for row in selected_rows]
    selected_service_formats = [
        {"service_id": int(row[0]), "is_online": bool(row[1])} for row in selected_rows
    ]

    # capacity = 1: individual template rows only — quick-setup never writes group rows, and a
    # group row's hour bucket leaking into this grid would confuse the onboarding picker. Group
    # rows are also never deleted by the save that follows (``only_capacity_one``).
    #
    # Full precision on purpose: reading the hour and dropping the minutes turned a 13:25 slot
    # into 13:00 the moment the trainer re-opened this screen and pressed «Сохранить».
    r_tpl = await session.execute(
        text(
            """
            SELECT day_of_week, start_time, duration_minutes, arena_id
            FROM trainer_schedule_templates
            WHERE trainer_id = :tid AND capacity = 1
            ORDER BY day_of_week, start_time
            """
        ),
        {"tid": trainer_id},
    )
    existing_slots: dict[int, list[dict[str, Any]]] = {}
    existing: dict[int, list[int]] = {}
    existing_day_arena: dict[int, int] = {}
    for row in r_tpl.fetchall():
        dow = int(row[0])
        start_minute = int(row[1].hour) * 60 + int(row[1].minute)
        arena_id = int(row[3]) if row[3] is not None else None
        existing_slots.setdefault(dow, []).append(
            {
                "start_minute": start_minute,
                "duration_minutes": int(row[2]),
                "arena_id": arena_id,
            }
        )
        # ``hours`` / ``arena_id`` below are the legacy shape, kept one release so a Mini App
        # still running the previous script keeps rendering a week instead of an empty grid.
        # Lossy by nature — that is why the client prefers ``slots``.
        existing.setdefault(dow, []).append(start_minute // 60)
        if arena_id is not None and dow not in existing_day_arena:
            existing_day_arena[dow] = arena_id

    # Candidate arenas for the picker, each with city_id + grid so the Mini App can scope by
    # the city the trainer just picked (DEC-009) and still lock hour labels / duration.
    r_cities = await session.execute(
        text(
            """
            SELECT id, name, is_active
            FROM cities
            WHERE is_active = true OR created_by_trainer_id = :tid
            ORDER BY sort_order, name, id
            """
        ),
        {"tid": trainer_id},
    )
    cities = [
        {"id": int(row[0]), "name": row[1], "is_active": bool(row[2])}
        for row in r_cities.fetchall()
    ]

    r_arenas = await session.execute(
        text(
            """
            SELECT a.id, a.name, a.address, a.city_id, c.name AS city_name,
                   COALESCE(p.grid_kind, 'quarter_15') AS grid_kind,
                   COALESCE(p.minute_offset, 0) AS minute_offset,
                   COALESCE(p.hour_start, 6) AS hour_start,
                   COALESCE(p.hour_end, 23) AS hour_end,
                   p.slot_duration_minutes,
                   a.is_confirmed, a.venue_type
            FROM arenas a
            JOIN cities c ON c.id = a.city_id
              AND (c.is_active = true OR c.created_by_trainer_id = :tid)
            LEFT JOIN arena_schedule_presets p ON p.arena_id = a.id
            WHERE a.is_active = true
              -- Магазин и школа — не место работы тренера (TASK-146, PDEC-028).
              AND a.venue_type = ANY(:trainer_venue_types)
              -- Зимние катки и коробки тренеру пока не предлагаются, кроме уже привязанных.
              AND (
                a.venue_type <> 'outdoor'
                OR a.id IN (SELECT ta.arena_id FROM trainer_arenas ta WHERE ta.trainer_id = :tid)
              )
            ORDER BY c.sort_order, c.name, a.sort_order, a.name
            """
        ),
        {"tid": trainer_id, "trainer_venue_types": list(TRAINER_VENUE_TYPE_KEYS)},
    )
    arenas = [
        {
            "id": int(row[0]),
            "name": row[1],
            "address": row[2] or "",
            "city_id": int(row[3]),
            "city_name": row[4],
            "grid_kind": row[5],
            "minute_offset": int(row[6]),
            "hour_start": int(row[7]),
            "hour_end": int(row[8]),
            "fixed_duration_minutes": int(row[9]) if row[9] is not None else None,
            "is_confirmed": bool(row[10]),
            "venue_type": normalize_venue_type(row[11]),
            "venue_chip": venue_type_chip(row[11]),
        }
        for row in r_arenas.fetchall()
    ]
    from src.application.arena_media import attach_arena_media_payloads, public_arena_thumb_url

    await attach_arena_media_payloads(session, arenas)
    for arena_row in arenas:
        arena_row["thumb_url"] = public_arena_thumb_url(arena_row.get("hero"))
        arena_row.pop("hero", None)
        arena_row.pop("gallery", None)

    r_linked = await session.execute(
        text("SELECT arena_id FROM trainer_arenas WHERE trainer_id = :tid"),
        {"tid": trainer_id},
    )
    linked_arena_ids = [int(row[0]) for row in r_linked.fetchall()]

    trainer = await get_trainer(session, trainer_id) or {}
    profile = trainer.get("profile") if isinstance(trainer.get("profile"), dict) else {}
    first_name = (profile.get("first_name") or "").strip()
    last_name = (profile.get("last_name") or "").strip()
    city_id = int(profile["city_id"]) if profile.get("city_id") is not None else None
    distinct_arenas_in_week = {
        s["arena_id"]
        for rows in existing_slots.values()
        for s in rows
        if s["arena_id"] is not None
    }

    return {
        "trainer_id": trainer_id,
        "first_name": first_name,
        # Имя, фамилия и фото — для мини-карточки «как увидит ученик» над шагами онбординга.
        "last_name": last_name,
        "photo_url": trainer_photo_url(trainer),
        "services": services,
        "selected_service_ids": selected,
        "selected_services": selected_service_formats,
        "week": (
            [
                {
                    "day_of_week": d,
                    "hours": sorted(set(existing.get(d, []))),
                    "arena_id": existing_day_arena.get(d),
                    "slots": existing_slots[d],
                }
                for d in sorted(existing_slots)
            ]
            if existing_slots
            else [{**row, "arena_id": None, "slots": []} for row in suggested_week()]
        ),
        "week_is_suggestion": not existing,
        "already_done": bool(existing),
        "duration_minutes": (
            profile.get("session_duration_minutes") or DEFAULT_SESSION_DURATION_MINUTES
        ),
        "cities": cities,
        "city_id": city_id,
        "arenas": arenas,
        "linked_arena_ids": linked_arena_ids,
        "primary_arena_id": trainer.get("primary_arena_id"),
        # Initial UI mode when re-opening: derived from what is actually saved, never stored
        # separately — «несколько площадок» is exactly «more than one distinct arena in the week».
        "multi_arena": len(distinct_arenas_in_week) > 1,
        # Кем себя называет специалист. NULL (ещё не спрашивали) отдаём как есть,
        # чтобы экран мог не подсвечивать ни один чип вместо ложного «Тренер».
        "specialist_role": profile.get("specialist_role"),
        "specialist_roles": _quick_setup_specialist_roles(profile),
        "specialist_role_suggestions": list(SUGGESTED_ROLES),
        "online_enabled": bool(profile.get("online_enabled")),
        "venue_types": venue_type_options(),
    }


class TrainerOnboardingCityBody(BaseModel):
    name: str = Field(..., min_length=1, max_length=128)


@router.post("/trainer/onboarding/city")
async def post_trainer_onboarding_city(
    body: TrainerOnboardingCityBody,
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """Предложить город, которого нет в каталоге (TASK-170). ``is_active=false`` до модерации."""
    from src.application.trainer_city_create_use_cases import create_trainer_city

    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    await ensure_trainer_welcome_trial(session, trainer_id)
    if not await trainer_has_crm_access(session, trainer_id):
        raise HTTPException(status_code=403, detail=WEBAPP_DETAIL_SUBSCRIPTION_CRM_REQUIRED)
    try:
        result = await create_trainer_city(session, trainer_id, name=body.name)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return result


class QuickSetupServiceFormatItem(BaseModel):
    service_id: int = Field(..., ge=1)
    is_online: bool = False


class QuickSetupCustomServiceItem(BaseModel):
    name: str = Field(..., min_length=1, max_length=128)
    is_online: bool = False


class TrainerQuickSetupBody(BaseModel):
    """First-run payload: what the trainer coaches, where (optional city), and when."""

    service_ids: list[int] = Field(default_factory=list)
    services: list[QuickSetupServiceFormatItem] = Field(
        default_factory=list,
        description="Selected catalog services with per-offer online/offline format.",
    )
    days: list[dict[str, Any]] = Field(default_factory=list)
    duration_minutes: int = Field(default=60, ge=15, le=480)
    city_id: int | None = Field(default=None, ge=1)
    specialist_role: str | None = Field(
        default=None,
        description="Legacy: одна роль. Используйте specialist_roles.",
    )
    specialist_roles: list[str] | None = Field(
        default=None,
        description="Кем специалист себя называет (несколько чипов). Пустой список — сброс.",
    )
    online_enabled: bool | None = Field(
        default=None,
        description="Deprecated: online is derived from services.is_online; ignored on write.",
    )
    custom_service_names: list[str] = Field(
        default_factory=list,
        max_length=MAX_CUSTOM_SERVICES_PER_TRAINER,
        description="Legacy: names only (offline). Prefer custom_services.",
    )
    custom_services: list[QuickSetupCustomServiceItem] = Field(
        default_factory=list,
        max_length=MAX_CUSTOM_SERVICES_PER_TRAINER,
        description="Custom services with online/offline format.",
    )


@router.post("/trainer/onboarding/quick-setup")
async def post_trainer_onboarding_quick_setup(
    body: TrainerQuickSetupBody,
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """
    The entire first run in one request: services + defaults + weekly template + two weeks of slots,
    and the invite link to hand to a client.

    This is the only write the onboarding makes. Not one DB transaction — see
    ``run_trainer_quick_setup``'s docstring for what that means on partial failure — but every
    write it performs is a per-day/per-week replace, so retrying this same request after a 400
    is always safe and self-heals whatever was left half-done.
    """
    from src.application.trainer_custom_service_use_cases import (
        CustomServiceError,
        add_trainer_custom_service,
    )
    from src.application.trainer_quick_setup_use_cases import (
        QuickSetupError,
        parse_quick_setup_days,
        run_trainer_quick_setup,
    )
    from src.infrastructure.repositories.trainer_repository import TrainerRepository
    from src.shared.specialist_roles import (
        InvalidSpecialistRoleError,
        SUGGESTED_ROLES,
        TooManySpecialistRolesError,
        normalize_specialist_role,
        normalize_specialist_roles,
        specialist_roles_join,
    )

    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    await ensure_trainer_welcome_trial(session, trainer_id)
    if not await trainer_has_crm_access(session, trainer_id):
        raise HTTPException(status_code=403, detail=WEBAPP_DETAIL_SUBSCRIPTION_CRM_REQUIRED)

    # Свои услуги создаём до основного сохранения: их id должны попасть в тот же
    # набор service_ids, иначе тренер увидит «сохранено», а вписанная услуга
    # останется неприкреплённой и пропадёт с экрана при следующем открытии.
    custom_services: list[dict[str, Any]] = []
    online_by_service_id: dict[int, bool] = {
        int(item.service_id): bool(item.is_online) for item in body.services
    }
    try:
        for item in body.custom_services:
            custom_services.append(
                await add_trainer_custom_service(
                    session, trainer_id, item.name, is_online=bool(item.is_online)
                )
            )
        # Legacy names-only list (offline). Skip names already covered by custom_services.
        covered = {str(cs.get("name") or "").casefold() for cs in custom_services}
        for raw_name in body.custom_service_names:
            if str(raw_name or "").casefold() in covered:
                continue
            custom_services.append(
                await add_trainer_custom_service(session, trainer_id, raw_name, is_online=False)
            )
    except CustomServiceError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e

    service_ids = [int(s) for s in body.service_ids]
    service_ids.extend(int(item.service_id) for item in body.services)
    service_ids.extend(int(cs["service_id"]) for cs in custom_services)
    for cs in custom_services:
        online_by_service_id[int(cs["service_id"])] = bool(cs.get("is_online"))

    try:
        if body.specialist_roles is not None or body.specialist_role is not None:
            roles: list[str] | None = None
            role_display: str | None = None
            if body.specialist_roles is not None:
                roles = normalize_specialist_roles(body.specialist_roles)
                role_display = specialist_roles_join(roles)
            elif body.specialist_role is not None:
                single = normalize_specialist_role(body.specialist_role)
                roles = [single] if single else []
                role_display = specialist_roles_join(roles)
            repo = TrainerRepository(session)
            await repo.ensure_trainer_profile_row(trainer_id)
            await repo.update_profile(
                trainer_id,
                specialist_roles=roles if roles is not None else None,
                specialist_role=role_display,
            )
            await session.commit()
            if roles:
                from src.application.admin_custom_specialist_role_notify import (
                    notify_admins_new_custom_specialist_role,
                )

                suggested_cf = {r.casefold() for r in SUGGESTED_ROLES}
                for role_label in roles:
                    if role_label.casefold() in suggested_cf:
                        continue
                    try:
                        await notify_admins_new_custom_specialist_role(
                            role=role_label, trainer_id=int(trainer_id)
                        )
                    except Exception:  # noqa: BLE001
                        pass
    except (InvalidSpecialistRoleError, TooManySpecialistRolesError) as e:
        raise HTTPException(status_code=400, detail=str(e)) from e

    try:
        days = parse_quick_setup_days(body.days)
        result = await run_trainer_quick_setup(
            session,
            trainer_id,
            service_ids=sorted(set(service_ids)),
            days=days,
            duration_minutes=int(body.duration_minutes),
            city_id=int(body.city_id) if body.city_id is not None else None,
        )
        if online_by_service_id:
            from src.application.trainer_use_cases import (
                platform_service_ids,
                sync_trainer_online_enabled_from_services,
            )

            blocked = await platform_service_ids(session, list(online_by_service_id))
            for sid in blocked:
                online_by_service_id[int(sid)] = False
            for sid, is_on in online_by_service_id.items():
                await session.execute(
                    text(
                        """
                        UPDATE trainer_services
                        SET is_online = :is_online
                        WHERE trainer_id = :tid AND service_id = :sid
                        """
                    ),
                    {"tid": trainer_id, "sid": int(sid), "is_online": bool(is_on)},
                )

            await sync_trainer_online_enabled_from_services(session, trainer_id)
            await session.commit()
    except QuickSetupError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e

    settings = Settings()
    link, share_text = None, None
    if settings.client_bot_username:
        from src.application.site_trainer_page import trainer_invite_link

        link, err = await trainer_invite_link(session, int(trainer_id))
        if err:
            link = None
        if link:
            share_text = msg.TRAINER_INVITE_PLAIN_CLIENT_NO_CATALOG.format(deep_link=link)

    share_body = share_body_for_native_share_dialog(share_text, link) if link and share_text else None
    return {
        "ok": True,
        "slots_created": result.slots_created,
        "open_slots_ahead": result.open_slots_ahead,
        "days_with_slots": result.days_with_slots,
        "duration_minutes": result.duration_minutes,
        "custom_services": custom_services,
        "link": link,
        "share_text": share_text,
        "share_body": share_body,
    }


@router.get("/trainer/onboarding/moderation-readiness")
async def webapp_trainer_moderation_readiness(
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """Submission + full-profile completeness for Mini App (same dict as embedded profile moderation_readiness)."""
    trainer_id = await get_trainer_id_linked_any_status_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail="Telegram not linked to a trainer")
    data = await get_trainer_moderation_readiness(session, trainer_id)
    if not data:
        raise HTTPException(status_code=404, detail="Trainer not found")
    return data


@router.get("/trainer/onboarding/checklist")
async def webapp_trainer_onboarding_checklist(
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """Profile / slots / optional booking flag for the «Первые шаги» strip (trainer hub Mini App)."""
    trainer_id = await get_trainer_id_linked_any_status_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail="Telegram not linked to a trainer")
    data = await get_trainer_onboarding_checklist(session, trainer_id)
    if not data:
        raise HTTPException(status_code=404, detail="Trainer not found")
    from src.application.trainer_hint_dismissal_use_cases import get_active_snoozes

    data["active_hint_snoozes"] = list((await get_active_snoozes(session, trainer_id)).keys())
    return data


class TrainerHubFirstHoursBody(BaseModel):
    preset: str = Field(..., min_length=1, max_length=64)


@router.post("/trainer/hub/first-hours")
async def post_trainer_hub_first_hours(
    body: TrainerHubFirstHoursBody,
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """
    Первые часы одним тапом с главной — экран дня ноль (TASK-173).

    Отдельная ручка, а не повторный вызов quick-setup: онбординг переписывает услуги, роли
    и город из своего состояния, а здесь тренер отвечает только про время — всё остальное
    у него уже сохранено и трогать его нечем.

    Как и quick-setup, не одна транзакция: шаблон и недели пишутся заменой по дню и по
    неделе, поэтому повтор того же запроса после 400 безопасен и ничего не задваивает.
    """
    from src.application.trainer_hub_first_hours import (
        apply_trainer_first_hours_preset,
    )
    from src.application.trainer_quick_setup_use_cases import QuickSetupError

    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    if not await trainer_has_crm_access(session, trainer_id):
        raise HTTPException(status_code=403, detail=WEBAPP_DETAIL_SUBSCRIPTION_CRM_REQUIRED)

    try:
        result = await apply_trainer_first_hours_preset(session, trainer_id, body.preset)
    except QuickSetupError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e

    return {
        "ok": True,
        "open_slots_ahead": result.open_slots_ahead,
        "days_with_slots": result.days_with_slots,
        "horizon_date": result.horizon_date.isoformat(),
    }


class TrainerNextStepDismissBody(BaseModel):
    key: str


@router.post("/trainer/onboarding/next-step/dismiss")
async def webapp_trainer_dismiss_next_step(
    body: TrainerNextStepDismissBody,
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """
    Remember «закрыть» on the hub catalog invite — permanently, and on every device.

    The answer used to live in ``localStorage`` only, so it was forgotten on another device or
    after a cache clear and the trainer was asked again. This is the one nudge that may be
    switched off for good: everything else the hub shows is work that is actually blocking.

    The invite itself moved from the next-step card (``catalog_invite``) to an action-inbox row
    (``catalog_publication``); both ids are accepted so a client served from cache before the
    move still lands on the same column instead of a silent 422.
    """
    trainer_id = await get_trainer_id_linked_any_status_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail="Telegram not linked to a trainer")
    if body.key not in ("catalog_publication", "catalog_invite"):
        raise HTTPException(status_code=422, detail="This step cannot be dismissed")
    await session.execute(
        text(
            """
            UPDATE trainer_profiles
            SET catalog_invite_dismissed_at = NOW()
            WHERE trainer_id = :tid AND catalog_invite_dismissed_at IS NULL
            """
        ),
        {"tid": trainer_id},
    )
    await session.commit()
    return {"ok": True}


class TrainerRhythmHintDismissBody(BaseModel):
    hint_id: str


@router.post("/trainer/hub/rhythm-hint/dismiss")
async def webapp_trainer_dismiss_rhythm_hint(
    body: TrainerRhythmHintDismissBody,
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """
    Server-side «Не сейчас» for a hub rhythm hint (TASK-029) — distinct from the catalog
    invite's dismiss above: different table, different id namespace, always-urgent hints
    (open_loop_no_next, slots_this_week) are rejected on principle, not just by omission.
    """
    from src.application.trainer_hint_dismissal_use_cases import dismiss_rhythm_hint

    trainer_id = await get_trainer_id_linked_any_status_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail="Telegram not linked to a trainer")
    try:
        await dismiss_rhythm_hint(session, trainer_id, body.hint_id)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    return {"ok": True}


@router.post("/trainer/onboarding/submit-for-moderation")
async def webapp_trainer_submit_for_moderation(
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """422 if submission tier (8 criteria) incomplete; otherwise same rules as REST submit-for-moderation."""
    trainer_id = await get_trainer_id_linked_any_status_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail="Telegram not linked to a trainer")
    result = await try_submit_trainer_for_moderation_review(session, trainer_id)
    if result.get("error") == "not_found":
        raise HTTPException(status_code=404, detail="Trainer not found")
    if not result.get("ok"):
        raise HTTPException(
            status_code=422,
            detail={
                "message": "Profile incomplete for moderation submission (8 criteria)",
                "missing_fields": result.get("missing_fields", []),
                "missing_labels_ru": result.get("missing_labels_ru", []),
            },
        )
    if result.get("noop"):
        return {
            "ok": True,
            "noop": True,
            "trainer_status": result.get("trainer_status"),
            "reason": result.get("reason"),
        }
    return {"ok": True, "submitted": True}


@router.get("/trainer/requests/ping")
async def trainer_requests_ping(step: str | None = Query(None)):
    """Diagnostic: no auth, just log. step=img|script|loadList to trace where page execution reaches."""
    logger.info("trainer_requests_ping step=%s", step or "none")
    return {"ok": True}


@router.get("/trainer/requests/summary")
async def get_trainer_requests_summary(
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """Lightweight hub: count of requests the trainer has not answered yet. Auth: trainer initData."""
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    n = await count_unanswered_requests_for_trainer(session, trainer_id)
    return {"unanswered_count": n}


@router.get("/trainer/requests")
async def get_trainer_requests(
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """List client requests for this trainer (city+service match). New first, then in progress. Auth: trainer initData."""
    logger.info("GET /trainer/requests authenticated")
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    items = await list_requests_for_trainer(session, trainer_id)
    if not items:
        logger.info("trainer_requests_empty trainer_id=%s (profile city+service may not match any request)", trainer_id)
    new_list = [r for r in items if not r.get("has_responded")]
    in_progress_list = [r for r in items if r.get("has_responded")]
    combined = new_list + in_progress_list
    serialized = [_serialize_trainer_request(r) for r in combined]
    await _enrich_trainer_request_certificate_products(session, trainer_id, serialized)
    await _enrich_trainer_pass_order_active_pass(session, trainer_id, serialized)
    return {"items": serialized}


class TrainerRespondBody(BaseModel):
    trainer_comment: str | None = None


@router.post("/trainer/requests/{request_id:int}/respond")
async def post_trainer_request_respond(
    request_id: int,
    body: TrainerRespondBody,
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """Respond to request (optional comment). Auth: trainer initData."""
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    comment = (body.trainer_comment or "").strip() or None
    resp_id = await create_request_response(session, request_id, trainer_id, trainer_comment=comment)
    if resp_id is None:
        raise HTTPException(status_code=400, detail="Already responded or request not found")
    return {"success": True, "response_id": resp_id}


@router.post("/trainer/requests/{request_id:int}/decline")
async def post_trainer_request_decline(
    request_id: int,
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """Decline request (hide from trainer list). Auth: trainer initData."""
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    ok = await create_request_decline(session, request_id, trainer_id)
    if not ok:
        raise HTTPException(
            status_code=400,
            detail="Не удалось скрыть заявку (нет доступа или заявка уже закрыта).",
        )
    return {"success": True}


@router.post("/trainer/requests/{request_id:int}/remind-slots")
async def post_trainer_request_remind_slots(
    request_id: int,
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """Set 'remind me when I have slots' for this request. Auth: trainer initData."""
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    was_new = await add_trainer_pending_request_booking(session, trainer_id, request_id)
    return {"success": True, "remind_slots_pending": True, "was_new": was_new}


@router.get("/trainer/requests/{request_id:int}/slots")
async def get_trainer_request_slots(
    request_id: int,
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """Available slots for next 2 weeks (for booking client from request). Auth: trainer initData."""
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    client_info = await get_request_client_for_trainer_booking(session, request_id, trainer_id)
    if not client_info:
        raise HTTPException(status_code=404, detail="Request not found or not responded")
    today = date.today()
    to_date = today + timedelta(days=14)
    slots = await list_slots(session, trainer_id, today, to_date)
    available = [s for s in slots if (s.get("status") or "available") == "available"]
    now_minsk = datetime.now(ZoneInfo(NOTIFICATION_TZ))
    trainer = await get_trainer(session, trainer_id)
    min_hours = 3
    if trainer and trainer.get("profile"):
        min_hours = trainer["profile"].get("min_hours_before_booking", 3) or 3
    available = [
        s for s in available
        if working_hours_between(now_minsk, s["slot_date"], s["start_time"]) >= min_hours
    ]
    return {
        "slots": [
            {
                "id": s["id"],
                "slot_date": s["slot_date"].isoformat() if hasattr(s["slot_date"], "isoformat") else str(s["slot_date"]),
                "start_time": s["start_time"].strftime("%H:%M") if hasattr(s["start_time"], "strftime") else str(s["start_time"])[:5],
                "end_time": s["end_time"].strftime("%H:%M") if hasattr(s["end_time"], "strftime") else str(s["end_time"])[:5],
            }
            for s in available
        ],
    }


class TrainerBookRequestBody(BaseModel):
    slot_id: int
    service_price_variant_id: int | None = None


@router.post("/trainer/requests/{request_id:int}/book")
async def post_trainer_request_book(
    request_id: int,
    body: TrainerBookRequestBody,
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    """Create booking for client from request (trainer books client). Auth: trainer initData."""
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    client_info = await get_request_client_for_trainer_booking(session, request_id, trainer_id)
    if not client_info:
        raise HTTPException(status_code=404, detail="Request not found or not responded")
    try:
        booking_id, (first_booking_milestone, share_catalog_tip) = await create_booking(
            session,
            slot_id=body.slot_id,
            trainer_id=trainer_id,
            client_id=client_info["client_id"],
            service_id=client_info["service_id"],
            client_comment=None,
            client_request_id=request_id,
            created_by_trainer=True,
            service_price_variant_id=body.service_price_variant_id,
            strict_service_price_variant=False,
        )
    except ServiceOnlineFormatMismatch as e:
        detail = (
            "Онлайн-слот — только с онлайн-услугой."
            if e.code == "online_slot_needs_online_service"
            else "Онлайн-услуга — только с онлайн-слотом."
        )
        raise HTTPException(status_code=422, detail=detail) from e
    if not booking_id:
        raise HTTPException(status_code=400, detail="Slot not available")
    await clear_trainer_pending_request_booking(session, trainer_id, request_id)
    slot_row = await get_slot(session, body.slot_id)
    if slot_row and not is_slot_end_in_past_local(slot_row.get("slot_date"), slot_row.get("end_time")):
        await generate_reminders_for_booking(session, booking_id)
    return {
        "success": True,
        "booking_id": booking_id,
        "first_booking_milestone": first_booking_milestone,
        "share_catalog_tip": share_catalog_tip,
    }


# --- Collective studio (Wave P1) ---

from src.application.collective_use_cases import (
    get_trainer_collective_studio_payload,
    issue_collective_invite_token,
    is_collective_owner_role,
    is_collective_studio_admin_role,
    promote_collective_member_to_admin,
    preview_collective_member_removal,
    resolve_collective_membership,
    update_collective_brand,
    upload_collective_asset_from_bytes,
    remove_collective_member,
    transfer_collective_ownership,
    revoke_pending_collective_invites,
    create_collective_subscription_invoice,
    confirm_collective_invoice_after_payment,
    admin_grant_collective_subscription,
    get_effective_studio_access_mode,
)
from src.application.collective_booking_context_use_cases import (
    assert_delegate_personal_slot_booking,
    create_staff_center_session_booking,
    list_staff_bookable_center_sessions,
    list_trainer_booking_contexts,
)
from src.application.collective_invoice_admin_notify import notify_admins_new_collective_subscription_invoice
from src.application.collective_session_booking_notify import (
    prepare_collective_session_booking_notify,
    resolve_trainer_bot_token,
    send_collective_session_booking_notify,
)

CollectiveSlugQuery = Annotated[
    str | None,
    Query(description="Studio context when trainer has multiple memberships"),
]


async def _require_collective_owner(
    session: AsyncSession,
    principal: MiniAppPrincipal,
    *,
    collective_slug: str | None = None,
) -> tuple[int, Any]:
    trainer_id = await get_trainer_id_linked_any_status_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail="Trainer not linked")
    membership = await resolve_collective_membership(
        session,
        trainer_id,
        collective_slug=collective_slug,
    )
    if membership is None:
        raise HTTPException(status_code=404, detail="Not in a collective")
    if not is_collective_owner_role(membership.role):
        raise HTTPException(status_code=403, detail="Owner only")
    return trainer_id, membership


async def _require_collective_studio_admin(
    session: AsyncSession,
    principal: MiniAppPrincipal,
    *,
    collective_slug: str | None = None,
) -> tuple[int, Any]:
    trainer_id = await get_trainer_id_linked_any_status_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail="Trainer not linked")
    membership = await resolve_collective_membership(
        session,
        trainer_id,
        collective_slug=collective_slug,
    )
    if membership is None:
        raise HTTPException(status_code=404, detail="Not in a collective")
    if not is_collective_studio_admin_role(membership.role):
        raise HTTPException(status_code=403, detail="Studio admin only")
    return trainer_id, membership


async def _require_collective_member(
    session: AsyncSession,
    principal: MiniAppPrincipal,
    *,
    collective_slug: str | None = None,
) -> tuple[int, Any]:
    trainer_id = await get_trainer_id_linked_any_status_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail="Trainer not linked")
    membership = await resolve_collective_membership(
        session,
        trainer_id,
        collective_slug=collective_slug,
    )
    if membership is None:
        raise HTTPException(status_code=404, detail="Not in a collective")
    return trainer_id, membership


class TrainerCollectiveBrandPatch(BaseModel):
    display_name: str | None = Field(None, min_length=1, max_length=128)
    tagline: str | None = Field(None, max_length=2000)
    clear_tagline: bool = False
    about: str | None = Field(None, max_length=4000)
    clear_about: bool = False
    accent_preset: str | None = Field(None, max_length=32)
    contacts: dict[str, str] | None = None
    gallery_remove_key: str | None = Field(None, max_length=256)
    clear_logo: bool = False
    clear_cover: bool = False
    primary_arena_id: int | None = None
    clear_primary_arena: bool = False
    default_city_id: int | None = None
    clear_default_city: bool = False


@router.get("/trainer/collective/suspended-notice")
async def get_trainer_collective_suspended_notice(
    session: AsyncSession = Depends(get_session),
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
) -> dict[str, Any]:
    """Lightweight banner payload when trainer's collective is suspended (O8.4)."""
    if not Settings().trainer_collective_enabled:
        return {"suspended": False, "enabled": False}
    trainer_id = await get_trainer_id_linked_any_status_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail="Trainer not linked")
    from src.application.collective_use_cases import get_trainer_suspended_collective_notice

    notice = await get_trainer_suspended_collective_notice(session, int(trainer_id))
    if notice is None:
        return {"suspended": False, "enabled": True}
    return {"suspended": True, "enabled": True, **notice}


@router.get("/trainer/collective")
async def get_trainer_collective_studio(
    collective_slug: CollectiveSlugQuery = None,
    session: AsyncSession = Depends(get_session),
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
) -> dict[str, Any]:
    """Studio screen for collective members; 404 when trainer is solo."""
    if not Settings().trainer_collective_enabled:
        return {"enabled": False}
    trainer_id = await get_trainer_id_linked_any_status_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail="Trainer not linked")
    payload = await get_trainer_collective_studio_payload(
        session,
        trainer_id,
        collective_slug=collective_slug,
    )
    if payload is None:
        raise HTTPException(status_code=404, detail="Not in a collective")
    return payload


@router.post("/trainer/collective/invite")
async def post_trainer_collective_invite(
    collective_slug: CollectiveSlugQuery = None,
    session: AsyncSession = Depends(get_session),
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
) -> dict[str, Any]:
    """Owner issues a one-time col_inv_* deep link for a new member."""
    trainer_id, membership = await _require_collective_owner(
        session,
        principal,
        collective_slug=collective_slug,
    )
    issued = await issue_collective_invite_token(session, membership.collective_id, trainer_id)
    if issued is None:
        raise HTTPException(status_code=403, detail="Cannot issue invite")
    if issued.get("error") == "seats_full":
        raise HTTPException(status_code=409, detail="Seats full")
    return {
        "invite_link": issued.get("deep_link"),
        "start_payload": issued.get("start_payload"),
        "expires_at": issued.get("expires_at"),
        "seat_limit": issued.get("seat_limit"),
        "active_count": issued.get("active_count"),
    }


@router.patch("/trainer/collective")
async def patch_trainer_collective_brand(
    body: TrainerCollectiveBrandPatch,
    collective_slug: CollectiveSlugQuery = None,
    session: AsyncSession = Depends(get_session),
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
) -> dict[str, Any]:
    """Owner updates studio display name and tagline (Wave P1.5-B)."""
    trainer_id, membership = await _require_collective_studio_admin(
        session,
        principal,
        collective_slug=collective_slug,
    )
    if not any(
        [
            body.display_name is not None,
            body.tagline is not None,
            body.clear_tagline,
            body.about is not None,
            body.clear_about,
            body.accent_preset is not None,
            body.contacts is not None,
            body.gallery_remove_key,
            body.clear_logo,
            body.clear_cover,
            body.primary_arena_id is not None,
            body.clear_primary_arena,
            body.default_city_id is not None,
            body.clear_default_city,
        ]
    ):
        raise HTTPException(status_code=400, detail="Nothing to update")

    updated = await update_collective_brand(
        session,
        collective_id=membership.collective_id,
        trainer_id=trainer_id,
        display_name=body.display_name,
        tagline=body.tagline,
        clear_tagline=body.clear_tagline,
        about=body.about,
        clear_about=body.clear_about,
        accent_preset=body.accent_preset,
        contacts=body.contacts,
        gallery_remove_key=body.gallery_remove_key,
        clear_logo=body.clear_logo,
        clear_cover=body.clear_cover,
        primary_arena_id=body.primary_arena_id,
        clear_primary_arena=body.clear_primary_arena,
        default_city_id=body.default_city_id,
        clear_default_city=body.clear_default_city,
    )
    if updated is None:
        raise HTTPException(status_code=404, detail="Collective not found")
    err = updated.get("error")
    if err == "display_name_required":
        raise HTTPException(status_code=400, detail="Display name required")
    if err == "nothing_to_update":
        raise HTTPException(status_code=400, detail="Nothing to update")
    if err == "invalid_logo_key":
        raise HTTPException(status_code=400, detail="Invalid logo key")
    if err == "invalid_cover_key":
        raise HTTPException(status_code=400, detail="Invalid cover key")
    if err == "invalid_gallery_key":
        raise HTTPException(status_code=400, detail="Invalid gallery key")
    if err == "gallery_too_large":
        raise HTTPException(status_code=400, detail="Gallery limit reached")
    if err == "invalid_primary_arena":
        raise HTTPException(status_code=400, detail="Invalid primary arena")
    if err == "invalid_default_city":
        raise HTTPException(status_code=400, detail="Invalid default city")
    if err:
        raise HTTPException(status_code=403, detail=str(err))

    studio = await get_trainer_collective_studio_payload(
        session,
        trainer_id,
        collective_slug=membership.slug,
    )
    return studio or updated


@router.post("/trainer/collective/assets")
async def post_trainer_collective_asset(
    collective_slug: CollectiveSlugQuery = None,
    kind: str = Query(..., pattern="^(logo|cover|gallery)$"),
    file: UploadFile = File(...),
    session: AsyncSession = Depends(get_session),
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal_multipart),
) -> dict[str, Any]:
    """Owner uploads studio logo, cover, or gallery photo (Wave P1.6)."""
    trainer_id, membership = await _require_collective_studio_admin(
        session,
        principal,
        collective_slug=collective_slug,
    )
    content_type = file.content_type or "image/jpeg"
    body_bytes = await file.read()
    uploaded = await upload_collective_asset_from_bytes(
        session,
        collective_id=membership.collective_id,
        trainer_id=trainer_id,
        body=body_bytes,
        content_type=content_type,
        kind=kind,
    )
    err = uploaded.get("error")
    if err == "too_large":
        raise HTTPException(status_code=413, detail="File too large")
    if err == "not_image":
        raise HTTPException(status_code=400, detail="Not a valid image")
    if err == "gallery_full":
        raise HTTPException(status_code=409, detail="Gallery full")
    if err == "storage":
        raise HTTPException(status_code=503, detail="Storage temporarily unavailable")
    if err:
        raise HTTPException(status_code=403, detail=str(err))
    studio = await get_trainer_collective_studio_payload(
        session,
        trainer_id,
        collective_slug=membership.slug,
    )
    return {"asset": uploaded, "studio": studio}


class TrainerCollectiveTransferOwnershipBody(BaseModel):
    new_owner_trainer_id: int = Field(..., ge=1)


def _collective_governance_http_error(err: str | None) -> None:
    if err == "not_owner":
        raise HTTPException(status_code=403, detail="Owner only")
    if err in ("member_not_found", "target_not_active_member"):
        raise HTTPException(status_code=404, detail="Member not found")
    if err == "cannot_remove_owner":
        raise HTTPException(status_code=400, detail="Cannot remove owner")
    if err == "cannot_remove_self":
        raise HTTPException(status_code=400, detail="Use transfer ownership instead")
    if err == "same_owner":
        raise HTTPException(status_code=400, detail="Already owner")
    if err == "member_not_removable":
        raise HTTPException(status_code=409, detail="Member cannot be removed")
    if err:
        raise HTTPException(status_code=403, detail=str(err))


@router.get("/trainer/collective/members/{target_trainer_id:int}/removal-preview")
async def get_trainer_collective_member_removal_preview(
    target_trainer_id: int,
    collective_slug: CollectiveSlugQuery = None,
    session: AsyncSession = Depends(get_session),
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
) -> dict[str, Any]:
    """Owner-only soft validation before removing a member (O7.3)."""
    trainer_id, membership = await _require_collective_owner(
        session,
        principal,
        collective_slug=collective_slug,
    )
    preview = await preview_collective_member_removal(
        session,
        membership.collective_id,
        trainer_id,
        target_trainer_id,
    )
    err = preview.get("error")
    _collective_governance_http_error(err if isinstance(err, str) else None)
    return preview


@router.post("/trainer/collective/members/{target_trainer_id:int}/remove")
async def post_trainer_collective_member_remove(
    target_trainer_id: int,
    collective_slug: CollectiveSlugQuery = None,
    session: AsyncSession = Depends(get_session),
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
) -> dict[str, Any]:
    """Owner removes a studio member."""
    trainer_id, membership = await _require_collective_owner(
        session,
        principal,
        collective_slug=collective_slug,
    )

    result = await remove_collective_member(
        session,
        membership.collective_id,
        trainer_id,
        target_trainer_id,
    )
    err = result.get("error")
    _collective_governance_http_error(err if isinstance(err, str) else None)

    studio = await get_trainer_collective_studio_payload(
        session,
        trainer_id,
        collective_slug=membership.slug,
    )
    return {"ok": True, "studio": studio}


@router.post("/trainer/collective/transfer-ownership")
async def post_trainer_collective_transfer_ownership(
    body: TrainerCollectiveTransferOwnershipBody,
    collective_slug: CollectiveSlugQuery = None,
    session: AsyncSession = Depends(get_session),
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
) -> dict[str, Any]:
    """Owner transfers studio control to another active member."""
    trainer_id, membership = await _require_collective_owner(
        session,
        principal,
        collective_slug=collective_slug,
    )

    result = await transfer_collective_ownership(
        session,
        membership.collective_id,
        trainer_id,
        body.new_owner_trainer_id,
    )
    err = result.get("error")
    _collective_governance_http_error(err if isinstance(err, str) else None)

    studio = await get_trainer_collective_studio_payload(
        session,
        trainer_id,
        collective_slug=membership.slug,
    )
    return {"ok": True, "studio": studio}


@router.post("/trainer/collective/members/{target_trainer_id:int}/promote-admin")
async def post_trainer_collective_member_promote_admin(
    target_trainer_id: int,
    collective_slug: CollectiveSlugQuery = None,
    session: AsyncSession = Depends(get_session),
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
) -> dict[str, Any]:
    """Owner promotes active member to studio admin (W5)."""
    trainer_id, membership = await _require_collective_owner(
        session,
        principal,
        collective_slug=collective_slug,
    )
    result = await promote_collective_member_to_admin(
        session,
        membership.collective_id,
        trainer_id,
        target_trainer_id,
    )
    err = result.get("error")
    if err == "already_admin":
        raise HTTPException(status_code=400, detail="Already admin")
    if err == "cannot_promote_owner":
        raise HTTPException(status_code=400, detail="Cannot promote owner")
    _collective_governance_http_error(err if isinstance(err, str) else None)
    from src.shared.audit import ACTOR_API, audit_log

    audit_log(
        "collective.member.promoted_admin",
        ACTOR_API,
        int(trainer_id),
        {
            "collective_id": int(membership.collective_id),
            "promoted_trainer_id": int(target_trainer_id),
        },
    )
    studio = await get_trainer_collective_studio_payload(
        session,
        trainer_id,
        collective_slug=membership.slug,
    )
    return {"ok": True, "studio": studio}


@router.post("/trainer/collective/revoke-invites")
async def post_trainer_collective_revoke_invites(
    collective_slug: CollectiveSlugQuery = None,
    session: AsyncSession = Depends(get_session),
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
) -> dict[str, Any]:
    """Owner invalidates all unused invite links."""
    trainer_id, membership = await _require_collective_owner(
        session,
        principal,
        collective_slug=collective_slug,
    )

    result = await revoke_pending_collective_invites(
        session, membership.collective_id, trainer_id
    )
    err = result.get("error")
    _collective_governance_http_error(err if isinstance(err, str) else None)

    studio = await get_trainer_collective_studio_payload(
        session,
        trainer_id,
        collective_slug=membership.slug,
    )
    return {
        "ok": True,
        "revoked_count": int(result.get("revoked_count") or 0),
        "studio": studio,
    }


class CollectiveSubscriptionCheckoutBody(BaseModel):
    period_months: Literal[1, 3, 12]


@router.post("/trainer/collective/subscription/invoice-request")
async def post_trainer_collective_subscription_invoice_request(
    body: CollectiveSubscriptionCheckoutBody,
    collective_slug: CollectiveSlugQuery = None,
    session: AsyncSession = Depends(get_session),
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
) -> dict[str, Any]:
    """ERIP / manual: create unpaid studio pool invoice and notify admins."""
    settings = Settings()
    if settings.resolved_trainer_subscription_checkout_mode() != "invoice":
        raise HTTPException(
            status_code=400,
            detail="Запрос счёта доступен только в режиме «счёт / ЕРИП» (invoice).",
        )
    trainer_id, membership = await _require_collective_owner(session, principal, collective_slug=collective_slug)
    inv = await create_collective_subscription_invoice(
        session,
        collective_id=membership.collective_id,
        requested_by_trainer_id=trainer_id,
        period_months=int(body.period_months),
    )
    if not inv:
        raise HTTPException(status_code=400, detail="Could not create studio invoice")
    if inv.get("error"):
        raise HTTPException(status_code=403, detail=str(inv["error"]))

    invoice_id = int(inv["invoice_id"])
    try:
        await notify_admins_new_collective_subscription_invoice(invoice_id)
    except Exception:
        logger.exception("collective invoice-request: admin notify failed invoice_id=%s", invoice_id)

    studio = await get_trainer_collective_studio_payload(
        session,
        trainer_id,
        collective_slug=membership.slug,
    )
    return {
        "ok": True,
        "invoice_id": invoice_id,
        "amount_cents": int(inv["amount_cents"]),
        "plan_name": str(inv.get("plan_name") or "Подписка студии"),
        "period_months": int(inv["period_months"]),
        "studio": studio,
    }


class CollectiveSubscriptionStubConfirmBody(BaseModel):
    invoice_id: int


@router.post("/trainer/collective/subscription/stub-confirm")
async def post_trainer_collective_subscription_stub_confirm(
    body: CollectiveSubscriptionStubConfirmBody,
    collective_slug: CollectiveSlugQuery = None,
    session: AsyncSession = Depends(get_session),
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
) -> dict[str, Any]:
    """Sandbox: confirm studio pool invoice without a payment provider."""
    settings = Settings()
    if not settings.payment_sandbox:
        raise HTTPException(status_code=404, detail="Not available when payment_sandbox is false")
    trainer_id, membership = await _require_collective_owner(session, principal, collective_slug=collective_slug)
    from sqlalchemy import text

    r = await session.execute(
        text(
            """
            SELECT collective_id, requested_by_trainer_id
            FROM collective_invoices WHERE id = :iid
            """
        ),
        {"iid": body.invoice_id},
    )
    row = r.fetchone()
    if not row or int(row[0]) != membership.collective_id or int(row[1]) != trainer_id:
        raise HTTPException(status_code=403, detail="Invoice not found or not yours")
    payment_external_id = f"stub-colinv-{body.invoice_id}-{uuid.uuid4().hex[:12]}"
    ok = await confirm_collective_invoice_after_payment(
        session, body.invoice_id, payment_external_id
    )
    if not ok:
        raise HTTPException(status_code=400, detail="Invoice already paid or invalid")
    studio = await get_trainer_collective_studio_payload(
        session,
        trainer_id,
        collective_slug=membership.slug,
    )
    return {"success": True, "studio": studio}


@router.post("/trainer/collective/subscription/mock-checkout")
async def post_trainer_collective_subscription_mock_checkout(
    body: CollectiveSubscriptionCheckoutBody,
    collective_slug: CollectiveSlugQuery = None,
    session: AsyncSession = Depends(get_session),
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
) -> dict[str, Any]:
    """Sandbox demo: grant pool subscription without invoice (owner only)."""
    if not Settings().payment_sandbox:
        raise HTTPException(
            status_code=404,
            detail="Mock checkout is not available when payment_sandbox is disabled",
        )
    trainer_id, membership = await _require_collective_owner(session, principal, collective_slug=collective_slug)
    result = await admin_grant_collective_subscription(
        session,
        slug=membership.slug,
        period_months=int(body.period_months),
        modules=None,
        admin_id=trainer_id,
    )
    if not result or result.get("error"):
        raise HTTPException(status_code=400, detail="Could not activate studio subscription")
    studio = await get_trainer_collective_studio_payload(
        session,
        trainer_id,
        collective_slug=membership.slug,
    )
    return {"ok": True, "studio": studio, "expires_at": result.get("expires_at")}


# --- Collective center sessions (ADR-003 W2 studio_central) ---

from datetime import date as date_type, time as time_type

from src.application.collective_session_use_cases import (
    ATTENDANCE_MODES,
    cancel_collective_session,
    center_tariff_catalog,
    confirm_collective_session_booking,
    create_collective_session,
    create_collective_session_booking,
    decline_collective_session_booking,
    duplicate_collective_sessions_week,
    list_collective_sessions_for_studio,
    list_pending_collective_session_bookings_for_owner,
    update_collective_session_coaches,
)


def _parse_hhmm(raw: str) -> time_type:
    parts = (raw or "").strip().split(":")
    if len(parts) < 2:
        raise ValueError("invalid_time")
    hour = int(parts[0])
    minute = int(parts[1])
    return time_type(hour=hour, minute=minute)


class CollectiveSessionCreateBody(BaseModel):
    slot_date: date_type
    start_time: str = Field(..., pattern=r"^\d{2}:\d{2}$")
    end_time: str = Field(..., pattern=r"^\d{2}:\d{2}$")
    capacity: int = Field(1, ge=1, le=500)
    arena_id: int | None = None
    coach_trainer_ids: list[int] = Field(default_factory=list)


class CollectiveSessionCoachesBody(BaseModel):
    coach_trainer_ids: list[int] = Field(default_factory=list)


class CollectiveSessionDuplicateWeekBody(BaseModel):
    source_week_start: date_type
    weeks_ahead: int = Field(1, ge=1, le=8)


class ClientCollectiveSessionBookingBody(BaseModel):
    session_id: int = Field(..., gt=0)
    attendance_mode: str
    center_coach_id: int | None = None
    guest_count: int = Field(0, ge=0, le=20)
    client_comment: str | None = Field(None, max_length=2000)
    collective_pass_instance_id: int | None = Field(None, gt=0)
    phone: str | None = None
    first_name: str | None = None
    last_name: str | None = None


@router.get("/trainer/collective/sessions")
async def get_trainer_collective_sessions(
    collective_slug: CollectiveSlugQuery = None,
    from_date: date_type | None = None,
    to_date: date_type | None = None,
    session: AsyncSession = Depends(get_session),
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
) -> dict[str, Any]:
    """Owner: list center grid sessions for studio_central collective."""
    trainer_id, membership = await _require_collective_studio_admin(session, principal, collective_slug=collective_slug)
    studio = await get_trainer_collective_studio_payload(
        session,
        trainer_id,
        collective_slug=membership.slug,
    )
    if not studio or not studio.get("can_manage_center_schedule"):
        raise HTTPException(status_code=400, detail="Center schedule not enabled for this studio")
    today = date_type.today()
    fd = from_date or today
    td = to_date or (today + timedelta(days=28))
    if td < fd:
        raise HTTPException(status_code=400, detail="Invalid date range")
    items = await list_collective_sessions_for_studio(
        session,
        collective_id=membership.collective_id,
        from_date=fd,
        to_date=td,
    )
    return {
        "sessions": items,
        # TASK-196: владелец видит тарифы своего центра в валюте своего города.
        "tariffs": center_tariff_catalog(await resolve_trainer_currency(session, trainer_id)),
        "attendance_modes": list(ATTENDANCE_MODES),
    }


@router.post("/trainer/collective/sessions")
async def post_trainer_collective_session(
    body: CollectiveSessionCreateBody,
    collective_slug: CollectiveSlugQuery = None,
    session: AsyncSession = Depends(get_session),
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
) -> dict[str, Any]:
    """Owner creates a bookable center window."""
    trainer_id, membership = await _require_collective_studio_admin(session, principal, collective_slug=collective_slug)
    try:
        start = _parse_hhmm(body.start_time)
        end = _parse_hhmm(body.end_time)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid time format")
    created = await create_collective_session(
        session,
        collective_id=membership.collective_id,
        owner_trainer_id=trainer_id,
        slot_date=body.slot_date,
        start_time=start,
        end_time=end,
        capacity=body.capacity,
        arena_id=body.arena_id,
        coach_trainer_ids=body.coach_trainer_ids,
    )
    if created is None:
        raise HTTPException(status_code=404, detail="Collective not found")
    err = created.get("error")
    if err == "not_studio_central":
        raise HTTPException(status_code=400, detail="Studio is not studio_central")
    if err == "invalid_time_range":
        raise HTTPException(status_code=400, detail="End time must be after start time")
    if err:
        raise HTTPException(status_code=403, detail=str(err))
    return created


@router.post("/trainer/collective/sessions/duplicate-week")
async def post_trainer_collective_sessions_duplicate_week(
    body: CollectiveSessionDuplicateWeekBody,
    collective_slug: CollectiveSlugQuery = None,
    session: AsyncSession = Depends(get_session),
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
) -> dict[str, Any]:
    """Copy center grid windows from one week to the following week(s)."""
    trainer_id, membership = await _require_collective_studio_admin(session, principal, collective_slug=collective_slug)
    result = await duplicate_collective_sessions_week(
        session,
        collective_id=membership.collective_id,
        owner_trainer_id=trainer_id,
        source_week_start=body.source_week_start,
        weeks_ahead=body.weeks_ahead,
    )
    err = result.get("error")
    if err == "not_studio_central":
        raise HTTPException(status_code=400, detail="Studio is not studio_central")
    if err:
        raise HTTPException(status_code=403, detail=str(err))
    return result


@router.patch("/trainer/collective/sessions/{session_id:int}/coaches")
async def patch_trainer_collective_session_coaches(
    session_id: int,
    body: CollectiveSessionCoachesBody,
    collective_slug: CollectiveSlugQuery = None,
    session: AsyncSession = Depends(get_session),
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
) -> dict[str, Any]:
    trainer_id, _membership = await _require_collective_studio_admin(session, principal, collective_slug=collective_slug)
    updated = await update_collective_session_coaches(
        session,
        session_id=session_id,
        owner_trainer_id=trainer_id,
        coach_trainer_ids=body.coach_trainer_ids,
    )
    if updated is None:
        raise HTTPException(status_code=404, detail="Session not found")
    if updated.get("error"):
        raise HTTPException(status_code=403, detail=str(updated["error"]))
    return updated


@router.delete("/trainer/collective/sessions/{session_id:int}")
async def delete_trainer_collective_session(
    session_id: int,
    collective_slug: CollectiveSlugQuery = None,
    session: AsyncSession = Depends(get_session),
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
) -> dict[str, Any]:
    trainer_id, _membership = await _require_collective_studio_admin(session, principal, collective_slug=collective_slug)
    result = await cancel_collective_session(
        session,
        session_id=session_id,
        owner_trainer_id=trainer_id,
    )
    if result is None:
        raise HTTPException(status_code=404, detail="Session not found")
    if result.get("error"):
        raise HTTPException(status_code=403, detail=str(result["error"]))
    return result


@router.post("/client/collective-session-booking")
async def post_client_collective_session_booking(
    body: ClientCollectiveSessionBookingBody,
    background_tasks: BackgroundTasks,
    cred: MiniappCredentialIn = Depends(require_miniapp_credential_in),
    principal: MiniAppPrincipal = Depends(get_client_miniapp_principal),
    session: AsyncSession = Depends(get_session),
    x_profile_id: str | None = Header(None),
) -> dict[str, Any]:
    """Client books a studio_central center session (PAYG, W2)."""
    telegram_id = client_catalog_telegram_key(principal)
    client_id = await _ensure_client_for_webapp_miniapp(
        session,
        principal,
        cred.raw,
        phone=(body.phone or "").strip() or None,
        first_name=body.first_name,
        last_name=body.last_name,
        requested_profile_id=_parse_profile_id_header(x_profile_id),
    )
    if not client_id:
        raise HTTPException(status_code=400, detail="Client profile required")
    created = await create_collective_session_booking(
        session,
        session_id=body.session_id,
        client_id=int(client_id),
        attendance_mode=body.attendance_mode,
        center_coach_id=body.center_coach_id,
        guest_count=body.guest_count,
        client_comment=body.client_comment,
        collective_pass_instance_id=body.collective_pass_instance_id,
    )
    if created is None:
        raise HTTPException(status_code=404, detail="Session not found")
    err = created.get("error")
    if err == "session_not_available":
        raise HTTPException(status_code=400, detail="Session not available")
    if err == "session_full":
        raise HTTPException(status_code=409, detail="Session full")
    if err == "center_coach_required":
        raise HTTPException(status_code=400, detail="Coach required for this mode")
    if err == "coach_not_assigned":
        raise HTTPException(status_code=400, detail="Coach not assigned to session")
    if err == "guest_count_required":
        raise HTTPException(status_code=400, detail="Guest count required")
    if err == "pass_not_found":
        raise HTTPException(status_code=404, detail="Pass not found")
    if err == "pass_not_yours":
        raise HTTPException(status_code=403, detail="Pass not yours")
    if err == "pass_kind_mismatch":
        raise HTTPException(
            status_code=400,
            detail="Абонемент не подходит к формату визита: для дорожки — lane, для тренера центра — coach.",
        )
    if err == "pass_insufficient_credits":
        raise HTTPException(status_code=400, detail="Not enough visits on pass")
    if err == "pass_expired":
        raise HTTPException(status_code=400, detail="Pass expired")
    if err:
        raise HTTPException(status_code=400, detail=str(err))
    booking_id = created.get("booking_id")
    if (
        booking_id is not None
        and created.get("status") == "pending"
        and resolve_trainer_bot_token()
    ):
        notify_payload = await prepare_collective_session_booking_notify(session, int(booking_id))
        if notify_payload:
            background_tasks.add_task(send_collective_session_booking_notify, notify_payload)
    return {"success": True, **created}


@router.get("/trainer/collective/session-bookings")
async def get_trainer_collective_session_bookings(
    collective_slug: CollectiveSlugQuery = None,
    status: str = "pending",
    session: AsyncSession = Depends(get_session),
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
) -> dict[str, Any]:
    """Owner inbox: pending center session booking requests."""
    trainer_id, membership = await _require_collective_studio_admin(session, principal, collective_slug=collective_slug)
    if (status or "").strip().lower() != "pending":
        raise HTTPException(status_code=400, detail="Only pending inbox supported")
    result = await list_pending_collective_session_bookings_for_owner(
        session,
        collective_id=membership.collective_id,
        owner_trainer_id=trainer_id,
    )
    if result.get("error"):
        raise HTTPException(status_code=403, detail=str(result["error"]))
    return result


@router.post("/trainer/collective/session-bookings/{booking_id:int}/confirm")
async def post_trainer_collective_session_booking_confirm(
    booking_id: int,
    collective_slug: CollectiveSlugQuery = None,
    session: AsyncSession = Depends(get_session),
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
) -> dict[str, Any]:
    trainer_id, _membership = await _require_collective_studio_admin(session, principal, collective_slug=collective_slug)
    result = await confirm_collective_session_booking(
        session,
        booking_id=booking_id,
        trainer_id=trainer_id,
    )
    if result is None:
        raise HTTPException(status_code=404, detail="Booking not found")
    if result.get("error") == "forbidden":
        raise HTTPException(status_code=403, detail="Forbidden")
    if result.get("error") == "not_pending":
        raise HTTPException(status_code=400, detail="Booking not pending")
    if result.get("error"):
        raise HTTPException(status_code=400, detail=str(result["error"]))
    return result


@router.post("/trainer/collective/session-bookings/{booking_id:int}/decline")
async def post_trainer_collective_session_booking_decline(
    booking_id: int,
    collective_slug: CollectiveSlugQuery = None,
    session: AsyncSession = Depends(get_session),
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
) -> dict[str, Any]:
    trainer_id, _membership = await _require_collective_studio_admin(session, principal, collective_slug=collective_slug)
    result = await decline_collective_session_booking(
        session,
        booking_id=booking_id,
        trainer_id=trainer_id,
    )
    if result is None:
        raise HTTPException(status_code=404, detail="Booking not found")
    if result.get("error") == "forbidden":
        raise HTTPException(status_code=403, detail="Forbidden")
    if result.get("error") == "not_pending":
        raise HTTPException(status_code=400, detail="Booking not pending")
    if result.get("error"):
        raise HTTPException(status_code=400, detail=str(result["error"]))
    return result


from src.application.collective_pass_use_cases import (
    PASS_KINDS,
    issue_collective_pass_to_client,
    list_client_collective_passes,
    list_collective_pass_products,
    seed_reference_collective_pass_products,
    split_collective_pass_order_comment,
    submit_collective_pass_product_order_request,
    upsert_collective_pass_product,
)


class CollectivePassProductBody(BaseModel):
    pass_kind: str
    name: str = Field(..., min_length=1, max_length=128)
    sessions_total: int = Field(..., ge=1, le=500)
    price_cents: int = Field(..., ge=0)
    validity_days: int | None = Field(None, ge=1, le=3650)
    is_active: bool = True
    sort_order: int = 0


class CollectivePassProductPatchBody(BaseModel):
    pass_kind: str | None = None
    name: str | None = Field(None, min_length=1, max_length=128)
    sessions_total: int | None = Field(None, ge=1, le=500)
    price_cents: int | None = Field(None, ge=0)
    validity_days: int | None = Field(None, ge=1, le=3650)
    is_active: bool | None = None
    sort_order: int | None = None


class CollectivePassIssueBody(BaseModel):
    client_id: int = Field(..., gt=0)
    collective_pass_product_id: int = Field(..., gt=0)


@router.get("/trainer/collective/pass-products")
async def get_trainer_collective_pass_products(
    collective_slug: CollectiveSlugQuery = None,
    session: AsyncSession = Depends(get_session),
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
) -> dict[str, Any]:
    """Owner: center pass product catalog (W3)."""
    trainer_id, membership = await _require_collective_studio_admin(session, principal, collective_slug=collective_slug)
    products = await list_collective_pass_products(
        session,
        collective_id=membership.collective_id,
    )
    return {"products": products, "pass_kinds": list(PASS_KINDS)}


@router.post("/trainer/collective/pass-products/seed-reference")
async def post_trainer_collective_pass_products_seed(
    collective_slug: CollectiveSlugQuery = None,
    session: AsyncSession = Depends(get_session),
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
) -> dict[str, Any]:
    """Owner: load ADR-003 reference tariffs if empty."""
    trainer_id, membership = await _require_collective_studio_admin(session, principal, collective_slug=collective_slug)
    result = await seed_reference_collective_pass_products(
        session,
        collective_id=membership.collective_id,
        owner_trainer_id=trainer_id,
    )
    if result.get("error"):
        raise HTTPException(status_code=400, detail=str(result["error"]))
    return result


@router.post("/trainer/collective/pass-products")
async def post_trainer_collective_pass_product(
    body: CollectivePassProductBody,
    collective_slug: CollectiveSlugQuery = None,
    session: AsyncSession = Depends(get_session),
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
) -> dict[str, Any]:
    trainer_id, membership = await _require_collective_studio_admin(session, principal, collective_slug=collective_slug)
    created = await upsert_collective_pass_product(
        session,
        collective_id=membership.collective_id,
        owner_trainer_id=trainer_id,
        pass_kind=body.pass_kind,
        name=body.name,
        sessions_total=body.sessions_total,
        price_cents=body.price_cents,
        validity_days=body.validity_days,
        is_active=body.is_active,
        sort_order=body.sort_order,
    )
    if created.get("error"):
        raise HTTPException(status_code=400, detail=str(created["error"]))
    return created


@router.patch("/trainer/collective/pass-products/{product_id:int}")
async def patch_trainer_collective_pass_product(
    product_id: int,
    body: CollectivePassProductPatchBody,
    collective_slug: CollectiveSlugQuery = None,
    session: AsyncSession = Depends(get_session),
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
) -> dict[str, Any]:
    trainer_id, membership = await _require_collective_studio_admin(session, principal, collective_slug=collective_slug)
    existing_list = await list_collective_pass_products(
        session,
        collective_id=membership.collective_id,
    )
    existing = next((p for p in existing_list if int(p["id"]) == int(product_id)), None)
    if not existing:
        raise HTTPException(status_code=404, detail="Product not found")
    updated = await upsert_collective_pass_product(
        session,
        collective_id=membership.collective_id,
        owner_trainer_id=trainer_id,
        product_id=product_id,
        pass_kind=body.pass_kind or existing["pass_kind"],
        name=body.name or existing["name"],
        sessions_total=body.sessions_total if body.sessions_total is not None else existing["sessions_total"],
        price_cents=body.price_cents if body.price_cents is not None else existing["price_cents"],
        validity_days=body.validity_days if body.validity_days is not None else existing.get("validity_days"),
        is_active=body.is_active if body.is_active is not None else existing["is_active"],
        sort_order=body.sort_order if body.sort_order is not None else existing["sort_order"],
    )
    if updated.get("error"):
        raise HTTPException(status_code=400, detail=str(updated["error"]))
    return updated


@router.post("/trainer/collective/pass-products/{product_id:int}/issue")
async def post_trainer_collective_pass_issue(
    product_id: int,
    body: CollectivePassIssueBody,
    collective_slug: CollectiveSlugQuery = None,
    session: AsyncSession = Depends(get_session),
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
) -> dict[str, Any]:
    """Owner issues pass to client after external payment."""
    trainer_id, membership = await _require_collective_studio_admin(session, principal, collective_slug=collective_slug)
    issued = await issue_collective_pass_to_client(
        session,
        collective_id=membership.collective_id,
        owner_trainer_id=trainer_id,
        client_id=body.client_id,
        collective_pass_product_id=product_id,
    )
    if issued.get("error"):
        err = str(issued["error"])
        if err == "client_not_found":
            raise HTTPException(status_code=404, detail=err)
        raise HTTPException(status_code=400, detail=err)
    return {"ok": True, "pass": issued}


@router.get("/trainer/booking-contexts")
async def get_trainer_booking_contexts_route(
    session: AsyncSession = Depends(get_session),
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
) -> dict[str, Any]:
    """Context picker data: personal slots vs center sessions (ADR-003 W4–W5)."""
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    return await list_trainer_booking_contexts(session, trainer_id)


@router.get("/trainer/collective/staff-booking-sessions")
async def get_trainer_collective_staff_booking_sessions(
    collective_slug: str,
    from_date: date_type | None = None,
    to_date: date_type | None = None,
    session: AsyncSession = Depends(get_session),
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
) -> dict[str, Any]:
    """Upcoming center windows for staff/coach client booking."""
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    result = await list_staff_bookable_center_sessions(
        session,
        actor_trainer_id=trainer_id,
        collective_slug=collective_slug,
        from_date=from_date,
        to_date=to_date,
    )
    if result.get("error") == "not_in_collective":
        raise HTTPException(status_code=404, detail="Not in a collective")
    if result.get("error"):
        raise HTTPException(status_code=400, detail=str(result["error"]))
    return result


class TrainerStaffCenterBookingBody(BaseModel):
    collective_slug: str
    session_id: int = Field(..., gt=0)
    client_id: int = Field(..., gt=0)
    attendance_mode: str
    center_coach_id: int | None = Field(None, gt=0)
    guest_count: int = Field(0, ge=0, le=20)
    client_comment: str | None = Field(None, max_length=2000)
    target_trainer_id: int | None = Field(None, gt=0, description="Admin delegate: fulfillment coach")


@router.post("/trainer/collective/staff-session-booking")
async def post_trainer_collective_staff_session_booking(
    body: TrainerStaffCenterBookingBody,
    session: AsyncSession = Depends(get_session),
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
) -> dict[str, Any]:
    """Trainer/admin books client into center session (confirmed)."""
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    if not await trainer_has_crm_access(session, trainer_id):
        raise HTTPException(status_code=403, detail=WEBAPP_DETAIL_SUBSCRIPTION_CRM_REQUIRED)
    created = await create_staff_center_session_booking(
        session,
        actor_trainer_id=trainer_id,
        collective_slug=body.collective_slug.strip(),
        session_id=body.session_id,
        client_id=body.client_id,
        attendance_mode=body.attendance_mode,
        center_coach_id=body.center_coach_id,
        guest_count=body.guest_count,
        client_comment=body.client_comment,
        target_trainer_id=body.target_trainer_id,
    )
    if created is None:
        raise HTTPException(status_code=404, detail="Session not found")
    err = created.get("error")
    if err == "not_delegate_admin":
        raise HTTPException(status_code=403, detail="Delegate booking requires studio admin")
    if err == "not_assigned_coach":
        raise HTTPException(status_code=403, detail="Not assigned to this session")
    if err == "session_full":
        raise HTTPException(status_code=409, detail="Session full")
    if err:
        raise HTTPException(status_code=400, detail=str(err))
    return {"success": True, **created}


@router.get("/client/collective-passes")
async def get_client_collective_passes(
    collective_slug: str,
    session: AsyncSession = Depends(get_session),
    principal: MiniAppPrincipal = Depends(get_client_miniapp_principal),
) -> dict[str, Any]:
    """Client redeemable passes at a studio_central collective."""
    from src.application.collective_use_cases import get_collective_by_slug

    coll = await get_collective_by_slug(session, collective_slug.strip(), active_only=True)
    if coll is None:
        raise HTTPException(status_code=404, detail="Collective not found")
    telegram_id = client_catalog_telegram_key(principal)
    r = await session.execute(
        text("SELECT id FROM clients WHERE telegram_id = :tid LIMIT 1"),
        {"tid": telegram_id},
    )
    row = r.fetchone()
    if row is None:
        return {"passes": []}
    passes = await list_client_collective_passes(
        session,
        client_id=int(row[0]),
        collective_id=int(coll["id"]),
        redeemable_only=True,
    )
    return {"passes": passes, "collective_id": coll["id"]}


class ClientCollectivePassOrderRequestBody(BaseModel):
    collective_slug: str = Field(..., min_length=1, max_length=128)
    collective_pass_product_id: int = Field(..., ge=1)


@router.post("/client/collective-pass-order/request")
async def post_client_collective_pass_order_request(
    body: ClientCollectivePassOrderRequestBody,
    cred: MiniappCredentialIn = Depends(require_miniapp_credential_in),
    principal: MiniAppPrincipal = Depends(get_client_miniapp_principal),
    session: AsyncSession = Depends(get_session),
    idempotency_key: str | None = Header(None, alias="Idempotency-Key"),
    x_profile_id: str | None = Header(None),
):
    """Create a personalized center pass purchase request to the collective owner."""
    telegram_id = client_catalog_telegram_key(principal)
    ik = (idempotency_key or "").strip()
    idem_cache_key = (f"cpop{telegram_id}_{ik}"[:64]) if ik else ""
    if idem_cache_key:
        cached = await get_idempotency_response(session, idem_cache_key)
        if isinstance(cached, dict) and cached.get("success") is True:
            return cached

    client_id = await _ensure_client_for_webapp_miniapp(
        session,
        principal,
        cred.raw,
        phone=None,
        first_name=None,
        last_name=None,
        requested_profile_id=_parse_profile_id_header(x_profile_id),
    )
    result = await submit_collective_pass_product_order_request(
        session,
        client_id=client_id,
        telegram_id=telegram_id,
        collective_slug=body.collective_slug.strip(),
        collective_pass_product_id=body.collective_pass_product_id,
    )
    if result.get("ok"):
        out: dict[str, object] = {"success": True, "request_id": result["request_id"]}
        if idem_cache_key:
            await set_idempotency_response(session, idem_cache_key, dict(out))
        return out
    err = str(result.get("error") or "unknown")
    mapping: dict[str, tuple[int, str]] = {
        "collective_not_found": (404, "Центр не найден или недоступен."),
        "not_studio_central": (400, "Абонементы доступны только в центрах с общим расписанием."),
        "no_owner": (422, "У центра не назначен владелец — напишите администратору."),
        "product_not_found": (404, "Этот абонемент недоступен."),
        "product_inactive": (404, "Этот абонемент больше не продаётся."),
        "trainer_city_missing": (
            422,
            "У центра не заполнен город в профиле. Напишите администратору.",
        ),
        "trainer_service_missing": (
            422,
            "У центра не настроены услуги. Напишите администратору.",
        ),
        "duplicate_pending": (
            409,
            "Заявка на этот абонемент уже отправлена. Дождитесь ответа центра.",
        ),
        "daily_limit": (429, "Заявка на этот абонемент уже отправлялась сегодня."),
        "client_mismatch": (403, "Не удалось подтвердить аккаунт."),
    }
    status_code, detail = mapping.get(err, (400, "Не удалось отправить заявку."))
    raise HTTPException(status_code=status_code, detail=detail)


# --- Referral program (B2B: trainer invites trainer) ---

from src.application.referral_use_cases import (
    ensure_trainer_referral_code,
    get_referral_stats_for_trainer,
    list_referred_trainers,
    REFERRAL_CREDIT_DAYS_PER_REFERRAL,
    REFERRAL_ATTRIBUTION_WINDOW_DAYS,
)


@router.get("/trainer/referral")
async def get_trainer_referral_info(
    session: AsyncSession = Depends(get_session),
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
) -> dict[str, Any]:
    """Get referral info for trainer: code, link, stats, balance."""
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    code = await ensure_trainer_referral_code(session, trainer_id)
    if not code:
        raise HTTPException(status_code=500, detail="Failed to generate referral code")
    stats = await get_referral_stats_for_trainer(session, trainer_id)
    bot_username = Settings().trainer_bot_username or "trainer_bot"
    referral_link = f"https://t.me/{bot_username}?start=ref_{code}"
    return {
        "referral_code": code,
        "referral_link": referral_link,
        "credit_per_referral_days": REFERRAL_CREDIT_DAYS_PER_REFERRAL,
        "attribution_window_days": REFERRAL_ATTRIBUTION_WINDOW_DAYS,
        **stats,
    }


@router.get("/trainer/referral/referred")
async def get_trainer_referred_list(
    session: AsyncSession = Depends(get_session),
    principal: MiniAppPrincipal = Depends(get_trainer_miniapp_principal),
    limit: int = Query(50, ge=1, le=100),
) -> list[dict[str, Any]]:
    """List trainers referred by this trainer."""
    trainer_id = await get_trainer_id_for_webapp_trainer_operations_from_principal(session, principal)
    if not trainer_id:
        raise HTTPException(status_code=403, detail=TRAINER_WEBAPP_FORBIDDEN_DETAIL)
    return await list_referred_trainers(session, trainer_id, limit=limit)


from src.api.routes.webapp_client_hockey import router as _webapp_client_hockey_router
from src.api.routes.webapp_client_hockey_event import router as _webapp_client_hockey_event_router
from src.api.routes.webapp_client_hockey_leagues import router as _webapp_client_hockey_leagues_router
from src.api.routes.webapp_client_hockey_screens import router as _webapp_client_hockey_screens_router
from src.api.routes.webapp_client_hockey_share import router as _webapp_client_hockey_share_router
from src.api.routes.webapp_client_checkins import router as _webapp_client_checkins_router
from src.api.routes.webapp_client_trainer_edges import router as _webapp_client_trainer_edges_router
from src.api.routes.webapp_client_watches import router as _webapp_client_watches_router
from src.api.routes.webapp_client_ice_going import router as _webapp_client_ice_going_router
from src.api.routes.webapp_client_ui_flags import router as _webapp_client_ui_flags_router
from src.api.routes.webapp_client_ice_board import router as _webapp_client_ice_board_router
from src.api.routes.webapp_client_ice_schedule import router as _webapp_client_ice_schedule_router
from src.api.routes.webapp_client_me import router as _webapp_client_me_router
from src.api.routes.webapp_client_tab_timing import router as _webapp_client_tab_timing_router
from src.api.routes.webapp_training_groups import router as _webapp_training_groups_router
from src.api.routes.admin_ice_sessions import router as _admin_ice_sessions_router
from src.api.routes.admin_ice_sources import router as _admin_ice_sources_router
from src.api.routes.admin_ice_inbox import router as _admin_ice_inbox_router
from src.api.routes.admin_place_suggestions import router as _admin_place_suggestions_router
from src.api.routes.webapp_place_suggestions import router as _webapp_place_suggestions_router
from src.api.routes.winter import webapp_router as _winter_webapp_router
from src.api.routes.admin_session_load import router as _admin_session_load_router
from src.api.routes.admin_city_picks import router as _admin_city_picks_router
from src.api.routes.admin_hockey import router as _admin_hockey_router

router.include_router(_webapp_client_trainer_edges_router)
router.include_router(_webapp_client_watches_router)
router.include_router(_webapp_client_ice_going_router)
router.include_router(_webapp_client_ui_flags_router)
router.include_router(_webapp_client_ice_board_router)
router.include_router(_webapp_client_ice_schedule_router)
router.include_router(_webapp_client_me_router)
router.include_router(_webapp_client_tab_timing_router)
router.include_router(_webapp_client_hockey_router)
router.include_router(_webapp_client_hockey_event_router)
router.include_router(_webapp_client_hockey_leagues_router)
router.include_router(_webapp_client_hockey_screens_router)
router.include_router(_webapp_client_hockey_share_router)
router.include_router(_webapp_client_checkins_router)
router.include_router(_webapp_training_groups_router)
router.include_router(_admin_ice_sessions_router)
router.include_router(_admin_ice_sources_router)
router.include_router(_admin_ice_inbox_router)
router.include_router(_admin_place_suggestions_router)
router.include_router(_webapp_place_suggestions_router)
router.include_router(_winter_webapp_router)
router.include_router(_admin_session_load_router)
router.include_router(_admin_city_picks_router)
router.include_router(_admin_hockey_router)
