---
release_id: YYYY-MM-DD-slug
audience: trainers
segment: all
button_text: Открыть кабинет
webapp_path: /webapp/trainer-home
---

✨ <b>Заголовок — одна строка, без канцелярита</b>

Тёплый абзац: рады сообщить, что обновили. Что это даёт человеку, не «мы зарелизили».

<b>Что изменилось:</b>
• пункт 1 — конкретное действие, не фича
• пункт 2

<b>Что не изменилось:</b>
• записи, клиенты, расписание — на месте

Одна строка «что делать» + кнопка ниже.

---

## Как пользоваться

1. Скопировать этот файл → `YYYY-MM-DD-<slug>.trainers.md` или `.clients.md`
2. Для клиентов: `audience: clients`, `webapp_path: /webapp/client-home`
3. `segment` только у тренеров:
   - `all` — все с Telegram, кроме деактивированных
   - `pending_profile` — зашли в бота, анкета/каталог ещё не готовы (не слать тем, кто уже работает)
4. Для `segment: by_clients` по умолчанию `require_reachable: true` — не шлём тем, у кого уже был
   `chat not found` и нет успешной доставки / write-access. Явно `require_reachable: false` — старое поведение.
5. Для фото укажи `photo: static/webapp/имя.jpg` (путь от корня проекта). Текст станет подписью
   до 1024 символов. Для конкурса доступны `giveaway_participants` и `dormant_14d_non_participants`.
   У обоих сегментов есть отписка, проверка достижимости и журнал в БД. Для второго нужен
   `CATALOG_ACTOR_HMAC_SECRET`. Кнопка конкурса открывает `/webapp/giveaway`.
6. Превью себе, dry-run, рассылка — см. `README.md`. Без апрува текст не отправлять.
