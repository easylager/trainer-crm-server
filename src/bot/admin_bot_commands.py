"""Admin bot Telegram menu commands — single source for startup and /start refresh."""
from aiogram import Bot
from aiogram.types import BotCommand, BotCommandScopeAllPrivateChats, MenuButtonCommands

ADMIN_BOT_COMMANDS: list[BotCommand] = [
    BotCommand(command="giveaway", description="Розыгрыш коньков: участники и идеи"),
    BotCommand(command="pending", description="Тренеры на модерацию"),
    BotCommand(command="trainer_welcome_link", description="Ссылка тренеру (trial / подписка)"),
    BotCommand(command="stats", description="Статистика платформы"),
    BotCommand(command="ice_inbox", description="Скрины расписаний: проверить и опубликовать"),
    BotCommand(command="suggestions", description="Места от людей: заявки"),
    BotCommand(command="reviews", description="Отзывы на проверку"),
    BotCommand(command="winter", description="Зимние точки: сезон, очередь, дубли"),
    BotCommand(command="winter_import", description="Сверка с таблицей нового сезона (CSV)"),
    BotCommand(command="ice_sources", description="Источники расписаний катков"),
    BotCommand(command="journey", description="Путь тренеров: кто где застрял"),
    BotCommand(command="support", description="Обращения в поддержку"),
    BotCommand(command="dicts", description="Города и арены"),
    BotCommand(command="hockey", description="Матчи «КТО КОГО»: итоги и счёт"),
    BotCommand(command="giveaway_idea", description="Показать идею участника по Instagram"),
    BotCommand(command="giveaway_story", description="Засчитать сторис розыгрыша по Instagram"),
    BotCommand(command="giveaway_unstory", description="Снять зачёт сторис розыгрыша"),
    BotCommand(command="giveaway_export", description="Выгрузка участников и шансов розыгрыша"),
    BotCommand(command="giveaway_ban", description="Отправить в бан участника розыгрыша"),
    BotCommand(command="giveaway_unban", description="Снять бан с участника розыгрыша"),
    BotCommand(command="subscription_tiers", description="Тарифы подписки тренеров"),
    BotCommand(command="subscription_invoices", description="Счета по подписке (ERIP)"),
    BotCommand(command="grant_subscription", description="Выдать подписку тренеру"),
    BotCommand(command="collective_draft", description="Студия: черновик + claim"),
    BotCommand(command="collective_sub", description="Студия: подписка pool"),
    BotCommand(command="version", description="Версия деплоя и health API"),
    BotCommand(command="problem_reports", description="Аудит отчётов о проблемах (E6)"),
]


async def register_admin_bot_commands(bot: Bot) -> None:
    """Push command list to Telegram (default private chats + menu button)."""
    await bot.set_my_commands(ADMIN_BOT_COMMANDS, scope=BotCommandScopeAllPrivateChats())
    await bot.set_chat_menu_button(menu_button=MenuButtonCommands())
