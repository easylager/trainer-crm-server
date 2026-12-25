"""
Admin bot: moderation of trainers (approve / reject), platform stats Mini App, support inbox, referral management.
"""
import html
import logging
import re

from aiogram import Bot, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.filters import Command, CommandStart
from aiogram.types import BufferedInputFile, CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message, WebAppInfo

from src.application.admin_trainer_journey import get_admin_trainer_journey
from src.application.referral_use_cases import (
    admin_adjust_referral_credit,
    get_referral_credit_balance,
    get_referral_stats_for_trainer,
)
from src.application.stats_use_cases import get_platform_stats
from src.application.support_use_cases import (
    get_support_message,
    list_support_messages,
    reply_support_message,
)
from src.application.admin_moderation_queue import list_trainer_ids_eligible_for_admin_moderation
from src.application.admin_arena_moderation import (
    approve_arena,
    get_arena_pending_row,
    list_arenas_pending_moderation,
    reject_arena,
    set_arena_coordinates,
)
from src.bot.admin_arena_card import format_admin_arena_pending_caption
from src.bot.admin_service_direction_card import (
    CHANGE_TOKEN,
    DECISION_MARK,
    HIDE_TOKEN,
    SERVICE_DIRECTION_PREFIX,
    change_keyboard,
    decision_line,
    direction_keyboard,
    strip_decision,
)
from src.infrastructure.repositories.service_direction_repository import (
    get_service_direction,
    list_directions,
    set_service_direction,
)
from src.application.booking_problem_admin_use_cases import (
    count_booking_problem_reports_for_admin,
    list_booking_problem_reports_for_admin,
)
from src.application.platform_settings_use_cases import (
    WELCOME_TRIAL_PERIOD_DAYS_KEY,
    set_platform_int,
)
from src.application.subscription_invoice_admin_notify import (
    build_admin_subscription_invoice_keyboard,
    format_catalog_modules_short,
    load_subscription_invoice_admin_view,
    trainer_contact_link_html,
    trainer_contact_url,
)
from src.application.subscription_tier_use_cases import (
    SUBSCRIPTION_BILLING_PERIOD_MONTHS,
    SUBSCRIPTION_MODULE_ANALYTICS,
    SUBSCRIPTION_MODULE_GROUPS,
    SUBSCRIPTION_MODULE_ONLINE,
    SUBSCRIPTION_MODULES,
    SUBSCRIPTION_TIER_CRM,
    default_modules_dict,
    format_subscription_label,
    get_module_period_pricing,
    get_tier_period_pricing,
)
from src.application.subscription_use_cases import (
    admin_cancel_pending_subscription_invoice,
    admin_grant_subscription_for_invoice,
    admin_merge_modules_into_current_subscription,
    compute_prorated_module_addon_cost_cents,
    create_catalog_subscription_invoice_for_trainer,
    get_active_paid_subscription_for_merge,
    get_resolved_welcome_trial_days_for_display,
    list_pending_catalog_subscription_invoices,
)
from src.application.trainer_link_token_use_cases import (
    DEFAULT_TRAINER_LINK_EXPIRE_DAYS,
    WELCOME_GRANT_KIND_PAID,
    WELCOME_GRANT_KIND_TRIAL,
    create_trainer_and_issue_welcome_link_token,
    issue_trainer_welcome_link_token,
)
from src.bot.admin_bot_commands import register_admin_bot_commands
from src.application.place_suggestion_use_cases import (
    PlaceSuggestionAdminError,
    approve_place_suggestion,
    count_new_place_suggestions,
)
from src.shared.place_suggestion import PLACE_SUGGEST_APPROVE_PREFIX
from src.application.review_moderation_use_cases import (
    ReviewModerationError,
    list_pending_reviews,
    moderate_review,
)
from src.shared.review_moderation import REVIEW_APPROVE, REVIEW_MOD_PREFIX
from src.application.collective_use_cases import (
    admin_confirm_collective_invoice,
    admin_grant_collective_subscription,
    create_collective_draft,
    get_collective_ops_status,
    get_collective_subscription_status,
    issue_collective_claim_token,
    list_collective_org_format_presets,
    parse_admin_collective_draft_body,
)
from src.application.trainer_profile_pending import (
    build_trainer_profile_for_moderation_card,
    trainer_photo_file_key_for_moderation_ui,
)
from src.application.trainer_use_cases import (
    apply_photo_pending_to_published,
    apply_trainer_profile_pending_to_published,
    apply_moderator_revision_request,
    discard_active_trainer_text_revision_with_feedback,
    get_trainer,
    list_trainer_education,
    moderate_trainer_education_for_profile,
    set_trainer_moderation_feedback,
    update_trainer_status,
)
from src.bot import messages as msg
from src.bot.admin_moderation_card import (
    fetch_city_name,
    format_admin_trainer_moderation_caption,
    split_photo_caption_if_needed,
)
from src.bot.admin_health import fetch_api_health, format_admin_version_message
from src.bot.client_api import resolve_trainer_photo_bytes
from src.bot.handlers.trainer_handlers import (
    _trainer_moderation_profile_approved_reply_markup,
    _trainer_profile_footer_hint,
    _trainer_profile_keyboard,
)
from sqlalchemy import text

from src.infrastructure.db import async_session_factory
from src.infrastructure.repositories import TrainerRepository
from src.infrastructure.db.models import TRAINER_STATUS_ACTIVE, TRAINER_STATUS_DEACTIVATED, TRAINER_STATUS_PENDING_PROFILE
from src.application.trainer_catalog_notify import (
    notify_catalog_approved_again,
    notify_catalog_revision_published,
)
from src.application.trainer_catalog_state import (
    CATALOG_ACTOR_MODERATOR,
    CATALOG_STATE_DRAFT,
    CATALOG_STATE_NEEDS_REVISION,
    CATALOG_STATE_PUBLISHED,
    REASON_ACCOUNT_DEACTIVATED,
    REASON_MODERATOR_APPROVED,
    REASON_MODERATOR_REVISION,
    CatalogStateError,
    set_catalog_state,
)
from src.shared.catalog_visibility import trainer_is_listed, trainer_opted_into_catalog
from src.shared.audit import ACTOR_ADMIN_BOT, audit_log
from src.shared.config import Settings
from src.shared.currency import resolve_trainer_currency
from src.shared.validation import safe_parse_id


router = Router(name="admin")

logger = logging.getLogger(__name__)

ADMIN_APPROVE_PREFIX = "admin:approve:"
ADMIN_REJECT_PREFIX = "admin:reject:"
ADMIN_NEEDS_EDIT_PREFIX = "admin:needs_edit:"

# TASK-046: trainer-created arena moderation queue (separate from trainer profile moderation above).
ADMIN_ARENA_APPROVE_PREFIX = "admin:arena:approve:"
ADMIN_ARENA_REJECT_PREFIX = "admin:arena:reject:"

# In-memory state: admin user_id -> trainer_id (awaiting moderation feedback text)
_admin_awaiting_feedback: dict[int, int] = {}
# admin user_id -> support_id (awaiting reply text)
_admin_awaiting_support_reply: dict[int, int] = {}
ADMIN_SUPPORT_REPLY_PREFIX = "admin:support:reply:"
# admin user_id -> arena_id (awaiting manual "lat, lon" text — geocoding failed at creation)
_admin_awaiting_arena_coords: dict[int, int] = {}
# admin user_id -> hockey_matches.id (ждём счёт вручную: «3:2», «3:2 от», «3:2 б»)
_admin_awaiting_hockey_fix: dict[int, int] = {}
# admin user_id -> (hockey_matches.id, введённый счёт): правка уже разосланного итога ждёт подтверждения «Да»
_admin_pending_hockey_fix: dict[int, tuple[int, str]] = {}


def _is_admin(user_id: int | None) -> bool:
    if not user_id:
        return False
    settings = Settings()
    ids = settings.admin_telegram_ids or []
    return user_id in ids


async def _notify_trainer_education_moderation(
    trainer: dict | None,
    *,
    decision: str,
    reason: str | None = None,
) -> None:
    """Notify trainer in Telegram about education moderation result."""
    if not trainer:
        return
    telegram_id = trainer.get("telegram_id")
    if not telegram_id:
        return
    settings = Settings()
    if not settings.telegram_bot_token_trainer:
        return
    bot = Bot(
        token=settings.telegram_bot_token_trainer,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    try:
        if decision == "approved":
            text = msg.TRAINER_EDUCATION_MODERATION_APPROVED
        else:
            text = msg.TRAINER_EDUCATION_MODERATION_REJECTED.format(
                reason=html.escape((reason or "").strip() or "Причина не указана")
            )
        await bot.send_message(chat_id=telegram_id, text=text)
    except Exception:
        pass
    finally:
        await bot.session.close()


async def _trainer_bot_send_html_with_profile_button(telegram_id: int, html_body: str) -> None:
    """Send HTML to trainer bot with the same «Профиль» Web App button as /profile (no raw URL links)."""
    settings = Settings()
    if not settings.telegram_bot_token_trainer:
        return
    kb = _trainer_profile_keyboard()
    if kb is None:
        html_body = html_body + _trainer_profile_footer_hint()
    bot = Bot(token=settings.telegram_bot_token_trainer, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    try:
        await bot.send_message(chat_id=telegram_id, text=html_body, reply_markup=kb)
    except Exception:
        pass
    finally:
        await bot.session.close()


async def _notify_trainer_profile_moderation_feedback(trainer: dict | None, feedback_text: str) -> None:
    """Notify trainer in Telegram when admin leaves profile moderation comment (needs edit)."""
    if not trainer:
        return
    text = (feedback_text or "").strip()
    if not text:
        return
    telegram_id = trainer.get("telegram_id")
    if not telegram_id:
        return
    safe_feedback = html.escape(text)
    body = msg.TRAINER_PROFILE_MODERATION_FEEDBACK_PUSH.format(feedback=safe_feedback)
    body += msg.TRAINER_PROFILE_MODERATION_FEEDBACK_PUSH_FOOTER
    await _trainer_bot_send_html_with_profile_button(int(telegram_id), body)


async def _trainer_bot_send_moderation_profile_approved(telegram_id: int) -> None:
    """HTML push: celebratory catalog approval + WebApp row «Профиль» + «Статистика»."""
    settings = Settings()
    if not settings.telegram_bot_token_trainer:
        return
    html_body = msg.TRAINER_MODERATION_PROFILE_APPROVED
    kb = _trainer_moderation_profile_approved_reply_markup()
    if kb is None:
        html_body = html_body + _trainer_profile_footer_hint()
    bot = Bot(token=settings.telegram_bot_token_trainer, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    try:
        await bot.send_message(chat_id=telegram_id, text=html_body, reply_markup=kb)
    except Exception:
        pass
    finally:
        await bot.session.close()


async def _notify_trainer_moderation_approved(trainer: dict | None) -> None:
    """Notify trainer of first-time catalog approval only (not silent re-approval of profile edits)."""
    if not trainer:
        return
    telegram_id = trainer.get("telegram_id")
    if not telegram_id:
        return
    await _trainer_bot_send_moderation_profile_approved(int(telegram_id))


async def _notify_trainer_moderation_rejected(trainer: dict | None) -> None:
    """Notify trainer that the profile was rejected (deactivated / not in catalog)."""
    if not trainer:
        return
    telegram_id = trainer.get("telegram_id")
    if not telegram_id:
        return
    await _trainer_bot_send_html_with_profile_button(int(telegram_id), msg.TRAINER_MODERATION_PROFILE_REJECTED)


async def _send_trainer_for_moderation(message: Message, trainer_id: int) -> None:
    async with async_session_factory() as session:
        trainer = await get_trainer(session, trainer_id)
        education_items = await list_trainer_education(session, trainer_id, public_only=False)
        city_name = None
        currency = "BYN"
        if trainer:
            city_name = await fetch_city_name(session, (trainer.get("profile") or {}).get("city_id"))
            currency = await resolve_trainer_currency(session, trainer_id)
    if not trainer:
        await message.answer(f"Тренер #{trainer_id} не найден.")
        return
    caption = format_admin_trainer_moderation_caption(
        trainer, education_items or [], city_name=city_name, currency=currency
    )
    trainer_named = build_trainer_profile_for_moderation_card(dict(trainer))
    profile = trainer_named.get("profile") or {}
    name_plain = ((profile.get("first_name") or "") + " " + (profile.get("last_name") or "")).strip() or "—"
    keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(
                text=msg.ADMIN_BUTTON_APPROVE,
                callback_data=f"{ADMIN_APPROVE_PREFIX}{trainer_id}",
            ),
            InlineKeyboardButton(
                text=msg.ADMIN_BUTTON_REJECT,
                callback_data=f"{ADMIN_REJECT_PREFIX}{trainer_id}",
            ),
        ],
        [
            InlineKeyboardButton(
                text=msg.ADMIN_BUTTON_NEEDS_EDIT,
                callback_data=f"{ADMIN_NEEDS_EDIT_PREFIX}{trainer_id}",
            ),
        ],
    ])

    # Staged photo (active) or published trainer_photos
    file_key = trainer_photo_file_key_for_moderation_ui(trainer)
    body = await resolve_trainer_photo_bytes(file_key) if file_key else None
    if not body and file_key:
        logger.warning(
            "admin moderation: resolve_trainer_photo_bytes empty trainer_id=%s file_key=%s",
            trainer_id,
            file_key,
        )
    if body:
        photo_caption, continuation = split_photo_caption_if_needed(
            caption, trainer_id=trainer_id, name_plain=name_plain
        )
        try:
            if continuation:
                await message.answer_photo(
                    BufferedInputFile(body, filename="photo.jpg"),
                    caption=photo_caption,
                )
                await message.answer(continuation, reply_markup=keyboard)
            else:
                await message.answer_photo(
                    BufferedInputFile(body, filename="photo.jpg"),
                    caption=photo_caption,
                    reply_markup=keyboard,
                )
            return
        except Exception as e:
            logger.warning(
                "admin moderation photo send failed trainer_id=%s: %s",
                trainer_id,
                e,
            )
    # Text-only or photo path failed
    text_out = caption
    if len(text_out) > 4090:
        text_out = text_out[:4070] + "\n\n<i>…сообщение обрезано (лимит Telegram)</i>"
    await message.answer(text_out, reply_markup=keyboard)


@router.message(CommandStart())
async def cmd_start(message: Message) -> None:
    user_id = message.from_user.id if message.from_user else 0
    if not _is_admin(user_id):
        await message.answer(msg.ADMIN_NO_ACCESS)
        return
    try:
        await register_admin_bot_commands(message.bot)
    except Exception:
        pass
    await message.answer(msg.ADMIN_START)


def _admin_stats_message(s: dict) -> str:
    """Short founder pulse when Mini App URL is not configured."""
    parts = ["📊 <b>Сейчас</b>\n"]
    parts.append(f"• Занятия сегодня: <b>{s.get('bookings_today', 0)}</b>")
    parts.append(f"• На неделю впереди: <b>{s.get('bookings_upcoming_week', 0)}</b>")
    parts.append(f"• Живые тренеры за 7 дн: <b>{s.get('trainers_live_7d', 0)}</b>")
    parts.append(f"• Занятия за 7 дн: <b>{s.get('sessions_7d', 0)}</b>")
    mrr = (s.get("mrr_cents") or 0) / 100
    mrr_s = f"{mrr:.0f}" if mrr == int(mrr) else f"{mrr:.2f}"
    parts.append(f"• MRR: <b>{mrr_s}</b> · платных подписок: <b>{s.get('active_paid_subscriptions', 0)}</b>")
    action = int(s.get("action_count") or 0)
    parts.append("")
    parts.append(f"Сделать сегодня: <b>{action}</b>")
    if s.get("trainers_pending_moderation"):
        parts.append(f"• модерация: {s['trainers_pending_moderation']} — /pending")
    if s.get("support_new_count"):
        parts.append(f"• поддержка: {s['support_new_count']} — /support")
    exp = s.get("action_expiring_paid") or []
    if exp:
        parts.append(f"• истекают платные ≤7 дн: {len(exp)}")
    sleep = s.get("action_sleeping_paid") or []
    if sleep:
        parts.append(f"• платящие без записи >14 дн: {len(sleep)}")
    ghosts = s.get("ghost_trainers_count") or 0
    if ghosts:
        parts.append(f"\n<i>Пустых регистраций без Telegram: {ghosts}</i>")
    return "\n".join(parts)


@router.callback_query(lambda c: c.data == "admin:menu:pending")
async def admin_menu_pending(callback: CallbackQuery) -> None:
    if not _is_admin(callback.from_user.id if callback.from_user else 0):
        await callback.answer("Нет доступа", show_alert=True)
        return
    await callback.answer()
    await callback.message.answer("Используйте команду /pending для очереди тренеров на модерацию.")


@router.callback_query(lambda c: c.data == "admin:menu:support")
async def admin_menu_support(callback: CallbackQuery) -> None:
    if not _is_admin(callback.from_user.id if callback.from_user else 0):
        await callback.answer("Нет доступа", show_alert=True)
        return
    await callback.answer()
    async with async_session_factory() as session:
        items = await list_support_messages(session, limit=15, status=None)
    if not items:
        await callback.message.answer(msg.ADMIN_SUPPORT_EMPTY)
        return
    parts = [msg.ADMIN_SUPPORT_LIST_TITLE]
    kb_rows = []
    for it in items:
        role = "тренер" if it.get("from_role") == "trainer" else "клиент"
        date_str = (it.get("created_at") or "")[:10] if it.get("created_at") else ""
        text_preview = (it.get("message_text") or "")[:80].replace("\n", " ")
        if len((it.get("message_text") or "")) > 80:
            text_preview += "..."
        parts.append(msg.ADMIN_SUPPORT_ITEM.format(id=it["id"], role=role, date=date_str, text=text_preview))
        kb_rows.append([InlineKeyboardButton(
            text=f"Ответить #{it['id']}",
            callback_data=f"{ADMIN_SUPPORT_REPLY_PREFIX}{it['id']}",
        )])
    await callback.message.answer(
        "\n".join(parts),
        reply_markup=InlineKeyboardMarkup(inline_keyboard=kb_rows),
    )


