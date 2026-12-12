from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

from dyadtetrade.domain import Direction, Order

CENT = Decimal("0.01")


def money(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


@dataclass(frozen=True, slots=True)
class FeeBreakdown:
    commission: Decimal
    stamp_duty: Decimal
    transfer_fee: Decimal

    @property
    def total(self) -> Decimal:
        return self.commission + self.stamp_duty + self.transfer_fee


@dataclass(frozen=True, slots=True)
class AShareCommission:
    commission_rate: Decimal = Decimal("0.0003")
    minimum_commission: Decimal = Decimal("5")
    stamp_duty_rate: Decimal = Decimal("0.0005")
    transfer_fee_rate: Decimal = Decimal("0")

    def calculate(self, direction: Direction, price: Decimal, quantity: int) -> FeeBreakdown:
        if price <= 0 or quantity <= 0:
            raise ValueError("fee input price and quantity must be positive")
        return self._on_notional(direction, price * quantity)

    def for_fill(self, order: Order, price: Decimal, quantity: int) -> FeeBreakdown:
        """Charge the change in cumulative order fees, including one minimum commission."""
        if not order.filled_quantity:
            return self.calculate(order.request.direction, price, quantity)
        gross = order.average_fill_price * order.filled_quantity
        before = self._on_notional(order.request.direction, gross)
        after = self._on_notional(order.request.direction, gross + price * quantity)
        return FeeBreakdown(
            after.commission - before.commission,
            after.stamp_duty - before.stamp_duty,
            after.transfer_fee - before.transfer_fee,
        )

    def _on_notional(self, direction: Direction, notional: Decimal) -> FeeBreakdown:
        commission = money(max(notional * self.commission_rate, self.minimum_commission))
        stamp_duty = (
            money(notional * self.stamp_duty_rate) if direction is Direction.SELL else Decimal("0")
        )
        transfer_fee = money(notional * self.transfer_fee_rate)
        result = FeeBreakdown(commission, stamp_duty, transfer_fee)
        if result.total < 0:
            raise ArithmeticError("fees must never be negative")
        return result
