from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import Mock

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from dyadtetrade.core.config import ExecutionMode, Settings
from dyadtetrade.db.models import OmsOrderRecord, PaperAccountRecord
from dyadtetrade.db.session import Base
from dyadtetrade.domain import (
    Bar,
    Direction,
    Interval,
    OrderRequest,
    OrderStatus,
    OrderType,
    PriceType,
    Tick,
)
from dyadtetrade.modules.paper_trading import PaperStrategyRunner, PaperTradingService
from dyadtetrade.modules.paper_trading.repository import recover_paper_state, save_paper_state
from dyadtetrade.modules.risk import RiskEngine, RiskLimits
from dyadtetrade.modules.simulation import BarMatcher
from dyadtetrade.trading.client import TradingEngineClient

START = datetime(2026, 1, 5, 9, 31, tzinfo=UTC)
SYMBOL = "510300.SH"


def tick(service: PaperTradingService, minute: int, price: str = "10", volume: int = 1000) -> None:
    time = START + timedelta(minutes=minute)
    value = Decimal(price)
    service.on_bars(
        time, [Bar(SYMBOL, time, Interval.MINUTE_1, value, value, value, value, volume)]
    )


def buy(count: int = 200) -> OrderRequest:
    return OrderRequest(SYMBOL, Direction.BUY, count, strategy_id="test")


def test_partial_fill_is_fifo_with_one_fee_and_one_volume_budget() -> None:
    service = PaperTradingService()
    tick(service, 0)
    first = service.submit(buy())
    second = service.submit(buy())
    tick(service, 1)
    assert (first.filled_quantity, second.filled_quantity) == (100, 0)
    assert first.frozen_cash == 1000
    tick(service, 2, "11")
    assert first.status == OrderStatus.FILLED
    assert second.filled_quantity == 0
    assert sum(t.commission for t in service.oms.trades.values()) == 5
    tick(service, 3)
    assert second.filled_quantity == 100
    assert service.cancel(second.order_id) is second
    assert second.status == OrderStatus.CANCELLED
    service.cancel(second.order_id)
    service.cancel(first.order_id)
    assert service.risk.consecutive_cancels == 1
    assert service.broker.account.frozen_cash == 0
    assert service.broker.account.available_cash == 1_000_000 - 3110
    service.assert_reserves()


def test_retries_do_not_consume_risk_limits_or_change_identifiers() -> None:
    service = PaperTradingService()
    tick(service, 0)
    request = buy()
    order = service.submit(request)
    duplicate = replace(request, client_order_id="retry")
    assert service.submit(duplicate) is order
    with pytest.raises(ValueError, match="different request"):
        service.submit(replace(duplicate, quantity=300))
    with pytest.raises(ValueError, match="paper account"):
        service.submit(replace(duplicate, account_id="other"))
    assert service.risk.daily_order_count == 1
    assert service.risk.daily_turnover == 2000
    assert service.risk.consecutive_rejections == 0
    assert len(service.oms.orders) == 1


def test_pending_reserves_count_towards_exposure() -> None:
    service = PaperTradingService(initial_cash=Decimal("15000"))
    tick(service, 0)
    first = service.submit(buy())
    rejected = service.submit(buy())
    assert rejected.status == OrderStatus.RISK_REJECTED
    assert "MAX_SYMBOL_WEIGHT" in str(rejected.reject_reason)
    service.cancel(first.order_id)
    assert service.submit(buy()).status == OrderStatus.SUBMITTED


def test_gap_cannot_spend_another_orders_cash() -> None:
    risk = RiskEngine(
        RiskLimits(max_symbol_weight=Decimal("1"), max_total_position_weight=Decimal("1"))
    )
    service = PaperTradingService(initial_cash=Decimal("2050"), risk_engine=risk)
    tick(service, 0)
    first = service.submit(buy(100))
    second = service.submit(buy(100))
    tick(service, 1, "12")
    assert first.filled_quantity == second.filled_quantity == 0
    assert service.broker.account.available_cash == 40
    service.cancel(second.order_id)
    tick(service, 2, "12")
    assert first.filled_quantity == 100
    assert service.broker.account.available_cash == 845
    service.assert_reserves()


@pytest.mark.asyncio
async def test_partial_limit_restart_settlement_and_sell_cancellation(tmp_path: Path) -> None:
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'recovery.db'}")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    service = PaperTradingService()
    tick(service, 0)
    request = replace(
        buy(300),
        order_type=OrderType.LIMIT,
        price_type=PriceType.LIMIT,
        limit_price=Decimal("10"),
        signal_id="signal",
        strategy_release_id="release",
    )
    order = service.submit(request)
    tick(service, 1)
    assert order.status == OrderStatus.PARTIALLY_FILLED
    service.risk.switches.stopped_strategies = {"halted"}
    async with factory() as session:
        await save_paper_state(session, service)
    restored = PaperTradingService()
    async with factory() as session:
        assert await recover_paper_state(session, restored)
    assert restored.broker.now == START + timedelta(minutes=1)
    assert restored.risk.daily_order_count == 1
    assert restored.risk.daily_turnover == 3000
    assert restored.risk.switches.stopped_strategies == {"halted"}
    recovered = restored.submit(request)
    assert recovered.request == request
    assert recovered.order_id == order.order_id
    assert recovered.submitted_at == START
    assert recovered.frozen_cash == 2000
    restored.broker.matcher = BarMatcher(
        slippage_bps=Decimal("10"), max_volume_participation=Decimal(".1")
    )
    tick(restored, 2, "10.10")
    assert recovered.filled_quantity == 100
    tick(restored, 3)
    assert recovered.filled_quantity == 200
    assert recovered.average_fill_price == 10
    restored.cancel(recovered.order_id)
    assert restored.broker.account.frozen_cash == 0
    position = restored.broker.account.positions[SYMBOL]
    assert (position.today_bought, position.available_quantity) == (200, 0)
    assert sum(t.commission for t in restored.oms.trades.values()) == 5
    tick(restored, 1440)
    assert (position.today_bought, position.available_quantity) == (0, 200)
    assert restored.risk.daily_order_count == 0
    sell = restored.submit(OrderRequest(SYMBOL, Direction.SELL, 200))
    assert sell.frozen_quantity == 200
    tick(restored, 1441)
    async with factory() as session:
        await save_paper_state(session, restored)
    final = PaperTradingService()
    async with factory() as session:
        assert await recover_paper_state(session, final)
    final.cancel(sell.order_id)
    remaining = final.broker.account.positions[SYMBOL]
    assert (remaining.quantity, remaining.available_quantity, remaining.frozen_quantity) == (
        100,
        100,
        0,
    )
    final.assert_reserves()
    await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("count", [1, 2])