@router.callback_query(lambda c: c.data and c.data.startswith(ADMIN_SUPPORT_REPLY_PREFIX))
async def admin_support_reply_start(callback: CallbackQuery) -> None:
    if not _is_admin(callback.from_user.id if callback.from_user else 0):
        await callback.answer("Нет доступа", show_alert=True)
        return
    support_id = safe_parse_id(callback.data[len(ADMIN_SUPPORT_REPLY_PREFIX) :])
    if support_id is None:
        await callback.answer("Ошибка", show_alert=True)
        return
    await callback.answer()
    _admin_awaiting_support_reply[callback.from_user.id] = support_id  # type: ignore[union-attr]
    await callback.message.answer(msg.ADMIN_SUPPORT_REPLY_PROMPT)


@router.message(Command("support"))
async def cmd_support(message: Message) -> None:
    """List support tickets and allow reply."""
    if not _is_admin(message.from_user.id if message.from_user else 0):
        await message.answer(msg.ADMIN_NO_ACCESS)
        return
    async with async_session_factory() as session:
        items = await list_support_messages(session, limit=15, status=None)
    if not items:
        await message.answer(msg.ADMIN_SUPPORT_EMPTY)
        return
    parts = [msg.ADMIN_SUPPORT_LIST_TITLE]
    kb_rows = []
    for it in items:
        role = "тренер" if it.get("from_role") == "trainer" else "клиент"
        date_str = (it.get("created_at") or "")[:10] if it.get("created_at") else ""
        text_preview = (it.get("message_text") or "")[:80].replace("\n", " ")
        if len((it.get("message_text") or "")) > 80:
            text_preview += "..."
        parts.append(msg.ADMIN_SUPPORT_ITEM.format(id=it["id"], role=role, date=date_str, text=text_preview))
        kb_rows.append([InlineKeyboardButton(
            text=f"Ответить #{it['id']}",
            callback_data=f"{ADMIN_SUPPORT_REPLY_PREFIX}{it['id']}",
        )])
    await message.answer(
        "\n".join(parts),
        reply_markup=InlineKeyboardMarkup(inline_keyboard=kb_rows),
    )


@router.message(Command("version"))
async def cmd_version(message: Message) -> None:
    """Deploy label + GET /health (API + DB + S3)."""
    if not _is_admin(message.from_user.id if message.from_user else 0):
        await message.answer(msg.ADMIN_NO_ACCESS)
        return
    settings = Settings()
    health = await fetch_api_health()
    text = format_admin_version_message(settings, health)
    await message.answer(text, parse_mode=ParseMode.HTML)


def _admin_problem_report_slot_and_created(it: dict) -> tuple[str, str]:
    sd, st, et = it.get("slot_date"), it.get("start_time"), it.get("end_time")
    slot_s = "—"
    if sd is not None:
        dpart = sd.strftime("%d.%m.%y") if hasattr(sd, "strftime") else str(sd)
        t1 = st.strftime("%H:%M") if st and hasattr(st, "strftime") else ""
        t2 = et.strftime("%H:%M") if et and hasattr(et, "strftime") else ""
        slot_s = f"{dpart} {t1}–{t2}".strip()
    ca = it.get("created_at")
    if ca is not None and hasattr(ca, "isoformat"):
        created_s = ca.isoformat(timespec="seconds")
    else:
        created_s = str(ca or "—")
    return slot_s, created_s


@router.message(Command("problem_reports"))
async def cmd_problem_reports(message: Message) -> None:
    """E6 T6.2: list immutable problem reports (optional blacklist candidates, offset pagination)."""
    if not _is_admin(message.from_user.id if message.from_user else 0):
        await message.answer(msg.ADMIN_NO_ACCESS)
        return
    parts = (message.text or "").split()
    blacklist_only = False
    offset = 0
    if len(parts) >= 2:
        if parts[1].lower() == "blacklist":
            blacklist_only = True
            if len(parts) >= 3:
                try:
                    offset = max(0, int(parts[2]))
                except ValueError:
                    await message.answer("Смещение: целое число, напр. <code>/problem_reports blacklist 15</code>.")
                    return
        else:
            try:
                offset = max(0, int(parts[1]))
            except ValueError:
                await message.answer("Некорректный аргумент. См. <code>/problem_reports</code>.")
                return

    page_limit = 12
    async with async_session_factory() as session:
        total = await count_booking_problem_reports_for_admin(session, blacklist_only=blacklist_only)
        items = await list_booking_problem_reports_for_admin(
            session,
            limit=page_limit,
            offset=offset,
            blacklist_only=blacklist_only,
        )

    head = msg.ADMIN_PROBLEM_REPORTS_TITLE
    if blacklist_only:
        head += msg.ADMIN_PROBLEM_REPORTS_FILTER_BLACKLIST
    if not items:
        await message.answer(
            head + msg.ADMIN_PROBLEM_REPORTS_EMPTY,
            parse_mode=ParseMode.HTML,
        )
        return

    audit_log(
        "admin_problem_reports_list_viewed",
        ACTOR_ADMIN_BOT,
        message.from_user.id if message.from_user else 0,
        payload={
            "blacklist_only": blacklist_only,
            "offset": offset,
            "rows_returned": len(items),
        },
    )

    lines: list[str] = [head]
    for i, it in enumerate(items, start=1):
        bl_lbl = "канд. blacklist" if it.get("blacklist_candidate") else "—"
        pol = (it.get("policy_breach_code") or "").strip()
        bl_extra = f"{bl_lbl} ({pol})" if pol else bl_lbl
        slot_s, created_s = _admin_problem_report_slot_and_created(it)
        lines.append(
            msg.ADMIN_PROBLEM_REPORTS_LINE.format(
                n=i,
                rid=it["id"],
                bid=it["booking_id"],
                tid=it["trainer_id"],
                preset=html.escape(it.get("preset_id") or ""),
                pclass=html.escape(it.get("payment_class") or ""),
                bl=html.escape(bl_extra),
                status=html.escape(it.get("booking_status") or ""),
                slot=html.escape(slot_s),
                created=html.escape(created_s),
            )
        )
    footer = msg.ADMIN_PROBLEM_REPORTS_FOOTER.format(shown=len(items), total=total)
    out = "".join(lines) + footer
    if len(out) > 4090:
        out = out[:4070] + "\n\n<i>…обрезано (лимит Telegram)</i>"
    await message.answer(out, parse_mode=ParseMode.HTML)


@router.message(Command("stats"))
async def cmd_stats(message: Message) -> None:
    """Open platform analytics: pulse, money, trainers, history."""
    if not _is_admin(message.from_user.id if message.from_user else 0):
        await message.answer(msg.ADMIN_NO_ACCESS)
        return
    base = (Settings().webapp_base_url or "").rstrip("/")
    if not base:
        async with async_session_factory() as session:
            s = await get_platform_stats(session)
        await message.answer(_admin_stats_message(s), parse_mode=ParseMode.HTML)
        return

    def _wa(label: str, slug: str) -> InlineKeyboardButton:
        return InlineKeyboardButton(text=label, web_app=WebAppInfo(url=f"{base}/webapp/{slug}"))

    keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [_wa("📊 Сейчас", "admin-stats"), _wa("💰 Деньги", "admin-money")],
        [_wa("👥 Тренеры", "admin-trainers"), _wa("🕓 История", "admin-activity")],
        [_wa("🧭 Путь тренеров", "admin-journey")],
    ])
    await message.answer(
        "📊 <b>Что происходит с системой</b>\n\n"
        "<b>Сейчас</b> — пульс дня и кому ответить.\n"
        "<b>Деньги</b> — MRR, оплаты, висящие счета.\n"
        "<b>Тренеры</b> — кто платит, кто работает, кто молчит.\n"
        "<b>История</b> — лог действий.\n"
        "<b>Путь тренеров</b> — кто где остановился, кому написать.",
        parse_mode=ParseMode.HTML,
        reply_markup=keyboard,
    )


@router.message(Command("ice_inbox"))
async def cmd_ice_inbox(message: Message) -> None:
    """Open the schedule screenshots inbox (review parsed schedules, publish)."""
    if not _is_admin(message.from_user.id if message.from_user else 0):
        await message.answer(msg.ADMIN_NO_ACCESS)
        return
    base = (Settings().webapp_base_url or "").rstrip("/")
    if not base:
        await message.answer("WEBAPP_BASE_URL не задан — список недоступен.")
        return
    keyboard = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="Открыть входящие", web_app=WebAppInfo(url=f"{base}/webapp/admin-ice-inbox"))
    ]])
    await message.answer(
        "📥 <b>Скрины расписаний</b>\nПроверьте разобранное и опубликуйте.",
        parse_mode=ParseMode.HTML,
        reply_markup=keyboard,
    )


@router.message(Command("suggestions"))
async def cmd_suggestions(message: Message) -> None:
    """Заявки «места от людей» (PDEC-028): счётчик новых и кнопка в админский Mini App."""
    if not _is_admin(message.from_user.id if message.from_user else 0):
        await message.answer(msg.ADMIN_NO_ACCESS)
        return
    base = (Settings().webapp_base_url or "").rstrip("/")
    if not base:
        await message.answer("WEBAPP_BASE_URL не задан — список недоступен.")
        return
    async with async_session_factory() as session:
        new_count = await count_new_place_suggestions(session)
    keyboard = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="Открыть заявки", web_app=WebAppInfo(url=f"{base}/webapp/admin-place-suggestions"))
    ]])
    await message.answer(
        f"📍 <b>Места от людей</b>\nНовых заявок: {new_count}",
        parse_mode=ParseMode.HTML,
        reply_markup=keyboard,
    )


def format_place_suggestion_approved(sid: int, result: dict, *, base_url: str) -> str:
    """«Опубликовано: <ссылка>» или почему место пока не видно в каталоге."""
    url = f"{(base_url or '').rstrip('/')}{result.get('url') or ''}"
    hidden = []
    if not result.get("published"):
        hidden.append("карточка — черновик")
    if result.get("city_kept_inactive"):
        hidden.append("город скрыт")
    if result.get("country_not_public"):
        hidden.append("страна вне каталога")
    if not hidden:
        return f"Опубликовано: {html.escape(url)}"
    return (
        f"Заявка №{int(sid)} одобрена, но место пока не видно в каталоге: "
        f"{', '.join(hidden)}.\n{html.escape(url)}"
    )


async def _drop_place_suggestion_buttons(callback: CallbackQuery, sid: int) -> None:
    if not isinstance(callback.message, Message):
        return  # сообщение недоступно (старое/удалённое) — кнопки снять нельзя
    try:
        await callback.message.edit_reply_markup(reply_markup=None)
    except Exception:  # noqa: BLE001
        logger.warning("place suggestion approve: failed to drop markup sid=%s", sid, exc_info=True)


_ALERT_MAX = 200  # лимит Telegram на текст show_alert


@router.callback_query(lambda c: c.data and c.data.startswith(PLACE_SUGGEST_APPROVE_PREFIX))
async def on_place_suggestion_approve(callback: CallbackQuery) -> None:
    """«Одобрить как есть» из уведомления о новой заявке — тот же use case, что у админки."""
    user_id = callback.from_user.id if callback.from_user else 0
    if not _is_admin(user_id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    sid = safe_parse_id(callback.data[len(PLACE_SUGGEST_APPROVE_PREFIX):])
    if sid is None:
        await callback.answer()
        return
    try:
        async with async_session_factory() as session:
            result = await approve_place_suggestion(session, sid, admin_id=user_id)
    except PlaceSuggestionAdminError as exc:
        if exc.code == "closed":
            await callback.answer("Заявка уже разобрана", show_alert=True)
            await _drop_place_suggestion_buttons(callback, sid)
        else:
            await callback.answer(str(exc)[:_ALERT_MAX], show_alert=True)
        return
    except Exception:  # noqa: BLE001
        logger.exception("place suggestion approve failed sid=%s", sid)
        await callback.answer("Не удалось одобрить, см. логи", show_alert=True)
        return
    audit_log("place_suggestion.approved", ACTOR_ADMIN_BOT, user_id, {"suggestion_id": sid, **{
        k: result.get(k) for k in ("arena_id", "city_id", "city_created")
    }})
    reply = format_place_suggestion_approved(sid, result, base_url=Settings().webapp_base_url or "")
    if not isinstance(callback.message, Message):
        await callback.answer(html.unescape(reply)[:_ALERT_MAX], show_alert=True)
        return
    await _drop_place_suggestion_buttons(callback, sid)
    await callback.message.answer(reply, parse_mode=ParseMode.HTML)
    await callback.answer()


@router.message(Command("reviews"))
async def cmd_reviews(message: Message) -> None:
    """Отзывы на проверку: до 10 карточек с «Подтвердить» / «Отклонить» (остальное — следующим вызовом)."""
    if not _is_admin(message.from_user.id if message.from_user else 0):
        await message.answer(msg.ADMIN_NO_ACCESS)
        return
    from src.application.review_moderation_notify import format_review_card, review_keyboard
    from src.application.review_moderation_use_cases import load_review_for_moderation

    async with async_session_factory() as session:
        ids = await list_pending_reviews(session, limit=10)
        reviews = [await load_review_for_moderation(session, rid) for rid in ids]
    reviews = [r for r in reviews if r]
    if not reviews:
        await message.answer("Отзывов на проверку нет.")
        return
    for r in reviews:
        await message.answer(format_review_card(r), parse_mode=ParseMode.HTML, reply_markup=review_keyboard(r["id"]))


@router.callback_query(lambda c: c.data and c.data.startswith(REVIEW_MOD_PREFIX))
async def on_review_moderation(callback: CallbackQuery) -> None:
    """«Подтвердить» / «Отклонить» под карточкой отзыва: публично виден только подтверждённый текст."""
    user_id = callback.from_user.id if callback.from_user else 0
    if not _is_admin(user_id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    action, _, raw_id = callback.data[len(REVIEW_MOD_PREFIX):].partition(":")
    rating_id = safe_parse_id(raw_id)
    if rating_id is None or action not in (REVIEW_APPROVE, "no"):
        await callback.answer()
        return
    approve = action == REVIEW_APPROVE
    message = callback.message if isinstance(callback.message, Message) else None
    try:
        async with async_session_factory() as session:
            await moderate_review(session, rating_id, approve=approve, admin_id=user_id)
    except ReviewModerationError as exc:
        await callback.answer("Отзыв уже разобран" if exc.code == "closed" else "Отзыв не найден", show_alert=True)
        if message is not None:
            try:
                await message.edit_reply_markup(reply_markup=None)
            except Exception:  # noqa: BLE001
                logger.warning("review moderation: failed to drop markup id=%s", rating_id, exc_info=True)
        return
    except Exception:  # noqa: BLE001
        logger.exception("review moderation failed id=%s", rating_id)
        await callback.answer("Не удалось сохранить, см. логи", show_alert=True)
        return
    audit_log("review.approved" if approve else "review.rejected", ACTOR_ADMIN_BOT, user_id, {"rating_id": rating_id})
    verdict = "✅ Подтверждён — виден на сайте" if approve else "❌ Отклонён — на сайте не появится"
    if message is not None:
        try:
            await message.edit_text(
                f"{message.html_text}\n\n<b>{verdict}</b> · {html.escape(_admin_label(callback.from_user))}",
                parse_mode=ParseMode.HTML,
                reply_markup=None,
            )
        except Exception:  # noqa: BLE001
            logger.warning("review moderation: failed to edit card id=%s", rating_id, exc_info=True)
    await callback.answer(verdict[:_ALERT_MAX])


def _admin_label(user) -> str:
    if user.username:
        return f"@{user.username}"
    return user.full_name or str(user.id)


@router.callback_query(lambda c: c.data and c.data.startswith(SERVICE_DIRECTION_PREFIX))
async def on_service_direction(callback: CallbackQuery) -> None:
    """«Своя услуга #N»: привязать к направлению каталога, «Не показывать» или «Сменить»."""
    user_id = callback.from_user.id if callback.from_user else 0
    if not _is_admin(user_id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    sid_raw, _, action = callback.data[len(SERVICE_DIRECTION_PREFIX):].partition(":")
    sid = safe_parse_id(sid_raw)
    direction_id = None if action == HIDE_TOKEN else safe_parse_id(action)
    if sid is None or not action or (action not in (HIDE_TOKEN, CHANGE_TOKEN) and direction_id is None):
        await callback.answer()
        return
    message = callback.message if isinstance(callback.message, Message) else None
    base = strip_decision(message.html_text) if message else ""
    try:
        async with async_session_factory() as session:
            if action == CHANGE_TOKEN:
                directions = await list_directions(session)
            else:
                result = await set_service_direction(session, sid, direction_id, admin_id=user_id)
                state = await get_service_direction(session, sid)
    except Exception:  # noqa: BLE001
        logger.exception("service direction failed sid=%s action=%s", sid, action)
        await callback.answer("Не удалось сохранить, см. логи", show_alert=True)
        return
    if action == CHANGE_TOKEN:
        if message:
            await message.edit_text(
                base, parse_mode=ParseMode.HTML, reply_markup=direction_keyboard(sid, directions)
            )
        await callback.answer()
        return
    if result in ("not_found", "not_custom", "bad_direction"):
        await callback.answer(
            "Услуга или направление уже недоступны" if result != "not_custom" else "Это не своя услуга тренера",
            show_alert=True,
        )
        return
    if result == "changed":
        audit_log("service.direction_set", ACTOR_ADMIN_BOT, user_id, {"service_id": sid, "direction_id": direction_id})
    if message:
        # Повтор того же выбора показывает реальное решение (его автора), а не нажавшего вторым.
        label = _admin_label(callback.from_user)
        if result == "unchanged" and state and state["decided_by"] not in (None, user_id):
            label = f"id {state['decided_by']}"
        text = base + DECISION_MARK + decision_line(state["direction_name"] if state else None, label)
        if text != message.html_text:
            await message.edit_text(text, parse_mode=ParseMode.HTML, reply_markup=change_keyboard(sid))
    await callback.answer("Готово" if result == "changed" else "Уже выбрано")


@router.message(Command("ice_sources"))
async def cmd_ice_sources(message: Message) -> None:
    """Open the ice schedule sources list (link, collection mode, posting days)."""
    if not _is_admin(message.from_user.id if message.from_user else 0):
        await message.answer(msg.ADMIN_NO_ACCESS)
        return
    base = (Settings().webapp_base_url or "").rstrip("/")
    if not base:
        await message.answer("WEBAPP_BASE_URL не задан — список недоступен.")
        return
    keyboard = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="Открыть источники", web_app=WebAppInfo(url=f"{base}/webapp/admin-ice-sources"))
    ]])
    await message.answer(
        "🧊 <b>Источники расписаний</b>\nСсылка на источник, как забираем и в какие дни выкладывают.",
        parse_mode=ParseMode.HTML,
        reply_markup=keyboard,
    )


