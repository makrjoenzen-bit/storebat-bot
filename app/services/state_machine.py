from __future__ import annotations

from app.models import OrderStatus


class IllegalTransition(Exception):
    def __init__(self, current: OrderStatus, target: OrderStatus):
        self.current = current
        self.target = target
        super().__init__(f"Illegal transition {current.value} -> {target.value}")


# Allowed transitions (idempotent self-transitions always allowed)
_ALLOWED: dict[OrderStatus, set[OrderStatus]] = {
    OrderStatus.DRAFT: {
        OrderStatus.AWAITING_PAYMENT,
        OrderStatus.CANCELLED,
        OrderStatus.EXPIRED,
    },
    OrderStatus.AWAITING_PAYMENT: {
        OrderStatus.AWAITING_RECEIPT,
        OrderStatus.SHAM_PENDING_REVIEW,
        OrderStatus.PAID_AWAITING_FULFILLMENT,
        OrderStatus.BUYING,
        OrderStatus.CANCELLED,
        OrderStatus.EXPIRED,
        OrderStatus.REJECTED,
    },
    OrderStatus.AWAITING_RECEIPT: {
        OrderStatus.SHAM_PENDING_REVIEW,
        OrderStatus.CANCELLED,
        OrderStatus.EXPIRED,
        OrderStatus.REJECTED,
    },
    OrderStatus.SHAM_PENDING_REVIEW: {
        OrderStatus.PAID_AWAITING_FULFILLMENT,
        OrderStatus.BUYING,
        OrderStatus.AWAITING_MANUAL_DELIVERY,
        OrderStatus.DELIVERED,
        OrderStatus.REJECTED,
        OrderStatus.FAILED_REFUNDABLE,
    },
    OrderStatus.PAID_AWAITING_FULFILLMENT: {
        OrderStatus.BUYING,
        OrderStatus.AWAITING_MANUAL_DELIVERY,
        OrderStatus.DELIVERED,
        OrderStatus.FAILED_REFUNDABLE,
        OrderStatus.REJECTED,
    },
    OrderStatus.BUYING: {
        OrderStatus.POLLING,
        OrderStatus.DELIVERED,
        OrderStatus.PAID_AWAITING_FULFILLMENT,
        OrderStatus.AWAITING_MANUAL_DELIVERY,
        OrderStatus.FAILED_REFUNDABLE,
    },
    OrderStatus.POLLING: {
        OrderStatus.DELIVERED,
        OrderStatus.PAID_AWAITING_FULFILLMENT,
        OrderStatus.FAILED_REFUNDABLE,
    },
    OrderStatus.AWAITING_MANUAL_DELIVERY: {
        OrderStatus.DELIVERED,
        OrderStatus.REJECTED,
        OrderStatus.FAILED_REFUNDABLE,
    },
    OrderStatus.DELIVERED: set(),
    OrderStatus.REJECTED: set(),
    OrderStatus.CANCELLED: set(),
    OrderStatus.EXPIRED: {
        # Late payment may reopen to admin review without auto-fulfill
        OrderStatus.SHAM_PENDING_REVIEW,
        OrderStatus.PAID_AWAITING_FULFILLMENT,
        OrderStatus.REJECTED,
    },
    OrderStatus.FAILED: {OrderStatus.FAILED_REFUNDABLE, OrderStatus.PAID_AWAITING_FULFILLMENT},
    OrderStatus.FAILED_REFUNDABLE: set(),
}


def can_transition(current: OrderStatus, target: OrderStatus) -> bool:
    if current == target:
        return True  # idempotent
    return target in _ALLOWED.get(current, set())


def transition(current: OrderStatus, target: OrderStatus) -> OrderStatus:
    if current == target:
        return current
    if not can_transition(current, target):
        raise IllegalTransition(current, target)
    return target
