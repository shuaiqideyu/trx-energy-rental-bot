"""确认按钮：真实 Application + 假 Telegram + 假上游，不联网。"""

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from telegram import Update
from telegram.request import BaseRequest

from energy_bot import manager
from energy_bot.trxfee import OrderUnknownError, TrxFeeError

ADDRESS = "TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t"
OWNER = 7


class FakeTelegram(BaseRequest):
    def __init__(self, bot_id):
        self.bot_id = bot_id
        self.edits = []

    read_timeout = 5

    async def initialize(self):
        pass

    async def shutdown(self):
        pass

    async def do_request(self, url, method, request_data=None, **_):
        result = True
        if url.endswith("/getMe"):
            result = {"id": self.bot_id, "is_bot": True, "first_name": "b", "username": "b_bot"}
        elif url.endswith("/editMessageText"):
            self.edits.append((request_data.parameters["message_id"], request_data.parameters["text"]))
        return 200, json.dumps({"ok": True, "result": result}).encode()


class FakeUpstream:
    def __init__(self, seconds, error=None):
        self.seconds, self.error, self.orders = seconds, error, []

    async def create_order(self, **order):
        self.orders.append(order)
        await asyncio.sleep(self.seconds)
        if self.error:
            raise self.error
        return {}


def tap(app, update_id, message_id, data=f"send:1:{ADDRESS}", inaccessible=False):
    message = {"message_id": message_id, "date": 0 if inaccessible else 1767139200, "chat": {"id": OWNER, "type": "private"}}
    if not inaccessible:
        message["text"] = "?"
    query = {"id": str(update_id), "chat_instance": "1", "from": {"id": OWNER, "is_bot": False, "first_name": "o"}, "data": data, "message": message}
    return Update.de_json({"update_id": update_id, "callback_query": query}, app.bot)


class ConfirmTest(unittest.IsolatedAsyncioTestCase):
    async def start(self, seconds, error=None, bot_id=123456):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        with mock.patch.object(manager, "DATA_DIR", Path(folder.name)):
            app = manager.build_app(token=f"{bot_id}:{'A' * 35}", api_key="k", api_secret="s", base_url="https://trxfee.io/v1", recharge_addr="", admin_id=OWNER, is_main=False)
        telegram = FakeTelegram(bot_id)
        app.bot._request = (telegram, telegram)
        upstream = app.bot_data["client"] = FakeUpstream(seconds, error)
        await app.initialize()
        await app.start()
        return app, telegram, upstream

    async def finish(self, app):
        await asyncio.wait_for(app.update_queue.join(), 10)
        await app.stop()
        await app.shutdown()

    async def test_two_taps_on_one_message_buy_once(self):
        app, telegram, upstream = await self.start(1.2)
        await app.update_queue.put(tap(app, 1, 50))
        await app.update_queue.put(tap(app, 2, 50))
        await self.finish(app)
        self.assertEqual(len(upstream.orders), 1)
        self.assertIn("发送成功", telegram.edits[-1][1])

    async def test_a_tap_after_the_order_is_done_buys_nothing(self):
        app, telegram, upstream = await self.start(0)
        await app.update_queue.put(tap(app, 1, 50))
        await asyncio.sleep(1.1)
        await app.update_queue.put(tap(app, 2, 50))
        await self.finish(app)
        self.assertEqual(len(upstream.orders), 1)

    async def test_the_number_belongs_to_the_message(self):
        numbers = []
        for bot_id, message_id, inaccessible in ((123456, 50, False), (123456, 50, True), (123456, 51, False), (999999, 50, False)):
            app, _, upstream = await self.start(0, bot_id=bot_id)
            await app.update_queue.put(tap(app, 1, message_id, inaccessible=inaccessible))
            await self.finish(app)
            numbers.append(upstream.orders[0]["out_trade_no"])
        self.assertEqual(numbers[0], numbers[1])
        self.assertEqual(len(set(numbers)), 3)
        for number in numbers:
            self.assertRegex(number, r"^EB[0-9A-Z]{18}$")

    async def test_the_bot_answers_others_while_an_order_waits(self):
        app, telegram, upstream = await self.start(1.0)
        await app.update_queue.put(tap(app, 1, 50))
        await app.update_queue.put(tap(app, 2, 60, "cancel"))
        await asyncio.sleep(0.4)
        self.assertIn((60, "✖️ 已取消。"), telegram.edits)
        self.assertEqual(len(upstream.orders), 1)
        await self.finish(app)

    async def test_the_first_button_of_a_message_wins(self):
        app, telegram, upstream = await self.start(0.3)
        await app.update_queue.put(tap(app, 1, 50))
        await app.update_queue.put(tap(app, 2, 50, "cancel"))
        await app.update_queue.put(tap(app, 3, 51, "cancel"))
        await app.update_queue.put(tap(app, 4, 51))
        await self.finish(app)
        self.assertEqual(len(upstream.orders), 1)
        last = dict(telegram.edits)
        self.assertIn("发送成功", last[50])
        self.assertIn("已取消", last[51])

    async def test_an_unknown_result_is_not_called_failed(self):
        app, telegram, _ = await self.start(0, OrderUnknownError("请勿重复下单"))
        await app.update_queue.put(tap(app, 1, 50))
        await self.finish(app)
        self.assertIn("结果未知", telegram.edits[-1][1])
        self.assertNotIn("失败", telegram.edits[-1][1])

    async def test_a_refusal_is_called_failed(self):
        app, telegram, _ = await self.start(0, TrxFeeError("余额不足"))
        await app.update_queue.put(tap(app, 1, 50))
        await self.finish(app)
        self.assertIn("发送失败", telegram.edits[-1][1])


if __name__ == "__main__":
    unittest.main()
