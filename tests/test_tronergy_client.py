"""真实 SDK + 本机假 API，不下真单：python -m unittest discover tests"""

import asyncio
import json
import threading
import unittest
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from energy_bot.tronergy_client import TronergyClient
from energy_bot.trxfee import OrderUnknownError, TrxFeeClient, TrxFeeError
from energy_bot.upstream import is_tronergy, make_client

ADDRESS = "TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t"
ORDER = "11111111-1111-4111-8111-111111111111"


class FakeApi(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def reply(self, status, body):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        state = self.server.state
        if "balance" in self.path:
            if state.get("bad_key"):
                return self.reply(401, {"ok": False, "error": "UNAUTHORIZED", "message": "no"})
            return self.reply(200, {"ok": True, "currency": "TRX", "available": "12.5", "inflight": "0", "total": "12.5"})
        state["reads"] = state.get("reads", 0) + 1
        if state.get("read_error"):
            return self.reply(404, {"ok": False, "error": "NOT_FOUND", "message": "no"})
        status = state.get("status", "completed") if state["reads"] > 1 else "processing"
        self.reply(200, {"ok": True, "operation": {**state["operation"], "status": status, "errorCode": state.get("error_code")}})

    def do_POST(self):
        state = self.server.state
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        state.setdefault("orders", []).append(body)
        if state.get("refuse"):
            return self.reply(*state["refuse"])
        self.reply(202, state["accepted"])


class TronergyClientTest(unittest.TestCase):
    def setUp(self):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), FakeApi)
        self.server.state = self.state = {
            "accepted": {"ok": True, "operationId": ORDER, "status": "queued"},
            "operation": {"id": ORDER, "chain": "tron", "mode": "delegate_energy", "environment": "live", "createdAt": "2026-12-31T00:00:00Z", "updatedAt": "2026-12-31T00:00:00Z"},
        }
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.client = TronergyClient("key", f"http://127.0.0.1:{self.server.server_port}", wait_timeout=0.5, poll_interval=0.01)

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def order(self, **changes):
        fields = {"energy_amount": 131000, "receive_address": ADDRESS, "period": "1H", "out_trade_no": "EB1", **changes}
        return asyncio.run(self.client.create_order(**fields))

    def test_waits_until_the_energy_is_there(self):
        self.assertEqual(self.order(), {"data": {"order_id": ORDER}})
        self.assertGreaterEqual(self.state["reads"], 2)
        sent = self.state["orders"][0]
        self.assertEqual(sent["payload"], {"target_address": ADDRESS, "energy_amount": 131000, "duration_seconds": 3600})
        self.assertEqual(sent["idempotencyKey"], str(uuid.uuid5(uuid.NAMESPACE_URL, f"EB1:{ADDRESS}")))

    def test_the_same_order_number_sends_the_same_key(self):
        self.order()
        self.order()
        self.assertEqual(len({order["idempotencyKey"] for order in self.state["orders"]}), 1)
        self.order(out_trade_no="EB2")
        self.assertEqual(len({order["idempotencyKey"] for order in self.state["orders"]}), 2)

    def test_an_answer_that_cannot_be_read_is_unclear(self):
        self.state["accepted"] = {"ok": True}
        with self.assertRaisesRegex(OrderUnknownError, "请勿重复下单"):
            self.order()

    def test_a_failed_order_is_not_a_success(self):
        self.state.update(status="failed", error_code="PROVIDER_FAILED")
        with self.assertRaisesRegex(TrxFeeError, "能量未到账.*PROVIDER_FAILED") as caught:
            self.order()
        self.assertNotIsInstance(caught.exception, OrderUnknownError)

    def test_an_unclear_result_warns_against_a_second_order(self):
        self.state["status"] = "processing"
        with self.assertRaisesRegex(OrderUnknownError, f"请勿重复下单.*{ORDER}"):
            self.order()
        self.state["read_error"] = True
        with self.assertRaisesRegex(OrderUnknownError, f"请勿重复下单.*{ORDER}"):
            self.order()

    def test_a_server_error_on_the_order_is_unclear_too(self):
        self.state["refuse"] = (503, {"ok": False, "error": "WORKFLOW_START_FAILED", "message": "no"})
        with self.assertRaisesRegex(OrderUnknownError, "请勿重复下单"):
            self.order()
        self.assertEqual(len({order["idempotencyKey"] for order in self.state["orders"]}), 1)

    def test_a_refusal_has_a_readable_reason(self):
        self.state["refuse"] = (402, {"ok": False, "error": "INSUFFICIENT_BALANCE", "message": "no"})
        with self.assertRaisesRegex(TrxFeeError, "余额不足"):
            self.order()
        self.assertEqual(len(self.state["orders"]), 1)

    def test_other_periods_are_refused_before_an_order(self):
        with self.assertRaises(TrxFeeError):
            self.order(period="1D")
        self.assertNotIn("orders", self.state)

    def test_balance(self):
        self.assertEqual(asyncio.run(self.client.api_info()), {"data": {"balance": "12.5"}})
        self.state["bad_key"] = True
        with self.assertRaisesRegex(TrxFeeError, "API-KEY 无效"):
            asyncio.run(self.client.api_info())

    def test_the_address_of_the_api_chooses_the_client(self):
        self.assertIsInstance(make_client("k", "", "https://apiv2.tronergy.io/api"), TronergyClient)
        self.assertIsInstance(make_client("k", "s", "https://trxfee.io/v1"), TrxFeeClient)
        self.assertFalse(is_tronergy("https://tronergy.io.example.com/api"))


if __name__ == "__main__":
    unittest.main()