@router.message(Command("journey"))
async def cmd_journey(message: Message) -> None:
    """Open the trainer journey list (who stopped at which onboarding step)."""
    if not _is_admin(message.from_user.id if message.from_user else 0):
        await message.answer(msg.ADMIN_NO_ACCESS)
        return
    base = (Settings().webapp_base_url or "").rstrip("/")
    if not base:
        await message.answer("WEBAPP_BASE_URL не задан — список недоступен.")
        return
    async with async_session_factory() as session:
        data = await get_admin_trainer_journey(
            session, exclude_telegram_ids=list(Settings().admin_telegram_ids or [])
        )
    items = data["items"]
    working = sum(1 for i in items if i["working"])
    no_client = sum(1 for i in items if 4 <= i["reached"] <= 5)
    not_written = sum(1 for i in items if not i["working"] and not i["contacted_at"])
    keyboard = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(
            text="Открыть список", web_app=WebAppInfo(url=f"{base}/webapp/admin-journey")
        )
    ]])
    await message.answer(
        f"🧭 <b>Путь тренеров</b>\n{data['total']} в системе, новые сверху.\n\n"
        f"Без первого клиента: {no_client}\n"
        f"Работают с записями: {working}\n"
        f"Застряли, и мы ещё не писали: {not_written}",
        parse_mode=ParseMode.HTML,
        reply_markup=keyboard,
    )


@router.message(Command("dicts"))
async def cmd_dicts(message: Message) -> None:
    """Open cities & arenas Mini App."""
    if not _is_admin(message.from_user.id if message.from_user else 0):
        await message.answer(msg.ADMIN_NO_ACCESS)
        return
    base = Settings().webapp_base_url or ""
    url = f"{base.rstrip('/')}/webapp/admin-dicts" if base else ""
    if not url:
        await message.answer("Не настроен webapp_base_url. Укажите в .env.")
        return
    await message.answer(
        "🏙 Города и арены",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="Открыть справочники", web_app=WebAppInfo(url=url))],
        ]),
    )


@router.message(Command("hockey"))
async def cmd_hockey(message: Message) -> None:
    """Матчи «Кто кого»: проверить итоги и ввести счёт, если источники не сошлись."""
    if not _is_admin(message.from_user.id if message.from_user else 0):
        await message.answer(msg.ADMIN_NO_ACCESS)
        return
    base = Settings().webapp_base_url or ""
    url = f"{base.rstrip('/')}/webapp/admin-hockey" if base else ""
    if not url:
        await message.answer("Не настроен webapp_base_url. Укажите в .env.")
        return
    await message.answer(
        "🏒 Матчи «КТО КОГО» — итоги и ручной ввод счёта",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="Открыть матчи", web_app=WebAppInfo(url=url))],
        ]),
    )
    await _send_hockey_queue(message)


def _hockey_markup(rows: list[list[dict]]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(**b) for b in row] for row in rows])


async def _send_hockey_queue(message: Message) -> None:
    """Очередь ручной проверки итогов Экстралиги и месяцы, которые можно закрыть сразу (TASK-334 S6)."""
    from datetime import datetime, timezone

    from src.application.hockey_races import pending_month_closures
    from src.application.hockey_review import (
        month_close_buttons,
        month_close_text,
        review_buttons,
        recent_final_text,
        recent_finals,
        review_queue,
        review_text,
    )
    from src.application.hockey_notices import rescore_audience

    now = datetime.now(timezone.utc)
    async with async_session_factory() as session:
        queue = await review_queue(session)
        months = await pending_month_closures(session, now=now)
        finals = [(row, await rescore_audience(session, row.id)) for row in await recent_finals(session, now=now)]
    for item in queue:
        await message.answer(review_text(item), reply_markup=_hockey_markup(review_buttons(item)))
    for row, delivered in finals:
        await message.answer(
            recent_final_text(row, delivered),
            reply_markup=_hockey_markup([[{"text": "Поправить", "callback_data": f"hk:fix:{row.id}"}]]),
        )
    for entry in months:
        await message.answer(month_close_text(entry), reply_markup=_hockey_markup(month_close_buttons(entry)))
    if not queue and not months and not finals:
        await message.answer("Очередь пуста: итогов на проверке, недавних итогов и месяцев к закрытию нет.")


async def _hockey_guard(callback: CallbackQuery) -> bool:
    if not _is_admin(callback.from_user.id if callback.from_user else 0):
        await callback.answer("Нет доступа", show_alert=True)
        return False
    return True


def _hockey_match_id(callback: CallbackQuery) -> int | None:
    try:
        return int((callback.data or "").rsplit(":", 1)[-1])
    except ValueError:
        return None


async def _hockey_close_card(callback: CallbackQuery, line: str) -> None:
    await callback.answer(line, show_alert=True)
    if callback.message is not None:
        try:
            await callback.message.edit_reply_markup(reply_markup=None)
        except Exception:  # noqa: BLE001 — карточка могла быть уже изменена
            pass
        await callback.message.answer(line)


@router.callback_query(lambda c: c.data and c.data.startswith("hk:ok:"))
async def on_hockey_accept(callback: CallbackQuery) -> None:
    """Принять счёт последнего опроса hockey.by."""
    from datetime import datetime, timezone

    from src.application.hockey_review import ReviewError, accept_probe

    if not await _hockey_guard(callback):
        return
    match_id = _hockey_match_id(callback)
    if match_id is None:
        await callback.answer()
        return
    async with async_session_factory() as session:
        try:
            title = await accept_probe(session, match_id, now=datetime.now(timezone.utc))
            await session.commit()
        except ReviewError as exc:
            await callback.answer(str(exc), show_alert=True)
            return
    audit_log("hockey.review_accept", ACTOR_ADMIN_BOT, callback.from_user.id, {"match_id": match_id})
    await _hockey_close_card(callback, f"Итог принят: {title}. Очки посчитаны.")


@router.callback_query(lambda c: c.data and c.data.startswith("hk:fix:"))
async def on_hockey_fix(callback: CallbackQuery) -> None:
    """«Поправить»: ждём счёт сообщением."""
    if not await _hockey_guard(callback):
        return
    match_id = _hockey_match_id(callback)
    if match_id is None:
        await callback.answer()
        return
    _admin_awaiting_hockey_fix[callback.from_user.id] = match_id
    # Итог уже записан, но, возможно, не разослан: пока админ правит, рассылку держим (до HOLD_FOR).
    from datetime import datetime, timezone

    from src.application.hockey_review import hold_delivery

    async with async_session_factory() as session:
        await hold_delivery(session, match_id, now=datetime.now(timezone.utc))
        await session.commit()
    await callback.answer()
    await callback.message.answer(
        "Пришлите счёт: 3:2 — основное время, 3:2 от — овертайм, 3:2 б — буллиты. Отмена — /cancel."
    )


async def _hockey_apply_fix(answer, user_id: int, match_id: int, raw: str) -> bool:
    """Записать счёт и ответить админу: что записано, сколько игроков получат исправление. False — ввод не принят."""
    from datetime import datetime, timezone

    from src.application.hockey_notices import pending_rescores
    from src.application.hockey_review import ReviewError, fix_result

    async with async_session_factory() as session:
        try:
            title = await fix_result(session, match_id, raw=raw, now=datetime.now(timezone.utc))
            notified = await pending_rescores(session, match_id)
            await session.commit()
        except ReviewError as exc:
            await answer(f"{exc} (или /cancel)")
            return False
    audit_log("hockey.review_fix", ACTOR_ADMIN_BOT, user_id, {"match_id": match_id, "raw": raw[:20]})
    if notified:
        await answer(f"Счёт записан: {title}. Очки пересчитаны. Исправление уйдёт {notified} игрокам.")
    else:
        await answer(f"Счёт записан: {title}. Очки посчитаны.")
    return True


@router.callback_query(lambda c: c.data and c.data.startswith("hk:okd:"))
async def on_hockey_auto_ok(callback: CallbackQuery) -> None:
    """«Всё верно» под сообщением об автоитоге: ничего не меняет (рассылка идёт и без нажатия), снимает кнопки."""
    from src.application.hockey_review import release_hold

    if not await _hockey_guard(callback):
        return
    match_id = _hockey_match_id(callback)
    if match_id is None:
        await callback.answer()
        return
    async with async_session_factory() as session:
        await release_hold(session, match_id)  # если до этого нажимали «Поправить» и передумали
        await session.commit()
    _admin_awaiting_hockey_fix.pop(callback.from_user.id, None)
    await callback.answer("Подтверждено")
    try:
        await callback.message.edit_text((callback.message.html_text or "") + "\n\nПодтверждено.", reply_markup=None)
    except Exception:  # noqa: BLE001 — сообщение могло быть изменено; хотя бы снимем кнопки
        try:
            await callback.message.edit_reply_markup(reply_markup=None)
        except Exception:  # noqa: BLE001
            pass


@router.callback_query(lambda c: c.data and c.data.startswith("hk:fy:"))
async def on_hockey_fix_confirm(callback: CallbackQuery) -> None:
    """«Да» под вопросом про уже разосланный итог: применяем отложенную правку."""
    if not await _hockey_guard(callback):
        return
    match_id = _hockey_match_id(callback)
    pending = _admin_pending_hockey_fix.get(callback.from_user.id)
    if match_id is None or pending is None or pending[0] != match_id:
        await callback.answer("Правка уже не ждёт подтверждения", show_alert=True)
        return
    _admin_pending_hockey_fix.pop(callback.from_user.id, None)
    await callback.answer()
    try:
        await callback.message.edit_reply_markup(reply_markup=None)
    except Exception:  # noqa: BLE001
        pass
    await _hockey_apply_fix(callback.message.answer, callback.from_user.id, match_id, pending[1])


@router.callback_query(lambda c: c.data and c.data.startswith("hk:fn:"))
async def on_hockey_fix_decline(callback: CallbackQuery) -> None:
    if not await _hockey_guard(callback):
        return
    _admin_pending_hockey_fix.pop(callback.from_user.id, None)
    await callback.answer()
    try:
        await callback.message.edit_reply_markup(reply_markup=None)
    except Exception:  # noqa: BLE001
        pass
    await callback.message.answer("Правка отменена, итог не менялся.")


@router.callback_query(lambda c: c.data and c.data.startswith("hk:no:"))
async def on_hockey_cancel_ask(callback: CallbackQuery) -> None:
    """Отмена матча необратима для очков — спрашиваем второй раз."""
    if not await _hockey_guard(callback):
        return
    match_id = _hockey_match_id(callback)
    if match_id is None:
        await callback.answer()
        return
    await callback.answer()
    await callback.message.answer(
        "Отменить матч? Очки снимутся, козыри вернутся, в короны матч не пойдёт.",
        reply_markup=_hockey_markup(
            [[{"text": "Да, отменить", "callback_data": f"hk:no2:{match_id}"}]]
        ),
    )


@router.callback_query(lambda c: c.data and c.data.startswith("hk:no2:"))
async def on_hockey_cancel(callback: CallbackQuery) -> None:
    from datetime import datetime, timezone

    from src.application.hockey_review import ReviewError, cancel_review

    if not await _hockey_guard(callback):
        return
    match_id = _hockey_match_id(callback)
    if match_id is None:
        await callback.answer()
        return
    async with async_session_factory() as session:
        try:
            title = await cancel_review(session, match_id, now=datetime.now(timezone.utc))
            await session.commit()
        except ReviewError as exc:
            await callback.answer(str(exc), show_alert=True)
            return
    audit_log("hockey.review_cancel", ACTOR_ADMIN_BOT, callback.from_user.id, {"match_id": match_id})
    await _hockey_close_card(callback, f"Матч отменён: {title}.")


@router.callback_query(lambda c: c.data and c.data.startswith("hk:cm:"))
async def on_hockey_close_month(callback: CallbackQuery) -> None:
    """Закрыть месяц сразу (``confirm_close_month``): корона пишется, не дожидаясь окна исправления."""
    from datetime import datetime, timezone

    from src.application.hockey_races import confirm_close_month_by_race
    from src.application.hockey_review import ALL_CLUBS

    if not await _hockey_guard(callback):
        return
    try:
        _, _, raw_race, club = (callback.data or "").split(":", 3)
        race_id = int(raw_race)
    except ValueError:
        await callback.answer()
        return
    async with async_session_factory() as session:
        try:
            closure = await confirm_close_month_by_race(
                session,
                race_id=race_id,
                club=None if club == ALL_CLUBS else club,
                now=datetime.now(timezone.utc),
            )
            await session.commit()
        except (ValueError, LookupError) as exc:
            await callback.answer(str(exc) or "Срез закрыть нельзя", show_alert=True)
            return
    if closure is None:
        await _hockey_close_card(callback, "Этот срез уже закрыт.")
        return
    audit_log("hockey.close_month", ACTOR_ADMIN_BOT, callback.from_user.id, {"race_id": race_id, "club": club})
    await _hockey_close_card(callback, "Месяц закрыт: короны записаны.")


@router.callback_query(lambda c: c.data and c.data.startswith("hk:lclr:"))
async def on_hockey_league_clear(callback: CallbackQuery) -> None:
    """Жалоба на лигу подтвердилась (TASK-361): убрать картинку и строку «на что играем»."""
    from src.application.hockey_league_reports import clear_identity_now

    if not await _hockey_guard(callback):
        return
    league_id = _hockey_match_id(callback)  # id в хвосте данных кнопки — тот же разбор, что у матча
    if league_id is None:
        await callback.answer()
        return
    async with async_session_factory() as session:
        cleared = await clear_identity_now(session, league_id=league_id)
    if cleared is None:
        await _hockey_close_card(callback, "Лиги уже нет.")
        return
    audit_log("hockey.league_identity_cleared", ACTOR_ADMIN_BOT, callback.from_user.id, {**cleared, "via": "admin_bot"})
    await _hockey_close_card(callback, f"Картинка и строка лиги «{cleared['name']}» очищены.")


@router.message(Command("subscription_tiers"))
async def cmd_subscription_tiers(message: Message) -> None:
    """Open admin Mini App to edit subscription tier pricing."""
    if not _is_admin(message.from_user.id if message.from_user else 0):
        await message.answer(msg.ADMIN_NO_ACCESS)
        return
    base = Settings().webapp_base_url or ""
    url = f"{base.rstrip('/')}/webapp/admin-subscription-tiers" if base else ""
    if not url:
        await message.answer("Не настроен webapp_base_url. Укажите в .env.")
        return
    await message.answer(
        f"{msg.ADMIN_SUBSCRIPTION_TIERS_TITLE}\n\n{msg.ADMIN_SUBSCRIPTION_TIERS_HINT}",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="Открыть тарифы", web_app=WebAppInfo(url=url))],
        ]),
    )


@router.message(Command("subscription_invoices"))
async def cmd_subscription_invoices(message: Message) -> None:
    """List unpaid catalog subscription invoices (ERIP / manual checkout). One actionable card per item."""
    user_id = message.from_user.id if message.from_user else 0
    if not _is_admin(user_id):
        await message.answer(msg.ADMIN_NO_ACCESS)
        return
    async with async_session_factory() as session:
        items = await list_pending_catalog_subscription_invoices(session, limit=40)
    audit_log(
        "admin_subscription_invoices_list_viewed",
        ACTOR_ADMIN_BOT,
        user_id,
        payload={"rows_returned": len(items)},
    )
    if not items:
        await message.answer(
            msg.ADMIN_SUBSCRIPTION_INVOICES_TITLE + msg.ADMIN_SUBSCRIPTION_INVOICES_EMPTY,
            parse_mode=ParseMode.HTML,
        )
        return
    await message.answer(msg.ADMIN_SUBSCRIPTION_INVOICES_TITLE, parse_mode=ParseMode.HTML)
    for i, it in enumerate(items, start=1):
        tid = int(it["trainer_id"])
        fn = (it.get("first_name") or "").strip()
        ln = (it.get("last_name") or "").strip()
        name_plain = " ".join([fn, ln]).strip() or f"id{tid}"
        bundle = it.get("checkout_bundle_tier")
        bpm = it.get("checkout_billing_period_months")
        if bundle:
            plan_short = html.escape(f"пакет {bundle} · {bpm} мес.")
        else:
            plan_short = html.escape(
                f"конструктор · {bpm} мес. · {format_catalog_modules_short(it.get('checkout_modules'))}"
            )
        amt = int(it["amount_cents"]) / 100
        amt_s = str(int(amt)) if amt == int(amt) else f"{amt:.2f}"
        ps = it.get("period_start")
        pe = it.get("period_end")
        ps_s = ps.strftime("%d.%m.%y") if hasattr(ps, "strftime") else str(ps)[:10]
        pe_s = pe.strftime("%d.%m.%y") if hasattr(pe, "strftime") else str(pe)[:10]
        link = trainer_contact_link_html(it.get("telegram_id"), it.get("telegram_username"))
        card = msg.ADMIN_SUBSCRIPTION_INVOICES_LINE.format(
            n=i,
            iid=it["invoice_id"],
            tid=tid,
            name=html.escape(name_plain),
            plan_short=plan_short,
            amt=amt_s,
            ps=html.escape(ps_s),
            pe=html.escape(pe_s),
            st=html.escape(str(it.get("status") or "")),
            link=link,
        )
        kb = build_admin_subscription_invoice_keyboard(int(it["invoice_id"]))
        await message.answer(card, parse_mode=ParseMode.HTML, reply_markup=kb)


