import os
import asyncio
import json
import logging
import secrets
import time
from datetime import datetime
from zoneinfo import ZoneInfo

import jobs
from posts import buttons, content, length, replace_id, send_post
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest, TelegramForbiddenError
from aiogram.fsm.storage.memory import SimpleEventIsolation
from aiogram.filters import Command
from aiogram import Bot, Dispatcher, types
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.filters import CommandStart, BaseFilter


def required_token():
    token = os.environ.get("BOT_TOKEN", "").strip()
    if not token:
        raise SystemExit("BOT_TOKEN is required and must not be blank")
    return token


class SafeFormatter(logging.Formatter):
    def format(self, record):
        if record.exc_info or record.name.startswith(("aiogram", "aiohttp", "asyncio")):
            error = record.exc_info[0].__name__ if record.exc_info else "event"
            return f"{record.levelname} {record.name} {error}"
        return super().format(record).replace(bot.token, "[redacted]")


ADMIN_ID = 7947733356
CHANNEL_ID = -1003880102647

ADMINS = {int(x) for x in os.getenv("ADMIN_IDS", str(ADMIN_ID)).split(",")}
CHANNEL_ID = int(os.getenv("CHANNEL_ID", str(CHANNEL_ID)))
ZONE = ZoneInfo(os.getenv("BOT_TZ", "Asia/Tehran"))
FORMAT = "%Y-%m-%d %H:%M"
bot = Bot(token=required_token())
storage = MemoryStorage()
dp = Dispatcher(storage=storage, events_isolation=SimpleEventIsolation())
STALE = "این درخواست منقضی شده است. از /preview یا /jobs استفاده کنید."
UNKNOWN = "نتیجه ارسال نامشخص است. قبل از ارسال مجدد کانال را بررسی کنید."


class AdminFilter(BaseFilter):
    async def __call__(self, event):
        message = event.message if isinstance(event, types.CallbackQuery) else event
        return bool(event.from_user and event.from_user.id in ADMINS
                    and isinstance(message, types.Message) and message.chat.type == "private"
                    and message.chat.id == event.from_user.id)


dp.message.filter(AdminFilter())
dp.callback_query.filter(AdminFilter())


class PostStates(StatesGroup):
    waiting_for_text = State()
    waiting_for_photo = State()
    waiting_for_link = State()
    editing = State()
    identifier = State()
    schedule = State()
    confirmation = State()


def keyboard(actions, key):
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=label, callback_data=f"{action}:{key}") for action, label in row]
        for row in actions])


async def preview(message, state):
    data = await state.get_data()
    if not data.get("post"):
        await message.answer("ابتدا /start را بزنید.")
        return
    key = secrets.token_hex(10)
    await state.update_data(key=key)
    await state.set_state(PostStates.confirmation)
    try:
        await send_post(bot, message.chat.id, data["post"])
    except TelegramBadRequest:
        await message.answer("تلگرام پیش‌نمایش را نپذیرفت. متن، عکس یا دکمه‌ها را اصلاح کنید.",
                             reply_markup=keyboard([[("edit", "متن"), ("photo", "عکس"),
                                                     ("links", "دکمه‌ها")]], key))
        return
    actions = [[("edit", "ویرایش متن"), ("photo", "تغییر عکس")],
               [("links", "دکمه‌ها"), ("id", "تعویض شناسه")],
               [("time", "زمان‌بندی"), ("cancel", "لغو پیش‌نویس")]]
    label = "انتشار اکنون"
    if data.get("job"):
        label = "ذخیره تغییرات"
    info = "پیش‌نمایش بالا را تأیید می‌کنید؟"
    if data.get("due"):
        info += "\n" + datetime.fromtimestamp(data["due"], ZONE).strftime(FORMAT) + f" {ZONE}"
        label = "ذخیره زمان‌بندی"
    actions.insert(0, [("confirm", label)])
    await message.answer(info, reply_markup=keyboard(actions, key))


@dp.message(CommandStart())
async def cmd_start(message: types.Message, state: FSMContext):
    await state.clear()
    await state.set_state(PostStates.waiting_for_text)
    await message.answer("متن یا یک عکس با کپشن دلخواه بفرستید. فوروارد هم پذیرفته می‌شود.\n"
                         "/jobs فهرست زمان‌بندی‌ها • /cancel لغو پیش‌نویس")


