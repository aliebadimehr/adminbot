import asyncio
import os
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from aiogram import Bot, types
from aiogram.exceptions import TelegramBadRequest, TelegramNetworkError
from aiogram.methods import SendMessage, SendPhoto, EditMessageText

import jobs

with patch.dict(os.environ, {"BOT_TOKEN": "123456:test"}):
    import tg


class BotTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.bot = Bot("123456:test")
        self.bot.session = AsyncMock(return_value=True)
        for obj, name, value in [(jobs, "DB", temp.name + "/test.db"), (tg, "bot", self.bot),
                                 (tg, "ADMINS", {1, 2}), (tg, "CHANNEL_ID", -100)]:
            change = patch.object(obj, name, value)
            change.start()
            self.addCleanup(change.stop)
        jobs.migrate()
        jobs.migrate()
        jobs.check()
        tg.storage.storage.clear()
        self.addCleanup(self.assert_integrity)

    def assert_integrity(self):
        self.assertEqual(jobs.query("PRAGMA integrity_check")[0][0], "ok")

    async def feed(self, text=None, user=1, callback=None, **fields):
        sender = dict(id=user, is_bot=False, first_name="test")
        message = {"message_id": 7, "date": 100, "chat": dict(id=user, type="private"),
                   "from": sender, "text": text, **fields}
        if callback:
            update = dict(callback_query={"id": "q", "from": sender, "chat_instance": "test",
                                          "data": callback, "message": message})
        else:
            update = dict(message=message)
        await tg.dp.feed_update(self.bot, types.Update(update_id=1, **update))

    def calls(self):
        return [c.args[1] for c in self.bot.session.await_args_list]

    def published(self):
        return [c for c in self.calls() if isinstance(c, (SendMessage, SendPhoto)) and c.chat_id == -100]

    def button(self, action):
        for call in reversed(self.calls()):
            markup = getattr(call, "reply_markup", None)
            if markup:
                for row in markup.inline_keyboard:
                    for item in row:
                        if (item.callback_data or "").startswith(action + ":"):
                            return item.callback_data
        self.fail(action)

    async def draft(self, user=1):
        await self.feed("/start", user)
        await self.feed("hello", user)
        return self.button("confirm")

    async def test_auth_and_isolation(self):
        await self.feed("/start", 3)
        self.assertFalse(self.calls())
        first = await self.draft()
        second = await self.draft(2)
        await self.feed(user=3, callback=first)
        await self.feed(user=2, callback=first)
        self.assertFalse(self.published())
        await self.feed(user=2, callback=second)
        await self.feed(callback=first)
        self.assertEqual(len(self.published()), 2)

    async def test_preview_edit_buttons_and_stale(self):
        old = await self.draft()
        self.assertEqual(self.calls()[-2].text, "hello")
        await self.feed(callback=self.button("edit"))
        await self.feed("changed")
        await self.feed(callback=self.button("links"))
        await self.feed("bad | javascript:invalid")
        self.assertIn("https", self.calls()[-1].text)
        await self.feed("A | https://example.org\nB | https://example.com")
        await self.feed(callback=old)
        self.assertFalse(self.published())
        await self.feed(callback=self.button("confirm"))
        sent, = self.published()
        self.assertEqual(sent.text, "changed")
        self.assertEqual(len(sent.reply_markup.inline_keyboard), 2)

    async def test_forward_photo_caption(self):
        await self.feed("/start")
        photo = [dict(file_id="file", file_unique_id="unique", width=5, height=5)]
        await self.feed(photo=photo, caption="😀 @old\n@old",
                        caption_entities=[dict(type="bold", offset=0, length=2)],
                        forward_origin=dict(type="hidden_user", sender_user_name="source", date=1))
        self.assertEqual(self.calls()[-2].caption, "😀 @old\n@old")
        await self.feed(callback=self.button("id"))
        await self.feed("@wrong @new")
        self.assertIn("آخرین", self.calls()[-1].text)
        await self.feed("@old @new")
        await self.feed(callback=self.button("confirm"))
        sent, = self.published()
        self.assertIsInstance(sent, SendPhoto)
        self.assertEqual((sent.photo, sent.caption), ("file", "😀 @old\n@new"))
        self.assertEqual(sent.caption_entities[0].length, 2)
        self.assertNotIn("forward_origin", sent.model_dump())

    async def test_unsupported_and_cancel(self):
        await self.feed("/start")
        await self.feed(sticker=dict(file_id="f", file_unique_id="u", type="regular",
                                     width=5, height=5, is_animated=False, is_video=False))
        self.assertIn("فقط", self.calls()[-1].text)
        key = await self.draft()
        await self.feed(callback=self.button("cancel"))
        await self.feed(callback=key)
        self.assertFalse(self.published())

    async def test_concurrent_and_ui_failure(self):
        key = await self.draft()

        async def fail_ui(bot, method, **kwargs):
            if isinstance(method, EditMessageText):
                raise TelegramBadRequest(method=method, message="test")
            return True

        self.bot.session.side_effect = fail_ui
        await asyncio.gather(self.feed(callback=key), self.feed(callback=key))
        self.assertEqual(len(self.published()), 1)

    async def schedule(self):
        await self.draft()
        await self.feed(callback=self.button("time"))
        await self.feed("invalid")
        self.assertIn("YYYY", self.calls()[-1].text)
        await self.feed("2099-01-01 12:00")
        await self.feed(callback=self.button("confirm"))
        await self.feed("/jobs")

    async def test_schedule_edit_cancel(self):
        await self.schedule()
        old = self.button("remove")
        await self.feed(callback=old, user=2)
        await self.feed(callback=self.button("open"))
        await self.feed(callback=self.button("edit"))
        await self.feed("edited")
        await self.feed(callback=self.button("confirm"))
        await self.feed(callback=old)
        row, = jobs.pending(1, -100)
        self.assertIn("edited", row["payload"])
        await self.feed(callback=f"remove:{row['id']}:{row['revision']}")
        self.assertFalse(jobs.pending(1, -100))

    async def test_restart_and_publish(self):
        await self.schedule()
        subprocess.run([sys.executable, "-c",
                        "import jobs; jobs.check(); assert len(jobs.pending(1,-100))==1"],
                       env=dict(os.environ, BOT_DB=jobs.DB), check=True)
        await tg.publish_due()
        self.assertFalse(self.published())
        jobs.query("UPDATE jobs SET due=0")
        await asyncio.gather(tg.publish_due(), tg.publish_due())
        self.assertEqual(len(self.published()), 1)
        self.assertEqual(jobs.query("SELECT status FROM jobs")[0][0], "sent")

    async def test_network_failure(self):
        await self.schedule()
        jobs.query("UPDATE jobs SET due=0")

        async def timeout(bot, method, **kwargs):
            if getattr(method, "chat_id", None) == -100:
                raise TelegramNetworkError(method=method, message="timeout")
            return True

        self.bot.session.side_effect = timeout
        await tg.publish_due()
        await tg.publish_due()
        self.assertEqual(jobs.pending(1, -100)[0]["status"], "unknown")
        self.assertEqual(len(self.published()), 1)

    async def test_backup_and_interrupted_job(self):
        jobs.save(1, -100, 0, "{}")
        self.assertTrue(jobs.claim(1, -100))
        backup = jobs.DB + ".backup"
        subprocess.run([sys.executable, "jobs.py", "backup", backup],
                       env=dict(os.environ, BOT_DB=jobs.DB), check=True)
        with patch.object(jobs, "DB", backup):
            jobs.check()
            self.assert_integrity()
            self.assertFalse(jobs.claim(2, -100))
            self.assertEqual(jobs.pending(1, -100)[0]["status"], "sending")

    async def test_old_job_menu_cannot_replace_draft(self):
        await self.schedule()
        key = self.button("open")
        confirm = await self.draft()
        await self.feed(callback=key)
        await self.feed(callback=confirm)
        self.assertEqual(len(self.published()), 1)


class SecurityTests(unittest.TestCase):
    def test_missing_and_blank_token(self):
        for env in ({}, {"BOT_TOKEN": "  "}):
            with patch.dict(os.environ, env, clear=True):
                with self.assertRaisesRegex(SystemExit, "BOT_TOKEN is required"):
                    tg.required_token()

    def test_secret_redaction(self):
        import logging
        for name in ("root", "aiogram.dispatcher"):
            record = logging.LogRecord(name, logging.ERROR, "", 0, "error %s", (tg.bot.token,), None)
            self.assertNotIn(tg.bot.token, tg.SafeFormatter().format(record))

    def test_private_database(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "qa.db")
            with patch.object(jobs, "DB", path):
                jobs.migrate()
                os.chmod(path, 0o644)
                jobs.check()
                self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
