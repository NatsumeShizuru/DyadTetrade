"""Run an in-memory paper order against three synthetic market events."""

from datetime import datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from dyadtetrade.domain import Bar, Direction, Interval, OrderRequest, OrderStatus
from dyadtetrade.modules.paper_trading import PaperTradingService


def main() -> None:
    service = PaperTradingService()
    symbol = "510300.SH"
    start = datetime(2026, 1, 5, 9, 31, tzinfo=ZoneInfo("Asia/Shanghai"))
    price = Decimal("4.00")

    def market(at: datetime) -> None:
        bar = Bar(symbol, at, Interval.MINUTE_1, price, price, price, price, 1000)
        service.on_bars(at, [bar])

    market(start)
    request = OrderRequest(symbol, Direction.BUY, 300, idempotency_key="example-1")
    order = service.submit(request)
    retry = service.submit(request)
    assert retry.order_id == order.order_id
    assert order.status == OrderStatus.SUBMITTED
    market(start + timedelta(minutes=1))
    account = service.broker.account
    position = account.positions[symbol]
    print(f"Partial fill: {order.filled_quantity}/300, reserved: {account.frozen_cash:.2f}")
    assert order.filled_quantity == 100 and account.frozen_cash == 800
    service.cancel(order.order_id)
    service.assert_reserves()
    assert position.available_quantity == 0 and account.frozen_cash == 0
    print(f"Cancelled remainder. Cash: {account.cash:.2f}, assets: {account.total_assets:.2f}")
    assert account.cash == 999595 and account.total_assets == 999995
    market(start + timedelta(days=1))
    assert position.available_quantity == 100
    print(f"Next day: {position.available_quantity} shares available")


if __name__ == "__main__":
    main()