@dp.message(Command("cancel"))
async def cancel(message, state):
    await state.clear()
    await message.answer("پیش‌نویس کنار گذاشته شد.")


@dp.message(Command("preview"))
async def show_preview(message, state):
    await preview(message, state)


@dp.message(Command("jobs"))
async def list_jobs(message):
    rows = jobs.pending(message.chat.id, CHANNEL_ID)
    if not rows:
        await message.answer("زمان‌بندی فعالی ندارید.")
    for row in rows:
        key = f"{row['id']}:{row['revision']}"
        markup = keyboard([[("open", "ویرایش"), ("remove", "لغو زمان‌بندی")]], key)
        when = datetime.fromtimestamp(row["due"], ZONE).strftime(FORMAT)
        status = {"pending": "در انتظار", "sending": "در حال ارسال یا نیازمند بررسی",
                  "failed": "ناموفق", "unknown": "نتیجه نامشخص"}[row["status"]]
        excerpt = json.loads(row["payload"])["text"][:100] or "عکس"
        await message.answer(f"#{row['id']} • {when} {ZONE} • {status}\n{excerpt}",
                             reply_markup=markup if row["status"] == "pending" else None)
        await asyncio.sleep(1)


def parse_date(text):
    naive = datetime.strptime(text.strip(), FORMAT)
    local = naive.replace(tzinfo=ZONE)
    if (local.utcoffset() != local.replace(fold=1).utcoffset()
            or local.timestamp() <= time.time()):
        raise ValueError
    return int(local.timestamp())


@dp.message()
async def process_text(message: types.Message, state: FSMContext):
    stage = await state.get_state()
    data = await state.get_data()
    post = data.get("post")
    text = message.text or ""
    try:
        if stage == PostStates.waiting_for_text.state:
            post = content(message)
        elif stage == PostStates.waiting_for_photo.state:
            if text == "/skip" and post["text"].strip():
                post = dict(post, photo=None)
            elif message.photo and not message.media_group_id:
                post = dict(post, photo=message.photo[-1].file_id)
            else:
                raise ValueError("یک عکس بفرستید یا برای پست دارای متن /skip را بزنید.")
        elif stage == PostStates.editing.state:
            if not text.strip():
                raise ValueError("لطفاً متن بفرستید.")
            updated = content(message)
            post = dict(post, text=text, entities=updated["entities"])
        elif stage == PostStates.waiting_for_link.state:
            try:
                post = dict(post, buttons=[] if text == "/skip" else buttons(text))
            except ValueError:
                raise ValueError("یک تا ده خط به صورت عنوان | https://example.com بفرستید.")
        elif stage == PostStates.identifier.state:
            post = replace_id(post, text)
        elif stage == PostStates.schedule.state:
            try:
                await state.update_data(due=parse_date(text))
            except ValueError:
                raise ValueError(f"زمان آینده و بدون ابهام وارد کنید. YYYY-MM-DD HH:MM ({ZONE})")
        else:
            await message.answer("برای پست جدید /start و برای پیش‌نویس /preview را بزنید.")
            return
        if length(post["text"]) > (1024 if post["photo"] else 4096):
            raise ValueError("متن طولانی است. سقف کپشن ۱۰۲۴ و متن ۴۰۹۶ واحد است.")
    except ValueError as error:
        await message.answer(str(error))
        return
    await state.update_data(post=post)
    await preview(message, state)


PROMPTS = {
    "edit": (PostStates.editing, "متن یا کپشن جدید را بفرستید."),
    "photo": (PostStates.waiting_for_photo, "عکس جدید را بفرستید یا برای حذف عکس /skip را بزنید."),
    "links": (PostStates.waiting_for_link, "هر خط یک دکمه، مانند عنوان | https://example.com یا /skip برای حذف همه"),
    "id": (PostStates.identifier, "شناسه آخرین خط و جایگزین را بفرستید. نمونه: @old_id @new_id"),
    "time": (PostStates.schedule, f"تاریخ و ساعت میلادی را وارد کنید. YYYY-MM-DD HH:MM ({ZONE})"),
}