# ---------------------------------------------------------------------------
# Admin: grant / edit / cancel subscription invoices via inline buttons.
#
# Callback grammar (kept under Telegram's 64-byte limit). `mode` in {s, m}:
#   s = stack    — new subscription period (extends after current, or starts now)
#   m = merge    — add modules to the trainer's current paid subscription in place,
#                  pro-rated to the remaining days (no period extension)
#
#   as:act:{iid}                                        one-tap activate as requested
#   as:cancel:{iid}                                     decline the request
#   as:edit:{iid}                                       open editor seeded from invoice
#   as:mode:{iid}:{flags}:{months}:{mode}               switch editor mode
#   as:tog:{iid}:{flags}:{months}:{mode}:{module}       toggle a module bit
#   as:setper:{iid}:{flags}:{months}:{mode}             apply chosen period (stack only)
#   as:apply:{iid}:{flags}:{months}:{mode}              commit edits and activate
#
# `flags` packs the three module bits: 1=online, 2=analytics, 4=groups.
# ---------------------------------------------------------------------------

ADMIN_SUBSCRIPTION_GRANT_PREFIX = "as:"

_MODULE_BITS = {
    SUBSCRIPTION_MODULE_ONLINE: 1,
    SUBSCRIPTION_MODULE_ANALYTICS: 2,
    SUBSCRIPTION_MODULE_GROUPS: 4,
}
_MODULE_LABELS = {
    SUBSCRIPTION_MODULE_ONLINE: "Онлайн-запись",
    SUBSCRIPTION_MODULE_ANALYTICS: "Аналитика",
    SUBSCRIPTION_MODULE_GROUPS: "Группы",
}


def _flags_to_modules(flags: int) -> dict[str, bool]:
    return {k: bool(int(flags) & bit) for k, bit in _MODULE_BITS.items()}


def _modules_to_flags(modules: dict | None) -> int:
    f = 0
    if not isinstance(modules, dict):
        return f
    for k, bit in _MODULE_BITS.items():
        if modules.get(k):
            f |= bit
    return f


async def _calc_total_byn(session, flags: int, months: int) -> tuple[int | None, int | None]:
    """Return (total_cents, period_days) for current editor state, or (None, None) if pricing missing."""
    base = await get_tier_period_pricing(session, SUBSCRIPTION_TIER_CRM, months)
    if not base:
        return None, None
    total = int(base["price_cents"])
    period_days = int(base["period_days"])
    mods = _flags_to_modules(flags)
    for key in SUBSCRIPTION_MODULES:
        if not mods.get(key):
            continue
        mp = await get_module_period_pricing(session, key, months)
        if not mp:
            return None, None
        total += int(mp["price_cents"])
    return total, period_days


_MODE_STACK = "s"
_MODE_MERGE = "m"


def _fmt_amount_byn(cents: int | None) -> str:
    if cents is None:
        return "—"
    v = int(cents) / 100
    return str(int(v)) if v == int(v) else f"{v:.2f}"


def _fmt_date_ru(d) -> str:
    return d.strftime("%d.%m.%Y") if d and hasattr(d, "strftime") else "—"


async def _build_editor_keyboard(
    session,
    invoice_id: int,
    trainer_id: int,
    flags: int,
    months: int,
    mode: str,
) -> InlineKeyboardMarkup:
    """
    Editor keyboard. In merge mode the period row is replaced by a lock, module toggles
    for modules ALREADY active on the current sub are marked (cannot remove them), and
    the activate button reflects pro-rated add-on pricing.
    """
    current = await get_active_paid_subscription_for_merge(session, trainer_id)
    can_merge = current is not None
    effective_mode = mode if (mode == _MODE_STACK or (mode == _MODE_MERGE and can_merge)) else _MODE_STACK

    rows: list[list[InlineKeyboardButton]] = []

    # Row 1: mode toggle (only shown if trainer has an active paid subscription).
    if can_merge:
        expires_str = _fmt_date_ru(current["expires_at"])
        stack_marker = "✅ " if effective_mode == _MODE_STACK else ""
        merge_marker = "✅ " if effective_mode == _MODE_MERGE else ""
        rows.append([
            InlineKeyboardButton(
                text=f"{stack_marker}🔄 Продлить",
                callback_data=f"as:mode:{invoice_id}:{int(flags)}:{int(months)}:{_MODE_STACK}",
            ),
            InlineKeyboardButton(
                text=f"{merge_marker}➕ Добавить (до {expires_str})",
                callback_data=f"as:mode:{invoice_id}:{int(flags)}:{int(months)}:{_MODE_MERGE}",
            ),
        ])

    # CRM base indicator. In merge mode it stays on (can't remove), in stack mode also on.
    rows.append([InlineKeyboardButton(text="✅ CRM (база — всегда включена)", callback_data="as:noop")])

    for code in SUBSCRIPTION_MODULES:
        bit = _MODULE_BITS[code]
        is_on_in_editor = bool(int(flags) & bit)
        already_active = bool(effective_mode == _MODE_MERGE and current and current["modules"].get(code))
        if already_active:
            # In merge mode we don't allow removing modules the trainer already paid for.
            rows.append([
                InlineKeyboardButton(
                    text=f"✅ {_MODULE_LABELS[code]} (уже активен)",
                    callback_data="as:noop",
                )
            ])
        else:
            prefix = "✅" if is_on_in_editor else "➕"
            rows.append([
                InlineKeyboardButton(
                    text=f"{prefix} {_MODULE_LABELS[code]}",
                    callback_data=f"as:tog:{invoice_id}:{int(flags)}:{int(months)}:{effective_mode}:{code}",
                )
            ])

    if effective_mode == _MODE_STACK:
        period_row: list[InlineKeyboardButton] = []
        for m in SUBSCRIPTION_BILLING_PERIOD_MONTHS:
            marker = "✅ " if int(months) == m else ""
            period_row.append(
                InlineKeyboardButton(
                    text=f"{marker}{m} мес.",
                    callback_data=f"as:setper:{invoice_id}:{int(flags)}:{m}:{_MODE_STACK}",
                )
            )
        rows.append(period_row)
        rows.append([
            InlineKeyboardButton(
                text=f"✅ Активировать на {int(months)} мес.",
                callback_data=f"as:apply:{invoice_id}:{int(flags)}:{int(months)}:{_MODE_STACK}",
            )
        ])
    else:
        # Merge mode: period is dictated by remaining days of current sub, not editable.
        expires_str = _fmt_date_ru(current["expires_at"]) if current else "—"
        rows.append([
            InlineKeyboardButton(
                text=f"✅ Добавить к текущей (до {expires_str})",
                callback_data=f"as:apply:{invoice_id}:{int(flags)}:{int(months)}:{_MODE_MERGE}",
            )
        ])

    rows.append([
        InlineKeyboardButton(
            text="❌ Отклонить заявку",
            callback_data=f"as:cancel:{invoice_id}",
        )
    ])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def _format_editor_body(
    session,
    invoice_view: dict,
    flags: int,
    months: int,
    mode: str = _MODE_STACK,
) -> str:
    tid = int(invoice_view["trainer_id"])
    fn = (invoice_view.get("first_name") or "").strip()
    ln = (invoice_view.get("last_name") or "").strip()
    name_plain = " ".join([fn, ln]).strip() or f"id{tid}"
    contact_url = trainer_contact_url(invoice_view.get("telegram_id"), invoice_view.get("telegram_username"))
    contact_block = (
        f'<a href="{html.escape(contact_url)}">Открыть контакт тренера в Telegram</a>'
        if contact_url
        else "<i>Нет @username / id — ищите по internal id.</i>"
    )

    editor_flags_modules = _flags_to_modules(flags)

    if mode == _MODE_MERGE:
        current = await get_active_paid_subscription_for_merge(session, tid)
        if current:
            added_codes = [k for k in SUBSCRIPTION_MODULES if editor_flags_modules.get(k) and not current["modules"].get(k)]
            total_modules = dict(current["modules"])
            for k in added_codes:
                total_modules[k] = True
            final_label = format_subscription_label(total_modules)
            cost_cents = await compute_prorated_module_addon_cost_cents(session, added_codes, current["remaining_days"])
            amount_str = _fmt_amount_byn(cost_cents)
            added_label = ", ".join(_MODULE_LABELS[c] for c in added_codes) or "—"
            plan_line = (
                f"Режим: <b>Добавить модули к текущей</b>\n"
                f"До: <b>{_fmt_date_ru(current['expires_at'])}</b> "
                f"(осталось {current['remaining_days']} дн.)\n"
                f"Добавляем: <b>{html.escape(added_label)}</b>\n"
                f"После активации: <b>{html.escape(final_label)}</b>"
            )
            return msg.ADMIN_SUBSCRIPTION_GRANT_EDIT_TITLE.format(
                invoice_id=int(invoice_view["invoice_id"]),
                trainer_name=html.escape(name_plain),
                trainer_id=tid,
                plan_line=plan_line,
                amount_byn=amount_str,
                months=f"пропорц. {current['remaining_days']} дн.",
                trainer_contact_block=contact_block,
            )
        # Fall through to stack rendering if no current paid sub (shouldn't happen, but safe).

    total_cents, _ = await _calc_total_byn(session, flags, months)
    plan_label = format_subscription_label(editor_flags_modules)
    amount_str = _fmt_amount_byn(total_cents)
    plan_line = f"Режим: <b>Новый период</b>\nСостав: <b>{html.escape(plan_label)}</b>"
    return msg.ADMIN_SUBSCRIPTION_GRANT_EDIT_TITLE.format(
        invoice_id=int(invoice_view["invoice_id"]),
        trainer_name=html.escape(name_plain),
        trainer_id=tid,
        plan_line=plan_line,
        amount_byn=amount_str,
        months=f"{int(months)} мес.",
        trainer_contact_block=contact_block,
    )


