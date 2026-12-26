"""Повторное использование загруженной картинки в рассылках одного бота."""
import os
from typing import Any

# Картинка уже лежит у Telegram: шлём её ``file_id``, а не грузим файл заново каждому (пятничная рассылка — сотни
# одинаковых постеров). Ключ — бот, путь и время изменения файла: заменили постер — загрузится заново.
_PHOTO_IDS: dict[tuple[int | None, str, float], str] = {}


async def send_photo(bot: Any, chat_id: int, photo: str, caption: str, markup: Any) -> None:
    from aiogram.exceptions import TelegramBadRequest
    from aiogram.types import FSInputFile

    try:
        modified = os.path.getmtime(photo)
    except OSError:
        modified = 0.0
    key = (getattr(bot, "id", None), photo, modified)
    cached = _PHOTO_IDS.get(key)
    if cached:
        try:
            await bot.send_photo(chat_id=chat_id, photo=cached, caption=caption, reply_markup=markup)
            return
        except TelegramBadRequest as exc:
            error = str(exc).lower()
            if not any(marker in error for marker in ("file", "photo invalid", "wrong remote")):
                raise
            _PHOTO_IDS.pop(key, None)  # file_id устарел (другой бот, чистка у Telegram) — загрузим файл
    sent = await bot.send_photo(chat_id=chat_id, photo=FSInputFile(photo), caption=caption, reply_markup=markup)
    sizes = getattr(sent, "photo", None) or []
    if sizes:
        _PHOTO_IDS[key] = sizes[-1].file_id
