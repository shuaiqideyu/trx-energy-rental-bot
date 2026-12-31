"""上游能量 API 客户端：Tronergy（https://docs.tronergy.io/zh/docs/guides/rent-energy）。

与 TrxFeeClient 的调用面一致，handlers 无需改动。只需要 API-KEY，没有 SECRET，也不用加 IP 白名单。
下单后会等到链上能量到账再返回；同一个 out_trade_no + 地址重复提交，只会有一笔订单。
"""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

from tronergy import Tronergy, TronergyError

from .trxfee import OrderUnknownError, TrxFeeError

_REASONS = {
    "INSUFFICIENT_BALANCE": "余额不足，请先充值 TRX",
    "UNAUTHORIZED": "API-KEY 无效",
}
# 这些情况下订单可能已经提交，不能当作失败直接重下。
_UNKNOWN = {"NETWORK_ERROR", "WAIT_TIMEOUT"}


class TronergyClient:
    def __init__(self, api_key: str, base_url: str, *, wait_timeout: float = 120.0, poll_interval: float = 2.0):
        self._api = Tronergy(api_key, base_url=base_url.rstrip("/"))
        self._wait_timeout = wait_timeout
        self._poll_interval = poll_interval

    async def api_info(self) -> dict[str, Any]:
        balance = await asyncio.to_thread(self._call, self._api.balance)
        return {"data": {"balance": balance.available}}

    async def create_order(
        self,
        energy_amount: int,
        receive_address: str,
        *,
        period: str = "1H",
        out_trade_no: str,
        auto_activation: bool = True,
    ) -> dict[str, Any]:
        """地址未激活时会自动激活并计费，没有关闭选项，所以不接受 auto_activation=False。"""
        if period != "1H":
            raise TrxFeeError("Tronergy 只提供 1 小时能量")
        if not auto_activation:
            raise TrxFeeError("Tronergy 会自动激活新地址，无法关闭")
        return await asyncio.to_thread(self._order, energy_amount, receive_address, str(uuid.uuid5(uuid.NAMESPACE_URL, f"{out_trade_no}:{receive_address}")))

    def _order(self, energy: int, address: str, key: str) -> dict[str, Any]:
        order_id = ""
        try:
            order_id = self._api.rent_energy(address, energy, idempotency_key=key).operation_id
            order = self._api.wait_for_operation(order_id, timeout=self._wait_timeout, interval=self._poll_interval)
        except Exception as exc:
            # 只有 API 明确拒绝下单才算失败。已有订单号之后的错误只说明查询失败，不说明订单失败。
            refused = isinstance(exc, TronergyError) and not order_id and exc.code not in _UNKNOWN and exc.status < 500
            if not refused:
                raise OrderUnknownError(f"请勿重复下单。先到 TronScan 查看地址能量，再到控制台核对订单 {order_id or key}") from exc
            raise self._readable(exc) from exc
        if order.status != "completed":
            raise TrxFeeError(f"能量未到账（{order.error_code or order.status}），订单 {order_id}")
        return {"data": {"order_id": order_id}}

    def _call(self, request: Any) -> Any:
        try:
            return request()
        except TronergyError as exc:
            raise self._readable(exc) from exc

    @staticmethod
    def _readable(exc: TronergyError) -> TrxFeeError:
        return TrxFeeError(_REASONS.get(exc.code) or ("API-KEY 无效" if exc.status == 401 else f"{exc}（{exc.code}）"), exc.body)
