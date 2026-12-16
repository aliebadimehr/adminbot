import re
from urllib.parse import urlsplit

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, MessageEntity


def length(text):
    return len(text.encode("utf-16-le")) // 2


def content(message):
    if message.media_group_id or message.content_type not in ("text", "photo"):
        raise ValueError("فقط متن یا یک عکس پشتیبانی می‌شود. آلبوم قابل انتشار نیست.")
    photo = message.photo
    text = (message.caption if photo else message.text) or ""
    entities = message.caption_entities if photo else message.entities
    if not photo and not text.strip():
        raise ValueError("متن خالی است.")
    return dict(text=text, photo=photo[-1].file_id if photo else None,
                entities=[e.model_dump(mode="json", exclude_none=True) for e in entities or []],
                buttons=[])


def replace_id(post, value):
    old, sep, new = value.strip().partition(" ")
    if not sep or not all(re.fullmatch(r"@[a-zA-Z0-9_]{1,32}", s) for s in (old, new)):
        raise ValueError("نمونه صحیح: @old_id @new_id")
    text = post["text"]
    if text.rstrip().split("\n")[-1].strip() != old:
        raise ValueError("شناسه قبلی باید تنها عبارت آخرین خط باشد.")
    start = length(text[:text.rindex(old)])
    end = start + length(old)
    entities = []
    for item in post["entities"]:
        left, right = item["offset"], item["offset"] + item["length"]
        if right <= start:
            entities.append(item)
        elif left <= start and right >= end and item["type"] in (
                "bold", "italic", "underline", "strikethrough", "mention", "spoiler"):
            entities.append(dict(item, length=item["length"] + len(new) - len(old)))
        elif left < end:
            raise ValueError("قالب شناسه پیچیده است. متن را دستی ویرایش کنید.")
    return dict(post, text=new.join(text.rsplit(old, 1)), entities=entities)


def buttons(text):
    result = []
    for line in text.splitlines():
        label, _, url = line.partition("|")
        label, url = label.strip(), url.strip()
        parsed = urlsplit(url)
        if (not 1 <= len(label) <= 64 or parsed.scheme not in ("http", "https")
                or not parsed.hostname or "." not in parsed.hostname or parsed.username is not None
                or re.search(r'[\s\\\x00-\x1f]', url) or len(url) > 2048
                or parsed.port == 0 or len(result) >= 10):
            raise ValueError("نشانی یا عنوان نامعتبر است.")
        result.append([label, url])
    if not result:
        raise ValueError("دکمه خالی است.")
    return result


async def send_post(bot, chat, post):
    rows = [[InlineKeyboardButton(text=name, url=url)] for name, url in post["buttons"]]
    markup = InlineKeyboardMarkup(inline_keyboard=rows) if rows else None
    entities = [MessageEntity(**e) for e in post["entities"]]
    if post["photo"]:
        return await bot.send_photo(chat_id=chat, photo=post["photo"], caption=post["text"],
                                    caption_entities=entities, reply_markup=markup)
    return await bot.send_message(chat_id=chat, text=post["text"], entities=entities,
                                  reply_markup=markup)