async def test_legacy_buys_must_reconcile_without_guessing(count: int) -> None:
    engine = create_async_engine("sqlite+aiosqlite://")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    service = PaperTradingService()
    tick(service, 0)
    for _ in range(count):
        service.submit(buy())
    async with factory() as session:
        await save_paper_state(session, service)
        account = await session.scalar(select(PaperAccountRecord))
        assert account
        account.runtime_json = None
        for record in await session.scalars(select(OmsOrderRecord)):
            record.payload_json = json.dumps({"limit_price": None})
            record.submitted_at = None
        await session.commit()
    restored = PaperTradingService()
    async with factory() as session:
        if count == 1:
            assert await recover_paper_state(session, restored)
            restored.cancel(restored.oms.active_orders()[0].order_id)
            assert restored.broker.account.frozen_cash == 0
        else:
            with pytest.raises(ValueError, match="multiple pending buys"):
                await recover_paper_state(session, restored)
    await engine.dispose()


def test_strategy_receives_only_its_own_partial_fills(monkeypatch: pytest.MonkeyPatch) -> None:
    service = PaperTradingService()
    runner = PaperStrategyRunner(
        service, "buy_and_hold", "test", {"symbol": SYMBOL, "quantity": 300}
    )
    runner.start()
    orders = Mock()
    trades = Mock()
    monkeypatch.setattr(runner.strategy, "on_order", orders)
    monkeypatch.setattr(runner.strategy, "on_trade", trades)
    tick(service, 0)
    service.submit(replace(buy(100), strategy_id="someone-else"))
    service.submit(buy(300))
    for minute in (1, 2, 3):
        tick(service, minute)
        runner._dispatch_order_and_trade_updates()
    assert orders.call_count == 3
    assert trades.call_count == 2
    runner.restore(runner.snapshot())
    runner._dispatch_order_and_trade_updates()
    assert trades.call_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", [ExecutionMode.PAPER, ExecutionMode.DISABLED])
async def test_local_modes_never_use_engine_ipc(
    mode: ExecutionMode, monkeypatch: pytest.MonkeyPatch
) -> None:
    ipc = Mock(side_effect=AssertionError("unexpected IPC"))
    monkeypatch.setattr("dyadtetrade.trading.client.httpx.Client", ipc)
    monkeypatch.setattr("dyadtetrade.trading.client.httpx.AsyncClient", ipc)
    service = PaperTradingService()
    client = TradingEngineClient(
        Settings(execution_mode=mode), paper_status=service.execution_snapshot
    )
    status = client.status()
    assert status["execution_mode"] == mode.value
    assert not status["connected"]
    assert status["engine_online"] == (mode is ExecutionMode.PAPER)
    with pytest.raises(RuntimeError, match="unavailable"):
        await client.request("POST", "/connect")
    ipc.assert_not_called()


def test_realtime_uses_quote_time_incremental_volume_and_current_price() -> None:
    service = PaperTradingService()
    start = START + timedelta(hours=2)
    daily = Bar(
        SYMBOL,
        START,
        Interval.DAY_1,
        Decimal(8),
        Decimal(13),
        Decimal(7),
        Decimal(10),
        100_000,
        is_final=False,
    )

    def quote(seconds: int, price: int, volume: int) -> None:
        tick = Tick(SYMBOL, start + timedelta(seconds=seconds), Decimal(price))
        service.on_ticks([tick], [replace(daily, close=Decimal(price), volume=volume)])

    quote(0, 10, 100_000)
    assert not service.risk.switches.no_new_positions
    order = service.submit(buy(300))
    assert order.status is OrderStatus.SUBMITTED
    quote(1, 11, 100_000)
    assert order.filled_quantity == 0
    quote(2, 12, 101_000)
    assert (order.filled_quantity, order.average_fill_price) == (100, Decimal(12))
    with pytest.raises(ValueError, match="advance"):
        quote(2, 13, 102_000)
    quote(3, 10, 102_000)
    assert (order.filled_quantity, order.average_fill_price) == (200, Decimal(11))
    # A new trading day must not reuse volume reported before the first quote.
    tomorrow = start + timedelta(days=1)
    service.on_ticks(
        [Tick(SYMBOL, tomorrow, Decimal(10))],
        [replace(daily, timestamp=START + timedelta(days=1), volume=200_000)],
    )
    assert order.filled_quantity == 200
    service.assert_reserves()
