from __future__ import annotations

from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal

from dyadtetrade.domain import (
    Bar,
    CancelRequest,
    Direction,
    Interval,
    Order,
    OrderRequest,
    OrderStatus,
    Tick,
    TradingStatus,
)
from dyadtetrade.modules.oms import OrderManagementService
from dyadtetrade.modules.risk import RiskEngine
from dyadtetrade.modules.simulation import AShareCommission, BarMatcher, SimulatedBroker


class PaperTradingService:
    """Bar-driven paper broker. It has no XtTrader dependency or live order path."""

    def __init__(
        self,
        *,
        initial_cash: Decimal = Decimal("1000000"),
        risk_engine: RiskEngine | None = None,
    ) -> None:
        self.broker = SimulatedBroker(
            initial_cash=initial_cash,
            commission=AShareCommission(commission_rate=Decimal("0.0001")),
            matcher=BarMatcher(max_volume_participation=Decimal("0.1")),
            enforce_t1=True,
            max_history_bars=20_000,
        )
        # Paper runtimes can be started before the first market event.  Give
        # operational lifecycle timestamps a real clock instead of datetime.min.
        self.broker.set_time(datetime.now(UTC))
        self.broker.account.account_id = "paper"
        self.risk = risk_engine or RiskEngine()
        self.oms = OrderManagementService()
        self.last_trade_date: date | None = None
        self.last_reconciled_at: datetime | None = None
        self.strategy_heartbeats: dict[str, datetime] = {}
        self._tick_volumes: dict[str, tuple[datetime, int]] = {}

    def on_ticks(self, ticks: list[Tick], daily_bars: list[Bar]) -> None:
        """Mark using the latest quote, without reusing the day's open or cumulative volume."""
        snapshots = {bar.symbol: bar for bar in daily_bars}
        market: list[Bar] = []
        volumes: dict[str, tuple[datetime, int]] = {}
        for tick in ticks:
            daily = snapshots[tick.symbol]
            prior = self._tick_volumes.get(tick.symbol)
            # The first quote after startup or a date change only establishes a baseline.
            previous = prior[1] if prior and prior[0] == daily.timestamp else daily.volume
            volumes[tick.symbol] = (daily.timestamp, max(previous, daily.volume))
            market.append(
                replace(
                    daily,
                    timestamp=tick.timestamp,
                    interval=Interval.TICK,
                    open=tick.last_price,
                    high=tick.last_price,
                    low=tick.last_price,
                    close=tick.last_price,
                    volume=max(0, daily.volume - previous),
                    amount=Decimal(0),
                    suspended=daily.suspended or tick.trading_status is TradingStatus.SUSPENDED,
                )
            )
        self.on_bars(max(tick.timestamp for tick in ticks), market)
        self._tick_volumes.update(volumes)

    def on_bars(self, timestamp: datetime, bars: list[Bar]) -> None:
        previous = self.last_reconciled_at
        if previous is not None:
            if (previous.tzinfo is None) != (timestamp.tzinfo is None):
                raise ValueError("keep the paper clock timezone consistent")
            if timestamp <= previous:
                raise ValueError("paper bars must advance the clock")
        previous_total_assets = self.broker.account.total_assets
        self.broker.set_time(timestamp)
        if self.last_trade_date != timestamp.date():
            self.broker.settle_new_day()
            self.risk.reset_day()
            self.last_trade_date = timestamp.date()
        for trade in self.broker.match(bars):
            order = self.oms.orders.get(trade.order_id)
            paper_trade = replace(
                trade,
                execution_mode="paper",
                account_id="paper",
                strategy_id=order.request.strategy_id if order is not None else "",
                source="paper_match",
                is_simulated=True,
            )
            self.oms.record_trade(paper_trade)
        self.broker.mark(bars)
        self.risk.monitor_intraday(
            now=timestamp,
            account=self.broker.account,
            last_market_at=max((bar.timestamp for bar in bars), default=None),
            gateway_connected=True,
            strategy_heartbeats=self.strategy_heartbeats,
            active_orders=self.oms.active_orders(),
            previous_total_assets=previous_total_assets,
        )
        self.reconcile(timestamp)

    def heartbeat_strategy(self, strategy_id: str, at: datetime) -> None:
        self.strategy_heartbeats[strategy_id] = at

    def submit(self, request: OrderRequest) -> Order:
        if request.account_id != "paper":
            raise ValueError("paper orders require the paper account")
        if not request.idempotency_key.strip() or not request.client_order_id.strip():
            raise ValueError("paper order identifiers must not be empty")
        keys = {
            key
            for key in (
                self.oms.by_client_order_id.get(request.client_order_id),
                self.oms.by_idempotency_key.get(request.idempotency_key),
            )
            if key is not None
        }
        if keys:
            if len(keys) != 1:
                raise ValueError("conflicting paper order identifiers")
            existing = self.oms.orders[next(iter(keys))]
            previous = existing.request
            if (
                replace(
                    request,
                    client_order_id=previous.client_order_id,
                    created_at=previous.created_at,
                )
                != previous
            ):
                raise ValueError("paper order identifier already used for a different request")
            return existing
        market = self.broker.current(request.symbol)
        result = self.risk.check_order(
            request,
            account=self.broker.account,
            market=market,
            active_orders=self.oms.active_orders(),
            now=self.broker.now,
        )
        if not result.accepted:
            order = Order(f"RISK-{request.client_order_id}", request)
            order.reject_reason = f"{result.code}: {result.message}"
            order.transition(OrderStatus.RISK_REJECTED, self.broker.now)
            return self.oms.register(order, self.broker.now)
        return self.oms.register(self.broker.submit_order(request), self.broker.now)

    def cancel(self, order_id: str) -> Order | None:
        request = CancelRequest(order_id, requested_at=self.broker.now)
        order = self.oms.orders.get(order_id)
        if order is None or order.status not in {
            OrderStatus.SUBMITTED,
            OrderStatus.PARTIALLY_FILLED,
            OrderStatus.CANCELLING,
        }:
            return order
        self.oms.request_cancel(request, self.broker.now)
        cancelled = self.broker.cancel_order(request)
        if cancelled is None:
            raise RuntimeError("active paper order is missing from the broker")
        self.risk.record_cancel()
        return cancelled

    def assert_reserves(self) -> None:
        account = self.broker.account
        account.assert_identity()
        reserved_cash = Decimal(0)
        reserved_shares: dict[str, int] = {}
        for order in self.oms.active_orders():
            symbol = order.request.symbol
            if order.request.direction is Direction.BUY:
                if order.frozen_cash < 0:
                    raise ValueError("negative paper buy reserve")
                reserved_cash += order.frozen_cash
            else:
                if (
                    order.frozen_quantity != order.remaining_quantity
                    or symbol not in account.positions
                ):
                    raise ValueError("inconsistent paper sell reserve")
                reserved_shares[symbol] = reserved_shares.get(symbol, 0) + order.frozen_quantity
        if reserved_cash != account.frozen_cash:
            raise ValueError("paper cash reserves do not reconcile")
        for symbol, position in account.positions.items():
            if (
                position.today_bought < 0
                or position.available_quantity < 0
                or reserved_shares.get(symbol, 0) != position.frozen_quantity
                or position.available_quantity + position.today_bought + position.frozen_quantity
                != position.quantity
            ):
                raise ValueError(f"paper position does not reconcile for {symbol}")

    def reconcile(self, at: datetime) -> None:
        for order in self.broker.orders:
            if order.order_id not in self.oms.orders:
                self.oms.register(order, at)
        self.assert_reserves()
        self.last_reconciled_at = at

    def execution_snapshot(self) -> dict[str, object]:
        ledger = self.snapshot()
        switches = self.risk.switches
        if switches.global_stop:
            state = "HALTED"
        elif switches.cancel_only:
            state = "CANCEL_ONLY"
        elif switches.no_new_positions:
            state = "REDUCE_ONLY"
        else:
            state = "NORMAL"
        return {
            "execution_mode": "paper",
            "engine_role": "paper",
            "engine_online": True,
            "connected": False,
            "subscribed": False,
            "account_healthy": True,
            "account": "paper",
            "assets": ledger["account"],
            "positions": ledger["positions"],
            "orders": ledger["orders"],
            "trades": ledger["trades"],
            "last_reconciled_at": ledger["last_reconciled_at"],
            "kill_switch": switches.global_stop,
            "cancel_only": switches.cancel_only,
            "no_new_positions": switches.no_new_positions,
            "risk_state": {"state": state, "reason": "本机模拟账本，未连接券商账户"},
        }

    def snapshot(self) -> dict[str, object]:
        account = self.broker.account
        return {
            "mode": "paper",
            "account": {
                "account_id": account.account_id,
                "cash": str(account.cash),
                "available_cash": str(account.available_cash),
                "frozen_cash": str(account.frozen_cash),
                "positions_value": str(account.positions_value),
                "total_assets": str(account.total_assets),
            },
            "positions": [
                {
                    "symbol": position.symbol,
                    "quantity": position.quantity,
                    "available_quantity": position.available_quantity,
                    "frozen_quantity": position.frozen_quantity,
                    "average_cost": str(position.average_cost),
                    "last_price": str(position.last_price),
                    "market_value": str(position.market_value),
                    "today_bought": position.today_bought,
                }
                for position in account.positions.values()
            ],
            "orders": [
                {
                    "order_id": order.order_id,
                    "symbol": order.request.symbol,
                    "direction": order.request.direction.value,
                    "quantity": order.request.quantity,
                    "filled_quantity": order.filled_quantity,
                    "remaining_quantity": order.remaining_quantity,
                    "frozen_cash": str(order.frozen_cash),
                    "frozen_quantity": order.frozen_quantity,
                    "updated_at": order.updated_at.isoformat() if order.updated_at else None,
                    "status": order.status.value,
                    "reject_reason": order.reject_reason,
                }
                for order in self.oms.orders.values()
            ],
            "trades": [
                {
                    "trade_id": trade.trade_id,
                    "order_id": trade.order_id,
                    "symbol": trade.symbol,
                    "direction": trade.direction.value,
                    "strategy_id": trade.strategy_id,
                    "quantity": trade.quantity,
                    "price": str(trade.price),
                    "fees": str(trade.total_fees),
                    "source": trade.source,
                    "execution_mode": trade.execution_mode,
                    "is_simulated": trade.is_simulated,
                    "timestamp": trade.timestamp.isoformat(),
                }
                for trade in self.oms.trades.values()
            ],
            "risk": {
                "global_stop": self.risk.switches.global_stop,
                "cancel_only": self.risk.switches.cancel_only,
                "no_new_positions": self.risk.switches.no_new_positions,
                "daily_order_count": self.risk.daily_order_count,
                "daily_turnover": str(self.risk.daily_turnover),
                "events": [
                    {
                        "code": event.code,
                        "message": event.message,
                        "checked_at": event.checked_at.isoformat(),
                        "details": event.details,
                    }
                    for event in self.risk.events[-100:]
                ],
            },
            "last_reconciled_at": (
                self.last_reconciled_at.isoformat() if self.last_reconciled_at else None
            ),
        }