@dp.callback_query()
async def process_confirmation(callback_query: types.CallbackQuery, state: FSMContext):
    message = callback_query.message
    owner = callback_query.from_user.id
    action, _, key = (callback_query.data or "").partition(":")
    try:
        await callback_query.answer()
    except TelegramAPIError:
        # An expired callback must not trigger publication.
        return
    if action in ("open", "remove"):
        pieces = key.split(":")
        if len(pieces) != 2 or not all(v.isdecimal() and len(v) <= 18 for v in pieces):
            return
        job = tuple(map(int, pieces))
        rows = jobs.select_job(owner, CHANNEL_ID, job, cancel=action == "remove")
        if not rows:
            await message.answer(STALE)
        elif action == "remove":
            await message.answer("زمان‌بندی لغو شد.")
        elif await state.get_state() is not None:
            await message.answer("ابتدا پیش‌نویس فعلی را تکمیل یا با /cancel لغو کنید.")
        else:
            await state.set_data(dict(job=job, due=rows[0]["due"], post=json.loads(rows[0]["payload"])))
            await preview(message, state)
        return

    data = await state.get_data()
    if await state.get_state() != PostStates.confirmation.state or key != data.get("key"):
        await message.answer(STALE)
        return
    if action in PROMPTS:
        stage, prompt = PROMPTS[action]
        await state.set_state(stage)
        await message.answer(prompt)
    elif action == "cancel":
        await cancel(message, state)
    elif action == "confirm":
        if data.get("due"):
            if data["due"] <= time.time():
                await message.answer("زمان گذشته است. زمان جدید انتخاب کنید.")
                return
            saved = jobs.save(owner, CHANNEL_ID, data["due"], json.dumps(data["post"]), data.get("job"))
            await state.clear()
            await message.answer("زمان‌بندی ذخیره شد." if saved else STALE)
            return
        # Consume the confirmation before the first external side effect.
        await state.clear()
        try:
            await send_post(bot, CHANNEL_ID, data["post"])
        except (TelegramBadRequest, TelegramForbiddenError):
            await state.set_data(dict(post=data["post"]))
            await message.answer("تلگرام ارسال را رد کرد. دسترسی و محتوا را بررسی کنید. /preview")
            return
        except (TelegramAPIError, OSError, TimeoutError):
            await message.answer(UNKNOWN)
            return
        await message.edit_text("پست در کانال ارسال شد.")


@dp.errors()
async def handle_error(event):
    logging.warning("Update failed: %s", type(event.exception).__name__)
    update = event.update
    message = update.callback_query.message if update.callback_query else update.message
    if message and message.chat.id in ADMINS:
        try:
            await bot.send_message(message.chat.id, "خطا در عملیات. وضعیت را با /jobs یا /preview بررسی کنید.")
        except (TelegramAPIError, OSError):
            pass
    return True


async def publish_due():
    rows = jobs.claim(int(time.time()), CHANNEL_ID)
    if not rows:
        return
    row = rows[0]
    status = "failed"
    if row["owner"] in ADMINS:
        try:
            await send_post(bot, CHANNEL_ID, json.loads(row["payload"]))
            status = "sent"
        except (TelegramBadRequest, TelegramForbiddenError):
            status = "failed"
        except Exception as exc:
            logging.warning("Job %s: %s", row["id"], type(exc).__name__)
            status = "unknown"
    jobs.finish(row["id"], status)
    if status != "sent" and row["owner"] in ADMINS:
        reason = UNKNOWN if status == "unknown" else "ارسال انجام نشد."
        await bot.send_message(row["owner"], f"#{row['id']} {reason}")


async def scheduler():
    while True:
        try:
            await publish_due()
        except Exception as exc:
            logging.warning("Scheduler: %s", type(exc).__name__)
        await asyncio.sleep(2)


async def main():
    jobs.check()
    worker = asyncio.create_task(scheduler())
    try:
        await dp.start_polling(bot, close_bot_session=False)
    finally:
        worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)
        await bot.session.close()


if __name__ == '__main__':
    handler = logging.StreamHandler()
    handler.setFormatter(SafeFormatter())
    logging.basicConfig(handlers=[handler], force=True)
    try:
        asyncio.run(main())
    except Exception as exc:
        raise SystemExit(f"Bot stopped: {type(exc).__name__}. Check configuration and migrations.") from None