async def _notify_trainer_subscription_granted(
    trainer_id: int,
    label: str,
    expires_iso: str | None,
) -> None:
    """Push to trainer bot when admin activates their subscription."""
    settings = Settings()
    if not settings.telegram_bot_token_trainer:
        return
    async with async_session_factory() as session:
        r = await session.execute(
            text("SELECT telegram_id FROM trainers WHERE id = :id"),
            {"id": int(trainer_id)},
        )
        row = r.fetchone()
    if not row or not row[0]:
        return
    expires_date = "—"
    if expires_iso:
        s = str(expires_iso)[:10]
        try:
            y, m, d = s.split("-")
            expires_date = f"{d}.{m}.{y}"
        except ValueError:
            expires_date = s
    body = msg.TRAINER_SUBSCRIPTION_GRANTED_BY_ADMIN.format(
        label=html.escape(label),
        expires_date=html.escape(expires_date),
    )
    bot = Bot(
        token=settings.telegram_bot_token_trainer,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    try:
        try:
            await bot.send_message(chat_id=int(row[0]), text=body)
        except Exception:
            logger.exception(
                "trainer subscription grant notification failed trainer_id=%s",
                trainer_id,
            )
    finally:
        await bot.session.close()


async def _notify_trainer_subscription_invoice_declined(trainer_id: int) -> None:
    settings = Settings()
    if not settings.telegram_bot_token_trainer:
        return
    async with async_session_factory() as session:
        r = await session.execute(
            text("SELECT telegram_id FROM trainers WHERE id = :id"),
            {"id": int(trainer_id)},
        )
        row = r.fetchone()
    if not row or not row[0]:
        return
    bot = Bot(
        token=settings.telegram_bot_token_trainer,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    try:
        try:
            await bot.send_message(
                chat_id=int(row[0]),
                text=msg.TRAINER_SUBSCRIPTION_INVOICE_DECLINED,
            )
        except Exception:
            logger.exception(
                "trainer subscription decline notification failed trainer_id=%s",
                trainer_id,
            )
    finally:
        await bot.session.close()


@router.callback_query(lambda c: c.data == "as:noop")
async def on_admin_sub_invoice_noop(callback: CallbackQuery) -> None:
    await callback.answer()


@router.callback_query(lambda c: c.data and c.data.startswith("cs:act:"))
async def on_admin_collective_invoice_activate(callback: CallbackQuery) -> None:
    """One-tap: confirm studio pool invoice (ERIP / manual)."""
    user_id = callback.from_user.id if callback.from_user else 0
    if not _is_admin(user_id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    iid = safe_parse_id(callback.data[len("cs:act:"):])
    if iid is None:
        await callback.answer()
        return
    async with async_session_factory() as session:
        result = await admin_confirm_collective_invoice(session, iid, admin_id=user_id)
    if not result:
        await callback.answer("Счёт не найден или уже обработан", show_alert=True)
        return
    await callback.answer("Pool-подписка активирована")
    if callback.message:
        await callback.message.answer(
            msg.ADMIN_COLLECTIVE_INVOICE_CONFIRMED.format(
                invoice_id=result["invoice_id"],
                display_name=html.escape(result["display_name"]),
                slug=html.escape(result["slug"]),
            ),
            parse_mode=ParseMode.HTML,
        )


@router.callback_query(lambda c: c.data and c.data.startswith("as:act:"))
async def on_admin_sub_invoice_activate(callback: CallbackQuery) -> None:
    """One-tap: activate the trainer's invoice exactly as they requested."""
    user_id = callback.from_user.id if callback.from_user else 0
    if not _is_admin(user_id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    iid = safe_parse_id(callback.data[len("as:act:"):])
    if iid is None:
        await callback.answer()
        return
    async with async_session_factory() as session:
        view = await load_subscription_invoice_admin_view(session, iid)
        if not view:
            await callback.answer(msg.ADMIN_SUBSCRIPTION_GRANT_NOT_FOUND, show_alert=True)
            return
        result = await admin_grant_subscription_for_invoice(
            session, iid, modules=None, period_months=None, admin_id=user_id
        )
    if not result:
        await callback.answer(msg.ADMIN_SUBSCRIPTION_GRANT_FAILED, show_alert=True)
        return
    await _send_grant_success(callback, view, result)


@router.callback_query(lambda c: c.data and c.data.startswith("as:cancel:"))
async def on_admin_sub_invoice_cancel(callback: CallbackQuery) -> None:
    user_id = callback.from_user.id if callback.from_user else 0
    if not _is_admin(user_id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    iid = safe_parse_id(callback.data[len("as:cancel:"):])
    if iid is None:
        await callback.answer()
        return
    async with async_session_factory() as session:
        result = await admin_cancel_pending_subscription_invoice(session, iid)
    if not result:
        await callback.answer(msg.ADMIN_SUBSCRIPTION_GRANT_NOT_FOUND, show_alert=True)
        return
    audit_log(
        "admin_subscription_invoice_cancelled",
        ACTOR_ADMIN_BOT,
        user_id,
        payload={"invoice_id": int(iid), "trainer_id": int(result["trainer_id"])},
    )
    try:
        await callback.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass
    await callback.message.answer(
        msg.ADMIN_SUBSCRIPTION_GRANT_CANCELLED.format(invoice_id=int(iid)),
        parse_mode=ParseMode.HTML,
    )
    await _notify_trainer_subscription_invoice_declined(int(result["trainer_id"]))
    await callback.answer()


@router.callback_query(lambda c: c.data and c.data.startswith("as:edit:"))
async def on_admin_sub_invoice_edit(callback: CallbackQuery) -> None:
    """Open the module/period editor seeded from the invoice's current state."""
    user_id = callback.from_user.id if callback.from_user else 0
    if not _is_admin(user_id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    iid = safe_parse_id(callback.data[len("as:edit:"):])
    if iid is None:
        await callback.answer()
        return
    async with async_session_factory() as session:
        view = await load_subscription_invoice_admin_view(session, iid)
        if not view:
            await callback.answer(msg.ADMIN_SUBSCRIPTION_GRANT_NOT_FOUND, show_alert=True)
            return
        flags = _modules_to_flags(view.get("checkout_modules"))
        months = int(view.get("checkout_billing_period_months") or 1)
        if months not in SUBSCRIPTION_BILLING_PERIOD_MONTHS:
            months = SUBSCRIPTION_BILLING_PERIOD_MONTHS[0]
        # Default mode: stack. Admin can flip to merge via the mode button if applicable.
        mode = _MODE_STACK
        body = await _format_editor_body(session, view, flags, months, mode)
        kb = await _build_editor_keyboard(session, int(iid), int(view["trainer_id"]), flags, months, mode)
    await callback.message.answer(body, reply_markup=kb, parse_mode=ParseMode.HTML)
    await callback.answer()


async def _re_render_editor(callback: CallbackQuery, iid: int, flags: int, months: int, mode: str) -> None:
    async with async_session_factory() as session:
        view = await load_subscription_invoice_admin_view(session, iid)
        if not view:
            await callback.answer(msg.ADMIN_SUBSCRIPTION_GRANT_NOT_FOUND, show_alert=True)
            return
        body = await _format_editor_body(session, view, flags, months, mode)
        kb = await _build_editor_keyboard(session, int(iid), int(view["trainer_id"]), flags, months, mode)
    try:
        await callback.message.edit_text(body, reply_markup=kb, parse_mode=ParseMode.HTML)
    except Exception:
        await callback.message.answer(body, reply_markup=kb, parse_mode=ParseMode.HTML)


def _parse_mode(part: str) -> str:
    return _MODE_MERGE if part == _MODE_MERGE else _MODE_STACK


@router.callback_query(lambda c: c.data and c.data.startswith("as:mode:"))
async def on_admin_sub_invoice_mode(callback: CallbackQuery) -> None:
    """Flip editor between stack (new period) and merge (add modules to current)."""
    user_id = callback.from_user.id if callback.from_user else 0
    if not _is_admin(user_id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    parts = (callback.data or "").split(":")
    if len(parts) != 6:
        await callback.answer()
        return
    try:
        iid = int(parts[2]); flags = int(parts[3]); months = int(parts[4])
    except ValueError:
        await callback.answer()
        return
    mode = _parse_mode(parts[5])
    # When switching TO merge: pre-fill editor flags from current sub's modules + requested delta,
    # so all existing modules show as selected (admin can only add, not remove in merge mode).
    if mode == _MODE_MERGE:
        async with async_session_factory() as session:
            view = await load_subscription_invoice_admin_view(session, iid)
            if view:
                current = await get_active_paid_subscription_for_merge(session, int(view["trainer_id"]))
                if current:
                    current_flags = _modules_to_flags(current["modules"])
                    flags = int(flags) | current_flags
    await _re_render_editor(callback, iid, flags, months, mode)
    await callback.answer()


@router.callback_query(lambda c: c.data and c.data.startswith("as:tog:"))
async def on_admin_sub_invoice_toggle(callback: CallbackQuery) -> None:
    user_id = callback.from_user.id if callback.from_user else 0
    if not _is_admin(user_id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    parts = (callback.data or "").split(":")
    if len(parts) != 7:
        await callback.answer()
        return
    try:
        iid = int(parts[2]); flags = int(parts[3]); months = int(parts[4])
    except ValueError:
        await callback.answer()
        return
    mode = _parse_mode(parts[5])
    code = parts[6]
    bit = _MODULE_BITS.get(code)
    if bit is None:
        await callback.answer()
        return
    flags ^= bit
    await _re_render_editor(callback, iid, flags, months, mode)
    await callback.answer()


@router.callback_query(lambda c: c.data and c.data.startswith("as:setper:"))
async def on_admin_sub_invoice_setper(callback: CallbackQuery) -> None:
    user_id = callback.from_user.id if callback.from_user else 0
    if not _is_admin(user_id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    parts = (callback.data or "").split(":")
    if len(parts) != 6:
        await callback.answer()
        return
    try:
        iid = int(parts[2]); flags = int(parts[3]); months = int(parts[4])
    except ValueError:
        await callback.answer()
        return
    mode = _parse_mode(parts[5])
    if months not in SUBSCRIPTION_BILLING_PERIOD_MONTHS:
        await callback.answer()
        return
    await _re_render_editor(callback, iid, flags, months, mode)
    await callback.answer()


@router.callback_query(lambda c: c.data and c.data.startswith("as:apply:"))
async def on_admin_sub_invoice_apply(callback: CallbackQuery) -> None:
    user_id = callback.from_user.id if callback.from_user else 0
    if not _is_admin(user_id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    parts = (callback.data or "").split(":")
    if len(parts) != 6:
        await callback.answer()
        return
    try:
        iid = int(parts[2]); flags = int(parts[3]); months = int(parts[4])
    except ValueError:
        await callback.answer()
        return
    mode = _parse_mode(parts[5])
    if mode == _MODE_STACK and months not in SUBSCRIPTION_BILLING_PERIOD_MONTHS:
        await callback.answer(msg.ADMIN_SUBSCRIPTION_GRANT_FAILED, show_alert=True)
        return
    new_modules = _flags_to_modules(flags)
    async with async_session_factory() as session:
        view = await load_subscription_invoice_admin_view(session, iid)
        if not view:
            await callback.answer(msg.ADMIN_SUBSCRIPTION_GRANT_NOT_FOUND, show_alert=True)
            return
        if mode == _MODE_MERGE:
            result = await admin_merge_modules_into_current_subscription(
                session, iid, add_modules=new_modules, admin_id=user_id
            )
        else:
            result = await admin_grant_subscription_for_invoice(
                session, iid, modules=new_modules, period_months=int(months), admin_id=user_id
            )
    if not result:
        await callback.answer(msg.ADMIN_SUBSCRIPTION_GRANT_FAILED, show_alert=True)
        return
    await _send_grant_success(callback, view, result)


async def _send_grant_success(callback: CallbackQuery, view: dict, result: dict) -> None:
    user_id = callback.from_user.id if callback.from_user else 0
    iid = int(result["invoice_id"])
    tid = int(result["trainer_id"])
    label = format_subscription_label(result.get("modules") or default_modules_dict())
    months = int(result.get("period_months") or 0)
    is_merge = bool(result.get("merged"))
    amount_cents = result.get("amount_cents") or 0
    amt = amount_cents / 100
    amount_byn = str(int(amt)) if amt == int(amt) else f"{amt:.2f}"
    period_end = result.get("period_end")
    if hasattr(period_end, "strftime"):
        expires_date = period_end.strftime("%d.%m.%Y")
        expires_iso = period_end.isoformat()
    else:
        expires_date = str(period_end)[:10] if period_end else "—"
        expires_iso = str(period_end) if period_end else None
    fn = (view.get("first_name") or "").strip()
    ln = (view.get("last_name") or "").strip()
    name_plain = " ".join([fn, ln]).strip() or f"id{tid}"
    audit_log(
        "admin_subscription_invoice_granted" if not is_merge else "admin_subscription_modules_merged",
        ACTOR_ADMIN_BOT,
        user_id,
        payload={
            "invoice_id": iid,
            "trainer_id": tid,
            "modules": result.get("modules"),
            "added_modules": result.get("added_modules"),
            "period_months": months,
            "amount_cents": int(amount_cents),
            "merged": is_merge,
        },
    )
    try:
        await callback.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass
    # In merge mode we spell out that we extended the existing subscription, not started a new one.
    period_str = f"{months} мес." if not is_merge else f"пропорц. {int(result.get('remaining_days') or 0)} дн."
    await callback.message.answer(
        msg.ADMIN_SUBSCRIPTION_GRANT_ACTIVATED.format(
            invoice_id=iid,
            trainer_name=html.escape(name_plain),
            label=html.escape(label),
            months=period_str,
            amount_byn=amount_byn,
            expires_date=html.escape(expires_date),
        ),
        parse_mode=ParseMode.HTML,
    )
    await _notify_trainer_subscription_granted(tid, label, expires_iso)
    await callback.answer("Активировано")


@router.message(Command("grant_subscription"))
async def cmd_grant_subscription(message: Message) -> None:
    """Ad-hoc grant: open the editor for any trainer (creates a draft CRM invoice first)."""
    user_id = message.from_user.id if message.from_user else 0
    if not _is_admin(user_id):
        await message.answer(msg.ADMIN_NO_ACCESS)
        return
    parts = (message.text or "").split()
    if len(parts) < 2:
        await message.answer(msg.ADMIN_SUBSCRIPTION_GRANT_HELP, parse_mode=ParseMode.HTML)
        return
    tid = safe_parse_id(parts[1])
    if tid is None:
        await message.answer(msg.ADMIN_SUBSCRIPTION_GRANT_HELP, parse_mode=ParseMode.HTML)
        return
    async with async_session_factory() as session:
        trainer = await get_trainer(session, int(tid))
        if not trainer:
            await message.answer(
                msg.ADMIN_SUBSCRIPTION_GRANT_NO_TRAINER.format(tid=int(tid)),
                parse_mode=ParseMode.HTML,
            )
            return
        draft = await create_catalog_subscription_invoice_for_trainer(
            session,
            int(tid),
            tier=None,
            modules=default_modules_dict(),
            period_months=1,
        )
        if not draft:
            await message.answer(msg.ADMIN_SUBSCRIPTION_GRANT_DRAFT_FAILED, parse_mode=ParseMode.HTML)
            return
        view = await load_subscription_invoice_admin_view(session, int(draft["invoice_id"]))
        if not view:
            await message.answer(msg.ADMIN_SUBSCRIPTION_GRANT_NOT_FOUND, parse_mode=ParseMode.HTML)
            return
        flags = _modules_to_flags(view.get("checkout_modules"))
        months = int(view.get("checkout_billing_period_months") or 1)
        mode = _MODE_STACK
        body = await _format_editor_body(session, view, flags, months, mode)
        kb = await _build_editor_keyboard(
            session, int(draft["invoice_id"]), int(tid), flags, months, mode
        )
    audit_log(
        "admin_subscription_grant_started",
        ACTOR_ADMIN_BOT,
        user_id,
        payload={"trainer_id": int(tid), "invoice_id": int(draft["invoice_id"])},
    )
    await message.answer(body, reply_markup=kb, parse_mode=ParseMode.HTML)


@router.message(Command("welcome_trial_days"))
async def cmd_welcome_trial_days(message: Message) -> None:
    """Show or set welcome-link trial length (days, max tier). Env TRIAL_PERIOD_DAYS overrides."""
    user_id = message.from_user.id if message.from_user else 0
    if not _is_admin(user_id):
        await message.answer(msg.ADMIN_NO_ACCESS)
        return
    parts = (message.text or "").split()
    if len(parts) < 2:
        async with async_session_factory() as session:
            days = await get_resolved_welcome_trial_days_for_display(session)
        await message.answer(
            msg.ADMIN_WELCOME_TRIAL_DAYS_CURRENT.format(days=days),
            parse_mode=ParseMode.HTML,
        )
        return
    try:
        d = int(parts[1].strip())
    except ValueError:
        await message.answer(msg.ADMIN_WELCOME_TRIAL_DAYS_INVALID, parse_mode=ParseMode.HTML)
        return
    if d < 1 or d > 365:
        await message.answer(msg.ADMIN_WELCOME_TRIAL_DAYS_INVALID, parse_mode=ParseMode.HTML)
        return
    async with async_session_factory() as session:
        await set_platform_int(session, WELCOME_TRIAL_PERIOD_DAYS_KEY, d)
    await message.answer(
        msg.ADMIN_WELCOME_TRIAL_DAYS_SET.format(days=d),
        parse_mode=ParseMode.HTML,
    )


@router.message(Command("trainer_welcome_link"))
async def cmd_trainer_welcome_link(message: Message) -> None:
    """Open welcome-link constructor: trial or prepaid subscription on first open."""
    user_id = message.from_user.id if message.from_user else 0
    if not _is_admin(user_id):
        await message.answer(msg.ADMIN_NO_ACCESS)
        return
    parts = (message.text or "").split()
    if len(parts) >= 2 and parts[1].lower() in ("help", "?", "помощь"):
        await message.answer(msg.ADMIN_TRAINER_WELCOME_LINK_HELP, parse_mode=ParseMode.HTML)
        return

    expire_days = DEFAULT_TRAINER_LINK_EXPIRE_DAYS
    trainer_id: int | None = None
    new_trainer_flow = False

    if len(parts) == 1:
        new_trainer_flow = True
    elif len(parts) >= 2 and parts[1].lower() == "new":
        new_trainer_flow = True
        if len(parts) >= 3:
            try:
                expire_days = int(parts[2].strip())
            except ValueError:
                await message.answer(msg.ADMIN_TRAINER_WELCOME_LINK_BAD_ARGS, parse_mode=ParseMode.HTML)
                return
            if expire_days < 1 or expire_days > 365:
                await message.answer(msg.ADMIN_TRAINER_WELCOME_LINK_BAD_ARGS, parse_mode=ParseMode.HTML)
                return
    else:
        try:
            trainer_id = int(parts[1].strip())
        except ValueError:
            await message.answer(msg.ADMIN_TRAINER_WELCOME_LINK_BAD_ARGS, parse_mode=ParseMode.HTML)
            return
        if trainer_id < 1:
            await message.answer(msg.ADMIN_TRAINER_WELCOME_LINK_BAD_ARGS, parse_mode=ParseMode.HTML)
            return
        if len(parts) >= 3:
            try:
                expire_days = int(parts[2].strip())
            except ValueError:
                await message.answer(msg.ADMIN_TRAINER_WELCOME_LINK_BAD_ARGS, parse_mode=ParseMode.HTML)
                return
            if expire_days < 1 or expire_days > 365:
                await message.answer(msg.ADMIN_TRAINER_WELCOME_LINK_BAD_ARGS, parse_mode=ParseMode.HTML)
                return
        async with async_session_factory() as session:
            trainer = await get_trainer(session, int(trainer_id))
            if not trainer:
                await message.answer(msg.ADMIN_TRAINER_WELCOME_LINK_NO_TRAINER)
                return

    flow = "n" if new_trainer_flow else "e"
    tid = 0 if new_trainer_flow else int(trainer_id or 0)
    trial_days = 14
    async with async_session_factory() as session:
        trial_days = await get_resolved_welcome_trial_days_for_display(session)

    target = (
        msg.ADMIN_TRAINER_WELCOME_LINK_TARGET_NEW
        if new_trainer_flow
        else msg.ADMIN_TRAINER_WELCOME_LINK_TARGET_EXISTING.format(trainer_id=tid)
    )
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=f"🎁 Пробный период ({trial_days} дн.)",
                    callback_data=f"tw:issue:{flow}:{tid}:{expire_days}:t:0:0",
                )
            ],
            [
                InlineKeyboardButton(
                    text="💳 Выдать подписку",
                    callback_data=f"tw:edit:{flow}:{tid}:{expire_days}:0:1",
                )
            ],
            [
                InlineKeyboardButton(
                    text="❌ Отмена",
                    callback_data="tw:cancel",
                )
            ],
        ]
    )
    await message.answer(
        msg.ADMIN_TRAINER_WELCOME_LINK_CHOOSE.format(target=target, expire_days=expire_days),
        reply_markup=kb,
        parse_mode=ParseMode.HTML,
    )


def _tw_target_html(*, flow: str, trainer_id: int) -> str:
    if flow == "n":
        return msg.ADMIN_TRAINER_WELCOME_LINK_TARGET_NEW
    return msg.ADMIN_TRAINER_WELCOME_LINK_TARGET_EXISTING.format(trainer_id=trainer_id)


async def _tw_paid_editor_body(session, *, flow: str, trainer_id: int, flags: int, months: int) -> str:
    total, _ = await _calc_total_byn(session, flags, months)
    mods = _flags_to_modules(flags)
    parts = ["CRM"]
    for code in SUBSCRIPTION_MODULES:
        if mods.get(code):
            parts.append(_MODULE_LABELS[code])
    return msg.ADMIN_TRAINER_WELCOME_LINK_PAID_EDITOR.format(
        target=_tw_target_html(flow=flow, trainer_id=trainer_id),
        modules_line=html.escape(", ".join(parts)),
        months=int(months),
        amount_byn=_fmt_amount_byn(total),
    )


def _tw_paid_editor_keyboard(
    *, flow: str, trainer_id: int, expire_days: int, flags: int, months: int
) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = [
        [InlineKeyboardButton(text="✅ CRM (база — всегда включена)", callback_data="tw:noop")],
    ]
    for code in SUBSCRIPTION_MODULES:
        bit = _MODULE_BITS[code]
        is_on = bool(int(flags) & bit)
        prefix = "✅" if is_on else "➕"
        rows.append([
            InlineKeyboardButton(
                text=f"{prefix} {_MODULE_LABELS[code]}",
                callback_data=f"tw:tog:{flow}:{trainer_id}:{expire_days}:{int(flags)}:{int(months)}:{code}",
            )
        ])
    period_row: list[InlineKeyboardButton] = []
    for m in SUBSCRIPTION_BILLING_PERIOD_MONTHS:
        marker = "✅ " if int(months) == m else ""
        period_row.append(
            InlineKeyboardButton(
                text=f"{marker}{m} мес.",
                callback_data=f"tw:setper:{flow}:{trainer_id}:{expire_days}:{int(flags)}:{m}",
            )
        )
    rows.append(period_row)
    rows.append([
        InlineKeyboardButton(
            text=f"✅ Создать ссылку · {int(months)} мес.",
            callback_data=f"tw:issue:{flow}:{trainer_id}:{expire_days}:p:{int(flags)}:{int(months)}",
        )
    ])
    rows.append([
        InlineKeyboardButton(text="◀️ Назад", callback_data=f"tw:back:{flow}:{trainer_id}:{expire_days}"),
        InlineKeyboardButton(text="❌ Отмена", callback_data="tw:cancel"),
    ])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def _tw_issue_and_reply(
    callback: CallbackQuery,
    *,
    flow: str,
    trainer_id: int,
    expire_days: int,
    grant_kind: str,
    flags: int,
    months: int,
) -> None:
    user_id = callback.from_user.id if callback.from_user else 0
    modules = _flags_to_modules(flags) if grant_kind == WELCOME_GRANT_KIND_PAID else None
    period_months = int(months) if grant_kind == WELCOME_GRANT_KIND_PAID else None
    async with async_session_factory() as session:
        if flow == "n":
            result = await create_trainer_and_issue_welcome_link_token(
                session,
                expire_days=expire_days,
                welcome_grant_kind=grant_kind,
                welcome_grant_modules=modules,
                welcome_grant_period_months=period_months,
                welcome_grant_admin_id=user_id,
            )
        else:
            result = await issue_trainer_welcome_link_token(
                session,
                trainer_id,
                expire_days=expire_days,
                welcome_grant_kind=grant_kind,
                welcome_grant_modules=modules,
                welcome_grant_period_months=period_months,
                welcome_grant_admin_id=user_id,
            )
            if result is None:
                await callback.answer(msg.ADMIN_TRAINER_WELCOME_LINK_NO_TRAINER, show_alert=True)
                return

    tid = int(result["trainer_id"])
    audit_log(
        "admin.trainer_welcome_link_issued",
        ACTOR_ADMIN_BOT,
        user_id,
        {
            "trainer_id": tid,
            "expire_days": expire_days,
            "new_trainer": bool(result.get("created_new_trainer")),
            "welcome_grant_kind": grant_kind,
            "welcome_grant_period_months": period_months,
            "welcome_grant_modules": modules,
        },
    )
    exp = result["expires_at"]
    expires_str = exp.strftime("%d.%m.%Y %H:%M UTC") if hasattr(exp, "strftime") else str(exp)
    dl = result.get("deep_link")
    if dl:
        link_block = (
            f'<a href="{html.escape(dl)}">Открыть в Telegram</a>\n\n'
            f"<code>{html.escape(dl)}</code>"
        )
    else:
        link_block = msg.ADMIN_TRAINER_WELCOME_LINK_BLOCK_NO_USERNAME.format(
            start_payload=html.escape(result["start_payload"]),
        )
    if grant_kind == WELCOME_GRANT_KIND_PAID:
        grant_label = (
            f"подписка · {format_subscription_label(modules or default_modules_dict())} · {int(months)} мес."
        )
    else:
        async with async_session_factory() as session:
            trial_days = await get_resolved_welcome_trial_days_for_display(session)
        grant_label = f"пробный период · {trial_days} дн."

    intro = ""
    if result.get("created_new_trainer"):
        intro = msg.ADMIN_TRAINER_WELCOME_LINK_NEW_INTRO.format(trainer_id=tid)
    try:
        await callback.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass
    await callback.message.answer(
        intro
        + msg.ADMIN_TRAINER_WELCOME_LINK_ISSUED.format(
            trainer_id=tid,
            grant_label=html.escape(grant_label),
            expires=expires_str,
            link_block=link_block,
        ),
        parse_mode=ParseMode.HTML,
        disable_web_page_preview=True,
    )
    await callback.answer("Ссылка создана")


@router.callback_query(lambda c: c.data == "tw:noop")
async def on_tw_noop(callback: CallbackQuery) -> None:
    await callback.answer()


@router.callback_query(lambda c: c.data == "tw:cancel")
async def on_tw_cancel(callback: CallbackQuery) -> None:
    user_id = callback.from_user.id if callback.from_user else 0
    if not _is_admin(user_id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    try:
        await callback.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass
    await callback.message.answer(msg.ADMIN_TRAINER_WELCOME_LINK_CANCELLED)
    await callback.answer()


@router.callback_query(lambda c: c.data and c.data.startswith("tw:back:"))
async def on_tw_back(callback: CallbackQuery) -> None:
    user_id = callback.from_user.id if callback.from_user else 0
    if not _is_admin(user_id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    parts = (callback.data or "").split(":")
    if len(parts) != 5:
        await callback.answer()
        return
    flow, tid_s, expire_s = parts[2], parts[3], parts[4]
    try:
        tid = int(tid_s)
        expire_days = int(expire_s)
    except ValueError:
        await callback.answer()
        return
    trial_days = 14
    async with async_session_factory() as session:
        trial_days = await get_resolved_welcome_trial_days_for_display(session)
    target = _tw_target_html(flow=flow, trainer_id=tid)
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=f"🎁 Пробный период ({trial_days} дн.)",
                    callback_data=f"tw:issue:{flow}:{tid}:{expire_days}:t:0:0",
                )
            ],
            [
                InlineKeyboardButton(
                    text="💳 Выдать подписку",
                    callback_data=f"tw:edit:{flow}:{tid}:{expire_days}:0:1",
                )
            ],
            [InlineKeyboardButton(text="❌ Отмена", callback_data="tw:cancel")],
        ]
    )
    try:
        await callback.message.edit_text(
            msg.ADMIN_TRAINER_WELCOME_LINK_CHOOSE.format(target=target, expire_days=expire_days),
            reply_markup=kb,
            parse_mode=ParseMode.HTML,
        )
    except Exception:
        await callback.message.answer(
            msg.ADMIN_TRAINER_WELCOME_LINK_CHOOSE.format(target=target, expire_days=expire_days),
            reply_markup=kb,
            parse_mode=ParseMode.HTML,
        )
    await callback.answer()


@router.callback_query(lambda c: c.data and c.data.startswith("tw:edit:"))
async def on_tw_edit(callback: CallbackQuery) -> None:
    user_id = callback.from_user.id if callback.from_user else 0
    if not _is_admin(user_id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    parts = (callback.data or "").split(":")
    if len(parts) != 7:
        await callback.answer()
        return
    flow = parts[2]
    try:
        tid = int(parts[3])
        expire_days = int(parts[4])
        flags = int(parts[5])
        months = int(parts[6])
    except ValueError:
        await callback.answer()
        return
    if months not in SUBSCRIPTION_BILLING_PERIOD_MONTHS:
        months = SUBSCRIPTION_BILLING_PERIOD_MONTHS[0]
    async with async_session_factory() as session:
        body = await _tw_paid_editor_body(
            session, flow=flow, trainer_id=tid, flags=flags, months=months
        )
    kb = _tw_paid_editor_keyboard(
        flow=flow, trainer_id=tid, expire_days=expire_days, flags=flags, months=months
    )
    try:
        await callback.message.edit_text(body, reply_markup=kb, parse_mode=ParseMode.HTML)
    except Exception:
        await callback.message.answer(body, reply_markup=kb, parse_mode=ParseMode.HTML)
    await callback.answer()


@router.callback_query(lambda c: c.data and c.data.startswith("tw:tog:"))
async def on_tw_tog(callback: CallbackQuery) -> None:
    user_id = callback.from_user.id if callback.from_user else 0
    if not _is_admin(user_id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    parts = (callback.data or "").split(":")
    if len(parts) != 8:
        await callback.answer()
        return
    flow = parts[2]
    try:
        tid = int(parts[3])
        expire_days = int(parts[4])
        flags = int(parts[5])
        months = int(parts[6])
    except ValueError:
        await callback.answer()
        return
    code = parts[7]
    bit = _MODULE_BITS.get(code)
    if bit is None:
        await callback.answer()
        return
    flags ^= bit
    async with async_session_factory() as session:
        body = await _tw_paid_editor_body(
            session, flow=flow, trainer_id=tid, flags=flags, months=months
        )
    kb = _tw_paid_editor_keyboard(
        flow=flow, trainer_id=tid, expire_days=expire_days, flags=flags, months=months
    )
    try:
        await callback.message.edit_text(body, reply_markup=kb, parse_mode=ParseMode.HTML)
    except Exception:
        pass
    await callback.answer()


@router.callback_query(lambda c: c.data and c.data.startswith("tw:setper:"))
async def on_tw_setper(callback: CallbackQuery) -> None:
    user_id = callback.from_user.id if callback.from_user else 0
    if not _is_admin(user_id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    parts = (callback.data or "").split(":")
    if len(parts) != 7:
        await callback.answer()
        return
    flow = parts[2]
    try:
        tid = int(parts[3])
        expire_days = int(parts[4])
        flags = int(parts[5])
        months = int(parts[6])
    except ValueError:
        await callback.answer()
        return
    if months not in SUBSCRIPTION_BILLING_PERIOD_MONTHS:
        await callback.answer()
        return
    async with async_session_factory() as session:
        body = await _tw_paid_editor_body(
            session, flow=flow, trainer_id=tid, flags=flags, months=months
        )
    kb = _tw_paid_editor_keyboard(
        flow=flow, trainer_id=tid, expire_days=expire_days, flags=flags, months=months
    )
    try:
        await callback.message.edit_text(body, reply_markup=kb, parse_mode=ParseMode.HTML)
    except Exception:
        pass
    await callback.answer()


@router.callback_query(lambda c: c.data and c.data.startswith("tw:issue:"))
async def on_tw_issue(callback: CallbackQuery) -> None:
    user_id = callback.from_user.id if callback.from_user else 0
    if not _is_admin(user_id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    parts = (callback.data or "").split(":")
    if len(parts) != 8:
        await callback.answer()
        return
    flow = parts[2]
    try:
        tid = int(parts[3])
        expire_days = int(parts[4])
        kind_code = parts[5]
        flags = int(parts[6])
        months = int(parts[7])
    except ValueError:
        await callback.answer()
        return
    if flow not in ("n", "e"):
        await callback.answer()
        return
    if kind_code == "p":
        grant_kind = WELCOME_GRANT_KIND_PAID
        if months not in SUBSCRIPTION_BILLING_PERIOD_MONTHS:
            await callback.answer("Неверный срок", show_alert=True)
            return
    else:
        grant_kind = WELCOME_GRANT_KIND_TRIAL
        flags = 0
        months = 0
    await _tw_issue_and_reply(
        callback,
        flow=flow,
        trainer_id=tid,
        expire_days=expire_days,
        grant_kind=grant_kind,
        flags=flags,
        months=months,
    )


@router.message(Command("collective_draft"))
async def cmd_collective_draft(message: Message) -> None:
    """Create draft studio + owner claim link (Wave P0)."""
    user_id = message.from_user.id if message.from_user else 0
    if not _is_admin(user_id):
        await message.answer(msg.ADMIN_NO_ACCESS)
        return
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) < 2 or parts[1].lower() in ("help", "?", "помощь"):
        await message.answer(msg.ADMIN_COLLECTIVE_DRAFT_HELP, parse_mode=ParseMode.HTML)
        return
    body = parts[1].strip()
    if body.lower().startswith("status"):
        slug_parts = body.split(maxsplit=1)
        if len(slug_parts) < 2 or not slug_parts[1].strip():
            await message.answer(msg.ADMIN_COLLECTIVE_DRAFT_STATUS_HELP, parse_mode=ParseMode.HTML)
            return
        slug = slug_parts[1].strip().split()[0]
        async with async_session_factory() as session:
            ops = await get_collective_ops_status(session, slug=slug)
        if ops is None:
            await message.answer(
                msg.ADMIN_COLLECTIVE_DRAFT_STATUS_NOT_FOUND.format(slug=html.escape(slug)),
                parse_mode=ParseMode.HTML,
            )
            return
        owner_line = (
            f"<code>{ops['owner_trainer_id']}</code>"
            + (f" · {html.escape(ops['owner_display_name'])}" if ops.get("owner_display_name") else "")
            if ops.get("owner_trainer_id") is not None
            else "— (не claimed)"
        )
        await message.answer(
            msg.ADMIN_COLLECTIVE_DRAFT_STATUS.format(
                slug=html.escape(ops["slug"]),
                display_name=html.escape(ops["display_name"]),
                collective_status=html.escape(ops["status"]),
                claim_state=html.escape(ops["claim_state_label"]),
                organization_format=html.escape(str(ops["organization_format"])),
                schedule_mode=html.escape(str(ops["schedule_mode"])),
                owner_mode_label=html.escape(str(ops["owner_studio_access_mode_label"])),
                owner_line=owner_line,
                active_count=ops["active_member_count"],
                seat_limit=ops["seat_limit"],
                pending_invites=ops["pending_invite_count"],
                pending_claims=ops["pending_claim_count"],
            ),
            parse_mode=ParseMode.HTML,
        )
        return
    if body.lower() in ("formats", "format", "форматы", "формат"):
        lines = [
            "<b>Форматы организации (Collective draft)</b>",
            "",
            "<code>/collective_draft slug|Название|format|места|owner</code>",
            "",
        ]
        for preset in list_collective_org_format_presets():
            lines.append(
                f"• <code>{html.escape(preset.key)}</code> — {html.escape(preset.label_ru)}"
                f" · мест по умолч. {preset.seat_limit_default}"
            )
        lines.extend(
            [
                "",
                "<b>Алиасы format</b> (см. also legacy):",
                "• studio → ice, coworking, lanes, rental…",
                "• center → manager, facility, operator…",
                "• center_hybrid → hybrid, throwing, studio_central",
                "• legacy: format <code>center</code> + owner <code>trainer</code> → center_hybrid",
                "",
                "Owner: <code>trainer</code> (личный CRM) или <code>manager</code> (только студия).",
                "",
                "Ops: <code>/collective_draft status slug</code>",
                "",
                "Таблица format → UX: <code>docs/adr/003-appendix-organization-format-ux.md</code>",
                "Runbook: <code>docs/ops/onboard-collective-formats.md</code>",
                "",
                "Примеры:",
                "<code>/collective_draft broski|Broski Center|center_hybrid|8</code>",
                "<code>/collective_draft ice-yoga|Ice Yoga Lane|studio</code>",
                "<code>/collective_draft fit-hub|Fit Hub|studio|12</code>",
                "<code>/collective_draft ops|Ops Desk|center</code>",
            ]
        )
        await message.answer("\n".join(lines), parse_mode=ParseMode.HTML)
        return
    if "|" not in body:
        await message.answer(msg.ADMIN_COLLECTIVE_DRAFT_BAD_ARGS, parse_mode=ParseMode.HTML)
        return
    spec = parse_admin_collective_draft_body(body)
    if isinstance(spec, str):
        err_map = {
            "missing_fields": msg.ADMIN_COLLECTIVE_DRAFT_BAD_ARGS,
            "invalid_slug": msg.ADMIN_COLLECTIVE_DRAFT_BAD_ARGS,
            "invalid_format": msg.ADMIN_COLLECTIVE_DRAFT_INVALID_FORMAT,
            "invalid_seats": msg.ADMIN_COLLECTIVE_DRAFT_INVALID_SEATS,
            "invalid_owner_mode": msg.ADMIN_COLLECTIVE_DRAFT_INVALID_OWNER,
        }
        await message.answer(
            err_map.get(spec, msg.ADMIN_COLLECTIVE_DRAFT_BAD_ARGS),
            parse_mode=ParseMode.HTML,
        )
        return
    try:
        async with async_session_factory() as session:
            collective = await create_collective_draft(
                session,
                slug=spec.slug,
                display_name=spec.display_name,
                seat_limit=spec.seat_limit,
                schedule_mode=spec.schedule_mode,
                owner_studio_access_mode=spec.owner_studio_access_mode,
                organization_format=spec.organization_format,
            )
            claim = await issue_collective_claim_token(session, int(collective["id"]))
    except ValueError as exc:
        if str(exc) == "slug_invalid":
            await message.answer(msg.ADMIN_COLLECTIVE_DRAFT_BAD_ARGS, parse_mode=ParseMode.HTML)
        else:
            await message.answer(f"Ошибка: {html.escape(str(exc))}", parse_mode=ParseMode.HTML)
        return
    except Exception as exc:
        err = str(exc).lower()
        if "unique" in err and "slug" in err:
            await message.answer("Студия с таким slug уже существует.", parse_mode=ParseMode.HTML)
            return
        raise
    if claim is None:
        await message.answer("Не удалось выпустить claim-ссылку.", parse_mode=ParseMode.HTML)
        return
    audit_log(
        "admin.collective_draft_created",
        ACTOR_ADMIN_BOT,
        user_id,
        {
            "collective_id": collective["id"],
            "slug": collective["slug"],
            "organization_format": collective.get("organization_format"),
            "schedule_mode": collective.get("schedule_mode"),
            "owner_studio_access_mode": collective.get("owner_studio_access_mode"),
        },
    )
    exp = claim["expires_at"]
    expires_str = exp[:16].replace("T", " ") if isinstance(exp, str) else str(exp)
    dl = claim.get("deep_link")
    if dl:
        link_block = (
            f'<a href="{html.escape(dl)}">Открыть claim в Telegram</a>\n\n'
            f"<code>{html.escape(dl)}</code>"
        )
    else:
        link_block = msg.ADMIN_TRAINER_WELCOME_LINK_BLOCK_NO_USERNAME.format(
            start_payload=html.escape(claim["start_payload"]),
        )
    owner_label = (
        "менеджер (без личного CRM)"
        if collective.get("owner_studio_access_mode") == "studio_admin_only"
        else "тренер (полный CRM)"
    )
    schedule_label = (
        "центр (studio_central)"
        if collective.get("schedule_mode") == "studio_central"
        else "автономные тренеры"
    )
    await message.answer(
        msg.ADMIN_COLLECTIVE_DRAFT_ISSUED.format(
            collective_id=collective["id"],
            slug=html.escape(collective["slug"]),
            display_name=html.escape(collective["display_name"]),
            seat_limit=collective["seat_limit"],
            org_format=html.escape(str(collective.get("organization_format") or "studio")),
            schedule_label=html.escape(schedule_label),
            owner_label=html.escape(owner_label),
            expires=html.escape(expires_str),
            link_block=link_block,
        ),
        parse_mode=ParseMode.HTML,
        disable_web_page_preview=True,
    )


def _parse_collective_sub_modules(tokens: list[str]) -> dict[str, bool] | None:
    """Optional trailing module flags; None = full studio pool."""
    if not tokens:
        return None
    allowed = {"online", "analytics", "groups"}
    unknown = [t for t in tokens if t.lower() not in allowed]
    if unknown:
        return {}
    mods = default_modules_dict()
    for t in tokens:
        mods[t.lower()] = True
    return mods


@router.message(Command("collective_sub"))
async def cmd_collective_sub(message: Message) -> None:
    """Grant or inspect collective subscription pool (Wave P1.5-A)."""
    user_id = message.from_user.id if message.from_user else 0
    if not _is_admin(user_id):
        await message.answer(msg.ADMIN_NO_ACCESS)
        return

    parts = (message.text or "").split()
    if len(parts) < 2 or parts[1].lower() in ("help", "?", "помощь"):
        await message.answer(msg.ADMIN_COLLECTIVE_SUB_HELP, parse_mode=ParseMode.HTML)
        return

    action = parts[1].lower()
    if action == "status":
        if len(parts) < 3:
            await message.answer(msg.ADMIN_COLLECTIVE_SUB_HELP, parse_mode=ParseMode.HTML)
            return
        slug = parts[2].strip()
        async with async_session_factory() as session:
            status = await get_collective_subscription_status(session, slug=slug)
        if status is None:
            await message.answer(
                msg.ADMIN_COLLECTIVE_SUB_NOT_FOUND.format(slug=html.escape(slug)),
                parse_mode=ParseMode.HTML,
            )
            return
        active = status.get("active_subscription")
        if active:
            exp = active.get("expires_at") or "—"
            exp_disp = exp[:16].replace("T", " ") if isinstance(exp, str) else str(exp)
            mods = active.get("modules") or {}
            mod_parts = ["CRM"]
            for key in ("online", "analytics", "groups"):
                if mods.get(key):
                    mod_parts.append(key)
            sub_block = (
                f"Активна до <b>{html.escape(exp_disp)}</b>\n"
                f"Модули: <code>{html.escape(', '.join(mod_parts))}</code>"
            )
        else:
            sub_block = "Активной подписки нет — members используют только solo-тариф."
        await message.answer(
            msg.ADMIN_COLLECTIVE_SUB_STATUS.format(
                slug=html.escape(status["slug"]),
                display_name=html.escape(status["display_name"]),
                collective_status=html.escape(status["status"]),
                seat_limit=status["seat_limit"],
                active_count=status["active_member_count"],
                sub_block=sub_block,
            ),
            parse_mode=ParseMode.HTML,
        )
        return

    if action != "grant" and action != "confirm":
        await message.answer(msg.ADMIN_COLLECTIVE_SUB_HELP, parse_mode=ParseMode.HTML)
        return

    if action == "confirm":
        if len(parts) < 3:
            await message.answer(msg.ADMIN_COLLECTIVE_SUB_BAD_ARGS, parse_mode=ParseMode.HTML)
            return
        try:
            invoice_id = int(parts[2].strip())
        except ValueError:
            await message.answer(msg.ADMIN_COLLECTIVE_SUB_BAD_ARGS, parse_mode=ParseMode.HTML)
            return
        async with async_session_factory() as session:
            result = await admin_confirm_collective_invoice(
                session, invoice_id, admin_id=user_id
            )
        if result is None:
            await message.answer(
                f"Счёт <code>{invoice_id}</code> не найден или уже обработан.",
                parse_mode=ParseMode.HTML,
            )
            return
        await message.answer(
            msg.ADMIN_COLLECTIVE_INVOICE_CONFIRMED.format(
                invoice_id=result["invoice_id"],
                display_name=html.escape(result["display_name"]),
                slug=html.escape(result["slug"]),
            ),
            parse_mode=ParseMode.HTML,
        )
        return

    if len(parts) < 4:
        await message.answer(msg.ADMIN_COLLECTIVE_SUB_BAD_ARGS, parse_mode=ParseMode.HTML)
        return

    slug = parts[2].strip()
    try:
        months = int(parts[3].strip())
    except ValueError:
        await message.answer(msg.ADMIN_COLLECTIVE_SUB_BAD_ARGS, parse_mode=ParseMode.HTML)
        return

    mod_tokens = parts[4:]
    modules = _parse_collective_sub_modules(mod_tokens)
    if modules == {}:
        await message.answer(msg.ADMIN_COLLECTIVE_SUB_BAD_ARGS, parse_mode=ParseMode.HTML)
        return

    async with async_session_factory() as session:
        result = await admin_grant_collective_subscription(
            session,
            slug=slug,
            period_months=months,
            modules=modules,
            admin_id=user_id,
        )

    if result is None:
        await message.answer(
            msg.ADMIN_COLLECTIVE_SUB_NOT_FOUND.format(slug=html.escape(slug)),
            parse_mode=ParseMode.HTML,
        )
        return
    if result.get("error") == "invalid_period":
        await message.answer(msg.ADMIN_COLLECTIVE_SUB_BAD_ARGS, parse_mode=ParseMode.HTML)
        return
    if result.get("error"):
        await message.answer(
            f"Не удалось выдать подписку: <code>{html.escape(str(result['error']))}</code>",
            parse_mode=ParseMode.HTML,
        )
        return

    exp = result.get("expires_at") or ""
    exp_disp = exp[:16].replace("T", " ") if isinstance(exp, str) else str(exp)
    extend_note = (
        " (продлено от текущего периода)"
        if result.get("extended_from_existing")
        else ""
    )
    await message.answer(
        msg.ADMIN_COLLECTIVE_SUB_GRANTED.format(
            slug=html.escape(result["slug"]),
            display_name=html.escape(result["display_name"]),
            months=result["period_months"],
            modules_label=html.escape(result["modules_label"]),
            expires=html.escape(exp_disp),
            extend_note=extend_note,
        ),
        parse_mode=ParseMode.HTML,
    )


@router.message(Command("pending"))
async def cmd_pending(message: Message) -> None:
    user_id = message.from_user.id if message.from_user else 0
    if not _is_admin(user_id):
        await message.answer(msg.ADMIN_NO_ACCESS)
        return
    async with async_session_factory() as session:
        eligible_ids = await list_trainer_ids_eligible_for_admin_moderation(session)
    if not eligible_ids:
        await message.answer(msg.ADMIN_PENDING_EMPTY)
        return
    for tid in eligible_ids:
        await _send_trainer_for_moderation(message, tid)


@router.callback_query(lambda c: c.data and c.data.startswith(ADMIN_APPROVE_PREFIX))
async def on_approve(callback: CallbackQuery) -> None:
    user_id = callback.from_user.id if callback.from_user else 0
    if not _is_admin(user_id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    trainer_id = safe_parse_id(callback.data[len(ADMIN_APPROVE_PREFIX) :])
    if trainer_id is None:
        await callback.answer()
        return
    trainer: dict | None = None
    ok = False
    # Only first-time catalog activation should get the celebratory push; re-approval of
    # pending edits (trainer already ACTIVE) is intentionally silent unless admin flags issues.
    notify_primary_catalog_approval = False
    async with async_session_factory() as session:
        t0 = await get_trainer(session, trainer_id)
        st = (t0.get("status") or "").strip() if t0 else ""
        had_revision = bool(t0 and (t0.get("profile_pending") or t0.get("photo_pending")))
        card_was_published = trainer_is_listed(t0)
        if st == TRAINER_STATUS_ACTIVE:
            await session.execute(
                text("UPDATE trainers SET moderation_feedback = NULL WHERE id = :id"),
                {"id": trainer_id},
            )
            ok = await apply_trainer_profile_pending_to_published(session, trainer_id)
            ok_photo = await apply_photo_pending_to_published(session, trainer_id)
            ok = ok and ok_photo
            repo_ap = TrainerRepository(session)
            await repo_ap.clear_moderation_submitted_at(trainer_id)
            await session.flush()
            await moderate_trainer_education_for_profile(
                session,
                trainer_id,
                decision="approved",
                admin_id=user_id,
            )
            trainer = await get_trainer(session, trainer_id)
        else:
            notify_primary_catalog_approval = True
            await set_trainer_moderation_feedback(session, trainer_id, None)
            ok = await update_trainer_status(session, trainer_id, TRAINER_STATUS_ACTIVE)
            trainer = await get_trainer(session, trainer_id)
            await moderate_trainer_education_for_profile(
                session,
                trainer_id,
                decision="approved",
                admin_id=user_id,
            )
        # The card is published by the state machine, never by the account status. A card that
        # was already published (an active trainer whose revision we just approved) stays put —
        # ``set_catalog_state`` treats same-state as a no-op, so no bogus journal entry.
        if ok:
            try:
                await set_catalog_state(
                    session,
                    trainer_id,
                    CATALOG_STATE_PUBLISHED,
                    reason=REASON_MODERATOR_APPROVED,
                    actor_type=CATALOG_ACTOR_MODERATOR,
                    actor_id=user_id,
                    notify=False,
                )
            except CatalogStateError:
                logger.exception("approve: catalog publish refused trainer_id=%s", trainer_id)
                ok = False
            trainer = await get_trainer(session, trainer_id)
    if ok:
        audit_log("trainer.approved", ACTOR_ADMIN_BOT, user_id, {"trainer_id": trainer_id})
        await callback.message.edit_reply_markup(reply_markup=None)
        await callback.message.answer(msg.ADMIN_APPROVED)
        # Что сказать тренеру, решает переход КАРТОЧКИ, а не статус аккаунта.
        #
        # Здесь ветвились по «первая активация аккаунта → поздравляем, иначе молчим». Пока
        # `active` значило «в каталоге», это совпадало. С TASK-140 `active` — липкая веха
        # «когда-то прошёл модерацию», и у давно активного тренера, чью карточку сняли на
        # правки и потом вернули, не срабатывала ни одна ветка: `notify_primary…` False,
        # `card_was_published` тоже False. Карточка публиковалась, тренеру не приходило ничего.
        if not card_was_published:
            # Карточки в каталоге не было — теперь есть. Первую публикацию празднуем, все
            # последующие возвраты сообщаем сухо: «поздравляем» второй раз звучит издёвкой.
            if notify_primary_catalog_approval:
                await _notify_trainer_moderation_approved(trainer)
            else:
                async with async_session_factory() as s_notify:
                    await notify_catalog_approved_again(s_notify, trainer_id)
        elif had_revision:
            # Карточка всё это время висела опубликованной, менялась только правка. Раньше это
            # было молчанием намеренно — и тренер не мог понять, доехало ли новое фото до
            # клиентов (TASK-140).
            async with async_session_factory() as s_notify:
                await notify_catalog_revision_published(s_notify, trainer_id)
    else:
        await callback.message.answer(f"Не удалось одобрить тренера #{trainer_id}.")
    await callback.answer()


@router.callback_query(lambda c: c.data and c.data.startswith(ADMIN_REJECT_PREFIX))
async def on_reject(callback: CallbackQuery) -> None:
    user_id = callback.from_user.id if callback.from_user else 0
    if not _is_admin(user_id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    trainer_id = int(callback.data[len(ADMIN_REJECT_PREFIX) :])
    trainer: dict | None = None
    async with async_session_factory() as session:
        trainer = await get_trainer(session, trainer_id)
        if trainer and (trainer.get("status") or "").strip() == TRAINER_STATUS_ACTIVE:
            await callback.answer(
                "Для активного тренера не деактивируйте профиль — используйте «Нужны правки».",
                show_alert=True,
            )
            return
        ok = await update_trainer_status(session, trainer_id, TRAINER_STATUS_DEACTIVATED)
        if ok:
            # A card must not outlive the account it belongs to.
            await set_catalog_state(
                session,
                trainer_id,
                CATALOG_STATE_DRAFT,
                reason=REASON_ACCOUNT_DEACTIVATED,
                actor_type=CATALOG_ACTOR_MODERATOR,
                actor_id=user_id,
                notify=False,
            )
    if ok:
        await callback.message.edit_reply_markup(reply_markup=None)
        await callback.message.answer(msg.ADMIN_REJECTED)
        await _notify_trainer_moderation_rejected(trainer)
    else:
        await callback.message.answer(f"Не удалось отклонить тренера #{trainer_id}.")
    await callback.answer()


@router.callback_query(lambda c: c.data and c.data.startswith(ADMIN_NEEDS_EDIT_PREFIX))
async def on_needs_edit(callback: CallbackQuery) -> None:
    user_id = callback.from_user.id if callback.from_user else 0
    if not _is_admin(user_id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    trainer_id = safe_parse_id(callback.data[len(ADMIN_NEEDS_EDIT_PREFIX) :])
    if trainer_id is None:
        await callback.answer()
        return
    _admin_awaiting_feedback[user_id] = trainer_id
    await callback.message.edit_reply_markup(reply_markup=None)
    await callback.message.answer(msg.ADMIN_NEEDS_EDIT_PROMPT)
    await callback.answer()


_format_admin_arena_pending_caption = format_admin_arena_pending_caption


def _arena_pending_keyboard(arena_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(
            text=msg.ADMIN_BUTTON_APPROVE,
            callback_data=f"{ADMIN_ARENA_APPROVE_PREFIX}{arena_id}",
        ),
        InlineKeyboardButton(
            text=msg.ADMIN_BUTTON_REJECT,
            callback_data=f"{ADMIN_ARENA_REJECT_PREFIX}{arena_id}",
        ),
    ]])


def _parse_admin_coords_text(text_in: str) -> tuple[float, float] | None:
    """Accept "lat, lon" / "lat lon" (comma or whitespace separated); reject out-of-range values."""
    parts = [p for p in re.split(r"[,\s]+", (text_in or "").strip()) if p]
    if len(parts) != 2:
        return None
    try:
        lat, lon = float(parts[0]), float(parts[1])
    except ValueError:
        return None
    if not (-90.0 <= lat <= 90.0) or not (-180.0 <= lon <= 180.0):
        return None
    return lat, lon


@router.message(Command("pending_arenas"))
async def cmd_pending_arenas(message: Message) -> None:
    """TASK-046: post-hoc moderation queue for arenas trainers created themselves."""
    user_id = message.from_user.id if message.from_user else 0
    if not _is_admin(user_id):
        await message.answer(msg.ADMIN_NO_ACCESS)
        return
    # A fresh listing means the admin is starting over — drop any dangling "awaiting coords"
    # state from an earlier approve tap so a later free-text message can't get misattributed
    # to whichever arena that state was still pointing at.
    _admin_awaiting_arena_coords.pop(user_id, None)
    async with async_session_factory() as session:
        pending = await list_arenas_pending_moderation(session)
    if not pending:
        await message.answer("Нет арен, ожидающих подтверждения.")
        return
    for arena in pending:
        try:
            caption = _format_admin_arena_pending_caption(arena)
            await message.answer(caption, reply_markup=_arena_pending_keyboard(arena["id"]))
        except Exception:  # noqa: BLE001
            logger.exception("pending_arenas: failed to render arena_id=%s", arena.get("id"))


@router.callback_query(lambda c: c.data and c.data.startswith(ADMIN_ARENA_APPROVE_PREFIX))
async def on_arena_approve(callback: CallbackQuery) -> None:
    """
    Approve requires coordinates. If auto-geocoding failed at creation, this does not confirm —
    it puts the admin into a one-shot "send coordinates" prompt (see on_admin_message) and the
    admin re-taps Подтвердить afterwards. Keeps "auto-geocode, else admin enters manually, only
    then approve" as one linear, unambiguous path instead of a silent confirm-with-no-coords.
    """
    user_id = callback.from_user.id if callback.from_user else 0
    if not _is_admin(user_id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    arena_id = safe_parse_id(callback.data[len(ADMIN_ARENA_APPROVE_PREFIX):])
    if arena_id is None:
        await callback.answer()
        return
    async with async_session_factory() as session:
        arena = await get_arena_pending_row(session, arena_id)
        if arena is None:
            await callback.answer()
            await callback.message.answer(f"Арена #{arena_id} не найдена.")
            return
        needs_coords = arena.get("latitude") is None or arena.get("longitude") is None
        ok = False if needs_coords else await approve_arena(session, arena_id, user_id)
    if needs_coords:
        # At most one "awaiting free text" flow per admin — otherwise the next message could
        # get consumed by the wrong one (e.g. sent as trainer moderation feedback, read back
        # as arena coordinates, or vice versa).
        _admin_awaiting_feedback.pop(user_id, None)
        _admin_awaiting_support_reply.pop(user_id, None)
        _admin_awaiting_arena_coords[user_id] = arena_id
        await callback.answer("Сначала укажите координаты", show_alert=True)
        await callback.message.answer(
            f"У арены #{arena_id} не определены координаты (автогеокодинг не сработал).\n"
            "Пришлите их одним сообщением в формате «широта, долгота», например:\n"
            "<code>53.9006, 27.5590</code>\n"
            "После сохранения нажмите «Подтвердить» ещё раз. Отменить — /cancel."
        )
        return
    if ok:
        audit_log("arena.approved", ACTOR_ADMIN_BOT, user_id, {"arena_id": arena_id})
        await callback.message.edit_reply_markup(reply_markup=None)
        await callback.message.answer(f"Арена #{arena_id} подтверждена — теперь видна в каталоге.")
    else:
        await callback.message.answer(f"Не удалось подтвердить арену #{arena_id}.")
    await callback.answer()


@router.callback_query(lambda c: c.data and c.data.startswith(ADMIN_ARENA_REJECT_PREFIX))
async def on_arena_reject(callback: CallbackQuery) -> None:
    user_id = callback.from_user.id if callback.from_user else 0
    if not _is_admin(user_id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    arena_id = safe_parse_id(callback.data[len(ADMIN_ARENA_REJECT_PREFIX):])
    if arena_id is None:
        await callback.answer()
        return
    async with async_session_factory() as session:
        ok = await reject_arena(session, arena_id)
    if ok:
        audit_log("arena.rejected", ACTOR_ADMIN_BOT, user_id, {"arena_id": arena_id})
        await callback.message.edit_reply_markup(reply_markup=None)
        await callback.message.answer(
            f"Арена #{arena_id} отклонена и деактивирована"
            " (если её уже использовал тренер, у него она тоже стала недоступна)."
        )
    else:
        await callback.message.answer(f"Не удалось отклонить арену #{arena_id}.")
    await callback.answer()


# --- Referral admin commands ---

@router.message(Command("referral_balance"))
async def cmd_referral_balance(message: Message) -> None:
    """Check referral balance for a trainer: /referral_balance <trainer_id>"""
    user_id = message.from_user.id if message.from_user else 0
    if not _is_admin(user_id):
        return
    text = (message.text or "").strip()
    parts = text.split()
    if len(parts) < 2:
        await message.answer("Использование: /referral_balance <trainer_id>")
        return
    try:
        trainer_id = int(parts[1])
    except ValueError:
        await message.answer("trainer_id должен быть числом")
        return
    async with async_session_factory() as session:
        stats = await get_referral_stats_for_trainer(session, trainer_id)
    await message.answer(
        f"📊 <b>Реферальная статистика тренера #{trainer_id}</b>\n\n"
        f"Баланс: <b>{stats['balance_days']}</b> дней\n"
        f"Всего заработано: <b>{stats['total_earned_days']}</b> дней\n"
        f"Приглашено: <b>{stats['total_referred']}</b>\n"
        f"Оплатили: <b>{stats['credited_count']}</b>",
        parse_mode=ParseMode.HTML,
    )


@router.message(Command("referral_adjust"))
async def cmd_referral_adjust(message: Message) -> None:
    """Adjust referral credit: /referral_adjust <trainer_id> <days> [note]"""
    user_id = message.from_user.id if message.from_user else 0
    if not _is_admin(user_id):
        return
    text = (message.text or "").strip()
    parts = text.split(maxsplit=3)
    if len(parts) < 3:
        await message.answer("Использование: /referral_adjust <trainer_id> <days> [note]\ndays может быть отрицательным")
        return
    try:
        trainer_id = int(parts[1])
        days = int(parts[2])
    except ValueError:
        await message.answer("trainer_id и days должны быть числами")
        return
    note = parts[3] if len(parts) > 3 else None
    async with async_session_factory() as session:
        new_balance = await admin_adjust_referral_credit(session, trainer_id, days, user_id, note)
    audit_log("referral.admin_adjust", ACTOR_ADMIN_BOT, user_id, {
        "trainer_id": trainer_id,
        "days": days,
        "note": note,
        "new_balance": new_balance,
    })
    sign = "+" if days > 0 else ""
    await message.answer(
        f"✅ Реферальный баланс тренера #{trainer_id} изменён на <b>{sign}{days}</b> дней.\n"
        f"Новый баланс: <b>{new_balance}</b> дней.",
        parse_mode=ParseMode.HTML,
    )


@router.message(Command("giveaway"))
async def cmd_giveaway(message: Message) -> None:
    """Админка розыгрыша коньков: участники, сторис, бан и выгрузка."""
    if not _is_admin(message.from_user.id if message.from_user else 0):
        await message.answer(msg.ADMIN_NO_ACCESS)
        return
    if _giveaway_nick_arg(message):
        await cmd_giveaway_idea(message)
        return
    base = (Settings().webapp_base_url or "").rstrip("/")
    if not base:
        await message.answer("WEBAPP_BASE_URL не задан, админка розыгрыша недоступна.")
        return
    keyboard = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="Открыть розыгрыш", web_app=WebAppInfo(url=f"{base}/webapp/admin-giveaway"))
    ]])
    await message.answer(
        "⛸ <b>Розыгрыш коньков</b>\nУчастники, шансы, идеи и сторис.\nПосмотреть идею: /giveaway_idea anna.skate",
        parse_mode=ParseMode.HTML,
        reply_markup=keyboard,
    )


def _giveaway_nick_arg(message: Message) -> str | None:
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) < 2 or not parts[1].strip():
        return None
    return parts[1].strip()


@router.message(Command("giveaway_idea"))
async def cmd_giveaway_idea(message: Message) -> None:
    from src.application.giveaway import GiveawayError, admin_entry_by_nick

    if not _is_admin(message.from_user.id if message.from_user else 0):
        await message.answer(msg.ADMIN_NO_ACCESS)
        return
    nick = _giveaway_nick_arg(message)
    if not nick:
        await message.answer("Напиши ник участника, например /giveaway_idea anna.skate")
        return
    async with async_session_factory() as session:
        try:
            item = await admin_entry_by_nick(session, nick)
        except GiveawayError as exc:
            await message.answer(str(exc))
            return
    idea = item["idea"]
    if not idea:
        await message.answer("Участник пока не прислал идею.")
        return
    keyboard = None
    if idea["active"]:
        keyboard = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(
                text="Отклонить идею",
                callback_data=f"gw_reject:{item['id']}:{idea['id']}",
            )
        ]])
    status = "+1 шанс" if idea["active"] else "Отклонена"
    await message.answer(
        f"Идея @{html.escape(item['instagram'])} · {status}\n\n{html.escape(idea['text'])}",
        parse_mode=ParseMode.HTML,
        reply_markup=keyboard,
    )


@router.callback_query(lambda c: c.data and c.data.startswith("gw_reject:"))
async def on_giveaway_reject_idea(callback: CallbackQuery) -> None:
    from src.application.giveaway import GiveawayError, reject_idea
    from src.bot.giveaway_notifications import notify_idea_rejected

    if not _is_admin(callback.from_user.id):
        await callback.answer(msg.ADMIN_NO_ACCESS, show_alert=True)
        return
    parts = (callback.data or "").split(":")
    if len(parts) != 3 or not all(p.isascii() and p.isdigit() and len(p) <= 18 for p in parts[1:]):
        await callback.answer("Открой идею заново.", show_alert=True)
        return
    async with async_session_factory() as session:
        try:
            result = await reject_idea(
                session, entry_id=int(parts[1]), idea_id=int(parts[2]), admin_telegram_id=callback.from_user.id
            )
        except GiveawayError as exc:
            await callback.answer(str(exc), show_alert=True)
            return
    notified = await notify_idea_rejected(**result)
    await callback.answer("Идея отклонена. Сняли 1 шанс." if notified else "Идея отклонена. Сообщение не ушло.")
    if isinstance(callback.message, Message):
        previous = callback.message.text or ""
        await callback.message.edit_text(
            html.escape(previous.replace(" · +1 шанс", " · Отклонена", 1)),
            parse_mode=ParseMode.HTML,
            reply_markup=None,
        )


@router.message(Command("giveaway_story"))
async def cmd_giveaway_story(message: Message) -> None:
    """Засчитать сторис конкурса: /giveaway_story <instagram>."""
    user_id = message.from_user.id if message.from_user else 0
    if not _is_admin(user_id):
        await message.answer(msg.ADMIN_NO_ACCESS)
        return
    nick = _giveaway_nick_arg(message)
    if not nick:
        await message.answer("Использование: /giveaway_story anna.skate")
        return
    from src.application.giveaway import GiveawayError, confirm_story
    from src.application.trainer_relay_delivery import send_client_plain_notification

    async with async_session_factory() as session:
        try:
            result = await confirm_story(session, instagram=nick, admin_telegram_id=int(user_id))
        except GiveawayError as exc:
            await message.answer(str(exc))
            return
    if result.get("notify"):
        try:
            await send_client_plain_notification(
                telegram_chat_id=int(result["telegram_id"]),
                html_text=msg.CLIENT_GIVEAWAY_STORY_OK.format(chances=int(result["chances"])),
            )
        except Exception:
            logging.getLogger(__name__).exception("giveaway story notify failed")
    already = "уже была засчитана" if result.get("already") else "засчитана"
    await message.answer(
        f"Сторис @{result['instagram']} {already}. Telegram {result['telegram_id']}, шансов: {result['chances']}."
    )


@router.message(Command("giveaway_unstory"))
async def cmd_giveaway_unstory(message: Message) -> None:
    """Снять зачёт сторис: /giveaway_unstory <instagram>."""
    user_id = message.from_user.id if message.from_user else 0
    if not _is_admin(user_id):
        await message.answer(msg.ADMIN_NO_ACCESS)
        return
    nick = _giveaway_nick_arg(message)
    if not nick:
        await message.answer("Использование: /giveaway_unstory anna.skate")
        return
    from src.application.giveaway import GiveawayError, unconfirm_story

    async with async_session_factory() as session:
        try:
            result = await unconfirm_story(session, instagram=nick)
        except GiveawayError as exc:
            await message.answer(str(exc))
            return
    await message.answer(
        f"Сторис @{result['instagram']} снята. Telegram {result['telegram_id']}, шансов: {result['chances']}."
    )


@router.message(Command("giveaway_export"))
async def cmd_giveaway_export(message: Message) -> None:
    """Выгрузка участников и шансов розыгрыша."""
    user_id = message.from_user.id if message.from_user else 0
    if not _is_admin(user_id):
        await message.answer(msg.ADMIN_NO_ACCESS)
        return
    from src.application.giveaway import export_tickets

    async with async_session_factory() as session:
        report = await export_tickets(session)
    caption = f"Участников: {report['participant_count']}. Шансов: {report['ticket_count']}."
    document = BufferedInputFile(report["csv"].encode("utf-8"), filename="glide-giveaway.csv")
    await message.answer_document(document, caption=caption)


@router.message(Command("giveaway_ban"))
async def cmd_giveaway_ban(message: Message) -> None:
    """Дисквалифицировать участника: /giveaway_ban @nick."""
    user_id = message.from_user.id if message.from_user else 0
    if not _is_admin(user_id):
        await message.answer(msg.ADMIN_NO_ACCESS)
        return
    nick = _giveaway_nick_arg(message)
    if not nick:
        await message.answer("Использование: /giveaway_ban anna.skate")
        return
    from src.application.giveaway import GiveawayError, disqualify_entry

    async with async_session_factory() as session:
        try:
            result = await disqualify_entry(session, instagram=nick)
        except GiveawayError as exc:
            await message.answer(str(exc))
            return
    already = "уже был в бане" if result.get("already") else "в бане"
    await message.answer(
        f"@{result['instagram']} {already}. Telegram {result['telegram_id']}."
    )


@router.message(Command("giveaway_unban"))
async def cmd_giveaway_unban(message: Message) -> None:
    """Вернуть участника: /giveaway_unban @nick."""
    user_id = message.from_user.id if message.from_user else 0
    if not _is_admin(user_id):
        await message.answer(msg.ADMIN_NO_ACCESS)
        return
    nick = _giveaway_nick_arg(message)
    if not nick:
        await message.answer("Использование: /giveaway_unban anna.skate")
        return
    from src.application.giveaway import GiveawayError, restore_entry

    async with async_session_factory() as session:
        try:
            result = await restore_entry(session, instagram=nick)
        except GiveawayError as exc:
            await message.answer(str(exc))
            return
    already = "не был в бане" if result.get("already") else "снова в розыгрыше"
    await message.answer(
        f"@{result['instagram']} {already}. Telegram {result['telegram_id']}."
    )


@router.message()
async def on_admin_message(message: Message) -> None:
    """Handle: 1) awaiting moderation feedback; 2) awaiting support reply; 3) awaiting arena coords."""
    user_id = message.from_user.id if message.from_user else 0
    if not _is_admin(user_id):
        return
    text = (message.text or "").strip()
    if text.lower() in ("/cancel", "отмена", "отменить"):
        _admin_awaiting_feedback.pop(user_id, None)
        support_id = _admin_awaiting_support_reply.pop(user_id, None)
        arena_coords_id = _admin_awaiting_arena_coords.pop(user_id, None)
        hockey_fix_id = _admin_awaiting_hockey_fix.pop(user_id, None)
        _admin_pending_hockey_fix.pop(user_id, None)
        if hockey_fix_id is not None:
            from src.application.hockey_review import release_hold

            async with async_session_factory() as session:
                await release_hold(session, hockey_fix_id)
                await session.commit()
        if support_id is not None:
            await message.answer(msg.ADMIN_SUPPORT_REPLY_CANCELLED)
        elif arena_coords_id is not None:
            await message.answer("Ввод координат отменён.")
        elif hockey_fix_id is not None:
            await message.answer("Ввод счёта отменён.")
        else:
            await message.answer(msg.ADMIN_NEEDS_EDIT_CANCELLED)
        return

    hockey_fix_id = _admin_awaiting_hockey_fix.pop(user_id, None)
    if hockey_fix_id is not None:
        from src.application.hockey_matches import get_match
        from src.application.hockey_notices import rescore_audience
        from src.application.hockey_review import ReviewError, parse_fix

        try:
            home, away, _decided = parse_fix(text)
        except ReviewError as exc:
            _admin_awaiting_hockey_fix[user_id] = hockey_fix_id
            await message.answer(f"{exc} (или /cancel)")
            return
        # Итог уже опубликован и разослан, счёт меняется → один раз спрашиваем: исправление уйдёт игрокам.
        async with async_session_factory() as session:
            current = await get_match(session, hockey_fix_id)
            delivered = 0
            if current is not None and current.status == "final" and (current.home_score, current.away_score) != (home, away):
                delivered = await rescore_audience(session, hockey_fix_id)
        if delivered:
            _admin_pending_hockey_fix[user_id] = (hockey_fix_id, text)
            await message.answer(
                f"Итог уже разослан {delivered} игрокам. Им уйдёт сообщение с исправлением. Подтвердить?",
                reply_markup=_hockey_markup(
                    [[
                        {"text": "Да", "callback_data": f"hk:fy:{hockey_fix_id}"},
                        {"text": "Отмена", "callback_data": f"hk:fn:{hockey_fix_id}"},
                    ]]
                ),
            )
            return
        if not await _hockey_apply_fix(message.answer, user_id, hockey_fix_id, text):
            _admin_awaiting_hockey_fix[user_id] = hockey_fix_id
        return

    arena_coords_id = _admin_awaiting_arena_coords.pop(user_id, None)
    if arena_coords_id is not None:
        coords = _parse_admin_coords_text(text)
        if coords is None:
            _admin_awaiting_arena_coords[user_id] = arena_coords_id
            await message.answer(
                f"Не удалось распознать координаты для арены #{arena_coords_id}."
                " Формат: «широта, долгота», например: 53.9006, 27.5590 (или /cancel)."
            )
            return
        lat, lon = coords
        async with async_session_factory() as session:
            saved = await set_arena_coordinates(session, arena_coords_id, lat, lon)
            arena = await get_arena_pending_row(session, arena_coords_id) if saved else None
        if not saved:
            await message.answer(
                f"Не удалось сохранить координаты для арены #{arena_coords_id}"
                " (возможно, она уже неактивна)."
            )
            return
        audit_log(
            "arena.coords_set",
            ACTOR_ADMIN_BOT,
            user_id,
            {"arena_id": arena_coords_id, "latitude": lat, "longitude": lon},
        )
        await message.answer(f"Координаты арены #{arena_coords_id} сохранены: {lat:.5f}, {lon:.5f}")
        if arena:
            await message.answer(
                _format_admin_arena_pending_caption(arena),
                reply_markup=_arena_pending_keyboard(arena_coords_id),
            )
        return

    support_id = _admin_awaiting_support_reply.pop(user_id, None)
    if support_id is not None:
        async with async_session_factory() as session:
            ticket = await get_support_message(session, support_id)
            if not ticket:
                await message.answer("Обращение не найдено.")
                return
            ok = await reply_support_message(session, support_id, user_id, text)
            if not ok:
                await message.answer("Не удалось сохранить ответ.")
                return
        if ticket:
            settings = Settings()
            from_role = ticket.get("from_role") or "client"
            token = settings.telegram_bot_token_trainer if from_role == "trainer" else settings.telegram_bot_token_client
            bot = Bot(token=token, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
            reply_html = msg.TRAINER_SUPPORT_REPLY_INTRO_HTML + html.escape(text)
            reply_kb: InlineKeyboardMarkup | None = None
            if from_role == "trainer":
                base = (settings.webapp_base_url or "").rstrip("/")
                if base.lower().startswith("https://"):
                    reply_kb = InlineKeyboardMarkup(
                        inline_keyboard=[
                            [
                                InlineKeyboardButton(
                                    text=msg.TRAINER_SUPPORT_REPLY_GO_PAY,
                                    web_app=WebAppInfo(
                                        url=f"{base}/webapp/trainer-subscription"
                                    ),
                                ),
                            ],
                        ]
                    )
            try:
                await bot.send_message(
                    chat_id=int(ticket["from_telegram_id"]),
                    text=reply_html,
                    reply_markup=reply_kb,
                )
            except Exception:
                pass
            finally:
                await bot.session.close()
        await message.answer(msg.ADMIN_SUPPORT_REPLY_SENT)
        return

    trainer_id = _admin_awaiting_feedback.pop(user_id, None)
    if trainer_id is None:
        return
    rejected_education = 0
    trainer: dict | None = None
    async with async_session_factory() as session:
        # Правило «что делать с карточкой» живёт в use case: оно продуктовое, а не про Telegram,
        # и его сломанная версия (ветка по статусу аккаунта) стоила тренеру застрявшего экрана.
        await apply_moderator_revision_request(
            session, trainer_id, feedback=text or None, moderator_id=user_id
        )
        trainer = await get_trainer(session, trainer_id)
        try:
            rejected_education = await moderate_trainer_education_for_profile(
                session,
                trainer_id,
                decision="rejected",
                admin_id=user_id,
                reason=text or "",
            )
        except ValueError:
            rejected_education = 0
    audit_log("trainer.needs_edit", ACTOR_ADMIN_BOT, user_id, {"trainer_id": trainer_id})
    await message.answer(msg.ADMIN_NEEDS_EDIT_DONE)
    feedback_stripped = (text or "").strip()
    if feedback_stripped:
        await _notify_trainer_profile_moderation_feedback(trainer, feedback_stripped)
    elif rejected_education > 0:
        await _notify_trainer_education_moderation(
            trainer,
            decision="rejected",
            reason=text or "",
        )
