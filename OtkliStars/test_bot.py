import unittest
from unittest.mock import patch, AsyncMock
from datetime import datetime
import tempfile
from pathlib import Path
from aiogram import Bot, Dispatcher
from aiogram.types import Update
from store import Store, ZONE, now
import bot


def seed(db):
    job = dict(
        topic=2,
        title="Обложка тест",
        body="Сделать обложку ролика",
        contact="@example",
        url="https://t.me/example/1",
        date=datetime.now(ZONE).strftime("%Y-%m-%d %H:%M"),
    )
    assert db.add([job, job]) == (1, 0, 1)
    assert not db.available(42)
    with db.db:
        db.q("UPDATE jobs SET state='live'")


class Tests(unittest.TestCase):
    def setUp(self):
        self.db = Store(":memory:")
        seed(self.db)
        self.ref = self.db.bill(42, 1)

    def tearDown(self):
        self.db.db.close()

    def test_check(self):
        for uid, price, cur in [(43, 10, "XTR"), (42, 1, "XTR"), (42, 10, "RUB")]:
            self.assertFalse(self.db.checkout(uid, self.ref, price, cur))
        with patch("store.now", return_value=now() + 901):
            self.assertFalse(self.db.checkout(42, self.ref, 10, "XTR"))

    def test_replay(self):
        d = self.db
        self.assertTrue(d.checkout(42, self.ref, 10, "XTR"))
        self.assertFalse(d.checkout(42, d.bill(42, 1), 10, "XTR"))
        self.assertFalse(d.bought(42, 1))
        for charge, status in [("a", "paid"), ("a", "paid"), ("b", "refund")]:
            self.assertEqual(
                d.settle(42, self.ref, 10, "XTR", charge)["status"], status
            )
        self.assertFalse(d.bill(42, 1))
        self.assertFalse(d.available(42))
        self.assertEqual(len(d.available(43, 2)), 1)
        self.assertFalse(d.available(43, 3))
        d.refunded("a")
        self.assertFalse(d.bought(42, 1))

    def test_late(self):
        d = self.db
        d.checkout(42, self.ref, 10, "XTR")
        with patch("store.now", return_value=now() + 8 * 86400):
            self.assertFalse(d.available(42))
            self.assertEqual(
                d.settle(42, self.ref, 10, "XTR", "late")["status"], "refund"
            )

    def test_closed(self):
        with self.db.db:
            self.db.q("UPDATE jobs SET state='closed'")
        self.assertFalse(self.db.checkout(42, self.ref, 10, "XTR"))


class Flow(unittest.IsolatedAsyncioTestCase):
    async def test_updates(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "test.db"
            bot.db = Store(path)
            seed(bot.db)
            dp = Dispatcher()
            dp.include_router(bot.router)
            u = {"id": 42, "first_name": "Test", "is_bot": False}
            m = {
                "from": u,
                "chat": {"id": 42, "type": "private"},
                "message_id": 8,
                "date": now(),
            }
            b = Bot("123456:placeholder")

            async def send(**kw):
                await dp.feed_update(b, Update.model_validate(dict(update_id=1, **kw)))

            async def click(data):
                await send(
                    callback_query={
                        "id": "1",
                        "from": u,
                        "chat_instance": "1",
                        "message": m,
                        "data": data,
                    }
                )

            with patch.object(
                b.session, "make_request", new_callable=AsyncMock
            ) as api, patch.object(bot, "SALES", True):
                await send(message=dict(m, text="/start"))
                self.assertIn("Otkli", api.call_args.args[1].text)
                await click("close:1")
                self.assertEqual(bot.db.job(1)["state"], "live")
                await click("list:2:0")
                await click("view:1")
                self.assertNotIn("@example", api.call_args.args[1].text)
                await click("buy:1")
                inv = api.call_args.args[1]
                self.assertEqual((inv.currency, inv.prices[0].amount), ("XTR", 10))
                info = dict(
                    currency="XTR", total_amount=10, invoice_payload=inv.payload
                )
                await send(pre_checkout_query={**info, "id": "1", "from": u})
                self.assertTrue(api.call_args.args[1].ok)
                await send(
                    message=dict(
                        m,
                        successful_payment=dict(
                            **info,
                            telegram_payment_charge_id="charge",
                            provider_payment_charge_id=""
                        ),
                    )
                )
                self.assertIn("@example", api.call_args.args[1].text)
                bot.db.db.close()
                bot.db = Store(path)
                await click("buy:1")
                self.assertIn("@example", api.call_args.args[1].text)
                await bot.refund(b, bot.db.bought(42, 1))
                self.assertFalse(bot.db.bought(42, 1))
                bot.db.db.close()
            await b.session.close()
